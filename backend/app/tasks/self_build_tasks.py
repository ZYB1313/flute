"""Celery orchestration for the self-built library pipeline (v1.3).

One task, six stages, resumable
-------------------------------
``run_self_build`` drives: split → MinerU parse → merge → model build → pack →
import. It writes ``stage``/``progress`` onto the job row as it goes, which is the
entire progress contract the frontend polls.

Retry is **part-level**, not job-level. A 900-page book is five MinerU parts; if
part 3 fails, re-running the whole job would re-parse (and re-pay for) parts 1, 2,
4 and 5. So each part's state lives in ``parts_json`` and a retry re-submits only
the unfinished ones. The user's quota is likewise charged per finished part, so a
retry never double-charges.

Why the model stage is chunked
------------------------------
One call per chapter-sized chunk. A whole book in a single call produces shallow
notes, and one failure would lose everything. Each chunk gets at most ONE repair
retry (the machine checks tell the model exactly what to fix), then its findings
are recorded rather than looped — an unbounded retry loop on a paid API is how a
fixed-price licence becomes a loss.
"""

from __future__ import annotations

import io
import logging
import uuid
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session_factory
from app.models.enums import SpaceVisibility
from app.models.self_build import ParseJob
from app.models.space import Space
from app.services import mineru_client, self_build_service
from app.services.parse_quota_service import (
    commit_pages,
    pick_token,
    record_token_result,
    reserve_token_pages,
)
from app.services.setup_service import (
    BuildFile,
    BuildPayload,
    ImageDecision,
    assemble_setup_messages,
    coarse_image_filter,
    parse_build_payload,
    validate_build_payload,
)
from app.tasks.celery_app import app, run_async

logger = logging.getLogger("kbsite.tasks.selfbuild")

__all__ = ["run_self_build"]

#: At most one repair retry per chunk (see module docstring).
_MAX_REPAIR = 1

#: 阶段中文名（失败详情里告诉用户/运维死在哪一步；与前端 STAGE_LABELS 同口径）。
_STAGE_LABELS: dict[str, str] = {
    "uploaded": "上传",
    "splitting": "拆分",
    "parsing": "解析",
    "merging": "合并",
    "building": "建库",
    "importing": "入库",
    "done": "完成",
}


async def _set_stage(
    session: AsyncSession,
    job: ParseJob,
    stage: str,
    *,
    done: int = 0,
    total: int = 1,
) -> None:
    """Persist stage + progress so the polling frontend sees movement."""
    job.stage = stage
    job.progress = self_build_service.progress_for(stage, done=done, total=total)
    await session.commit()


async def _fail(
    session: AsyncSession,
    job: ParseJob,
    info: mineru_client.ParseErrorInfo,
) -> None:
    """Record a terminal failure with a plain-language explanation (K4)."""
    job.status = "failed"
    job.error_code = info.code
    job.error_detail = _with_stage(job, info.message)
    await session.commit()
    logger.info("selfbuild job=%s failed code=%s", job.id, info.code)


def _with_stage(job: ParseJob, message: str) -> str:
    """Prefix a failure message with the stage it died in (v1.8)."""
    label = _STAGE_LABELS.get(job.stage, job.stage)
    return f"（失败阶段：{label}）{message}"


