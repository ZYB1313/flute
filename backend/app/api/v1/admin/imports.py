"""Admin import routes: zip upload, batch list, report detail (E2 / E3).

All routes sit behind ``CurrentAdmin``.  The import is synchronous within
the request for now; Celery offloading is batch-12 work.  For large zips
the admin should expect a longer response time — the body-limit middleware
already allows up to 200 MB on upload paths.

Security properties:

* **Directory traversal is blocked** in :func:`import_service.extract_zip_safe`
  before any file touches disk.  Absolute paths and ``..`` components are
  rejected with a 400.
* **Every batch is audited** with the acting admin's id.
* **The report is immutable** once written — there is no endpoint to edit
  it, only to read it.
"""

from __future__ import annotations

import logging
import uuid as _uuid
from typing import Any

from fastapi import APIRouter, Request, UploadFile
from sqlalchemy import select

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession, request_ip
from app.core.errors import BadRequest, ErrorCode, NotFound
from app.models.enums import AuditAction, UploadStatus
from app.models.upload import UploadBatch
from app.schemas.common import ok
from app.schemas.import_schema import ImportReportOut, UploadBatchOut
from app.services import import_service
from app.services.audit import write_audit

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.admin.imports")

router = APIRouter(prefix="/imports", tags=["admin-imports"])


@router.post("", summary="上传 zip 并导入")
async def upload_zip(
    file: UploadFile,
    session: DbSession,
    current: CurrentAdmin,
    space_id: str = "",
    publish: bool = True,
    sync: bool = False,
) -> dict[str, Any]:
    """Upload a zip file and import its contents into a space.

    默认**后台导入**：请求把归档落到共享卷、建好批次、派发给 worker 后立刻
    返回 ``batch_id``，前端用 ``/{batch_id}/progress`` 轮询。这样上传大包时
    重活落在有独立内存上限的 worker 容器里，不会把接待读者的 API 进程堵住
    ——2 核 2G 机器上此前"一上传全站卡死"就是这么来的。

    ``sync=true`` 保留原来的当场导入，供小库与自动化测试使用。

    Args:
        file: the uploaded zip file.
        session: database session.
        current: authenticated admin.
        space_id: target space UUID (query parameter).
        publish: when True (the default) newly imported nodes are published
            immediately, so every reader with access to the space sees them
            without a second manual step.  Pass False to stage the import as
            drafts and review before publishing.
        sync: run the import inside this request instead of dispatching it.

    Returns:
        dict[str, Any]: ``ok`` envelope. Async path returns ``batch_id`` and
        ``dispatched``; sync path returns the full import report as before.
    """
    if not space_id:
        raise BadRequest("缺少 space_id 参数", code=ErrorCode.BAD_REQUEST)

    try:
        sid = _uuid.UUID(space_id)
    except ValueError:
        raise BadRequest("space_id 格式无效", code=ErrorCode.BAD_REQUEST) from None

    await write_audit(
        session,
        actor_user_id=current.user_id,
        action=AuditAction.IMPORT_START,
        target_type="upload_batch",
        target_id=f"zip:{file.filename}",
    )

    if not sync:
        from app.services.import_dispatch import dispatch_zip_import

        payload = await file.read()
        result = await dispatch_zip_import(
            session,
            space_id=sid,
            zip_bytes=payload,
            label=file.filename,
            created_by=current.user_id,
            publish=publish,
        )
        await session.commit()
        return ok(result)

    stream = file.file
    batch, report = await import_service.import_zip(
        session,
        space_id=sid,
        zip_stream=stream,
        label=file.filename,
        created_by=current.user_id,
        publish=publish,
    )

    # I11: the service returns the PRIOR batch and an empty report when this
    # exact archive was already imported into this space. Answer immediately --
    # no extraction, no parse, no reindex happened.
    #
    # Detected by "report is completely empty AND the batch is already terminal
    # SUCCESS", not by a flag threaded through the service: an empty report from
    # a real run would mean the zip had no importable entries, and that batch
    # would be PARTIAL or FAILED, not SUCCESS.
    if (
        batch.status == UploadStatus.SUCCESS
        and not report.added
        and not report.updated
        and not report.skipped
        and not report.failed
    ):
        await session.commit()
        return ok(
            {
                "unchanged": True,
                "message": "已导入，无变更",
                "batch_id": str(batch.id),
                **ImportReportOut(**report.to_dict()).model_dump(),
            }
        )

    # A whole-archive refusal is distinguishable from per-file failures: the
    # service marks the batch FAILED and records exactly one entry whose path is
    # the sentinel ``<zip>``. Those are the security rejections -- bomb-shaped,
    # dangerous-extension, oversized, or corrupt archives -- and they get their own
    # audit verb so an operator can filter "was someone attacking the upload
    # endpoint" without reading every import report.
    whole_archive_refused = (
        batch.status == UploadStatus.FAILED
        and len(report.failed) == 1
        and report.failed[0].get("path") == "<zip>"
    )
    if whole_archive_refused:
        await write_audit(
            session,
            actor_user_id=current.user_id,
            action=AuditAction.UPLOAD_REJECTED,
            target_type="upload_batch",
            target_id=str(batch.id),
            detail={
                "filename": file.filename,
                "reason": report.failed[0].get("reason", ""),
            },
        )

    await write_audit(
        session,
        actor_user_id=current.user_id,
        action=AuditAction.IMPORT_DONE,
        target_type="upload_batch",
        target_id=str(batch.id),
        detail={
            "added": len(report.added),
            "updated": len(report.updated),
            "skipped": len(report.skipped),
            "failed": len(report.failed),
        },
    )
    await session.commit()

    return ok(ImportReportOut(**report.to_dict()).model_dump())


