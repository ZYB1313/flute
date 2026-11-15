"""Periodic resource measurement and enforcement (J3 / J4 / J7 / J9).

This is the half the previous stage was missing. ``admin/system_status.py``
computed the watermarks and returned sentences like "已暂停新增备份"; nothing
actually paused. Here the same decisions are *executed*:

* measure disk and memory, publish to ``resource_state`` so the AI hot path
  sees the degrade without doing a syscall per request;
* at 80% disk, prune logs immediately (the backup script refuses to start at
  that line on its own);
* at 90% disk, also fire the import-temp cleanup;
* alert through the configured channel when a line is crossed.

Runs every minute. That cadence is a deliberate trade: slower would let a
runaway log fill the disk between ticks, faster would spend CPU on a box that
has little to spare.
"""

from __future__ import annotations

import logging
from typing import Any

from app.core.config import get_settings
from app.services import resource_state
from app.services.resource_guard import (
    LOG_BUDGET_BYTES,
    LOG_MAX_AGE_DAYS,
    plan_log_prune,
)
from app.tasks.celery_app import app

logger = logging.getLogger("kbsite.tasks.resource")

__all__ = ["check_resource_watermarks", "enforce_resource_limits"]


@app.task(name="app.tasks.resource_tasks.check_resource_watermarks")
def check_resource_watermarks() -> dict[str, Any]:
    """Measure, publish, and act on the J7 watermarks.

    Returns:
        dict[str, Any]: the measured numbers and the actions taken. Returned
        (not just logged) so the beat run is inspectable and the verification
        script can assert on real effects.
    """
    cfg = get_settings()
    root = getattr(cfg, "storage_local_root", None) or "."
    snapshot = resource_state.measure(disk_path=root)
    resource_state.publish(snapshot)

    taken: list[str] = []
    disk = snapshot.disk
    memory = snapshot.memory

    if disk.warn:
        logger.warning(
            "disk_watermark used_percent=%.1f actions=%s",
            (disk.used_fraction or 0) * 100,
            ",".join(disk.actions),
        )
    if memory.warn:
        logger.warning(
            "memory_watermark available_mb=%s actions=%s",
            memory.available_mb,
            ",".join(memory.actions),
        )

    if "purge_logs" in disk.actions:
        taken.append("purge_logs")
        _purge_logs(cfg)
    if "trigger_cleanup" in disk.actions:
        taken.append("trigger_cleanup")
        try:
            from app.tasks.maintenance_tasks import cleanup_import_temp

            cleanup_import_temp.delay()
        except Exception:
            logger.warning("cleanup_dispatch_failed", exc_info=True)

    if memory.degrade:
        # No action needed beyond publishing: the gateway reads the cap from
        # resource_state on its next admission, and the usage sink checks the
        # same snapshot. Publishing IS the enforcement.
        taken.append("degrade_published")
        logger.error(
            "memory_degrade available_mb=%s ai_cap=%s usage_writes=paused",
            memory.available_mb,
            memory.ai_concurrency_cap,
        )

    return {
        "disk_used_percent": round((disk.used_fraction or 0) * 100, 1),
        "disk_measured": disk.measured,
        "disk_actions": list(disk.actions),
        "memory_available_mb": memory.available_mb,
        "memory_measured": memory.measured,
        "memory_actions": list(memory.actions),
        "ai_concurrency_cap": memory.ai_concurrency_cap,
        "taken": taken,
    }


def _purge_logs(cfg: Any) -> None:
    """Delete old / over-budget log files.

    Args:
        cfg: settings, for the log directory.
    """
    import time
    from pathlib import Path

    log_dir = Path(getattr(cfg, "log_dir", None) or "/app/logs")
    if not log_dir.is_dir():
        return

    entries: list[tuple[str, int, int]] = []
    active: set[str] = set()
    for path in log_dir.iterdir():
        if not path.is_file():
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        entries.append((path.name, stat.st_size, int(stat.st_mtime // 86400)))
        if path.suffix == ".log":
            active.add(path.name)

    plan = plan_log_prune(
        entries,
        budget_bytes=LOG_BUDGET_BYTES,
        max_age_days=LOG_MAX_AGE_DAYS,
        now_day=int(time.time() // 86400),
        active=active,
    )
    for name, _size in plan.delete:
        try:
            (log_dir / name).unlink()
        except OSError:
            continue
    if plan.delete:
        logger.info(
            "logs_purged count=%d remaining_bytes=%d",
            len(plan.delete),
            plan.remaining_bytes,
        )
    if plan.over_budget:
        logger.error("logs_over_budget remaining_bytes=%d", plan.remaining_bytes)


@app.task(name="app.tasks.resource_tasks.enforce_resource_limits")
def enforce_resource_limits() -> dict[str, Any]:
    """Alias kept for the beat entry name; delegates to the watermark check.

    Returns:
        dict[str, Any]: same payload as :func:`check_resource_watermarks`.
    """
    return check_resource_watermarks()
