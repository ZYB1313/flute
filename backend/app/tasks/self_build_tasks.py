"""Celery orchestration for the self-built library pipeline (v1.3).

One task, six stages, resumable
-------------------------------
``run_self_build`` drives: split → parse → merge → model build → pack →
import. It writes ``stage``/``progress`` onto the job row as it goes, which is the
entire progress contract the frontend polls. Since v1.2.3 parsing defaults to the
build vision model itself (rendered pages → transcription); the MinerU upstream
remains a console-set fallback (``selfbuild_parse_engine=mineru``).

Retry is **part-level**, not job-level. A 900-page book is five MinerU parts; if
part 3 fails, re-running the whole job would re-parse (and re-pay for) parts 1, 2,
4 and 5. So each part's state lives in ``parts_json`` and a retry re-submits only
the unfinished ones. The user's quota is likewise charged per finished part, so a
retry never double-charges.

Why the model stage is chunked
------------------------------
One call per chapter-sized chunk. A whole book in a single call produces shallow
notes, and one failure would lose everything. Each chunk gets at most TWO repair
retries (the machine checks tell the model exactly what to fix), then its findings
are recorded rather than looped — an unbounded retry loop on a paid API is how a
fixed-price licence becomes a loss.
"""

from __future__ import annotations

import asyncio
import io
import logging
import math
import uuid
import zipfile
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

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
    BANK_PRACTICE_INSTRUCTION,
    GRANULARITY,
    BuildFile,
    BuildPayload,
    ImageDecision,
    assemble_setup_messages,
    coarse_image_filter,
    parse_build_payload,
    validate_build_payload,
)
from app.services.sheet_service import sheet_to_markdown

# v1.2.5: the worker MUST use its own engine's factory. The web engine pools
# connections bound to the loop that opened them; run_async closes that loop
# after every task, so a pooled web connection would kill EVERY second task
# with "Future attached to a different loop" — surfacing as the generic
# "平台内部处理异常" at the upload stage. The alias keeps the module attribute
# name that tests monkeypatch.
from app.tasks.celery_app import app, run_async
from app.tasks.celery_app import get_task_session_factory as get_session_factory

logger = logging.getLogger("kbsite.tasks.selfbuild")

__all__ = ["run_self_build"]

#: At most two repair retries per chunk (v1.2.4; was one). The extra attempt is
#: bounded and paid only on failure, and chunk-level caching keeps a retry of an
#: already-finished chunk free.
_MAX_REPAIR = 2

#: v2.0.0: lenient/off quality mode allows ONE repair round (two full calls).
#: Strict keeps the historical two-round budget.
_MAX_REPAIR_LENIENT = 1

#: Bounded transient retry for ONE build call (v1.2.4). Network resets, 429/5xx
#: and empty replies used to return None and surface as "笔记质量不达标" with zero
#: retry. Now they get a few backoff retries; permanent credential/quota failures
#: and genuine contract failures are NOT retried here.
_BUILD_TRANSIENT_ATTEMPTS = 3
#: v2.0.0: lenient/off quality mode retries transient blips only twice — the
#: old 3 attempts × 3 repair rounds × slot waits was the "stuck at quality
#: check" marathon. Strict mode keeps the full budget.
_BUILD_TRANSIENT_ATTEMPTS_LENIENT = 2
_BUILD_TRANSIENT_BACKOFF = 2.0
_BUILD_TRANSIENT_CODES = frozenset(
    {"network", "timeout", "rate_limited", "upstream_error", "model_error"}
)

#: v2.0.1: total attempts for ONE transcription batch on a transient failure
#: (network/timeout/429/5xx/empty reply). Bounded so a flaky upstream cannot spin
#: a batch forever; the old code retried the whole PART once, re-transcribing
#: finished batches and compounding pool cooldowns into hour-long stalls.
_VISION_BATCH_ATTEMPTS = 3
#: Base backoff (seconds) between batch attempts; grows exponentially, capped.
_VISION_BATCH_BACKOFF = 2.0
_VISION_BATCH_BACKOFF_CAP = 8.0
#: Transient codes worth retrying at the batch level. ``output_truncated`` is
#: handled by halving (never same-parameter retry); ``contract_failed`` and
#: credential/quota faults are not transient.
_VISION_BATCH_RETRYABLE = frozenset(
    {"network", "timeout", "model_error", "rate_limited", "upstream_error"}
)

#: v2.0.6（需求⑩）：一个分片瞬态失败后最多尝试的令牌数（含首次）。有界重试，
#: 失败令牌冷却＋排除，保证「迅速分发给其余 API」而不是无限烧配额。
_PART_TOKEN_ATTEMPTS = 3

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


def _add_job_usage(job: ParseJob, sink: dict[str, int] | None) -> None:
    """Fold one call's token usage into the job's running totals (v2.0.2).

    ``tokens_used`` keeps its meaning (total model tokens, operator cost view);
    ``report_json["usage"]`` carries the prompt/completion split the cancel
    settlement prices. Called right after each model call so a cancel at any
    boundary settles what was actually consumed. No commit here — the caller's
    next progress write persists it.
    """
    if not sink:
        return
    prompt = int(sink.get("prompt_tokens") or 0)
    completion = int(sink.get("completion_tokens") or 0)
    total = int(sink.get("total_tokens") or 0) or prompt + completion
    job.tokens_used = int(job.tokens_used or 0) + total
    report = dict(job.report_json or {})
    usage = dict(report.get("usage") or {})
    usage["prompt"] = int(usage.get("prompt") or 0) + prompt
    usage["completion"] = int(usage.get("completion") or 0) + completion
    usage["total"] = int(usage.get("total") or 0) + total
    report["usage"] = usage
    job.report_json = report
    flag_modified(job, "report_json")


async def _settle_cancel_if_needed(session: AsyncSession, job: ParseJob) -> None:
    """Settle consumed tokens when the worker observes a cancel (v2.0.2).

    The API cancel settles what was recorded at click time; in-flight calls
    finish afterwards and their usage lands here. Idempotent at the ledger
    level, so API + worker + watchdog never double-charge.
    """
    if await _is_cancelled(session, job):
        await self_build_service.settle_cancel_tokens(session, job)
        await session.commit()


async def _set_stage(
    session: AsyncSession,
    job: ParseJob,
    stage: str,
    *,
    done: int = 0,
    total: int = 1,
    fraction: float | None = None,
) -> None:
    """Persist stage + progress so the polling frontend sees movement.

    ``fraction`` (v2.0.0) overrides the part-count math with a 0-1 completion
    within the stage, so batch-level progress moves inside a long part instead
    of freezing at the parsing floor (the "stuck at 6%" report).

    v2.0.1: every stage write also refreshes the progress heartbeat
    (``report_json.progress_detail.last_progress_at`` + a Redis mirror), so the
    progress-aware watchdog can tell a slow-but-alive job from a dead one.
    """
    job.stage = stage
    if fraction is not None:
        job.progress = self_build_service.progress_for_fraction(stage, fraction=fraction)
    else:
        job.progress = self_build_service.progress_for(stage, done=done, total=total)
    detail = dict((job.report_json or {}).get("progress_detail") or {})
    detail.setdefault("pages_total", int(job.page_count or 0))
    detail["stage"] = stage
    detail["stage_label"] = self_build_service.PROGRESS_STAGE_LABELS.get(stage, stage)
    detail["last_progress_at"] = datetime.now(UTC).isoformat()
    await _persist_progress(session, job, detail)
    await session.commit()


async def _persist_progress(
    session: AsyncSession, job: ParseJob, detail: dict[str, Any]
) -> None:
    """Store the fine-grained progress detail on the row + mirror to Redis.

    The detail lives in the existing ``report_json`` JSON column (no migration):
    the admin list and the reader poll both read it from there. The Redis copy is
    a best-effort low-latency heartbeat for the watchdog.

    Args:
        session: database session (caller commits).
        job: the job row.
        detail: the progress payload to persist.
    """
    report = dict(job.report_json or {})
    report["progress_detail"] = detail
    job.report_json = report
    flag_modified(job, "report_json")
    await self_build_service.write_progress_heartbeat(job.id, detail)