async def _parse_parts(
    session: AsyncSession,
    job: ParseJob,
    parts: list[self_build_service.PdfPart],
    client: httpx.AsyncClient,
) -> tuple[list[bytes], mineru_client.ParseErrorInfo | None]:
    """Submit and poll every unfinished part, charging only successes.

    Args:
        session: database session.
        job: the job row (its ``parts_json`` carries per-part state).
        parts: the split PDF parts.
        client: shared HTTP client.

    Returns:
        tuple: ``(zips_in_order, error)``. ``error`` is set when any part could
        not finish; the zips list still holds whatever succeeded, so a retry can
        reuse them.
    """
    state: list[dict[str, Any]] = list(job.parts_json or [])
    if len(state) != len(parts):
        state = [
            {
                "index": p.index,
                "first_page": p.first_page,
                "last_page": p.last_page,
                "pages": p.pages,
                "done": False,
                "zip": "",
            }
            for p in parts
        ]
    zips: list[bytes] = [b""] * len(parts)
    first_error: mineru_client.ParseErrorInfo | None = None

    pending = [i for i, item in enumerate(state) if not item.get("done")]
    if not pending:
        # Everything already parsed on an earlier attempt: fetch nothing, the
        # stored zips are re-downloaded by the caller from the stored URLs.
        pass

    for index in pending:
        pick = await pick_token(session)
        if pick is None:
            first_error = mineru_client.PARSE_ERRORS["no_token"]
            break
        token = await self_build_service.token_plaintext(session, pick.token_id)
        if not token:
            await record_token_result(
                session, token_id=pick.token_id, ok=False, error="decrypt failed"
            )
            first_error = mineru_client.PARSE_ERRORS["token_invalid"]
            break

        part = parts[index]
        name = f"part-{index + 1}.pdf"
        batch_id, urls, err = await mineru_client.request_upload_urls(
            client, token=token, parts=[(name, f"{job.id}-{index}")]
        )
        if err is not None:
            await record_token_result(
                session, token_id=pick.token_id, ok=False, error=err.code
            )
            state[index]["error"] = err.code
            first_error = first_error or err
            continue

        await reserve_token_pages(session, token_id=pick.token_id, pages=part.pages)
        upload_err = await mineru_client.upload_bytes(client, url=urls[0], data=part.data)
        if upload_err is not None:
            await record_token_result(
                session, token_id=pick.token_id, ok=False, error=upload_err.code
            )
            state[index]["error"] = upload_err.code
            first_error = first_error or upload_err
            continue

        async def _progress(done: int, total: int, *, _index: int = index) -> None:
            await _set_stage(session, job, "parsing", done=_index, total=len(parts))

        results = await mineru_client.poll_batch(
            client,
            token=token,
            batch_id=batch_id,
            part_count=1,
            on_progress=_progress,
        )
        result = results[0]
        if not result.ok:
            await record_token_result(
                session,
                token_id=pick.token_id,
                ok=False,
                error=result.error.code if result.error else "unknown",
            )
            state[index]["error"] = result.error.code if result.error else "unknown"
            first_error = first_error or result.error
            continue

        blob, dl_err = await mineru_client.download_zip(client, url=result.zip_url)
        if dl_err is not None or not blob:
            await record_token_result(
                session, token_id=pick.token_id, ok=False, error="download failed"
            )
            state[index]["error"] = "download"
            first_error = first_error or dl_err
            continue

        await record_token_result(session, token_id=pick.token_id, ok=True)
        state[index]["done"] = True
        state[index]["zip_url"] = result.zip_url
        state[index]["error"] = ""
        zips[index] = blob
        # Charge ONLY this successfully finished part — retry stays free.
        await commit_pages(
            session,
            user_id=job.user_id,
            pages=part.pages,
            ref_key=f"job:{job.id}:part:{index}",
        )
        job.charged_pages += part.pages
        job.parts_json = state
        await _set_stage(session, job, "parsing", done=index + 1, total=len(parts))

    # Re-fetch parts finished on an earlier attempt so the merge sees everything.
    for index, item in enumerate(state):
        if item.get("done") and not zips[index]:
            url = str(item.get("zip_url") or "")
            blob, err = await mineru_client.download_zip(client, url=url)
            if err is None and blob:
                zips[index] = blob
            else:
                item["done"] = False
                first_error = first_error or err
    job.parts_json = state
    await session.commit()
    return zips, first_error


