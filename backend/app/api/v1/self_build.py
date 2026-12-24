"""Reader-facing self-built library endpoints (v1.3).

The whole flow is one upload plus polling
-----------------------------------------
``POST /self-build/jobs`` accepts a PDF, checks the allowance, stores the bytes,
creates a job and dispatches the worker — then returns immediately. The frontend
polls ``GET /self-build/jobs/{id}`` for stage/progress, exactly like the admin zip
import does. No websocket, no second connection to keep alive.

Why the upload is refused *before* storing bytes when quota is short
-------------------------------------------------------------------
Counting pages needs the bytes, so the file is read first, but nothing is written
to storage and no job row is created until the allowance check passes. A refused
upload therefore leaves no orphan object and no phantom job in the user's list.

Retry is the user's decision
----------------------------
``POST /self-build/jobs/{id}/retry`` re-dispatches the same job. Finished parts
stay finished (see the task module), so a retry costs nothing for what already
worked, and the user's page ledger is not charged twice.
"""

from __future__ import annotations

import io
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, UploadFile
from sqlalchemy import func, select

from app.api.deps import CurrentUser
from app.core.deps import DbSession
from app.core.errors import BadRequest, ErrorCode, NotFound, TrialBlocked
from app.models.self_build import ParseJob
from app.schemas.common import ok
from app.services import self_build_service
from app.services.config_service import get_config
from app.services.parse_quota_service import check_quota, quota_view
from app.services.setup_service import GRANULARITY
from app.services.sheet_service import count_sheet_pages

logger = logging.getLogger("kbsite.api.selfbuild")


async def _block_trial(session: DbSession, current: CurrentUser) -> None:
    """Block trial accounts from the self-build library (v1.9).

    自建库是激活专属功能，试用态一律 403 TRIAL_BLOCKED。挂在 router 级
    dependencies 上，覆盖上传/解析任务/重试/取消/额度/列表全部接口——
    后端是唯一的锁。到期账号先被 CurrentUser 的访问守卫拦成
    ACCOUNT_EXPIRED（白名单之外），这里只处理试用态。

    Args:
        session: request-scoped database session.
        current: the authenticated reader.

    Raises:
        TrialBlocked: the account is in trial state.
    """
    from app.services.access_service import STATE_TRIAL, get_access

    info = await get_access(session, current.user)
    if info.state == STATE_TRIAL:
        raise TrialBlocked()


router = APIRouter(
    prefix="/self-build",
    tags=["self-build"],
    dependencies=[Depends(_block_trial)],
)

__all__ = ["router"]

#: Fallback upload ceiling (MB); the console can lower it.
_DEFAULT_MAX_MB = 60


def _job_out(
    job: ParseJob,
    *,
    space_slug: str | None = None,
    queue_ahead: int | None = None,
    upstream_degraded: bool = False,
) -> dict[str, Any]:
    """Project a job for the reader (never exposes storage keys or tokens).

    Args:
        job: the job row.
        space_slug: the built book's slug when known, so the frontend navigates
            by the real identifier instead of reconstructing it from the job id.
        queue_ahead: how many of the caller's own earlier jobs are still unfinished.
            None when not computed. Only counts the caller's jobs — showing a
            site-wide queue depth would leak other users' activity.
        upstream_degraded: MinerU's shared daily priority budget is exhausted, so
            work is queued upstream at lower priority. This is NOT a failure and
            the UI must say "waiting", not "broken".
    """
    return {
        "id": str(job.id),
        "queue_ahead": queue_ahead,
        "upstream_degraded": upstream_degraded,
        "title": job.title,
        "filename": job.filename,
        "space_id": str(job.space_id) if job.space_id else None,
        "space_slug": space_slug,
        "page_count": job.page_count,
        "granularity": job.granularity or "standard",
        "part_count": job.part_count,
        "stage": job.stage,
        "progress": job.progress,
        # v2.0.1: fine-grained progress (stage label, page/batch counts, retries,
        # last error, model, heartbeat). The reader bar advances per batch and the
        # UI can show "转写第 x/y 页·第 n/m 批" + an honest stall hint.
        "progress_detail": (job.report_json or {}).get("progress_detail") or {},
        "status": job.status,
        "error_code": job.error_code,
        "error_detail": job.error_detail,
        "retry_count": job.retry_count,
        "charged_pages": job.charged_pages,
        "parts": [
            {
                "index": p.get("index"),
                "pages": p.get("pages"),
                "done": bool(p.get("done")),
                "error": p.get("error") or "",
            }
            for p in (job.parts_json or [])
        ],
        "report": job.report_json or {},
        "created_at": job.created_at.isoformat() if job.created_at else None,
    }