async def _record_batch_progress(
    session: AsyncSession,
    job: ParseJob,
    *,
    pages_done: int,
    pages_total: int,
    batches_done: int,
    batches_total: int,
    current_batch: int,
    retries: int,
    last_error: str,
    model: str,
    fraction: float,
) -> None:
    """Write one batch-level progress update + heartbeat, then commit.

    Called after every transcribed batch (and at batch start) so the user bar and
    the admin detail move continuously and the watchdog sees a fresh heartbeat
    even while a long batch is in flight.

    Args:
        session: database session.
        job: the job row.
        pages_done: pages finished across the whole job.
        pages_total: total pages of the job.
        batches_done: batches finished across the whole job.
        batches_total: total batches expected across the whole job.
        current_batch: 1-based index of the batch in flight.
        retries: cumulative transient retries.
        last_error: last transient error code ("" when healthy).
        model: model label serving the call.
        fraction: 0-1 completion within the parsing stage for the coarse bar.
    """
    detail = self_build_service.build_progress_detail(
        stage="parsing",
        pages_done=pages_done,
        pages_total=pages_total,
        batches_done=batches_done,
        batches_total=batches_total,
        current_batch=current_batch,
        retries=retries,
        last_error=last_error,
        model=model,
    )
    job.stage = "parsing"
    job.progress = self_build_service.progress_for_fraction("parsing", fraction=fraction)
    await _persist_progress(session, job, detail)
    await session.commit()


async def _refund_on_failure(session: AsyncSession, job: ParseJob) -> bool:
    """Refund this job's parse charges on failure (v1.2.4 "失败不扣" promise).

    Idempotent at the ledger level, so the task failure path, the watchdog and the
    crash handler can all call it without double-refunding. Returns True only when
    money actually moved (i.e. some pages had been charged before the failure).
    """
    from app.services.credit_service import refund_job_parse

    return await refund_job_parse(
        session, user_id=job.user_id, job_id=job.id, epoch=int(job.retry_count or 0)
    )


async def _fail(
    session: AsyncSession,
    job: ParseJob,
    info: mineru_client.ParseErrorInfo,
) -> None:
    """Record a terminal failure with a plain-language explanation (K4)."""
    if job.status == "cancelled":
        # v1.2.5: a cancelled job is a user/admin decision, not a failure —
        # overwriting it with "failed" shows misleading error text.
        return
    refunded = await _refund_on_failure(session, job)
    job.status = "failed"
    job.error_code = info.code
    detail = _with_stage(job, info.message)
    if refunded:
        detail += "已退还本次解析扣除的 Credits。"
        job.charged_pages = 0
    job.error_detail = detail
    job.finished_at = datetime.now(UTC)
    await session.commit()
    await self_build_service.clear_progress_heartbeat(job.id)
    logger.info("selfbuild job=%s failed code=%s refunded=%s", job.id, info.code, refunded)


def _with_stage(job: ParseJob, message: str) -> str:
    """Prefix a failure message with the stage it died in (v1.8)."""
    label = _STAGE_LABELS.get(job.stage, job.stage)
    return f"（失败阶段：{label}）{message}"


async def _is_cancelled(session: AsyncSession, job: ParseJob) -> bool:
    """Check the DB status without refreshing the ORM object (v1.2.5).

    ``session.refresh(job)`` would reload parts_json/files_json into NEW objects,
    breaking the aliasing with the caller's state lists and silently disabling
    flag_modified persistence. A scalar SELECT reads only the status column.
    """
    status = await session.scalar(select(ParseJob.status).where(ParseJob.id == job.id))
    return status == "cancelled"