async def _build_files(
    session: AsyncSession,
    job: ParseJob,
    *,
    markdown: str,
    image_meta: list[dict[str, Any]],
    config: dict[str, Any],
    client: httpx.AsyncClient,
) -> tuple[BuildPayload | None, list[dict[str, str]], int, mineru_client.ParseErrorInfo | None]:
    """Transwrite the material into a file set, chunk by chunk.

    Returns:
        tuple: ``(payload, findings, tokens, error)``. ``payload`` merges every
        chunk's files; ``findings`` are the machine-check results that stay visible
        in the report even when the build succeeds.
    """
    chunks = self_build_service.chunk_markdown(markdown)
    if not chunks:
        return None, [], 0, mineru_client.PARSE_ERRORS["bad_file"]

    important, decoration, review = coarse_image_filter(image_meta)
    # The visual pass looks only at what the rules could not settle, plus a
    # sample of the important ones — sending every picture would dominate cost.
    to_review = review if config["vision"] else []
    visual_keep, visual_drop, visual_tokens = await _visual_pass(
        client, config=config, names=to_review, image_meta=image_meta
    )
    keep = set(important) | visual_keep
    drop = set(decoration) | visual_drop

    all_files: list[BuildFile] = []
    all_tags: set[str] = set()
    findings: list[dict[str, str]] = []
    tokens = visual_tokens
    source_map: list[dict[str, str]] = []

    for index, chunk in enumerate(chunks):
        await _set_stage(session, job, "building", done=index, total=len(chunks))
        names = sorted(n for n in keep if n in chunk) or sorted(keep)[:40]
        messages = assemble_setup_messages(
            book_title=job.title,
            material=chunk,
            image_names=names,
            tags_hint=sorted(all_tags),
            page_range=f"chunk {index + 1}/{len(chunks)}",
        )
        payload: BuildPayload | None = None
        for attempt in range(_MAX_REPAIR + 1):
            text, used, err = await self_build_service.call_build_model(
                client,
                base_url=config["base_url"],
                api_key=config["api_key"],
                model=config["model"],
                messages=messages,
            )
            tokens += used
            if err is not None:
                return None, findings, tokens, err
            parsed, reason = parse_build_payload(text)
            if parsed is None:
                if attempt < _MAX_REPAIR:
                    messages = assemble_setup_messages(
                        book_title=job.title,
                        material=chunk,
                        image_names=names,
                        tags_hint=sorted(all_tags),
                        extra_instruction=(
                        f"上次输出不符合契约（{reason}）。请只重新输出一个 JSON 对象。"
                    ),
                    )
                    continue
                return None, findings, tokens, mineru_client.PARSE_ERRORS["contract_failed"]
            issues = validate_build_payload(parsed)
            if issues and attempt < _MAX_REPAIR:
                summary = "；".join(f"{i['detail']}（{i['path']}）" for i in issues[:6])
                messages = assemble_setup_messages(
                    book_title=job.title,
                    material=chunk,
                    image_names=names,
                    tags_hint=sorted(all_tags),
                    extra_instruction=f"上次产物未通过校验：{summary}。请修正后重新输出完整 JSON。",
                )
                continue
            findings.extend(issues)
            payload = parsed
            break
        if payload is None:
            return None, findings, tokens, mineru_client.PARSE_ERRORS["contract_failed"]

        # Later chunks must not overwrite earlier files with the same path.
        existing = {f.path for f in all_files}
        for file in payload.files:
            path = file.path
            if path in existing:
                stem, _, suffix = path.rpartition(".")
                path = f"{stem}-{index + 1}.{suffix}"
            content = self_build_service.strip_dropped_references(file.content, drop)
            all_files.append(BuildFile(path=path, content=content))
            existing.add(path)
        all_tags.update(payload.tags)
        source_map.extend(payload.source_map)

    decisions = [
        ImageDecision(
            name=str(m["name"]),
            keep=str(m["name"]) in keep,
            category="规则保留" if str(m["name"]) in important else "视觉保留",
            reason="规则粗筛判为重要" if str(m["name"]) in important else "视觉细判通过",
        )
        for m in image_meta
        if str(m["name"]) in keep
    ] + [
        ImageDecision(
            name=name,
            keep=False,
            reason="规则粗筛判为装饰" if name in decoration else "视觉细判判为装饰",
        )
        for name in sorted(drop)
    ]
    merged = BuildPayload(
        files=tuple(all_files),
        tags=tuple(sorted(all_tags)),
        image_decisions=tuple(decisions),
        source_map=tuple(source_map),
    )
    await _set_stage(session, job, "building", done=len(chunks), total=len(chunks))
    return merged, findings, tokens, None