@router.get("/quota", summary="我的解析额度")
async def my_quota(session: DbSession, current: CurrentUser) -> dict[str, Any]:
    """Return the reader's lifetime pool and monthly headroom.

    Args:
        session: request-scoped database session.
        current: the authenticated reader.

    Returns:
        dict[str, Any]: ``ok`` envelope with the allowance and the upload ceiling.
    """
    from app.services.credit_service import credit_view

    view = await quota_view(session, user_id=current.user_id)
    wallet = await credit_view(session, user_id=current.user_id)
    max_mb = await get_config(session, "selfbuild_max_upload_mb", default=_DEFAULT_MAX_MB)
    enabled = await get_config(session, "selfbuild_enabled", default=True)
    split_at = await get_config(
        session, "selfbuild_split_pages", default=self_build_service.SPLIT_PAGES
    )
    # v1.2.4 J: the reader page shows which parse mode is live (vision vs
    # mineru+vision). Normalisation lives in build_config; reuse it so the
    # badge can never disagree with what the worker actually runs.
    build_cfg = await self_build_service.build_config(session)
    return ok(
        {
            **view.as_dict(),
            # v1.4: Credits are the ledger; pages above are a derived view. Both are
            # sent so the page can show the currency and the familiar page count.
            "credits_balance": wallet.balance,
            "credits_per_page": wallet.credits_per_page,
            "credits_month_remaining": wallet.month_remaining,
            "enabled": bool(enabled),
            "max_upload_mb": int(max_mb),
            "split_pages": int(split_at),
            "parse_engine": build_cfg["engine"],
        }
    )


@router.get("/jobs", summary="我的自建库任务")
async def list_jobs(session: DbSession, current: CurrentUser) -> dict[str, Any]:
    """List the reader's own jobs, newest first.

    Args:
        session: request-scoped database session.
        current: the authenticated reader.

    Returns:
        dict[str, Any]: ``ok`` envelope with the job list.
    """
    rows = (
        (
            await session.execute(
                select(ParseJob)
                .where(ParseJob.user_id == current.user_id)
                .order_by(ParseJob.created_at.desc())
                .limit(50)
            )
        )
        .scalars()
        .all()
    )
    slugs = await _slugs_for(session, rows)
    return ok([_job_out(j, space_slug=slugs.get(j.space_id)) for j in rows])


#: 一次上传最多文件数（多选按序合并成一个库；20 与综合测试章节上限同量级）。
_MAX_FILES_PER_JOB = 20

_CONTENT_TYPES = {
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "ppt": "application/vnd.ms-powerpoint",
    "pdf": "application/pdf",
    # v2.0.2：Word 与 Markdown 本地抽取建库，可与 PDF/PPT 混合上传。
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "doc": "application/msword",
    "md": "text/markdown",
    # v3.6.0：Excel 表格，本地读取，不经视觉模型。
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "xls": "application/vnd.ms-excel",
    "csv": "text/csv",
}


_SHEET_EXTS = frozenset({"xlsx", "xls", "csv"})