@router.get("", summary="导入批次列表")
async def list_batches(
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """List all import batches, newest first.

    Args:
        session: database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``ok`` envelope with batch summaries.
    """
    stmt = select(UploadBatch).order_by(UploadBatch.created_at.desc())
    rows = (await session.execute(stmt)).scalars().all()
    items = [
        UploadBatchOut(
            id=str(b.id),
            source=b.source.value,
            status=b.status.value,
            label=b.label,
            report=b.report_json,
            created_at=b.created_at.isoformat(),
        ).model_dump()
        for b in rows
    ]
    return ok(items)


@router.get("/{batch_id}/report", summary="导入报告详情")
async def get_report(
    batch_id: str,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Get the detailed report for one import batch.

    Args:
        batch_id: batch UUID.
        session: database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``ok`` envelope with the full report.

    Raises:
        NotFound: when the batch does not exist.
    """
    try:
        bid = _uuid.UUID(batch_id)
    except ValueError:
        raise NotFound("批次不存在", code=ErrorCode.NOT_FOUND) from None

    stmt = select(UploadBatch).where(UploadBatch.id == bid)
    batch = (await session.execute(stmt)).scalar_one_or_none()
    if batch is None:
        raise NotFound("批次不存在", code=ErrorCode.NOT_FOUND)

    report_data = batch.report_json or {}
    return ok(ImportReportOut(**report_data).model_dump())


#: I12's wire names for the batch state. The stored enum keeps the legacy
#: spellings (``pending`` / ``partial``) because rows already on disk carry them;
#: the console speaks I12's vocabulary. Mapping on the way OUT rather than
#: renaming the enum means old batches stay readable and no migration has to
#: rewrite history.
_WIRE_STATUS = {
    "pending": "queued",
    "partial": "partial_success",
}

#: I10's four stages, in order. The console renders them as a four-step progress
#: strip; ``current`` is derived from the batch state and the report so a finished
#: batch shows all four done.
_STAGES = ("extract", "dedupe", "persist", "reindex")


@router.get("/{batch_id}/progress", summary="四段进度与当前条目数")
async def batch_progress(
    batch_id: str, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Four-stage progress for the polling console (I10).

    The import currently runs inside the request, so a batch is either QUEUED
    (just created), RUNNING, or terminal. The stage is derived from that state
    plus the report rather than from a fabricated percentage: I10 asks for the
    four stages and the current item count, and inventing a percentage between
    them would be exactly the "编造百分比" A5 forbids elsewhere.

    Args:
        batch_id: batch UUID.
        session: database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: status (I12 wire name), stages, current stage, counts.

    Raises:
        NotFound: no such batch.
    """
    bid = _parse_batch_id(batch_id)
    batch = (
        await session.execute(select(UploadBatch).where(UploadBatch.id == bid))
    ).scalar_one_or_none()
    if batch is None:
        raise NotFound("批次不存在", code=ErrorCode.NOT_FOUND)

    raw = batch.status.value
    wire = _WIRE_STATUS.get(raw, raw)
    report = batch.report_json or {}
    processed = sum(len(report.get(key, [])) for key in ("added", "updated", "skipped", "failed"))

    if wire in ("queued",):
        stage_index = 0
    elif wire == "running":
        stage_index = 1
    else:
        stage_index = len(_STAGES)

    return ok(
        {
            "batch_id": str(batch.id),
            "status": wire,
            "stages": list(_STAGES),
            "current_stage": _STAGES[min(stage_index, len(_STAGES) - 1)],
            "completed_stages": stage_index,
            "processed": processed,
            "added": len(report.get("added", [])),
            "updated": len(report.get("updated", [])),
            "skipped": len(report.get("skipped", [])),
            "failed": len(report.get("failed", [])),
        }
    )


def _parse_batch_id(batch_id: str) -> _uuid.UUID:
    """Parse a batch id, turning a malformed one into a readable 404.

    Args:
        batch_id: raw path segment.

    Returns:
        uuid.UUID: the parsed id.

    Raises:
        NotFound: not a UUID.
    """
    try:
        return _uuid.UUID(batch_id)
    except ValueError:
        raise NotFound("批次不存在", code=ErrorCode.NOT_FOUND) from None


@router.get("/{batch_id}/failures", summary="失败清单（可一键复制）")
async def batch_failures(
    batch_id: str, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """The failure list as plain text lines, ready to copy (I12).

    Returns both the structured rows and a pre-joined ``text`` field: the console
    copies one string to the clipboard, and building that string on the client
    would mean every consumer re-implements the same "path — reason" format.

    Args:
        batch_id: batch UUID.
        session: database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``{"items": [...], "text": "...", "stage": ...}``.

    Raises:
        NotFound: no such batch.
    """
    bid = _parse_batch_id(batch_id)
    batch = (
        await session.execute(select(UploadBatch).where(UploadBatch.id == bid))
    ).scalar_one_or_none()
    if batch is None:
        raise NotFound("批次不存在", code=ErrorCode.NOT_FOUND)

    report = batch.report_json or {}
    failed = report.get("failed", [])
    # A whole-archive refusal is recorded under the sentinel path ``<zip>``,
    # which means the failure happened during EXTRACTION, before any per-file
    # work. I12 requires the failed stage to be shown, and this is the only
    # signal that distinguishes "the zip was rejected" from "some files failed".
    stage = "extract" if any(f.get("path") == "<zip>" for f in failed) else "persist"
    lines = [f"{f.get('path', '')} — {f.get('reason', '')}" for f in failed]
    return ok({"items": failed, "text": "\n".join(lines), "stage": stage})


@router.post("/{batch_id}/retry", summary="断点续跑重试")
async def retry_batch(
    batch_id: str,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Resume a failed batch, reprocessing only what did not succeed (I12).

    "Retry" here means **resume**, not "re-run everything": the per-file sha256
    diff in ``import_from_directory`` already skips unchanged files, so re-running
    the same archive through the same pipeline naturally processes only the
    entries that failed or never landed. That is why this endpoint does not need
    its own resume bookkeeping -- the idempotent pipeline IS the resume mechanism.

    The archive itself is not stored (J6: no leftovers on disk), so the operator
    must re-upload it. This endpoint therefore marks the batch as queued again and
    returns the space to upload into, rather than pretending it can resurrect
    bytes it no longer has.

    Args:
        batch_id: batch UUID.
        request: incoming request, for the audit IP.
        session: database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: the re-queued batch and its target space.

    Raises:
        NotFound: no such batch.
        BadRequest: the batch already succeeded, so there is nothing to resume.
    """
    from app.models.enums import UploadStatus

    bid = _parse_batch_id(batch_id)
    batch = (
        await session.execute(select(UploadBatch).where(UploadBatch.id == bid))
    ).scalar_one_or_none()
    if batch is None:
        raise NotFound("批次不存在", code=ErrorCode.NOT_FOUND)
    if batch.status == UploadStatus.SUCCESS:
        raise BadRequest("该批次已全部成功，无需重试", code=ErrorCode.BAD_REQUEST)

    batch.status = UploadStatus.QUEUED
    await write_audit(
        session,
        action=AuditAction.IMPORT_RETRY,
        actor_user_id=current.user.id,
        target_type="upload_batch",
        target_id=str(bid),
        ip=request_ip(request),
        detail={"space_id": str(batch.space_id)},
    )
    await session.commit()
    return ok(
        {
            "batch_id": str(bid),
            "status": "queued",
            "space_id": str(batch.space_id),
            "resume": True,
            "message": "已重新排队，请再次上传同一压缩包；已成功的文件会自动跳过",
        }
    )


@router.post("/cleanup-temp", summary="清理残留临时目录")
async def cleanup_temp(
    request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Remove leftover import temp directories (I12).

    I12 says this must run via Celery, not in the request thread. The task is
    dispatched and the answer is the task id; when Celery is unavailable the
    endpoint says so rather than silently doing the work inline, because an
    inline scan of a large temp root is exactly the request-thread stall the
    clause exists to prevent.

    Args:
        request: incoming request, for the audit IP.
        session: database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: dispatch result.
    """
    from app.tasks.maintenance_tasks import cleanup_import_temp

    try:
        async_result = cleanup_import_temp.delay()
        task_id = async_result.id
        dispatched = True
    except Exception:
        task_id = None
        dispatched = False

    await write_audit(
        session,
        action=AuditAction.TEMP_CLEANUP,
        actor_user_id=current.user.id,
        target_type="temp_dir",
        target_id="kbsite_import_*",
        ip=request_ip(request),
        detail={"dispatched": dispatched},
    )
    await session.commit()
    return ok(
        {
            "dispatched": dispatched,
            "task_id": task_id,
            "message": "已提交清理任务" if dispatched else "队列不可用，请稍后重试",
        }
    )


@router.post("/replace/{node_id}", summary="替换单文档（留 3 版）")
async def replace_node(
    node_id: str,
    file: UploadFile,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Overwrite one document, archive the old body, reindex, relocate anchors (I14).

    The four things I14 lists, in order:
    1. single-file overwrite;
    2. ``version_service.save_version`` (now capped at 3 by J5);
    3. re-parse, which rebuilds the node's search_vector and tags;
    4. highlight relocation, via the same hook the import path uses.

    Args:
        node_id: target document UUID.
        file: the replacement markdown file.
        request: incoming request, for the audit IP.
        session: database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: the new digest and body length.

    Raises:
        NotFound: no such node.
        BadRequest: the node is not a document, or the file is too large.
    """
    import hashlib

    from app.models.enums import NodeKind
    from app.models.node import Node, NodeContent
    from app.services import import_service
    from app.services.parse_pipeline import persist_parse_result
    from app.services.version_service import save_version

    nid = _parse_batch_id(node_id)  # same UUID parsing, same 404 semantics
    node = (await session.execute(select(Node).where(Node.id == nid))).scalar_one_or_none()
    if node is None:
        raise NotFound("文档不存在", code=ErrorCode.NOT_FOUND)
    if node.kind not in (NodeKind.MD, NodeKind.BASE):
        raise BadRequest("只能替换文档节点", code=ErrorCode.BAD_REQUEST)

    raw = await file.read()
    if len(raw) > 5 * 1024 * 1024:
        raise BadRequest("单文件不得超过 5MB", code=ErrorCode.BAD_REQUEST)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise BadRequest("文件必须是 UTF-8 文本", code=ErrorCode.BAD_REQUEST) from None

    content = (
        await session.execute(select(NodeContent).where(NodeContent.node_id == nid))
    ).scalar_one_or_none()
    digest = hashlib.sha256(raw).hexdigest()

    if content is not None:
        # Archive BEFORE overwriting, or the old body is gone and there is
        # nothing to roll back to.
        await save_version(
            session,
            node_id=nid,
            body=content.body,
            sha256=content.body_sha256,
            created_by=current.user.id,
            change_note="替换单文档",
        )
        content.body = text
        content.body_sha256 = digest
        content.word_count = len(text)
    else:
        session.add(NodeContent(node_id=nid, body=text, body_sha256=digest, word_count=len(text)))

    node.sha256 = digest
    node.size = len(raw)
    await session.flush()

    await persist_parse_result(session, node=node, raw_text=text)
    await import_service._relocate_highlights(session, node_id=nid)

    await write_audit(
        session,
        action=AuditAction.NODE_REPLACE,
        actor_user_id=current.user.id,
        target_type="node",
        target_id=str(nid),
        ip=request_ip(request),
        detail={"path": node.path, "bytes": len(raw)},
    )
    await session.commit()
    return ok({"node_id": str(nid), "sha256": digest, "bytes": len(raw)})