async def _visual_pass(
    client: httpx.AsyncClient,
    *,
    config: dict[str, Any],
    names: list[str],
    image_meta: list[dict[str, Any]],
) -> tuple[set[str], set[str], int]:
    """Ask the model about the pictures the rules could not settle (S25).

    Only borderline pictures are sent, and each is a separate tiny request: one
    batched call with 50 images would blow the context and make a single failure
    lose every verdict.

    Returns:
        tuple: ``(keep, drop, tokens)``. When vision is off or a call fails, the
        picture is kept — losing a teaching diagram is worse than keeping a logo.
    """
    if not names or not config["vision"] or not config["api_key"]:
        return set(), set(), 0
    keep: set[str] = set()
    drop: set[str] = set()
    tokens = 0
    by_name = {str(m["name"]): m for m in image_meta}
    for name in names[:40]:  # hard cap: cost control
        meta = by_name.get(name)
        if meta is None:
            continue
        data = meta.get("data")
        if not isinstance(data, bytes):
            keep.add(name)
            continue
        import base64

        encoded = base64.b64encode(data).decode()
        messages = [
            {
                "role": "system",
                "content": (
                    "你判断图片是否有教学价值。收：原理示意图、机制图、流程图、结构图、"
                    "数据图表、含教学信息的截图。丢：logo、图标、二维码、装饰分隔、"
                    "无信息量照片。只输出 JSON：{\"keep\":true,\"category\":\"原理图\"}"
                ),
            },
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encoded}"}},
                    {"type": "text", "text": "这张图有教学价值吗？"},
                ],
            },
        ]
        text, used, err = await self_build_service.call_build_model(
            client,
            base_url=config["base_url"],
            api_key=config["api_key"],
            model=config["model"],
            messages=messages,
            max_tokens=200,
        )
        tokens += used
        if err is not None:
            keep.add(name)
            continue
        import json

        try:
            verdict = json.loads(text.strip().strip("`"))
            if bool(verdict.get("keep")):
                keep.add(name)
            else:
                drop.add(name)
        except (ValueError, TypeError, AttributeError):
            keep.add(name)
    return keep, drop, tokens


async def _create_private_space(
    session: AsyncSession, job: ParseJob
) -> Space:
    """Create the user's own private library for this job.

    The slug is derived from the job id, so two uploads of the same title never
    collide (and never overwrite each other — I9's rule).
    """
    slug = f"my-{job.id.hex[:12]}"
    source_label = "演示文稿" if str(job.storage_key).lower().endswith(".pptx") else "PDF"
    space = Space(
        name=job.title,
        slug=slug,
        description=f"由我上传的 {source_label} 自动解析生成",
        visibility=SpaceVisibility.PRIVATE,
        owner_id=job.user_id,
    )
    session.add(space)
    await session.flush()
    job.space_id = space.id
    await session.commit()
    return space