def _count_one(filename: str, data: bytes, max_mb: int) -> tuple[str, int]:
    """Validate one uploaded file and count its pages/slides.

    Args:
        filename: original upload name.
        data: the file bytes.
        max_mb: per-file ceiling.

    Returns:
        tuple: ``(extension, page_count)``.

    Raises:
        BadRequest: wrong type, empty, too large, unreadable, or zero pages.
    """
    lowered = filename.lower()
    ext = ""
    for candidate in _CONTENT_TYPES:
        if lowered.endswith(f".{candidate}"):
            ext = candidate
            break
    if not ext:
        raise BadRequest(
            f"「{filename}」格式不支持：目前支持 PDF、Word（.docx/.doc）、"
            "Excel（.xlsx/.xls/.csv）、Markdown（.md）与 PPT（.pptx/.ppt）文件，可混合上传",
            code=ErrorCode.BAD_REQUEST,
        )
    if not data:
        raise BadRequest(f"「{filename}」是空文件", code=ErrorCode.BAD_REQUEST)
    if len(data) > max_mb * 1024 * 1024:
        raise BadRequest(
            f"「{filename}」超过 {max_mb}MB 上限，请压缩后再上传",
            code=ErrorCode.BAD_REQUEST,
        )
    try:
        if ext == "pptx":
            pages = self_build_service.count_slides(data)
        elif ext == "ppt":
            pages = self_build_service.count_ppt_slides(data)
        elif ext == "docx":
            pages = self_build_service.count_docx_pages(data)
        elif ext == "doc":
            pages = self_build_service.count_doc_pages(data)
        elif ext == "md":
            pages = self_build_service.count_md_pages(data)
        elif ext in _SHEET_EXTS:
            pages = count_sheet_pages(data, ext)
        else:
            pages = self_build_service.count_pages(data)
    except ValueError as exc:
        reason = str(exc)
        if reason == "legacy_complex":
            detail = (
                f"「{filename}」是旧版 Word 复杂格式，无法直接解析。"
                "请用 Word/WPS 另存为 .docx 后重新上传。"
            )
        elif reason == "sheet_too_large":
            detail = f"「{filename}」表格太大，请只保留需要的工作表，或拆成几个文件再上传。"
        elif reason == "encrypted":
            detail = f"「{filename}」已加密，无法解析。请提供未加密的文件。"
        elif ext in ("pptx", "ppt"):
            detail = f"「{filename}」无法读取，可能已损坏或不是有效的 PPT 文件。请换一份文件。"
        elif ext == "docx":
            detail = f"「{filename}」无法读取，可能已损坏或不是有效的 Word 文件。请换一份文件。"
        elif ext in _SHEET_EXTS:
            detail = f"「{filename}」无法读取，可能已损坏、加了密码或不是有效的表格文件。请换一份文件。"
        else:
            detail = f"「{filename}」无法读取，可能已损坏。请换一份文件。"
        raise BadRequest(detail, code=ErrorCode.BAD_REQUEST) from None
    if pages <= 0:
        if ext in ("pptx", "ppt"):
            kind = "幻灯片"
        elif ext in ("docx", "doc", "md"):
            kind = "正文内容"
        elif ext in _SHEET_EXTS:
            kind = "表格内容"
        else:
            kind = "页面"
        raise BadRequest(
            f"「{filename}」没有可解析的{kind}", code=ErrorCode.BAD_REQUEST
        )
    return ext, pages


def _parse_file_roles(raw: str, count: int) -> list[str]:
    """Parse the ``file_roles`` multipart field (v2.1.1 契约7).

    Args:
        raw: JSON string array aligned with the uploaded files; empty means
            "all textbook" (the pre-v2.1.1 behaviour).
        count: number of uploaded files.

    Returns:
        list[str]: one role per file, each ``"textbook"`` or ``"bank"``.

    Raises:
        BadRequest: not a JSON array, wrong length, or an unknown role value.
    """
    if not raw.strip():
        return ["textbook"] * count
    import json

    try:
        parsed = json.loads(raw)
    except ValueError:
        raise BadRequest(
            "文件角色格式不正确：应为 JSON 数组", code=ErrorCode.BAD_REQUEST
        ) from None
    if not isinstance(parsed, list) or len(parsed) != count:
        raise BadRequest(
            "文件角色数量与上传文件不一致，请重新选择", code=ErrorCode.BAD_REQUEST
        )
    roles: list[str] = []
    for item in parsed:
        if item not in ("textbook", "bank"):
            raise BadRequest(
                "文件角色只能是教材（textbook）或题库（bank）", code=ErrorCode.BAD_REQUEST
            )
        roles.append(str(item))
    return roles