async def _parse_parts_for_file(
    session: AsyncSession,
    job: ParseJob,
    parts: list[self_build_service.PdfPart],
    client: httpx.AsyncClient,
    *,
    state: list[dict[str, Any]],
    ref_prefix: str,
    progress_base: int = 0,
    progress_total: int = 0,
    retry_epoch: int = 0,
) -> tuple[list[bytes], mineru_client.ParseErrorInfo | None]:
    """Submit and poll every unfinished part of ONE file, charging successes.

    1.2.1 任务五b：状态与计费键参数化——多文件任务每个 PDF 有自己的分片状态
    （存在 files_json 的 entry 里）与 ``job:{id}:file:{fi}:part:{i}`` 计费键；
    旧单文件任务传 ``job.parts_json`` 与 ``job:{id}:part`` 前缀，口径不变。

    Args:
        session: database session.
        job: the job row.
        parts: the split PDF parts of this file.
        client: shared HTTP client.
        state: per-part state list (mutated in place; caller persists it).
        ref_prefix: idempotency prefix for charging, e.g. ``job:{id}:file:0``.
        progress_base: finished parts before this file (global progress).
        progress_total: total parts across all files (0 = use this file's count).
        retry_epoch: retry round of the job; billing keys carry ``r{epoch}`` so a
            refunded retry charges again instead of reusing the old idempotent key.

    Returns:
        tuple: ``(zips_in_order, error)``. ``error`` is set when any part could
        not finish; the zips list still holds whatever succeeded, so a retry can
        reuse them.
    """
    if len(state) != len(parts) or any("zip_key" in item for item in state):
        # v1.2.4: a state list carrying vision keys came from the fallback
        # engine's earlier pass; its zip_key entries are not MinerU URLs, so
        # rebuild rather than re-fetch garbage.
        state[:] = [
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
    total = progress_total or len(parts)
    zips: list[bytes] = [b""] * len(parts)
    first_error: mineru_client.ParseErrorInfo | None = None

    pending = [i for i, item in enumerate(state) if not item.get("done")]

    async def _attempt_part(
        index: int, *, exclude: set[uuid.UUID] | None = None
    ) -> mineru_client.ParseErrorInfo | None:
        """Run one part's upload→poll→download→charge chain once.

        Returns None on success (state/zips mutated), else the explanation.
        v2.0.6（需求⑩）：``exclude`` 传入本片已失败过的令牌 id，重试立即换钥匙。
        """
        # 首次尝试保持单参调用形状（既有测试替身按位置参数伪造 pick_token）。
        pick = (
            await pick_token(session)
            if not exclude
            else await pick_token(session, exclude=exclude)
        )
        if pick is None:
            return mineru_client.PARSE_ERRORS["no_token"]
        state[index]["token_id"] = str(pick.token_id)
        token = await self_build_service.token_plaintext(session, pick.token_id)
        if not token:
            await record_token_result(
                session, token_id=pick.token_id, ok=False, error="decrypt failed"
            )
            return mineru_client.PARSE_ERRORS["token_invalid"]

        part = parts[index]
        name = f"part-{index + 1}.pdf"
        batch_id, urls, err = await mineru_client.request_upload_urls(
            client, token=token, parts=[(name, f"{ref_prefix}-{index}")]
        )
        if err is not None:
            await record_token_result(session, token_id=pick.token_id, ok=False, error=err.code)
            state[index]["error"] = err.code
            return err

        await reserve_token_pages(session, token_id=pick.token_id, pages=part.pages)
        upload_err = await mineru_client.upload_bytes(client, url=urls[0], data=part.data)
        if upload_err is not None:
            await record_token_result(
                session, token_id=pick.token_id, ok=False, error=upload_err.code
            )
            state[index]["error"] = upload_err.code
            return upload_err

        async def _progress(done: int, total_: int, *, _index: int = index) -> None:
            # v2.0.0: count the polling part as partially complete so the bar
            # moves during a long MinerU wait instead of freezing at the floor.
            await _set_stage(
                session,
                job,
                "parsing",
                fraction=(progress_base + _index + 0.5) / max(1, total),
            )

        async def _poll_cancelled() -> bool:
            return await _is_cancelled(session, job)

        results = await mineru_client.poll_batch(
            client,
            token=token,
            batch_id=batch_id,
            part_count=1,
            on_progress=_progress,
            should_cancel=_poll_cancelled,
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
            return result.error

        blob, dl_err = await mineru_client.download_zip(client, url=result.zip_url)
        if dl_err is not None or not blob:
            await record_token_result(
                session, token_id=pick.token_id, ok=False, error="download failed"
            )
            state[index]["error"] = "download"
            return dl_err

        await record_token_result(session, token_id=pick.token_id, ok=True)
        state[index]["done"] = True
        state[index]["zip_url"] = result.zip_url
        state[index]["error"] = ""
        zips[index] = blob
        # Charge ONLY this successfully finished part. v2.0.0: the key carries
        # the retry epoch — a refund after a failed attempt must not make the
        # successful retry free (the old fixed key skipped the re-charge).
        await commit_pages(
            session,
            user_id=job.user_id,
            pages=part.pages,
            ref_key=f"{ref_prefix}:r{retry_epoch}:part:{index}",
        )
        job.charged_pages += part.pages
        await _set_stage(session, job, "parsing", done=progress_base + index + 1, total=total)
        return None

    part_retryable = {"network", "timeout", "upstream_error", "congested", "rate_limited"}
    for index in pending:
        if await _is_cancelled(session, job):
            # v1.2.5: admin/user cancel takes effect between parts — no more
            # upstream calls (or charges) for a job the operator stopped.
            first_error = first_error or mineru_client.PARSE_ERRORS["cancelled"]
            break
        # v2.0.6（需求⑩）：瞬态失败立即换令牌重跑整片，不再干等 3 秒。失败令牌
        # 已被 record_token_result 冷却，exclude 再保证本片重试不会撞回同一把钥匙。
        # 只对网络/超时/上游类错误重试；凭据、坏文件、额度类不重试（重试也无意义）。
        tried_tokens: set[uuid.UUID] = set()
        err = await _attempt_part(index)
        attempts = 1
        while err is not None and err.code in part_retryable and attempts < _PART_TOKEN_ATTEMPTS:
            last_pick = state[index].get("token_id")
            if last_pick:
                tried_tokens.add(uuid.UUID(str(last_pick)))
            err = await _attempt_part(index, exclude=tried_tokens)
            attempts += 1
        if err is not None:
            first_error = first_error or err
            if err.code in ("no_token", "token_invalid"):
                break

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
    if await _is_cancelled(session, job):
        # A cancel observed mid-part (or a break on no_token) still reports
        # cancelled — not the incidental error that happened to stop the loop.
        first_error = mineru_client.PARSE_ERRORS["cancelled"]
    await session.commit()
    return zips, first_error


async def _vision_parse_parts_for_file(
    session: AsyncSession,
    job: ParseJob,
    parts: list[self_build_service.PdfPart],
    client: httpx.AsyncClient,
    *,
    state: list[dict[str, Any]],
    ref_prefix: str,
    config: dict[str, Any],
    progress_base: int = 0,
    progress_total: int = 0,
    retry_epoch: int = 0,
) -> tuple[list[bytes], mineru_client.ParseErrorInfo | None]:
    """Transcribe every unfinished part with the build model (v1.2.3).

    Mirrors :func:`_parse_parts_for_file`'s contract — same per-part state shape,
    same ``job:{id}:file:{fi}:part:{i}`` charging keys, same ``(zips, error)``
    return — so merge/billing/retry downstream is reused unchanged. Each part's
    result is a MinerU-shaped zip (one markdown) persisted in storage, so a retry
    re-reads finished parts instead of paying the model again.
    """
    if len(state) != len(parts):
        state[:] = [
            {
                "index": p.index,
                "first_page": p.first_page,
                "last_page": p.last_page,
                "pages": p.pages,
                "done": False,
                "zip_key": "",
                "texts": [],
            }
            for p in parts
        ]
    total = progress_total or len(parts)
    zips: list[bytes] = [b""] * len(parts)
    first_error: mineru_client.ParseErrorInfo | None = None

    from app.services.storage import get_storage

    storage = get_storage()

    # v2.0.1: concurrency-safe cancel probe. Several batches run at once and each
    # forwards this predicate to the pool gate; a raw DB read per call would race
    # on the single asyncpg connection ("another operation is in progress"). Cache
    # the answer briefly and serialise the refresh behind a lock so concurrent
    # batches share one read instead of colliding.
    cancel_lock = asyncio.Lock()
    cancel_cache: dict[str, float | bool] = {"at": 0.0, "val": False}

    async def _cancelled() -> bool:
        import time as _time

        now = _time.monotonic()
        if now - float(cancel_cache["at"]) < 1.0:
            return bool(cancel_cache["val"])
        async with cancel_lock:
            now = _time.monotonic()
            if now - float(cancel_cache["at"]) < 1.0:
                return bool(cancel_cache["val"])
            val = await _is_cancelled(session, job)
            cancel_cache["at"] = now
            cancel_cache["val"] = val
            return val

    # v2.0.1: fan batches out across the operator-set concurrency ceiling. The
    # Redis slot gate (call_pooled_model) is the cross-job bound; this wave size
    # lets ONE part run up to max_concurrency batches at once instead of strictly
    # serial (the old loop never used the ceiling within a job). Waves are drained
    # in page order so the resume contract (texts = ordered prefix) always holds.
    concurrency = max(1, int(config.get("max_concurrency") or 1))
    batch_size = self_build_service._VISION_BATCH_PAGES
    pages_total = int(job.page_count or 0) or sum(p.pages for p in parts)
    batches_total = sum(max(1, math.ceil(p.pages / batch_size)) for p in parts)
    # Shared counters mutated only between awaits (asyncio is single-threaded, so
    # ``x += 1`` with no intervening await is atomic).
    counters = {"retries": 0, "batches_done": 0, "pages_done": 0}
    last_error_box = [""]
    model_label = str(config.get("model") or "")
    if config.get("pool"):
        model_label = str(config["pool"][0].get("model") or model_label)

    async def _heartbeat(current_batch: int) -> None:
        """Refresh the progress heartbeat without touching the coarse bar."""
        detail = self_build_service.build_progress_detail(
            stage="parsing",
            pages_done=counters["pages_done"],
            pages_total=pages_total,
            batches_done=counters["batches_done"],
            batches_total=batches_total,
            current_batch=current_batch,
            retries=counters["retries"],
            last_error=last_error_box[0],
            model=model_label,
        )
        await _persist_progress(session, job, detail)
        await session.commit()

    async def _transcribe_halving(
        pngs: list[bytes], first_page: int
    ) -> tuple[list[str] | None, mineru_client.ParseErrorInfo | None]:
        """Transcribe a batch; on length overflow halve the pages and recurse.

        v1.2.4: a truncated batch re-run with the SAME pages/tokens is doomed.
        Mirroring the build step's chunk-halving, split the batch in half and
        recurse; only a single page that still truncates fails. Non-truncation
        errors propagate unchanged so the batch-level transient retry handles them.
        """
        usage_sink: dict[str, int] = {}
        markdowns, _used, err = await self_build_service.vision_transcribe_batch(
            client,
            config=config,
            pages=pngs,
            first_page=first_page,
            should_cancel=_cancelled,
            usage_sink=usage_sink,
        )
        _add_job_usage(job, usage_sink)
        if err is None:
            return markdowns, None
        if err.code == "output_truncated" and len(pngs) > 1:
            mid = len(pngs) // 2
            left, lerr = await _transcribe_halving(pngs[:mid], first_page)
            if lerr is not None:
                return None, lerr
            right, rerr = await _transcribe_halving(pngs[mid:], first_page + mid)
            if rerr is not None:
                return None, rerr
            return (left or []) + (right or []), None
        return None, err

    async def _transcribe_with_retry(
        pngs: list[bytes], first_page: int
    ) -> tuple[list[str] | None, mineru_client.ParseErrorInfo | None]:
        """One batch with bounded transient retry + halving on truncation.

        v2.0.1: transient blips (network/timeout/429/5xx/empty) get a few backoff
        retries HERE, at batch granularity, so a flaky upstream never re-transcribes
        finished batches (the old part-level retry did) and never spins forever.
        """
        err: mineru_client.ParseErrorInfo | None = None
        for attempt in range(_VISION_BATCH_ATTEMPTS):
            if await _cancelled():
                return None, mineru_client.PARSE_ERRORS["cancelled"]
            markdowns, err = await _transcribe_halving(pngs, first_page)
            if err is None:
                return markdowns, None
            if err.code not in _VISION_BATCH_RETRYABLE:
                return None, err
            counters["retries"] += 1
            last_error_box[0] = err.code
            if attempt < _VISION_BATCH_ATTEMPTS - 1:
                await _heartbeat(0)
                delay = min(
                    _VISION_BATCH_BACKOFF_CAP, _VISION_BATCH_BACKOFF * (2**attempt)
                )
                await asyncio.sleep(delay)
        return None, err

    async def _transcribe_one(
        pngs: list[bytes], first_page: int, batch_no: int
    ) -> tuple[list[str] | None, mineru_client.ParseErrorInfo | None]:
        """Transcribe one batch (bounded retry + halving), no DB writes.

        Concurrency-safe: only the in-memory retry/last_error counters are touched
        here; all DB persistence happens in page order in :func:`_attempt_part`.
        """
        markdowns, err = await _transcribe_with_retry(pngs, first_page)
        if err is not None:
            last_error_box[0] = err.code
        return markdowns, err

    async def _attempt_part(index: int) -> mineru_client.ParseErrorInfo | None:
        """Render → transcribe (ordered concurrent waves) → pack → charge a part."""
        part = parts[index]
        # v1.2.4: batch-level resume. Transcribed pages live in state["texts"],
        # so a retry (or a soft-limit restart) re-pays only for the batches that
        # never finished instead of re-transcribing the whole part.
        texts: list[str] = list(state[index].get("texts") or [])
        start_offset = len(texts)
        # Render lazily in bounded batches (OOM fix): only a few batches of PNGs
        # are alive at once. Already-transcribed pages are skipped without rendering.
        rendered = 0
        pending: list[bytes] = []
        pending_start = start_offset
        batch_no = start_offset // batch_size
        # A wave holds up to ``concurrency`` batches; transcribe them concurrently,
        # then persist results in page order so texts stays an ordered prefix.
        wave: list[tuple[list[bytes], int, int]] = []

        async def _drain_wave() -> mineru_client.ParseErrorInfo | None:
            if not wave:
                return None
            await _heartbeat(wave[0][2])
            # v2.0.1: keep the heartbeat fresh WHILE the wave is in flight. A slow
            # batch (dense pages, a throttled model) can outlast the stall window;
            # without this refresher the progress-aware watchdog would reap a live
            # job. The refresher writes ONLY the Redis mirror — never the session:
            # a concurrent DB commit from a background task would expire/unload the
            # caller's aliased parts_json/files_json state. The watchdog takes the
            # fresher of the DB detail and this Redis beat, so Redis-only is enough.

            async def _refresh_inflight() -> None:
                interval = self_build_service._HEARTBEAT_INTERVAL
                while True:
                    # Event-based timer, NOT asyncio.sleep: tests stub sleep to a
                    # no-op to skip retry backoff, which would turn a sleep loop
                    # here into a busy spin. wait_for on an unset event always
                    # yields to the loop and fires after ``interval``.
                    try:
                        await asyncio.wait_for(asyncio.Event().wait(), timeout=interval)
                    except TimeoutError:
                        pass
                    detail = self_build_service.build_progress_detail(
                        stage="parsing",
                        pages_done=counters["pages_done"],
                        pages_total=pages_total,
                        batches_done=counters["batches_done"],
                        batches_total=batches_total,
                        current_batch=wave[0][2],
                        retries=counters["retries"],
                        last_error=last_error_box[0],
                        model=model_label,
                    )
                    await self_build_service.write_progress_heartbeat(job.id, detail)

            refresher = asyncio.create_task(_refresh_inflight())
            try:
                results = await asyncio.gather(
                    *[
                        _transcribe_one(pngs, part.first_page + start, bno)
                        for pngs, start, bno in wave
                    ]
                )
            finally:
                refresher.cancel()
                try:
                    await refresher
                except asyncio.CancelledError:
                    pass
            for (pngs, _start, bno), (markdowns, err) in zip(wave, results, strict=True):
                if err is not None:
                    state[index]["error"] = err.code
                    state[index]["texts"] = texts
                    flag_modified(job, "parts_json")
                    flag_modified(job, "files_json")
                    await _heartbeat(bno)
                    return err
                texts.extend(markdowns or [])
                state[index]["texts"] = texts
                flag_modified(job, "parts_json")
                flag_modified(job, "files_json")
                counters["batches_done"] += 1
                counters["pages_done"] += len(pngs)
                last_error_box[0] = ""
                fraction = min(1.0, counters["pages_done"] / max(1, pages_total))
                await _record_batch_progress(
                    session,
                    job,
                    pages_done=counters["pages_done"],
                    pages_total=pages_total,
                    batches_done=counters["batches_done"],
                    batches_total=batches_total,
                    current_batch=bno,
                    retries=counters["retries"],
                    last_error="",
                    model=model_label,
                    fraction=fraction,
                )
            wave.clear()
            return None

        try:
            for png_batch in self_build_service.iter_pdf_page_batches(part.data):
                if await _is_cancelled(session, job):
                    # v1.2.5: batch-level cancel — even a long single part stops
                    # at the next render batch instead of running to the end.
                    await _settle_cancel_if_needed(session, job)
                    return mineru_client.PARSE_ERRORS["cancelled"]
                for png in png_batch:
                    if rendered >= start_offset:
                        if not pending:
                            pending_start = rendered
                        pending.append(png)
                        if len(pending) >= batch_size:
                            batch_no += 1
                            wave.append((pending, pending_start, batch_no))
                            pending = []
                            if len(wave) >= concurrency:
                                err = await _drain_wave()
                                if err is not None:
                                    return err
                    rendered += 1
            if pending:
                batch_no += 1
                wave.append((pending, pending_start, batch_no))
            err = await _drain_wave()
            if err is not None:
                return err
        except ValueError:
            state[index]["error"] = "bad_file"
            return mineru_client.PARSE_ERRORS["bad_file"]
        if rendered == 0:
            state[index]["error"] = "bad_file"
            return mineru_client.PARSE_ERRORS["bad_file"]
        # v2.0.0 image fix: extract the part's embedded pictures locally and
        # wire them into the transcription. The model only marks positions
        # ([[FIGk]]); real bytes come from here, so invented file names can
        # never reach the reader. Extraction is best-effort: on any failure
        # the part still ships as text (never a dead "图片缺失" link).
        try:
            figures, fig_exts = self_build_service.extract_part_figures(part.data)
        except Exception:
            # Resilience: a broken extractor must never fail the part — the
            # transcription still ships as text, markers are cleaned below.
            logger.warning("selfbuild: part %s figure extraction failed", index)
            figures, fig_exts = {}, {}
        part_images: dict[str, bytes] = {}
        resolved: list[str] = []
        for offset, text in enumerate(texts):
            page_no = part.first_page + offset
            page_figs = figures.get(offset + 1, {})
            page_exts = {k: fig_exts.get(f"p{offset + 1}-fig{k}", "png") for k in page_figs}
            text = self_build_service.resolve_page_figures(text, page_no, page_exts)
            for k, raw in page_figs.items():
                ext = page_exts.get(k, "png")
                part_images[f"p{page_no}-fig{k}.{ext}"] = raw
            resolved.append(text)
        merged_text = "\n\n".join(
            f"## 第 {part.first_page + offset} 页\n\n{text}" for offset, text in enumerate(resolved)
        )
        merged_text = self_build_service.strip_unbacked_image_refs(merged_text, part_images)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(f"part-{index + 1}.md", merged_text)
            for name in sorted(part_images):
                archive.writestr(f"images/{name}", part_images[name])
        blob = buffer.getvalue()
        key = f"selfbuild/{job.user_id}/{job.id}/vpart-{index}.zip"
        await storage.put(key, io.BytesIO(blob))
        state[index]["done"] = True
        state[index]["zip_key"] = key
        state[index]["error"] = ""
        zips[index] = blob
        # Charge ONLY this successfully finished part. v2.0.0: the key carries
        # the retry epoch — after a refund, the successful retry must charge
        # again (the old fixed key made the retry silently free).
        await commit_pages(
            session,
            user_id=job.user_id,
            pages=part.pages,
            ref_key=f"{ref_prefix}:r{retry_epoch}:part:{index}",
        )
        job.charged_pages += part.pages
        await _set_stage(session, job, "parsing", done=progress_base + index + 1, total=total)
        return None

    # v2.0.1: transient retry now lives at BATCH granularity (_transcribe_with_retry,
    # bounded). The old whole-part retry re-transcribed finished batches and stacked
    # pool cooldowns into hour-long stalls; it is gone. A part that still fails after
    # its batches exhausted their budget surfaces its real error for the user to retry.
    for index in [i for i, item in enumerate(state) if not item.get("done")]:
        if await _is_cancelled(session, job):
            await _settle_cancel_if_needed(session, job)
            first_error = first_error or mineru_client.PARSE_ERRORS["cancelled"]
            break
        err = await _attempt_part(index)
        if err is not None:
            first_error = first_error or err
            if err.code in ("model_key", "cancelled"):
                break

    # Re-read parts finished on an earlier attempt so the merge sees everything.
    for index, item in enumerate(state):
        if item.get("done") and not zips[index]:
            try:
                blob = await storage.get(str(item.get("zip_key") or ""))
            except (FileNotFoundError, ValueError):
                blob = b""
            if blob:
                zips[index] = blob
            else:
                item["done"] = False
                first_error = first_error or mineru_client.PARSE_ERRORS["network"]
    if await _is_cancelled(session, job):
        await _settle_cancel_if_needed(session, job)
        first_error = mineru_client.PARSE_ERRORS["cancelled"]
    await session.commit()
    return zips, first_error


async def _vision_polish_deck(
    session: AsyncSession,
    job: ParseJob,
    item: dict[str, Any],
    client: httpx.AsyncClient,
    *,
    config: dict[str, Any],
    storage_key: str,
) -> tuple[str, mineru_client.ParseErrorInfo | None]:
    """Polish a deck's locally extracted markdown with the build model (v1.2.3).

    The extraction stays the raw material; the model fixes layout noise and
    describes pictures. The polished result is cached in storage under the
    entry's ``vision_md_key`` so a retry after a later-stage failure never pays
    for the same polish twice.
    """
    md = str(item["markdown"])
    cached_key = str(item.get("entry", {}).get("vision_md_key") or "")
    if cached_key:
        from app.services.storage import get_storage

        try:
            cached = await get_storage().get(cached_key)
        except (FileNotFoundError, ValueError):
            cached = b""
        if cached:
            return cached.decode("utf-8", errors="replace"), None
    chunks = self_build_service.chunk_markdown(md)
    polished: list[str] = []

    async def _polish_cancelled() -> bool:
        return await _is_cancelled(session, job)

    for chunk in chunks:
        if await _polish_cancelled():
            await _settle_cancel_if_needed(session, job)
            return "", mineru_client.PARSE_ERRORS["cancelled"]
        usage_sink: dict[str, int] = {}
        text, _used, err = await self_build_service.vision_polish_markdown(
            client,
            config=config,
            markdown=chunk,
            images=item["images"],
            should_cancel=_polish_cancelled,
            usage_sink=usage_sink,
        )
        _add_job_usage(job, usage_sink)
        if err is not None:
            if err.code in {"network", "timeout", "model_error", "rate_limited"}:
                if await _polish_cancelled():
                    await _settle_cancel_if_needed(session, job)
                    return "", mineru_client.PARSE_ERRORS["cancelled"]
                await asyncio.sleep(3.0)
                retry_sink: dict[str, int] = {}
                text, _used, err = await self_build_service.vision_polish_markdown(
                    client,
                    config=config,
                    markdown=chunk,
                    images=item["images"],
                    should_cancel=_polish_cancelled,
                    usage_sink=retry_sink,
                )
                _add_job_usage(job, retry_sink)
            if err is not None:
                return "", err
        polished.append(text)
    result = "\n\n".join(polished)
    from app.services.storage import get_storage

    key = f"selfbuild/{job.user_id}/{job.id}/{storage_key}"
    await get_storage().put(key, io.BytesIO(result.encode("utf-8")))
    item.setdefault("entry", {})["vision_md_key"] = key
    return result, None


def _merge_images(
    new_images: dict[str, bytes],
    new_meta: list[dict[str, Any]],
    images: dict[str, bytes],
    meta: list[dict[str, Any]],
    seen_digests: dict[str, str],
    *,
    prefix: str,
) -> dict[str, str]:
    """Merge one file's pictures into the job-wide set, dedup by content hash.

    多文件合并时图片名加文件前缀防碰撞；同字节图复用已有名字并累加 repeat
    （与 merge_mineru_zips 的去重口径一致）。返回 旧名→新名 映射，调用方据此
    重写该文件 markdown 里的引用。meta 的 referenced/context_hint 由调用方
    在全部 markdown 合并后统一重算。
    """
    rename: dict[str, str] = {}
    for name, raw in new_images.items():
        digest = _image_digest(raw)
        if digest in seen_digests:
            existing = seen_digests[digest]
            rename[name] = existing
            for m in meta:
                if m["name"] == existing:
                    m["repeat"] = int(m.get("repeat", 1)) + 1
            continue
        final = f"{prefix}{name}"
        images[final] = raw
        seen_digests[digest] = final
        rename[name] = final
        entry = next((m for m in new_meta if m["name"] == name), None)
        meta.append(
            {
                "name": final,
                "width": int(entry.get("width", 0)) if entry else 0,
                "height": int(entry.get("height", 0)) if entry else 0,
                "repeat": int(entry.get("repeat", 1)) if entry else 1,
                "context_hint": False,
                "referenced": True,
            }
        )
    return rename


def _rewrite_image_refs(markdown: str, rename: dict[str, str]) -> str:
    """Rewrite one file's picture references to the merged names.

    覆盖三种引用形状：``![[name]]``（deck 嵌入）、``images/name``（MinerU
    合并产物）、``(name)``（裸括号）。长名先替换，避免短名是长名前缀时误伤。
    """
    for old in sorted(rename, key=len, reverse=True):
        new = rename[old]
        if old == new:
            continue
        markdown = markdown.replace(f"![[{old}]]", f"![[{new}]]")
        markdown = markdown.replace(f"images/{old}", f"images/{new}")
        markdown = markdown.replace(f"({old})", f"({new})")
    return markdown


def _image_digest(raw: bytes) -> str:
    import hashlib

    return hashlib.sha256(raw).hexdigest()


async def _call_build_transient(
    client: httpx.AsyncClient,
    *,
    config: dict[str, Any],
    messages: list[dict[str, Any]],
    should_cancel: Callable[[], Awaitable[bool]] | None = None,
    usage_sink: dict[str, int] | None = None,
) -> tuple[str, int, mineru_client.ParseErrorInfo | None]:
    """One build call with bounded backoff retry on transient failures only.

    Network resets, timeouts, 429/5xx and empty replies are retried up to
    ``_BUILD_TRANSIENT_ATTEMPTS`` times with increasing backoff. Permanent
    credential/quota failures (``model_key``), length overflow
    (``output_truncated``) and genuine contract failures are returned immediately
    so the caller can classify them correctly instead of misreporting quality.

    v2.0.0: outside strict quality mode the budget shrinks to
    ``_BUILD_TRANSIENT_ATTEMPTS_LENIENT`` — three full attempts per repair round
    times three repair rounds was the "stuck in quality check" marathon. A
    ``should_cancel`` predicate stops the backoff sleep early for cancelled jobs.

    Args:
        client: shared HTTP client.
        config: build channel config.
        messages: the assembled build prompt.
        should_cancel: optional async predicate checked before each retry.
        usage_sink: optional dict accumulating the prompt/completion/total token
            split across attempts (v2.0.2 cancel settlement reads it).

    Returns:
        tuple: ``(text, tokens_used, error)``; tokens accumulate across attempts.
    """
    attempts = (
        _BUILD_TRANSIENT_ATTEMPTS
        if str(config.get("quality_mode") or "lenient") == "strict"
        else _BUILD_TRANSIENT_ATTEMPTS_LENIENT
    )
    used_total = 0
    text = ""
    err: mineru_client.ParseErrorInfo | None = None
    for attempt in range(attempts):
        # v1.2.4 J: pooled call — every attempt re-picks the least busy model,
        # so a throttled model is skipped on the retry instead of hammered.
        attempt_sink: dict[str, int] = {}
        text, used, err = await self_build_service.call_pooled_model(
            client,
            config=config,
            messages=messages,
            should_cancel=should_cancel,
            usage_sink=attempt_sink,
        )
        used_total += used
        if usage_sink is not None and attempt_sink:
            usage_sink["prompt_tokens"] = int(usage_sink.get("prompt_tokens") or 0) + int(
                attempt_sink.get("prompt_tokens") or 0
            )
            usage_sink["completion_tokens"] = int(
                usage_sink.get("completion_tokens") or 0
            ) + int(attempt_sink.get("completion_tokens") or 0)
            usage_sink["total_tokens"] = int(usage_sink.get("total_tokens") or 0) + int(
                attempt_sink.get("total_tokens") or 0
            )
        if err is None or err.code not in _BUILD_TRANSIENT_CODES:
            return text, used_total, err
        if attempt < attempts - 1:
            if should_cancel is not None and await should_cancel():
                return text, used_total, mineru_client.PARSE_ERRORS["cancelled"]
            await asyncio.sleep(_BUILD_TRANSIENT_BACKOFF * (2**attempt))
    return text, used_total, err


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
    chunk_chars, detail_instruction = GRANULARITY.get(job.granularity, GRANULARITY["standard"])
    chunks = self_build_service.chunk_markdown(markdown, max_chars=chunk_chars)
    if not chunks:
        return None, [], 0, mineru_client.PARSE_ERRORS["bad_file"]

    # v2.1.1（契约7）：任务含「题库」文件时，练习以原题 verbatim 为主、不足才
    # 自命；规则经 assemble_setup_messages 的 extra_instruction 注入每一次组装
    # （含修复重试），无题库文件保持全自命的既有行为。
    has_bank = any(
        str(e.get("role") or "textbook") == "bank" for e in (job.files_json or [])
    )
    # v3.6.0：颗粒度指令与题库规则一样，随每一次组装（含修复重试）下发。
    bank_instruction = "\n".join(
        part for part in (BANK_PRACTICE_INSTRUCTION if has_bank else "", detail_instruction) if part
    )

    important, decoration, review = coarse_image_filter(image_meta)
    # The visual pass looks only at what the rules could not settle, plus a
    # sample of the important ones — sending every picture would dominate cost.
    to_review = review if config["vision"] else []

    async def _visual_cancelled() -> bool:
        return await _is_cancelled(session, job)

    visual_sink: dict[str, int] = {}
    visual_keep, visual_drop, visual_tokens = await _visual_pass(
        client,
        config=config,
        names=to_review,
        image_meta=image_meta,
        should_cancel=_visual_cancelled,
        usage_sink=visual_sink,
    )
    _add_job_usage(job, visual_sink)
    keep = set(important) | visual_keep
    drop = set(decoration) | visual_drop

    all_files: list[BuildFile] = []
    all_tags: set[str] = set()
    findings: list[dict[str, str]] = []
    tokens = visual_tokens
    source_map: list[dict[str, str]] = []

    import hashlib
    import json as _json

    from app.services.storage import get_storage

    storage = get_storage()

    # The real failure cause of the chunk that failed (None = genuine contract /
    # quality failure after the repair loop). Lets the caller distinguish a
    # transient blip or credential fault from "笔记质量不达标" (v1.2.4).
    chunk_error: mineru_client.ParseErrorInfo | None = None

    async def _build_chunk(
        chunk: str, *, index: int, tags_hint: list[str], depth: int
    ) -> tuple[BuildPayload | None, int]:
        """Build one chunk with bounded repair; returns (payload, tokens).

        v1.2.4: successful chunks are cached in storage keyed by their content
        hash, so a job retry never re-pays for finished work. A reply truncated
        at the output ceiling halves the chunk and recurses (depth-bounded)
        instead of failing the whole book.
        """
        nonlocal findings, chunk_error
        chunk_error = None
        digest = hashlib.sha256(chunk.encode("utf-8")).hexdigest()[:16]
        cache_key = f"selfbuild/{job.user_id}/{job.id}/build-{digest}.json"
        try:
            cached = _json.loads(await storage.get(cache_key))
            return (
                BuildPayload(
                    files=tuple(
                        BuildFile(path=f["path"], content=f["content"]) for f in cached["files"]
                    ),
                    tags=tuple(cached.get("tags") or ()),
                    source_map=tuple(cached.get("source_map") or ()),
                ),
                0,
            )
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            pass

        names = sorted(n for n in keep if n in chunk) or sorted(keep)[:40]
        messages = assemble_setup_messages(
            book_title=job.title,
            material=chunk,
            image_names=names,
            tags_hint=tags_hint,
            page_range=f"chunk {index + 1}/{len(chunks)}",
            extra_instruction=bank_instruction,
        )
        used_tokens = 0
        payload: BuildPayload | None = None
        # v1.2.4: quality gate mode (lenient default / strict / off). Style
        # findings only repair in strict mode; broken JSON repairs in every mode.
        quality_mode = str(config.get("quality_mode") or "lenient")
        # v2.0.0: outside strict mode ONE repair round is enough — a chunk whose
        # JSON is still broken after two full calls is a real failure, not worth
        # a third paid marathon (the "stuck in quality check" report).
        max_repair = _MAX_REPAIR if quality_mode == "strict" else _MAX_REPAIR_LENIENT

        async def _chunk_cancelled() -> bool:
            return await _is_cancelled(session, job)

        for attempt in range(max_repair + 1):
            if attempt > 0 and await _chunk_cancelled():
                await _settle_cancel_if_needed(session, job)
                chunk_error = mineru_client.PARSE_ERRORS["cancelled"]
                return None, used_tokens
            chunk_sink: dict[str, int] = {}
            text, used, err = await _call_build_transient(
                client,
                config=config,
                messages=messages,
                should_cancel=_chunk_cancelled,
                usage_sink=chunk_sink,
            )
            _add_job_usage(job, chunk_sink)
            used_tokens += used
            if err is not None:
                if err.code == "output_truncated" and depth < 2 and len(chunk) > 2000:
                    half = len(chunk) // 2
                    cut = chunk.rfind("\n", 0, half)
                    if cut < half // 2:
                        cut = half
                    left, used_l = await _build_chunk(
                        chunk[:cut], index=index, tags_hint=tags_hint, depth=depth + 1
                    )
                    used_tokens += used_l
                    if left is None:
                        return None, used_tokens
                    right, used_r = await _build_chunk(
                        chunk[cut:], index=index, tags_hint=tags_hint, depth=depth + 1
                    )
                    used_tokens += used_r
                    if right is None:
                        return None, used_tokens
                    return (
                        BuildPayload(
                            files=left.files + right.files,
                            tags=tuple(sorted(set(left.tags) | set(right.tags))),
                            source_map=left.source_map + right.source_map,
                        ),
                        used_tokens,
                    )
                chunk_error = err
                return None, used_tokens
            parsed, reason = parse_build_payload(text)
            if parsed is None:
                if attempt < max_repair:
                    messages = assemble_setup_messages(
                        book_title=job.title,
                        material=chunk,
                        image_names=names,
                        tags_hint=tags_hint,
                        extra_instruction=(
                            (bank_instruction + "\n" if bank_instruction else "")
                            + f"上次输出不符合契约（{reason}）。请只重新输出一个 JSON 对象。"
                        ),
                    )
                    continue
                return None, used_tokens
            issues = [] if quality_mode == "off" else validate_build_payload(parsed)
            if issues and quality_mode == "strict" and attempt < max_repair:
                summary = "；".join(f"{i['detail']}（{i['path']}）" for i in issues[:6])
                messages = assemble_setup_messages(
                    book_title=job.title,
                    material=chunk,
                    image_names=names,
                    tags_hint=tags_hint,
                    extra_instruction=(
                        (bank_instruction + "\n" if bank_instruction else "")
                        + f"上次产物未通过校验：{summary}。请修正后重新输出完整 JSON。"
                    ),
                )
                continue
            findings.extend(issues)
            payload = parsed
            break
        if payload is not None:
            await storage.put(
                cache_key,
                io.BytesIO(
                    _json.dumps(
                        {
                            "files": [
                                {"path": f.path, "content": f.content} for f in payload.files
                            ],
                            "tags": list(payload.tags),
                            "source_map": list(payload.source_map),
                        },
                        ensure_ascii=False,
                    ).encode("utf-8")
                ),
            )
        return payload, used_tokens

    for index, chunk in enumerate(chunks):
        if await _is_cancelled(session, job):
            # v1.2.5: stop before paying for the next chunk of a cancelled job.
            await _settle_cancel_if_needed(session, job)
            return None, findings, tokens, mineru_client.PARSE_ERRORS["cancelled"]
        await _set_stage(session, job, "building", done=index, total=len(chunks))
        payload, used = await _build_chunk(chunk, index=index, tags_hint=sorted(all_tags), depth=0)
        tokens += used
        if payload is None:
            # v1.2.4: surface the REAL cause. A transient blip that exhausted its
            # retries keeps its retryable code; a credential/quota failure keeps
            # model_key; only a genuine contract/quality failure (chunk_error is
            # None after the repair loop) maps to contract_failed.
            return (
                None,
                findings,
                tokens,
                chunk_error or mineru_client.PARSE_ERRORS["contract_failed"],
            )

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
    should_cancel: Callable[[], Awaitable[bool]] | None = None,
    usage_sink: dict[str, int] | None = None,
) -> tuple[set[str], set[str], int]:
    """Ask the model about the pictures the rules could not settle (S25).

    Only borderline pictures are sent, and each is a separate tiny request: one
    batched call with 50 images would blow the context and make a single failure
    lose every verdict.

    Returns:
        tuple: ``(keep, drop, tokens)``. When vision is off or a call fails, the
        picture is kept — losing a teaching diagram is worse than keeping a logo.
    """
    has_key = bool(config.get("api_key")) or any(e.get("api_key") for e in config.get("pool", []))
    if not names or not config["vision"] or not has_key:
        return set(), set(), 0
    keep: set[str] = set()
    drop: set[str] = set()
    tokens = 0
    by_name = {str(m["name"]): m for m in image_meta}
    for name in names[:40]:  # hard cap: cost control
        if should_cancel is not None and await should_cancel():
            break
        meta = by_name.get(name)
        if meta is None:
            continue
        data = meta.get("data")
        if not isinstance(data, bytes):
            keep.add(name)
            continue
        import base64

        encoded = base64.b64encode(data).decode()
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    "你判断图片是否有教学价值。收：原理示意图、机制图、流程图、结构图、"
                    "数据图表、含教学信息的截图。丢：logo、图标、二维码、装饰分隔、"
                    '无信息量照片。只输出 JSON：{"keep":true,"category":"原理图"}'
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
        pic_sink: dict[str, int] = {}
        text, used, err = await self_build_service.call_pooled_model(
            client,
            config=config,
            messages=messages,
            max_tokens=200,
            should_cancel=should_cancel,
            usage_sink=pic_sink,
        )
        tokens += used
        if usage_sink is not None and pic_sink:
            usage_sink["prompt_tokens"] = int(usage_sink.get("prompt_tokens") or 0) + int(
                pic_sink.get("prompt_tokens") or 0
            )
            usage_sink["completion_tokens"] = int(
                usage_sink.get("completion_tokens") or 0
            ) + int(pic_sink.get("completion_tokens") or 0)
            usage_sink["total_tokens"] = int(usage_sink.get("total_tokens") or 0) + int(
                pic_sink.get("total_tokens") or 0
            )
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


async def _create_private_space(session: AsyncSession, job: ParseJob) -> Space:
    """Create the user's own private library for this job.

    The slug is derived from the job id, so two uploads of the same title never
    collide (and never overwrite each other — I9's rule).
    """
    slug = f"my-{job.id.hex[:12]}"
    # v2.0.2：按首个文件格式标注来源；多文件混合上传标注「多格式资料」。
    entries = list(job.files_json or [])
    keys = [str(e.get("storage_key") or "") for e in entries] or [str(job.storage_key)]
    if len(keys) > 1:
        source_label = "多格式资料"
    else:
        lowered = keys[0].lower()
        if lowered.endswith((".pptx", ".ppt")):
            source_label = "演示文稿"
        elif lowered.endswith(".docx"):
            source_label = "Word 文档"
        elif lowered.endswith(".doc"):
            source_label = "Word 文档（旧版）"
        elif lowered.endswith((".md", ".markdown")):
            source_label = "Markdown 文档"
        elif lowered.endswith((".xlsx", ".xls", ".csv")):
            source_label = "Excel 表格"
        else:
            source_label = "PDF"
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
        if job.started_at is None:
            job.started_at = datetime.now(UTC)
        job.error_code = ""
        job.error_detail = ""
        await session.commit()
        retry_epoch = int(job.retry_count or 0)

        config = await self_build_service.build_config(session)
        # v1.2.5: a pool entry may carry its own API key; an empty main key is
        # then a valid configuration (all keys live in the pool).
        if not config["api_key"] and not any(e.get("api_key") for e in config["pool"]):
            await _fail(session, job, mineru_client.PARSE_ERRORS["model_key"])
            return {"ok": False, "reason": "model_key"}

        from app.services.storage import get_storage

        storage = get_storage()

        # 1.2.1 任务五b：多文件有序批次。files_json 为空=旧单文件任务，
        # 包装成单元素列表，下游逻辑统一。顺序即用户上传顺序。
        file_entries: list[dict[str, Any]] = list(job.files_json or [])
        if not file_entries:
            file_entries = [
                {
                    "index": 0,
                    "filename": job.filename,
                    "storage_key": job.storage_key,
                    "pages": job.page_count,
                    "done": False,
                }
            ]
        # 旧单文件任务的 PDF 分片状态在 parts_json；多文件任务逐文件存 parts。
        legacy_parts_state: list[dict[str, Any]] = list(job.parts_json or [])

        # v2.0.0：失败退款后的重试必须重新计费。已完成分片会被缓存复用、不再
        # 走 commit_pages，若不先补扣，重试成功反而一分不扣。先查账本确认确有
        # 退款，再按本轮 epoch 键对已完成部分补扣（同轮重跑幂等不重扣）。
        if retry_epoch > 0:
            from app.models.credit import CreditTransaction

            refunded_before = await session.scalar(
                select(CreditTransaction.id).where(
                    CreditTransaction.user_id == job.user_id,
                    CreditTransaction.reason == "refund",
                    CreditTransaction.ref_key.startswith(f"job:{job.id}:"),
                )
            )
            if refunded_before is not None:
                for fi, entry in enumerate(file_entries):
                    if entry.get("done"):
                        await commit_pages(
                            session,
                            user_id=job.user_id,
                            pages=int(entry.get("pages") or 0),
                            ref_key=f"job:{job.id}:r{retry_epoch}:file:{fi}",
                        )
                        job.charged_pages += int(entry.get("pages") or 0)
                        continue
                    parts_state = entry.get("parts_state") or (
                        legacy_parts_state if fi == 0 else []
                    )
                    for part_state in parts_state:
                        if not part_state.get("done"):
                            continue
                        pi = int(part_state.get("index") or 0)
                        pages = int(part_state.get("pages") or 0)
                        await commit_pages(
                            session,
                            user_id=job.user_id,
                            pages=pages,
                            ref_key=f"job:{job.id}:r{retry_epoch}:file:{fi}:part:{pi}",
                        )
                        job.charged_pages += pages
                job.files_json = file_entries
                await session.commit()

        await _set_stage(session, job, "splitting")
        # 每个文件的产物：(markdown, images, meta, 计费页数, 是否已成功)。
        per_file: list[dict[str, Any]] = []
        total_parts = 0
        for entry in file_entries:
            key = str(entry.get("storage_key") or "")
            try:
                raw = await storage.get(key)
            except (FileNotFoundError, OSError):
                # v1.2.5: disk-level I/O errors are a file problem, not a platform
                # crash — they used to escape into the generic internal_error.
                await _fail(session, job, mineru_client.PARSE_ERRORS["bad_file"])
                return {"ok": False, "reason": "file_missing"}
            key_lower = key.lower()
            is_pptx = key_lower.endswith(".pptx")
            is_ppt = key_lower.endswith(".ppt")
            # v2.0.2：Word/Markdown 与 PDF/PPT 可混合上传。docx 与讲义同走
            # 视觉整理；doc/md 纯本地切伪页，零模型调用、零上游队列——
            # 这条路径不可能把通道卡死。
            is_docx = key_lower.endswith(".docx")
            is_doc = key_lower.endswith(".doc")
            is_md = key_lower.endswith(".md") or key_lower.endswith(".markdown")
            is_sheet = key_lower.endswith((".xlsx", ".xls", ".csv"))
            if is_pptx or is_ppt or is_docx:
                try:
                    if is_pptx:
                        md, imgs, mt = self_build_service.pptx_to_markdown(raw)
                    elif is_docx:
                        md, imgs, mt = self_build_service.docx_to_markdown(raw)
                    else:
                        md, imgs, mt = self_build_service.ppt_to_markdown(raw)
                except ValueError:
                    await _fail(session, job, mineru_client.PARSE_ERRORS["bad_file"])
                    return {"ok": False, "reason": "bad_deck"}
                if not md.strip():
                    await _fail(session, job, mineru_client.PARSE_ERRORS["bad_file"])
                    return {"ok": False, "reason": "empty_markdown"}
                per_file.append(
                    {
                        "entry": entry,
                        "kind": "deck",
                        "markdown": md,
                        "images": imgs,
                        "meta": mt,
                        "parts": [],
                    }
                )
                total_parts += 1
            elif is_doc or is_md or is_sheet:
                try:
                    if is_doc:
                        md, imgs, mt = self_build_service.doc_to_markdown(raw)
                    elif is_sheet:
                        md = sheet_to_markdown(raw, key_lower.rsplit(".", 1)[-1])
                        imgs, mt = {}, []
                    else:
                        md, imgs, mt = self_build_service.md_to_markdown(raw)
                except ValueError:
                    await _fail(session, job, mineru_client.PARSE_ERRORS["bad_file"])
                    return {"ok": False, "reason": "bad_text"}
                if not md.strip():
                    await _fail(session, job, mineru_client.PARSE_ERRORS["bad_file"])
                    return {"ok": False, "reason": "empty_markdown"}
                per_file.append(
                    {
                        "entry": entry,
                        "kind": "text",
                        "markdown": md,
                        "images": imgs,
                        "meta": mt,
                        "parts": [],
                    }
                )
                total_parts += 1
            else:
                try:
                    parts = self_build_service.split_pdf(raw, pages_per_part=config["split_pages"])
                except ValueError:
                    await _fail(session, job, mineru_client.PARSE_ERRORS["bad_file"])
                    return {"ok": False, "reason": "bad_pdf"}
                entry["pages"] = sum(p.pages for p in parts)
                per_file.append({"entry": entry, "kind": "pdf", "parts": parts})
                total_parts += len(parts)
        job.page_count = sum(int(e.get("pages") or 0) for e in file_entries)
        job.part_count = total_parts
        job.files_json = file_entries
        await session.commit()
        await _set_stage(session, job, "parsing", total=max(1, total_parts))

        duplicate_sources: list[dict[str, Any]] = []
        done_parts = 0
        # trust_env=False: a host-level HTTP(S)_PROXY must not route MinerU /
        # object-storage traffic through a proxy that resets long PUTs -- that
        # produced intermittent "upload stage" failures on the live site.
        async with httpx.AsyncClient(follow_redirects=True, trust_env=False) as client:
            merged_chunks: list[str] = []
            images: dict[str, bytes] = {}
            meta: list[dict[str, Any]] = []
            seen_image_digests: dict[str, str] = {}
            page_offset = 0
            for fi, item in enumerate(per_file):
                entry = item["entry"]
                fname = str(entry.get("filename") or f"文件{fi + 1}")
                # v2.1.1（契约7）：题库文件在来源标题上打标，模型据此知道
                # 哪段资料的原题要 verbatim 保留（配合题库规则注入）。
                if str(entry.get("role") or "textbook") == "bank":
                    fname = f"{fname}［题库］"
                if item["kind"] == "text":
                    # v2.0.2：doc/md 已在本地切成伪页，无解析/整理模型调用。
                    # 成功即整文件计费（与讲义同口径，ref_key 幂等）。
                    if not entry.get("done"):
                        await commit_pages(
                            session,
                            user_id=job.user_id,
                            pages=int(entry.get("pages") or 0),
                            ref_key=f"job:{job.id}:r{retry_epoch}:file:{fi}",
                        )
                        job.charged_pages += int(entry.get("pages") or 0)
                        entry["done"] = True
                        job.files_json = file_entries
                        await session.commit()
                    merged_chunks.append(f"# 来源文件：{fname}\n\n{item['markdown']}")
                    done_parts += 1
                    await _set_stage(session, job, "parsing", done=done_parts, total=total_parts)
                elif item["kind"] == "deck":
                    md, imgs, mt = item["markdown"], item["images"], item["meta"]
                    if config["engine"] != "mineru":
                        # v1.2.3：本地抽取只是原料，视觉模型整理后才算计费成功。
                        # v1.2.4：混合模式（mineru_vision）的 PPT 同样走视觉整理。
                        md, polish_err = await _vision_polish_deck(
                            session,
                            job,
                            item,
                            client,
                            config=config,
                            storage_key=f"deck-{fi}.md",
                        )
                        if polish_err is not None:
                            job.files_json = file_entries
                            await session.commit()
                            if polish_err.code == "cancelled":
                                return {"ok": False, "reason": "cancelled"}
                            await _fail(session, job, polish_err)
                            return {"ok": False, "reason": polish_err.code}
                    # 成功即计费（ref_key 幂等，同轮重试不重扣；退款后的新一轮
                    # 由上方预扣段或此处的 epoch 键重新计费）。
                    if not entry.get("done"):
                        await commit_pages(
                            session,
                            user_id=job.user_id,
                            pages=int(entry.get("pages") or 0),
                            ref_key=f"job:{job.id}:r{retry_epoch}:file:{fi}",
                        )
                        job.charged_pages += int(entry.get("pages") or 0)
                        entry["done"] = True
                        job.files_json = file_entries
                        await session.commit()
                    rename = _merge_images(
                        imgs, mt, images, meta, seen_image_digests, prefix=f"f{fi + 1}-"
                    )
                    md = _rewrite_image_refs(md, rename)
                    merged_chunks.append(f"# 来源文件：{fname}\n\n{md}")
                    done_parts += 1
                    await _set_stage(session, job, "parsing", done=done_parts, total=total_parts)
                else:
                    parts = item["parts"]
                    # PDF：复用分片级解析与计费。多文件任务把分片状态存进
                    # entry["parts_state"]；旧单文件任务沿用 parts_json。
                    if len(per_file) == 1 and not job.files_json:
                        job.parts_json = legacy_parts_state
                    sub_job_state = entry.get("parts_state") or (
                        legacy_parts_state if len(per_file) == 1 else []
                    )
                    entry["parts_state"] = sub_job_state
                    fell_back = False
                    zips: list[bytes] = []
                    parse_err: mineru_client.ParseErrorInfo | None = None
                    if config["engine"] in ("mineru", "mineru_vision"):
                        zips, parse_err = await _parse_parts_for_file(
                            session,
                            job,
                            parts,
                            client,
                            state=sub_job_state,
                            ref_prefix=f"job:{job.id}:file:{fi}",
                            progress_base=done_parts,
                            progress_total=total_parts,
                            retry_epoch=retry_epoch,
                        )
                    if config["engine"] == "mineru_vision" and (
                        parse_err is not None and not all(zips)
                    ):
                        # v1.2.4 混合引擎：MinerU 通道失败（无令牌、上游超时、
                        # 解析报错等）时重置该文件的分片状态，改走视觉转写兜底。
                        # MinerU 已成功的分片已计费且 ref_key 幂等，视觉重跑
                        # 不会重复扣页费。
                        logger.warning(
                            "selfbuild job=%s file=%s mineru failed (%s), falling back to vision",
                            job.id,
                            fi,
                            parse_err.code if parse_err else "incomplete",
                        )
                        sub_job_state.clear()
                        entry["mineru_failed"] = True
                        job.files_json = file_entries
                        await session.commit()
                        fell_back = True
                        parse_err = None
                    if config["engine"] == "vision" or fell_back:
                        zips, parse_err = await _vision_parse_parts_for_file(
                            session,
                            job,
                            parts,
                            client,
                            state=sub_job_state,
                            ref_prefix=f"job:{job.id}:file:{fi}",
                            config=config,
                            progress_base=done_parts,
                            progress_total=total_parts,
                            retry_epoch=retry_epoch,
                        )
                    if parse_err is not None and not all(zips):
                        job.files_json = file_entries
                        await session.commit()
                        if parse_err.code == "cancelled":
                            return {"ok": False, "reason": "cancelled"}
                        await _fail(session, job, parse_err)
                        return {"ok": False, "reason": parse_err.code}
                    md, imgs, mt = self_build_service.merge_mineru_zips(
                        zips,
                        page_offsets=[p.first_page + page_offset for p in parts],
                        duplicate_sources=duplicate_sources,
                    )
                    if not md.strip():
                        await _fail(session, job, mineru_client.PARSE_ERRORS["bad_file"])
                        return {"ok": False, "reason": "empty_markdown"}
                    rename = _merge_images(
                        imgs, mt, images, meta, seen_image_digests, prefix=f"f{fi + 1}-"
                    )
                    md = _rewrite_image_refs(md, rename)
                    merged_chunks.append(f"# 来源文件：{fname}\n\n{md}")
                    done_parts += len(parts)
                    entry["done"] = True
                    job.files_json = file_entries
                    await session.commit()
                page_offset += int(entry.get("pages") or 0)

            await _set_stage(session, job, "merging")
            markdown = "\n\n".join(merged_chunks)
            if duplicate_sources:
                logger.info(
                    "selfbuild job=%s excluded %s duplicate source(s): %s",
                    job.id,
                    len(duplicate_sources),
                    [d["excluded"] for d in duplicate_sources],
                )
            # 全部 markdown 合并后统一重算 referenced/context_hint（跨文件引用
            # 与图注提示以最终文本为准）。
            for mitem in meta:
                name = str(mitem["name"])
                mitem["referenced"] = name in markdown
                mitem["context_hint"] = self_build_service._has_figure_hint(markdown, name)
            # Hand the bytes to the visual pass without storing them on the row.
            for mitem in meta:
                mitem["data"] = images.get(str(mitem["name"]))

            payload, findings, tokens, build_err = await _build_files(
                session,
                job,
                markdown=markdown,
                image_meta=meta,
                config=config,
                client=client,
            )
            # v2.0.2：tokens_used 已随每次调用累计（解析+建库），这里不再覆盖。
            await session.commit()
            if build_err is not None or payload is None:
                if build_err is not None and build_err.code == "cancelled":
                    return {"ok": False, "reason": "cancelled"}
                await _fail(session, job, build_err or mineru_client.PARSE_ERRORS["model_error"])
                return {"ok": False, "reason": "build_failed"}

        await _set_stage(session, job, "importing")
        keep = {d.name for d in payload.image_decisions if d.keep}
        archive = self_build_service.pack_library_zip(payload, images, keep_names=keep)

        space: Space | None = None
        if job.space_id is not None:
            space = await session.get(Space, job.space_id)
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
        # v2.0.2：merge 而非整体覆盖——report_json 里已累计 usage（输入/输出
        # 拆分）与 cancel 结算字段，覆盖会把账目证据抹掉。
        report_json = dict(job.report_json or {})
        report_json.update(
            {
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
                "tokens_used": int(job.tokens_used or 0),
                "charged_pages": job.charged_pages,
                "vision_enabled": bool(config["vision"]),
                "parse_engine": str(config["engine"]),
            }
        )
        job.report_json = report_json
        await _set_stage(session, job, "done")
        job.status = "success"
        job.finished_at = datetime.now(UTC)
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
        await self_build_service.clear_progress_heartbeat(job.id)
        # V2.0.0（V-D4）：建库成功后离线抽取练习页大题，供管理端审核。
        # 尽力而为：派发失败只记日志，绝不把已完成的建库翻成失败。
        try:
            from app.tasks.solve_tasks import extract_space_problems

            extract_space_problems.delay(str(space.id))
        except Exception:
            logger.warning("solve extract dispatch failed space=%s", space.id, exc_info=True)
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
            refunded = await _refund_on_failure(session, job)
            job.status = "failed"
            job.error_code = info.code
            detail = _with_stage(job, info.message)
            if refunded:
                detail += "已退还本次解析扣除的 Credits。"
                job.charged_pages = 0
            job.error_detail = detail
            job.finished_at = datetime.now(UTC)
            await session.commit()
            await self_build_service.clear_progress_heartbeat(job.id)
    except Exception:
        logger.exception("selfbuild: could not mark job=%s aborted", job_id)
    # v2.0.0: an interrupted pipeline may have leaked model-pool cooldowns and
    # a slot-gate INCR (hard kill / crash between acquire and release). Clear
    # both so the NEXT job is not stalled by the dead one's residue.
    try:
        self_build_service.reset_pool_state()
        await self_build_service.reset_slot_gate()
    except Exception:
        logger.warning("selfbuild: pool/gate cleanup after abort failed", exc_info=True)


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