async def _run(job_id: uuid.UUID) -> dict[str, Any]:
    """Drive one job end to end. See module docstring for the stage contract."""
    factory = get_session_factory()
    async with factory() as session:
        job = await session.get(ParseJob, job_id)
        if job is None:
            return {"ok": False, "reason": "job_missing"}
        if job.status == "cancelled":
            return {"ok": False, "reason": "cancelled"}
        job.status = "running"
        job.error_code = ""
        job.error_detail = ""
        await session.commit()

        config = await self_build_service.build_config(session)
        if not config["api_key"]:
            await _fail(session, job, mineru_client.PARSE_ERRORS["model_key"])
            return {"ok": False, "reason": "model_key"}

        from app.services.storage import get_storage

        try:
            pdf_bytes = await get_storage().get(job.storage_key)
        except FileNotFoundError:
            await _fail(session, job, mineru_client.PARSE_ERRORS["bad_file"])
            return {"ok": False, "reason": "file_missing"}

        # 1.2.1 任务五：.pptx 走本地抽取（无 MinerU 分片/排队/上游额度），
        # 产物与 merge_mineru_zips 同形状，建库/入库/检索链路零改动。
        is_pptx = str(job.storage_key).lower().endswith(".pptx")
        duplicate_sources: list[dict[str, Any]] = []
        if is_pptx:
            await _set_stage(session, job, "splitting")
            try:
                markdown, images, meta = self_build_service.pptx_to_markdown(pdf_bytes)
            except ValueError:
                await _fail(session, job, mineru_client.PARSE_ERRORS["bad_file"])
                return {"ok": False, "reason": "bad_pptx"}
            job.part_count = 1
            await session.commit()
            await _set_stage(session, job, "parsing", total=1)
            if not markdown.strip():
                await _fail(session, job, mineru_client.PARSE_ERRORS["bad_file"])
                return {"ok": False, "reason": "empty_markdown"}
            # 本地抽取成功即计费（与 PDF 成功分片同口径；ref_key 幂等，重试不重扣）。
            await commit_pages(
                session,
                user_id=job.user_id,
                pages=job.page_count,
                ref_key=f"job:{job.id}:part:0",
            )
            job.charged_pages += job.page_count
            await _set_stage(session, job, "parsing", done=1, total=1)
            await _set_stage(session, job, "merging")
        else:
            await _set_stage(session, job, "splitting")
            try:
                parts = self_build_service.split_pdf(
                    pdf_bytes, pages_per_part=config["split_pages"]
                )
            except ValueError:
                await _fail(session, job, mineru_client.PARSE_ERRORS["bad_file"])
                return {"ok": False, "reason": "bad_pdf"}
            job.page_count = sum(p.pages for p in parts)
            job.part_count = len(parts)
            await session.commit()

            await _set_stage(session, job, "parsing", total=len(parts))

        async with httpx.AsyncClient(follow_redirects=True) as client:
            if not is_pptx:
                zips, parse_err = await _parse_parts(session, job, parts, client)
                if parse_err is not None and not all(zips):
                    await _fail(session, job, parse_err)
                    return {"ok": False, "reason": parse_err.code}

                await _set_stage(session, job, "merging")
                markdown, images, meta = self_build_service.merge_mineru_zips(
                    zips,
                    page_offsets=[p.first_page for p in parts],
                    duplicate_sources=duplicate_sources,
                )
                if duplicate_sources:
                    logger.info(
                        "selfbuild job=%s excluded %s duplicate source(s): %s",
                        job.id,
                        len(duplicate_sources),
                        [d["excluded"] for d in duplicate_sources],
                    )
                if not markdown.strip():
                    await _fail(session, job, mineru_client.PARSE_ERRORS["bad_file"])
                    return {"ok": False, "reason": "empty_markdown"}
            # Hand the bytes to the visual pass without storing them on the row.
            for item in meta:
                item["data"] = images.get(str(item["name"]))

            payload, findings, tokens, build_err = await _build_files(
                session,
                job,
                markdown=markdown,
                image_meta=meta,
                config=config,
                client=client,
            )
            job.tokens_used = tokens
            await session.commit()
            if build_err is not None or payload is None:
                await _fail(
                    session, job, build_err or mineru_client.PARSE_ERRORS["model_error"]
                )
                return {"ok": False, "reason": "build_failed"}

        await _set_stage(session, job, "importing")
        keep = {d.name for d in payload.image_decisions if d.keep}
        archive = self_build_service.pack_library_zip(payload, images, keep_names=keep)

        space = job.space_id and await session.get(Space, job.space_id)
        if space is None:
            space = await _create_private_space(session, job)

        from app.services.import_service import import_zip

        _batch, report = await import_zip(
            session,
            space_id=space.id,
            zip_stream=io.BytesIO(archive),
            label=f"selfbuild:{job.title}",
            created_by=job.user_id,
            publish=True,
        )
        job.report_json = {
            "files": len(payload.files),
            "images_total": len(meta),
            "images_kept": len(keep),
            "images_dropped": len(meta) - len(keep),
            "image_decisions": [
                {"name": d.name, "keep": d.keep, "reason": d.reason}
                for d in payload.image_decisions
            ],
            "findings": findings,
            "duplicate_sources_excluded": duplicate_sources,
            "source_map": list(payload.source_map),
            "tags": list(payload.tags),
            "imported": {"added": len(report.added), "failed": len(report.failed)},
            "tokens_used": tokens,
            "charged_pages": job.charged_pages,
            "vision_enabled": bool(config["vision"]),
        }
        await _set_stage(session, job, "done")
        job.status = "success"
        # Referral (v1.5): pay the inviter on the invitee's FIRST success only.
        # Best-effort; a referral failure must not undo a completed build.
        try:
            from app.models.user import User as _User
            from app.services import invite_service

            owner = await session.get(_User, job.user_id)
            if owner is not None:
                await invite_service.maybe_reward_inviter(
                    session, invitee=owner, exclude_job_id=job.id
                )
        except Exception:
            logger.warning("invite reward failed job=%s", job.id, exc_info=True)
        await session.commit()
        logger.info(
            "selfbuild job=%s done files=%s pages=%s tokens=%s",
            job.id,
            len(payload.files),
            job.charged_pages,
            tokens,
        )
        return {"ok": True, "space_id": str(space.id), "files": len(payload.files)}