@router.post("/jobs", summary="上传资料建库（可多选，按序合并）")
async def create_job(
    session: DbSession,
    current: CurrentUser,
    file: UploadFile | None = None,
    files: list[UploadFile] | None = None,
    title: str = "",
    file_roles: str = "",
    granularity: str = "standard",
) -> dict[str, Any]:
    """Accept one or more ordered files and start the pipeline.

    1.2.1 任务五b：多选上传。``files``（multipart 同名多值）按**上传顺序**
    合并成一个库；旧单文件契约 ``file`` 原样保留（两者同传时 files 优先）。
    每个文件独立校验与计页，全部通过才落盘建任务——拒绝不留孤儿对象。

    v2.1.1（契约7）：``file_roles`` 是 JSON 字符串数组，与 files 顺序对齐，
    值 "textbook"（教材/PPT）| "bank"（习题/题库）；缺省全 textbook。含 bank
    时建库练习以题库原题为主、不足才自命（规则经 extra_instruction 注入）。

    Args:
        session: request-scoped database session.
        current: the authenticated reader.
        file: legacy single-file field.
        files: ordered multi-file field (the frontend sends selection order).
        title: optional book name; defaults to the first file name.
        file_roles: JSON array of per-file roles, aligned with ``files``.
        granularity: ``coarse`` / ``standard`` / ``fine`` — how finely the material
            is split into notes (v3.6.0). Does not change the price per page.

    Returns:
        dict[str, Any]: ``ok`` envelope with the new job.

    Raises:
        BadRequest: feature disabled, no file, wrong type, too large, unreadable,
        bad file_roles, or insufficient allowance.
    """
    enabled = await get_config(session, "selfbuild_enabled", default=True)
    if not enabled:
        raise BadRequest("自建库功能当前未开放", code=ErrorCode.BAD_REQUEST)

    uploads = list(files or [])
    if not uploads and file is not None:
        uploads = [file]
    if not uploads:
        raise BadRequest("请选择要上传的文件", code=ErrorCode.BAD_REQUEST)
    if len(uploads) > _MAX_FILES_PER_JOB:
        raise BadRequest(
            f"一次最多上传 {_MAX_FILES_PER_JOB} 个文件，请分批建库",
            code=ErrorCode.BAD_REQUEST,
        )
    roles = _parse_file_roles(file_roles, len(uploads))
    if granularity not in GRANULARITY:
        raise BadRequest("建库颗粒度只能是概览、标准或精细", code=ErrorCode.BAD_REQUEST)

    max_mb = int(
        await get_config(session, "selfbuild_max_upload_mb", default=_DEFAULT_MAX_MB)
    )
    # 先全部读入并校验（拒绝不落盘）；20×60MB 的理论上界由请求体帽兜底。
    prepared: list[tuple[str, str, bytes, int]] = []
    total_pages = 0
    for upload in uploads:
        filename = (upload.filename or "document.pdf").strip()
        data = await upload.read()
        ext, pages = _count_one(filename, data, max_mb)
        prepared.append((filename, ext, data, pages))
        total_pages += pages

    # Refuse before writing anything: no orphan object, no phantom job.
    await check_quota(session, user_id=current.user_id, pages=total_pages)

    first_name = prepared[0][0]
    name = (title or first_name.rsplit(".", 1)[0]).strip()[:200] or "我的知识库"
    display_name = (
        first_name
        if len(prepared) == 1
        else f"{first_name} 等 {len(prepared)} 个文件"
    )
    job = ParseJob(
        user_id=current.user_id,
        title=name,
        filename=display_name[:300],
        storage_key="",
        page_count=total_pages,
        granularity=granularity,
        stage="uploaded",
        status="pending",
        error_code="",
        error_detail="",
    )
    session.add(job)
    await session.flush()

    from app.services.storage import get_storage

    storage = get_storage()
    files_meta: list[dict[str, Any]] = []
    for index, (filename, ext, data, pages) in enumerate(prepared):
        key = f"selfbuild/{current.user_id}/{job.id}/f{index}.{ext}"
        # storage.put takes a readable stream, not bytes (see StorageBackend.put).
        await storage.put(key, io.BytesIO(data), content_type=_CONTENT_TYPES[ext])
        files_meta.append(
            {
                "index": index,
                "filename": filename[:300],
                "storage_key": key,
                "pages": pages,
                "done": False,
                # v2.1.1（契约7）：textbook | bank，建库练习策略据此分流。
                "role": roles[index],
            }
        )
    job.files_json = files_meta
    # 单文件任务的 storage_key 保持旧口径（首个文件的 key），旧读取路径不破坏。
    job.storage_key = files_meta[0]["storage_key"]
    await session.commit()

    from app.tasks.self_build_tasks import run_self_build

    run_self_build.delay(str(job.id))
    logger.info(
        "selfbuild job=%s queued files=%s pages=%s user=%s",
        job.id,
        len(prepared),
        total_pages,
        current.user_id,
    )
    return ok(_job_out(job))


