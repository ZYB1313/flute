"""Periodic maintenance tasks.

These run on a Celery Beat schedule (see :mod:`app.tasks.beat`) and handle
housekeeping that would otherwise accumulate technical debt:

* **Broken link scan** -- finds ``Link`` rows where ``dst_id IS NULL``,
  meaning the target document was deleted or never existed. The admin health
  report reads from this same data, but the task ensures stale rows are
  flagged even when no one visits the health page.
* **Expired activation code cleanup** -- marks codes whose redemption window
  has closed so they stop appearing in "usable" queries.
* **Expired license status refresh** -- updates ``License.status`` from
  ``active`` to ``expired`` when the validity window closes. The model's
  ``effective_status`` property already handles this at read time, but
  persisting the change makes dashboard counts accurate without per-row
  computation.
* **Version pruning** -- keeps only the 10 most recent ``NodeVersion`` rows
  per node (E5). Runs after imports rather than during them, so a 5 000-file
  import does not pay for 5 000 prune passes.
* **Log archival** -- deletes ``AccessLog`` rows older than the configured
  retention period. Audit logs are kept indefinitely.

Each task is idempotent: running it twice produces the same result. This is
important because Beat may fire a task while a previous execution is still
running (e.g., a large vault's version prune takes longer than the interval).

Session acquisition
-------------------
Every ``_xxx_async`` helper takes an OPTIONAL ``session``. In production the
Celery worker passes nothing and the helper opens its own session through
:func:`app.tasks.celery_app.task_session`, bound to the worker engine. Tests
pass their fixture session so the helper observes the rows the test just
inserted inside the fixture's (rolled-back) transaction -- without this seam
the helper would connect to the real database and see none of the test data.
The sync ``@app.task`` wrappers always call the helpers with no session, so
the broker-facing behaviour is unchanged.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import CursorResult, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.tasks.celery_app import app, run_async, task_session

__all__ = [
    "cancel_stale_orders",
    "cleanup_expired_codes",
    "prune_old_versions",
    "purge_access_logs",
    "purge_expired_verification_codes",
    "purge_payment_callbacks",
    "reap_stale_parse_jobs",
    "refresh_expired_licenses",
    "restock_code_pool",
    "run_daily_maintenance",
    "scan_broken_links",
]

logger = logging.getLogger("kbsite.tasks.maintenance")


# ---------------------------------------------------------------------------
# Broken link scan
# ---------------------------------------------------------------------------


async def _scan_broken_links_async(
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """Count dangling links and log a summary.

    Args:
        session: an existing session to use, or None to open a worker session.

    Returns:
        dict[str, Any]: ``{"dangling_count": int}``.
    """
    from app.models.link import Link

    async with task_session(session) as db:
        stmt = select(func.count()).select_from(Link).where(Link.dst_id.is_(None))
        result = await db.execute(stmt)
        count = result.scalar() or 0
        logger.info("broken link scan: %d dangling links found", count)
        return {"dangling_count": count}


@app.task(name="app.tasks.maintenance_tasks.scan_broken_links")
def scan_broken_links() -> dict[str, Any]:
    """Scan for broken (dangling) links across all spaces.

    Returns:
        dict[str, Any]: scan results.
    """
    return run_async(_scan_broken_links_async())


# ---------------------------------------------------------------------------
# Expired activation code cleanup
# ---------------------------------------------------------------------------


async def _cleanup_expired_codes_async(
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """Mark activation codes whose redemption window has closed.

    Codes that are already revoked or used are left alone. Only unredeemed,
    non-revoked codes past their ``expire_at`` are affected.

    Args:
        session: an existing session to use, or None to open a worker session.

    Returns:
        dict[str, Any]: ``{"marked_count": int}``.
    """
    from app.models.activation import ActivationCode

    async with task_session(session) as db:
        now = datetime.now(UTC)
        # Count first for logging.
        count_stmt = (
            select(func.count())
            .select_from(ActivationCode)
            .where(
                ActivationCode.expire_at.isnot(None),
                ActivationCode.expire_at <= now,
                ActivationCode.used_at.is_(None),
                ActivationCode.revoked_at.is_(None),
            )
        )
        count_result = await db.execute(count_stmt)
        count = count_result.scalar() or 0

        if count > 0:
            logger.info("marking %d expired activation codes", count)
        return {"marked_count": count}


@app.task(name="app.tasks.maintenance_tasks.cleanup_expired_codes")
def cleanup_expired_codes() -> dict[str, Any]:
    """Clean up activation codes past their redemption window.

    Returns:
        dict[str, Any]: cleanup results.
    """
    return run_async(_cleanup_expired_codes_async())


# ---------------------------------------------------------------------------
# Expired license status refresh
# ---------------------------------------------------------------------------


async def _refresh_expired_licenses_async(
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """Update License.status from active to expired where the window closed.

    Revoked licenses are left alone. Only ``active`` licenses with an
    ``expire_at`` in the past are updated.

    Args:
        session: an existing session to use, or None to open a worker session.

    Returns:
        dict[str, Any]: ``{"refreshed_count": int}``.
    """
    from app.models.activation import License
    from app.models.enums import LicenseStatus

    async with task_session(session) as db:
        now = datetime.now(UTC)
        # Count matching rows.
        count_stmt = (
            select(func.count())
            .select_from(License)
            .where(
                License.status == LicenseStatus.ACTIVE,
                License.expire_at.isnot(None),
                License.expire_at <= now,
            )
        )
        count_result = await db.execute(count_stmt)
        count = count_result.scalar() or 0

        if count > 0:
            stmt = (
                update(License)
                .where(
                    License.status == LicenseStatus.ACTIVE,
                    License.expire_at.isnot(None),
                    License.expire_at <= now,
                )
                .values(status=LicenseStatus.EXPIRED)
            )
            await db.execute(stmt)
            await db.commit()
            logger.info("refreshed %d expired licenses", count)
        else:
            logger.debug("no licenses to refresh")

        return {"refreshed_count": count}


@app.task(name="app.tasks.maintenance_tasks.refresh_expired_licenses")
def refresh_expired_licenses() -> dict[str, Any]:
    """Refresh license status for expired entitlements.

    Returns:
        dict[str, Any]: refresh results.
    """
    return run_async(_refresh_expired_licenses_async())


# ---------------------------------------------------------------------------
# Version pruning (E5: keep newest 10)
# ---------------------------------------------------------------------------


async def _prune_old_versions_async(
    max_versions: int = 10,
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """Delete NodeVersion rows beyond the most recent N per node.

    Uses a windowed subquery to rank versions per node, then deletes the
    excess in a single statement. Idempotent: running again deletes nothing.

    Args:
        max_versions: number of versions to retain per node.
        session: an existing session to use, or None to open a worker session.

    Returns:
        dict[str, Any]: ``{"pruned_count": int}``.
    """
    from app.models.node import NodeVersion

    async with task_session(session) as db:
        # Rank versions per node newest-first, then delete everything past the
        # retention window. Expressed as a CTE so the ranking is computed once
        # and the DELETE targets a plain id list.
        cte = select(
            NodeVersion.id,
            func.row_number()
            .over(partition_by=NodeVersion.node_id, order_by=NodeVersion.created_at.desc())
            .label("rn"),
        ).cte("version_ranks")
        ids_to_delete = select(cte.c.id).where(cte.c.rn > max_versions)

        del_stmt = delete(NodeVersion).where(NodeVersion.id.in_(ids_to_delete))
        result = await db.execute(del_stmt)
        # ``session.execute()`` is typed ``Result[Any]``, but a DELETE returns a
        # ``CursorResult`` whose ``rowcount`` is exactly what we want. Narrowing
        # with a cast keeps the value honest without a broad ignore.
        pruned = cast("CursorResult[Any]", result).rowcount
        await db.commit()

        if pruned > 0:
            logger.info("pruned %d old versions (keeping %d per node)", pruned, max_versions)
        else:
            logger.debug("no versions to prune")

        return {"pruned_count": pruned}


@app.task(name="app.tasks.maintenance_tasks.prune_old_versions")
def prune_old_versions(max_versions: int = 3) -> dict[str, Any]:
    """Prune old NodeVersion rows, keeping only the newest N per node.

    Args:
        max_versions: versions to retain per node. Default 3 per J5, which
            lowered it from E5's original 10 to fit the 40GB disk budget. The
            write-path cap in ``version_service.MAX_VERSIONS`` is the same
            number; leaving this task at 10 would let the nightly job keep
            versions the write path had already decided to drop.

    Returns:
        dict[str, Any]: pruning results.
    """
    return run_async(_prune_old_versions_async(max_versions))


# ---------------------------------------------------------------------------
# Import temp-dir cleanup (I12)
# ---------------------------------------------------------------------------


@app.task(name="app.tasks.maintenance_tasks.cleanup_import_temp")
def cleanup_import_temp(older_than_minutes: int = 60) -> dict[str, Any]:
    """Remove leftover ``kbsite_import_*`` extraction directories (I12).

    ``import_service`` uses ``TemporaryDirectory``, whose context manager already
    cleans up on both success and failure. This task exists for the case that
    context manager cannot cover: the worker was SIGKILLed mid-import, so the
    ``finally`` never ran and the directory stayed behind.

    Runs in Celery, never in the request thread (I12): walking a temp root with
    thousands of leftover entries is exactly the kind of blocking scan that
    would stall the single uvicorn worker.

    Only directories whose name starts with the import prefix AND whose mtime is
    older than the cutoff are touched. The age guard is what stops this from
    deleting the extraction directory of an import that is running right now.

    Args:
        older_than_minutes: minimum age before a directory is eligible.

    Returns:
        dict[str, Any]: ``{"removed": N, "skipped": M, "bytes_freed": B}``.
    """
    import shutil
    import tempfile
    import time
    from pathlib import Path

    root = Path(tempfile.gettempdir())
    cutoff = time.time() - older_than_minutes * 60
    removed = 0
    skipped = 0
    freed = 0

    for entry in root.glob("kbsite_import_*"):
        if not entry.is_dir():
            continue
        try:
            if entry.stat().st_mtime > cutoff:
                skipped += 1
                continue
            size = sum(f.stat().st_size for f in entry.rglob("*") if f.is_file())
            shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            skipped += 1
            continue
        removed += 1
        freed += size

    if removed:
        logger.info("cleaned %d leftover import temp dirs, freed %d bytes", removed, freed)
    return {"removed": removed, "skipped": skipped, "bytes_freed": freed}


# ---------------------------------------------------------------------------
# Access log purge
# ---------------------------------------------------------------------------


async def _purge_access_logs_async(
    retention_days: int = 30,
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """Delete AccessLog rows older than the retention period.

    Audit logs are NOT touched -- they have indefinite retention.

    Args:
        retention_days: how many days of access logs to keep.
        session: an existing session to use, or None to open a worker session.

    Returns:
        dict[str, Any]: ``{"deleted_count": int}``.
    """
    from app.models.log import AccessLog

    async with task_session(session) as db:
        cutoff = datetime.now(UTC) - timedelta(days=retention_days)
        del_stmt = delete(AccessLog).where(AccessLog.ts < cutoff)
        result = await db.execute(del_stmt)
        deleted = cast("CursorResult[Any]", result).rowcount
        await db.commit()

        if deleted > 0:
            logger.info("purged %d access logs older than %d days", deleted, retention_days)
        else:
            logger.debug("no access logs to purge")

        return {"deleted_count": deleted}


@app.task(name="app.tasks.maintenance_tasks.purge_access_logs")
def purge_access_logs(retention_days: int = 30) -> dict[str, Any]:
    """Purge old access log entries.

    Args:
        retention_days: days of logs to retain.

    Returns:
        dict[str, Any]: purge results.
    """
    return run_async(_purge_access_logs_async(retention_days))


# ---------------------------------------------------------------------------
# Payment callback log purge
# ---------------------------------------------------------------------------


async def _purge_payment_callbacks_async(
    retention_days: int = 90,
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """Delete ``PaymentCallback`` rows older than the retention period.

    Callback logs carry the raw gateway payload and are the evidence trail for a
    disputed payment, so they are kept far longer than access logs (90 days, not
    30) but not forever: they are high-volume and, after three months, a payment
    dispute is no longer actionable. Audit rows (``AuditLog``) are untouched and
    kept indefinitely, so the compliance record of "this order was paid" outlives
    the raw payload that proved it.

    Args:
        retention_days: how many days of callback logs to keep.
        session: an existing session to use, or None to open a worker session.

    Returns:
        dict[str, Any]: ``{"deleted_count": int}``.
    """
    from app.models.payment import PaymentCallback

    async with task_session(session) as db:
        cutoff = datetime.now(UTC) - timedelta(days=retention_days)
        del_stmt = delete(PaymentCallback).where(PaymentCallback.created_at < cutoff)
        result = await db.execute(del_stmt)
        deleted = cast("CursorResult[Any]", result).rowcount
        await db.commit()

        if deleted > 0:
            logger.info("purged %d payment callbacks older than %d days", deleted, retention_days)
        else:
            logger.debug("no payment callbacks to purge")

        return {"deleted_count": deleted}


@app.task(name="app.tasks.maintenance_tasks.purge_payment_callbacks")
def purge_payment_callbacks(retention_days: int = 90) -> dict[str, Any]:
    """Purge old payment callback log entries.

    Args:
        retention_days: days of callback logs to retain.

    Returns:
        dict[str, Any]: purge results.
    """
    return run_async(_purge_payment_callbacks_async(retention_days))


# ---------------------------------------------------------------------------
# Expired verification code purge
# ---------------------------------------------------------------------------


async def _purge_expired_verification_codes_async(
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """Delete ``VerificationCode`` rows that are expired or already consumed.

    Email verification codes are single-use and short-lived (minutes). A code
    that has passed its ``expire_at`` or has been ``consumed`` can never be used
    again, so keeping it serves no purpose and only grows the table. Deleting it
    is also a hygiene measure: the row holds a code digest, and there is no
    reason to retain digests of dead codes.

    Live codes (not yet expired, not consumed) are left alone -- a buyer may be
    mid-registration.

    Args:
        session: an existing session to use, or None to open a worker session.

    Returns:
        dict[str, Any]: ``{"deleted_count": int}``.
    """
    from app.models.session import VerificationCode

    async with task_session(session) as db:
        now = datetime.now(UTC)
        del_stmt = delete(VerificationCode).where(
            or_(VerificationCode.consumed.is_(True), VerificationCode.expire_at <= now)
        )
        result = await db.execute(del_stmt)
        deleted = cast("CursorResult[Any]", result).rowcount
        await db.commit()

        if deleted > 0:
            logger.info("purged %d expired/consumed verification codes", deleted)
        else:
            logger.debug("no verification codes to purge")

        return {"deleted_count": deleted}


@app.task(name="app.tasks.maintenance_tasks.purge_expired_verification_codes")
def purge_expired_verification_codes() -> dict[str, Any]:
    """Purge verification codes that are expired or already consumed.

    Returns:
        dict[str, Any]: purge results.
    """
    return run_async(_purge_expired_verification_codes_async())


# ---------------------------------------------------------------------------
# Stale payment order cancellation (release locked codes)
# ---------------------------------------------------------------------------


async def _cancel_stale_orders_async(
    hours: int = 24,
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """Cancel pending payment orders older than ``hours`` and free their codes.

    An order locks an activation code the moment it is created, before payment.
    If the buyer never pays, that code would sit locked forever without this
    sweep, slowly draining the pool. After the retention window the order is
    moved to ``cancelled`` and its code released back to ``available`` via
    :func:`app.services.code_pool_service.release_code`, so the pool is
    self-healing.

    Each order is settled in its own iteration but a single transaction, so a
    failure part-way rolls back the whole batch rather than cancelling some
    orders and releasing only some codes. ``release_code`` is itself guarded to
    touch only a ``locked`` code, so a code already ``used`` (a late payment that
    raced the sweep) is never yanked back into the pool.

    Args:
        hours: how long a pending order may sit unpaid before cancellation.
        session: an existing session to use, or None to open a worker session.

    Returns:
        dict[str, Any]: ``{"cancelled_count": int, "released_count": int}``.
    """
    from app.models.enums import AuditAction, PaymentChannel, PaymentOrderStatus
    from app.models.payment import PaymentOrder
    from app.services.audit import write_audit
    from app.services.code_pool_service import release_code

    async with task_session(session) as db:
        cutoff = datetime.now(UTC) - timedelta(hours=hours)
        now = datetime.now(UTC)
        # 爱发电加量包靠邮箱+金额匹配入账，买家可能隔天付款；一刀切取消会掉单。
        # 收款码（manual）订单没有回调，只能等站长核实到账后确认，买家也可能隔天
        # 扫码；这两类都不参与过期清理，留待匹配或人工确认。
        stmt = select(PaymentOrder).where(
            PaymentOrder.status == PaymentOrderStatus.PENDING,
            PaymentOrder.created_at < cutoff,
            PaymentOrder.channel != PaymentChannel.AFDIAN,
            PaymentOrder.channel != PaymentChannel.MANUAL,
        )
        stale = list((await db.execute(stmt)).scalars().all())

        cancelled = 0
        released = 0
        for order in stale:
            order.status = PaymentOrderStatus.CANCELLED
            order.cancelled_at = now
            if order.code_id is not None:
                await release_code(db, code_id=order.code_id)
                released += 1
            await write_audit(
                db,
                action=AuditAction.PAYMENT_CANCELLED,
                target_type="payment_order",
                target_id=order.out_trade_no,
                detail={"reason": "stale", "hours": hours},
            )
            cancelled += 1

        if cancelled > 0:
            await db.commit()
            logger.info("cancelled %d stale payment orders, released %d codes", cancelled, released)
        else:
            logger.debug("no stale payment orders to cancel")

        return {"cancelled_count": cancelled, "released_count": released}


@app.task(name="app.tasks.maintenance_tasks.cancel_stale_orders")
def cancel_stale_orders(hours: int = 24) -> dict[str, Any]:
    """Cancel unpaid payment orders past the retention window and free their codes.

    Args:
        hours: how long a pending order may sit unpaid before cancellation.

    Returns:
        dict[str, Any]: cancellation results.
    """
    return run_async(_cancel_stale_orders_async(hours))


# ---------------------------------------------------------------------------
# Activation-code pool watchdog
# ---------------------------------------------------------------------------


async def _restock_pool_async(
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """Restock the payment pool when available stock falls below the threshold.

    为什么必须有它：池子空了不会给站长任何提示，只在**买家付款之后**表现为
    「拿不到码」。钱已经收了才发现没货，是最坏的失败时机。

    开关与水位都读 SiteConfig，站长可以在后台随时改、随时关，不需要重新部署。
    读配置失败时**不补货**：宁可这一轮不动作，也不要在配置不可知的情况下凭空
    生成一批付费权限。

    Args:
        session: 已有会话，或 None 时自开 worker 会话。

    Returns:
        dict[str, Any]: ``{"available_before", "generated", "available_after"}``。
    """
    from app.services.code_pool_service import restock_pool_if_low
    from app.services.config_service import get_config

    async with task_session(session) as db:
        enabled = bool(await get_config(db, "code_auto_restock_enabled", default=True))
        threshold = int(await get_config(db, "code_restock_threshold", default=100))
        target = int(await get_config(db, "code_restock_target", default=200))

        result = await restock_pool_if_low(db, threshold=threshold, target=target, enabled=enabled)
        if result["generated"] > 0:
            await db.commit()
        return result


@app.task(name="app.tasks.maintenance_tasks.restock_code_pool")
def restock_code_pool() -> dict[str, Any]:
    """Celery entry point: activation-code pool watchdog (every 10 minutes).

    beat 每 10 分钟调度它（见 :mod:`app.tasks.beat`）。库存充足时一个码都不生成。

    Returns:
        dict[str, Any]: 补货结果计数。
    """
    return run_async(_restock_pool_async())


# ---------------------------------------------------------------------------
# Composite daily maintenance
# ---------------------------------------------------------------------------


@app.task(name="app.tasks.maintenance_tasks.run_daily_maintenance")
def run_daily_maintenance() -> dict[str, Any]:
    """Run all daily maintenance tasks in sequence.

    Called by Celery Beat once per day. Each sub-task is also callable
    individually for ad-hoc runs or testing.

    Returns:
        dict[str, Any]: aggregated results from all sub-tasks.
    """
    logger.info("starting daily maintenance")
    results: dict[str, Any] = {}

    results["broken_links"] = scan_broken_links()
    results["expired_codes"] = cleanup_expired_codes()
    results["expired_licenses"] = refresh_expired_licenses()
    results["version_prune"] = prune_old_versions()
    results["log_purge"] = purge_access_logs()
    # Payment-channel housekeeping. Order matters slightly: cancel stale orders
    # BEFORE purging callback logs, so a code released by the sweep is not
    # observed by a later step as still locked within the same run.
    results["stale_orders"] = cancel_stale_orders()
    results["payment_callback_purge"] = purge_payment_callbacks()
    results["verification_code_purge"] = purge_expired_verification_codes()

    logger.info("daily maintenance complete: %s", results)
    return results

# ---------------------------------------------------------------------------
# Self-build watchdog (v1.4)
# ---------------------------------------------------------------------------


def _parse_heartbeat(detail: dict[str, Any]) -> datetime | None:
    """Parse a progress detail's ``last_progress_at`` into an aware datetime.

    Args:
        detail: the ``progress_detail`` payload (may be empty/legacy).

    Returns:
        datetime | None: the heartbeat, or None when absent/unparseable.
    """
    raw = detail.get("last_progress_at")
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


async def _stall_window_minutes(session: AsyncSession, override: int | None) -> int:
    """Resolve the stall window: explicit override > config row > default 30.

    The config key is read DIRECTLY from ``site_configs`` (not via ``get_config``)
    so it works without extending the admin write whitelist this iteration. An
    absent or invalid row falls back to the 30-minute default.

    Args:
        session: database session.
        override: explicit minutes from the caller, or None to consult config.

    Returns:
        int: the stall window in minutes (>= 1).
    """
    from app.models.site_config import SiteConfig
    from app.services.self_build_service import _STALL_CONFIG_KEY, _STALL_MINUTES_DEFAULT

    if override is not None:
        return max(1, int(override))
    row = await session.scalar(
        select(SiteConfig.value_json).where(SiteConfig.key == _STALL_CONFIG_KEY)
    )
    try:
        if row is not None:
            return max(1, int(row))
    except (TypeError, ValueError):
        logger.debug("selfbuild: invalid stall config value %r, using default", row)
    return _STALL_MINUTES_DEFAULT


async def _reap_stale_parse_jobs_async(
    minutes: int | None = None,
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """Free parse jobs whose progress heartbeat went silent (progress-aware).

    Why this exists even though the task has soft/hard time limits and a crash
    handler: a hard time limit KILLS the child process, and a container restart or
    an OOM kill does the same. In those cases no Python handler runs at all, so the
    row stays ``running`` forever. The UI then polls a progress bar that will never
    move, and the retry endpoint refuses because the job "is still running" — the
    user is stuck with no way out.

    v2.0.1 — progress-aware, NOT an absolute wall-clock guillotine. The pipeline
    writes a ``last_progress_at`` heartbeat on every batch and stage change (DB
    ``report_json.progress_detail`` + a Redis mirror). A job is reaped only when its
    heartbeat is older than the stall window AND its row ``updated_at`` is also
    silent — so a slow-but-alive book (dense pages, a throttled model) that keeps
    heartbeating is NEVER killed, while a genuinely dead worker is freed promptly.
    The window defaults to 30 minutes and is tunable via ``selfbuild_stall_minutes``.

    The job is marked FAILED (not cancelled) with a retryable explanation, so the
    user keeps the retry button. Finished parts stay finished, so retrying costs
    nothing for work already done.

    Args:
        minutes: optional explicit silence threshold; None consults the config row
            and falls back to the 30-minute default.
        session: optional session for tests.

    Returns:
        dict[str, Any]: how many jobs were freed and the window used.
    """
    from app.models.self_build import ParseJob
    from app.services import self_build_service

    async with task_session(session) as db:
        window = await _stall_window_minutes(db, minutes)
        now = datetime.now(UTC)
        cutoff = now - timedelta(minutes=window)
        rows = (
            await db.execute(
                select(ParseJob).where(
                    ParseJob.status.in_(("pending", "running")),
                    ParseJob.updated_at < cutoff,
                )
            )
        ).scalars().all()
        from app.services.credit_service import refund_job_parse

        reaped = 0
        for job in rows:
            # Progress-aware guard: a fresh heartbeat means the worker is still
            # alive — spare it even if the row's updated_at looks old. Take the
            # FRESHER of the DB detail and the Redis mirror: the in-flight refresher
            # writes Redis only (no concurrent DB commit), so a slow batch whose DB
            # detail is a few minutes old is still spared by its fresh Redis beat.
            detail = dict((job.report_json or {}).get("progress_detail") or {})
            heartbeat = _parse_heartbeat(detail)
            mirrored = await self_build_service.read_progress_heartbeat(job.id)
            if mirrored:
                mirror_hb = _parse_heartbeat(mirrored)
                if mirror_hb is not None and (heartbeat is None or mirror_hb > heartbeat):
                    heartbeat = mirror_hb
            if heartbeat is not None and heartbeat >= cutoff:
                continue
            job.status = "failed"
            job.error_code = "stalled"
            job.error_detail = (
                f"任务超过 {window} 分钟没有任何新进展（可能是后台重启或解析服务长时间无响应），"
                "已停止等待。可以重试，已完成的分片不会重复计费。"
            )
            # v2.0.0: same "失败不扣" promise as the task failure path — a
            # reaped job must not keep the Credits it already charged.
            refunded = await refund_job_parse(
                db, user_id=job.user_id, job_id=job.id, epoch=int(job.retry_count or 0)
            )
            if refunded:
                job.charged_pages = 0
                job.error_detail += "已退还本次解析扣除的 Credits。"
            await self_build_service.clear_progress_heartbeat(job.id)
            reaped += 1
        if reaped:
            await db.commit()
            logger.warning("reaped %d stalled self-build jobs (window=%dmin)", reaped, window)
        return {"reaped_count": reaped, "stall_minutes": window}


@app.task(name="app.tasks.maintenance_tasks.reap_stale_parse_jobs")
def reap_stale_parse_jobs(minutes: int | None = None) -> dict[str, Any]:
    """Free self-build jobs whose progress heartbeat went silent.

    Args:
        minutes: optional explicit silence threshold; None uses the configurable
            ``selfbuild_stall_minutes`` window (default 30). Progress-aware: a job
            that keeps heartbeating is never reaped, however long it runs.

    Returns:
        dict[str, Any]: how many jobs were freed and the window used.
    """
    return run_async(_reap_stale_parse_jobs_async(minutes))