async def _mark_aborted(job_id: uuid.UUID, info: mineru_client.ParseErrorInfo) -> None:
    """Record a terminal failure on a fresh session.

    Used when the pipeline was interrupted from OUTSIDE its own session (soft time
    limit, unexpected crash). The original session may be mid-transaction and unusable,
    so this opens its own — otherwise the job stays ``running`` forever and the user
    stares at a progress bar that will never move.
    """
    factory = get_session_factory()
    try:
        async with factory() as session:
            job = await session.get(ParseJob, job_id)
            if job is None or job.status in ("success", "cancelled"):
                return
            job.status = "failed"
            job.error_code = info.code
            job.error_detail = _with_stage(job, info.message)
            await session.commit()
    except Exception:
        logger.exception("selfbuild: could not mark job=%s aborted", job_id)


@app.task(
    bind=True,
    name="app.tasks.self_build_tasks.run_self_build",
    max_retries=0,
    acks_late=True,
)
def run_self_build(self: object, job_id: str) -> dict[str, Any]:
    """Run one self-build job (Celery entry point).

    ``max_retries=0`` is deliberate: retrying the whole job would re-parse parts
    that already succeeded. The user decides whether to retry, and the retry
    re-enters this task with the finished parts already marked done.

    Every exit path leaves the job in a terminal-or-retryable state. A task that
    dies while the row still says ``running`` is the worst outcome: the UI polls
    forever and the user cannot even press retry (the endpoint refuses while
    running). Hence the explicit soft-limit and crash handlers below, plus the
    periodic watchdog as a backstop.

    Args:
        self: Celery task instance (bound).
        job_id: UUID of the ParseJob row.

    Returns:
        dict[str, Any]: a small outcome summary for the worker log.
    """
    from celery.exceptions import SoftTimeLimitExceeded

    jid = uuid.UUID(job_id)
    try:
        return run_async(_run(jid))
    except SoftTimeLimitExceeded:
        logger.warning("selfbuild job=%s hit the soft time limit", jid)
        run_async(
            _mark_aborted(
                jid,
                mineru_client.ParseErrorInfo(
                    "timeout",
                    "解析耗时超出上限，已停止等待。文档较大或解析服务排队时容易发生，"
                    "可以重试；已完成的分片不会重复计费。",
                    True,
                    True,
                ),
            )
        )
        return {"ok": False, "reason": "soft_time_limit"}
    except Exception:
        logger.exception("selfbuild job=%s crashed", jid)
        run_async(_mark_aborted(jid, mineru_client.PARSE_ERRORS["internal_error"]))
        return {"ok": False, "reason": "crashed"}