async def _queue_ahead(
    session: DbSession, job: ParseJob
) -> int | None:
    """How many of THIS user's earlier jobs are still unfinished.

    Deliberately per-user, not site-wide: a global queue depth would tell one
    reader how many books other people are building. None for terminal jobs, so
    the UI stops showing a queue hint once the work is done.
    """
    if job.status not in ("pending", "running"):
        return None
    count = await session.scalar(
        select(func.count())
        .select_from(ParseJob)
        .where(
            ParseJob.user_id == job.user_id,
            ParseJob.status.in_(("pending", "running")),
            ParseJob.created_at < job.created_at,
        )
    )
    return int(count or 0)


async def _upstream_degraded(session: DbSession) -> bool:
    """Whether MinerU's shared daily priority budget is used up.

    Reads the same per-account grouping the scheduler uses: tokens of one account
    share ONE budget, so summing per token would understate congestion.
    """
    from datetime import UTC, datetime

    from app.models.self_build import MinerUToken

    today = datetime.now(UTC).date()
    rows = (
        (
            await session.execute(
                select(MinerUToken).where(MinerUToken.enabled.is_(True))
            )
        )
        .scalars()
        .all()
    )
    groups: dict[str, dict[str, int]] = {}
    for row in rows:
        if not row.token_encrypted:
            continue
        bucket = groups.setdefault(row.account_group, {"budget": 0, "used": 0})
        bucket["budget"] = max(bucket["budget"], row.daily_priority_pages)
        if row.day_key == today:
            bucket["used"] += row.day_pages
    if not groups:
        return False
    # Degraded only when EVERY usable account is out of budget — one account with
    # headroom means work still goes out at normal priority.
    return all(b["used"] >= b["budget"] for b in groups.values())


async def _slugs_for(
    session: DbSession, jobs: list[ParseJob]
) -> dict[Any, str]:
    """Resolve built books' slugs in one query (frontend navigates by slug)."""
    from app.models.space import Space

    ids = [j.space_id for j in jobs if j.space_id]
    if not ids:
        return {}
    rows = (
        await session.execute(select(Space.id, Space.slug).where(Space.id.in_(ids)))
    ).all()
    return dict(rows)


async def _own_job(
    session: DbSession, current: CurrentUser, job_id: uuid.UUID
) -> ParseJob:
    """Load a job the caller owns, or 404 (never leak another user's job)."""
    job = await session.get(ParseJob, job_id)
    if job is None or job.user_id != current.user_id:
        raise NotFound("任务不存在", code=ErrorCode.NOT_FOUND)
    return job


@router.get("/jobs/{job_id}", summary="任务进度")
async def job_progress(
    job_id: uuid.UUID, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """Poll one job's stage, progress and report.

    Args:
        job_id: the job to read.
        session: request-scoped database session.
        current: the authenticated reader.

    Returns:
        dict[str, Any]: ``ok`` envelope with the job projection.
    """
    job = await _own_job(session, current, job_id)
    slugs = await _slugs_for(session, [job])
    return ok(
        _job_out(
            job,
            space_slug=slugs.get(job.space_id),
            queue_ahead=await _queue_ahead(session, job),
            upstream_degraded=await _upstream_degraded(session),
        )
    )


def _remaining_pages(job: ParseJob) -> int:
    """Pages still needing quota headroom on a retry (v1.2.4).

    Multi-file jobs store per-file state in ``files_json`` (``parts_json`` is empty
    for them); legacy single-file jobs use ``parts_json``. A finished file needs
    nothing; an unfinished PDF needs only its unfinished parts (``parts_state``),
    falling back to the whole file when no part state exists yet; an unfinished
    deck needs its full page count.
    """
    files = list(job.files_json or [])
    if files:
        total = 0
        for entry in files:
            if entry.get("done"):
                continue
            parts_state = entry.get("parts_state")
            if parts_state:
                total += sum(
                    int(p.get("pages") or 0)
                    for p in parts_state
                    if not p.get("done")
                )
            else:
                total += int(entry.get("pages") or 0)
        return total
    return sum(
        int(p.get("pages") or 0) for p in (job.parts_json or []) if not p.get("done")
    )


@router.post("/jobs/{job_id}/retry", summary="重试解析")
async def retry_job(
    job_id: uuid.UUID, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """Re-dispatch a failed job, keeping finished parts.

    Args:
        job_id: the job to retry.
        session: request-scoped database session.
        current: the authenticated reader.

    Returns:
        dict[str, Any]: ``ok`` envelope with the refreshed job.

    Raises:
        BadRequest: the job is still running or already succeeded.
    """
    job = await _own_job(session, current, job_id)
    if job.status == "running":
        raise BadRequest("任务仍在进行中，请等待当前进度", code=ErrorCode.BAD_REQUEST)
    if job.status == "success":
        raise BadRequest("该任务已完成，无需重试", code=ErrorCode.BAD_REQUEST)

    # Only the unfinished pages need headroom; finished ones are already paid for.
    # v1.2.4: multi-file jobs keep per-file state in files_json (parts_json is empty
    # for them), so read that first; fall back to the legacy single-file parts_json.
    # v2.0.0: after a failure refund the finished parts are re-charged on retry,
    # so in that case the FULL page count needs headroom, not just the remainder.
    from app.models.credit import CreditTransaction

    refunded = await session.scalar(
        select(CreditTransaction.id).where(
            CreditTransaction.user_id == current.user_id,
            CreditTransaction.reason == "refund",
            CreditTransaction.ref_key.startswith(f"job:{job.id}:"),
        )
    )
    remaining = int(job.page_count or 0) if refunded is not None else _remaining_pages(job)
    if remaining:
        await check_quota(session, user_id=current.user_id, pages=remaining)

    job.status = "pending"
    job.retry_count += 1
    job.error_code = ""
    job.error_detail = ""
    await session.commit()

    from app.tasks.self_build_tasks import run_self_build

    run_self_build.delay(str(job.id))
    slugs = await _slugs_for(session, [job])
    return ok(_job_out(job, space_slug=slugs.get(job.space_id)))


@router.post("/jobs/{job_id}/cancel", summary="取消任务")
async def cancel_job(
    job_id: uuid.UUID, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """Cancel a job that has not finished (v2.0.2: tokens are settled).

    Pages already parsed stay charged, and the tokens consumed so far are
    priced at the target 40–50% margin and settled as Credits (capped by the
    uncharged pages, so cancelling never costs more than finishing). The
    response tells the reader whether the job was progressing normally, how
    many pages were consumed and how many Credits this cancel charged.

    Args:
        job_id: the job to cancel.
        session: request-scoped database session.
        current: the authenticated reader.

    Returns:
        dict[str, Any]: ``ok`` envelope with the refreshed job + ``cancel_info``.
    """
    job = await _own_job(session, current, job_id)
    if job.status in ("success", "cancelled"):
        return ok(_job_out(job))
    preview = await self_build_service.cancel_preview(session, job)
    job.status = "cancelled"
    job.error_code = "cancelled"
    settled = await self_build_service.settle_cancel_tokens(session, job)
    state = "任务正常进行中" if preview["was_running"] else "任务已停滞（长时间没有进展）"
    job.error_detail = (
        f"任务已取消。{state}，已消耗 {preview['consumed_pages']} 页；"
        f"按已消耗的 token 折算扣除 {settled['charged']} Credits，已完成部分不退回。"
    )
    job.finished_at = datetime.now(UTC)
    await session.commit()
    cancel_info = {**preview, "charged_credits": settled["charged"]}
    # v2.0.0：取消后立刻清掉模型池冷却与闸门计数，让后续任务不用等
    # 已取消任务留下的 30 秒冷却/泄漏计数，模型尽快恢复可用。
    try:
        self_build_service.reset_pool_state()
        await self_build_service.reset_slot_gate()
    except Exception:
        logger.warning("selfbuild: cancel cleanup failed", exc_info=True)
    slugs = await _slugs_for(session, [job])
    out = _job_out(job, space_slug=slugs.get(job.space_id))
    out["cancel_info"] = cancel_info
    return ok(out)


@router.get("/jobs/{job_id}/cancel-preview", summary="取消前预估")
async def cancel_preview_job(
    job_id: uuid.UUID, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """What cancelling now would consume and charge (no money moves).

    The confirm dialog reads this so the reader sees, BEFORE cancelling,
    whether the job is progressing normally, how many pages were consumed
    and how many Credits the cancel will deduct.

    Args:
        job_id: the job to preview.
        session: request-scoped database session.
        current: the authenticated reader.

    Returns:
        dict[str, Any]: ``ok`` envelope with the preview fields.
    """
    job = await _own_job(session, current, job_id)
    if job.status in ("success", "cancelled"):
        return ok(
            {
                "was_running": False,
                "consumed_pages": int(job.charged_pages or 0),
                "cancel_charge_credits": 0,
                "cost_cny": 0.0,
                "message": "任务已结束，取消不会再扣费。",
            }
        )
    return ok(await self_build_service.cancel_preview(session, job))
