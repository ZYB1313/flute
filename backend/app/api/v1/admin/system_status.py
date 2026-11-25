"""System status console (I18): numbers only, no charts, no threshold editors.

I18 is unusually explicit about what this page is NOT: no trend charts, no
threshold input boxes. Every tunable stays in environment variables or the
config table (A13 / J7), because an operator editing a watermark at 3am is how a
2GB box ends up OOM-killed. This module therefore exposes **read-only** numbers
and the actions the watermarks have already triggered.

Where the numbers come from
---------------------------
* disk: ``shutil.disk_usage`` on the data root -- no psutil dependency, which
  matters on a 2GB box where every extra package is resident memory.
* memory: ``/proc/meminfo`` on Linux (the production target). On a non-Linux dev
  box the fields are reported as None rather than fabricated, and the UI shows
  "未采集" -- inventing a number here would be worse than admitting the gap.
* AI counters: the gateway's own in-process admission state, which already
  tracks the breaker, the queue and the effective valve.
* alerts: the gateway's own ring buffer, read straight from the singleton so
  this page cannot disagree with the gateway about whether an alert fired.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from sqlalchemy import func, select

from app.api.deps import CurrentAdmin
from app.core.config import get_settings
from app.core.deps import DbSession
from app.models.ai_channel import ChannelUsage, ModelChannel
from app.schemas.common import ok

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.admin.system")

router = APIRouter(prefix="/system", tags=["admin-system"])

#: J7 disk watermarks, as fractions. Read-only here by design (I18).
_DISK_WARN = 0.70
_DISK_STOP_BACKUP = 0.80
_DISK_STOP_UPLOAD = 0.90

#: J7 memory watermarks, in MB of AVAILABLE memory.
_MEM_WARN_MB = 300
_MEM_DEGRADE_MB = 150


def _read_memory_mb() -> dict[str, int | None]:
    """Read available memory from ``/proc/meminfo``.

    Returns:
        dict[str, int | None]: ``total_mb`` and ``available_mb``. Both None on a
        platform without procfs -- reported honestly rather than guessed.
    """
    path = Path("/proc/meminfo")
    if not path.is_file():
        return {"total_mb": None, "available_mb": None}
    values: dict[str, int] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            key, _, rest = line.partition(":")
            parts = rest.split()
            if parts:
                values[key.strip()] = int(parts[0])  # kB
    except (OSError, ValueError):
        return {"total_mb": None, "available_mb": None}
    total = values.get("MemTotal")
    available = values.get("MemAvailable", values.get("MemFree"))
    return {
        "total_mb": total // 1024 if total is not None else None,
        "available_mb": available // 1024 if available is not None else None,
    }


@router.get("/status", summary="系统状态（只读纯数字）")
async def system_status(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """Disk, memory, AI counters and alert history (I18).

    Args:
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: the four number groups plus the triggered actions.
    """
    cfg = get_settings()

    # --- disk -------------------------------------------------------------
    root = Path(cfg.storage_root if hasattr(cfg, "storage_root") else ".")
    try:
        usage = shutil.disk_usage(str(root if root.exists() else Path(".")))
        used_fraction = usage.used / usage.total if usage.total else 0.0
        disk = {
            "total_bytes": usage.total,
            "used_bytes": usage.used,
            "free_bytes": usage.free,
            "used_percent": round(used_fraction * 100, 1),
        }
    except OSError:
        used_fraction = 0.0
        disk = {
            "total_bytes": None,
            "used_bytes": None,
            "free_bytes": None,
            "used_percent": None,
        }

    # Each watermark reports whether it is crossed AND what that means, so the
    # page answers "what is the box doing about it" rather than just "80%".
    disk_lines = [
        {
            "threshold_percent": int(_DISK_WARN * 100),
            "triggered": used_fraction >= _DISK_WARN,
            "action": "告警：磁盘占用超过 70%",
        },
        {
            "threshold_percent": int(_DISK_STOP_BACKUP * 100),
            "triggered": used_fraction >= _DISK_STOP_BACKUP,
            "action": "已暂停新增备份并清理日志",
        },
        {
            "threshold_percent": int(_DISK_STOP_UPLOAD * 100),
            "triggered": used_fraction >= _DISK_STOP_UPLOAD,
            "action": "已停止上传并触发清理任务",
        },
    ]

    # --- memory -----------------------------------------------------------
    memory = _read_memory_mb()
    available = memory["available_mb"]
    memory_lines = [
        {
            "threshold_mb": _MEM_WARN_MB,
            "triggered": available is not None and available < _MEM_WARN_MB,
            "action": "告警：可用内存低于 300MB",
        },
        {
            "threshold_mb": _MEM_DEGRADE_MB,
            "triggered": available is not None and available < _MEM_DEGRADE_MB,
            "action": "已降级：暂停用量统计写入，AI 并发上限临时降到 2",
        },
    ]

    # --- AI counters ------------------------------------------------------
    # Read the gateway's live admission state. Imported lazily: the gateway
    # singleton is built during app startup, and importing it at module scope
    # would create a cycle with the router assembly.
    ai: dict[str, Any] = {
        "global_valve": None,
        "in_flight": None,
        "queue_length": None,
        "degraded": None,
        "breaker_open_count": None,
        "alerts": [],
    }
    try:
        from app.api.v1.ai import get_gateway

        gateway = get_gateway()
        admission = getattr(gateway, "admission", None)
        if admission is not None:
            snapshot = admission.status_snapshot() if hasattr(admission, "status_snapshot") else {}
            ai.update(
                {
                    "global_valve": snapshot.get("global_valve"),
                    "in_flight": snapshot.get("in_flight"),
                    "queue_length": snapshot.get("queue_length"),
                    "degraded": snapshot.get("degraded"),
                    "breaker_open_count": snapshot.get("breaker_open_count"),
                    "alerts": snapshot.get("alerts", []),
                }
            )
    except Exception:
        # Not silent: an operator looking at "未采集" needs a trail explaining
        # why. The page still renders every other number, which is the point --
        # a gateway that has not been built yet must not blank the disk report.
        logger.warning("系统状态页未能读取网关计数，AI 部分显示为未采集", exc_info=True)

    # --- usage aggregates (from the DB, not the process) -------------------
    totals = (
        await session.execute(
            select(
                func.coalesce(func.sum(ChannelUsage.requests_ok), 0),
                func.coalesce(func.sum(ChannelUsage.requests_429), 0),
                func.coalesce(func.sum(ChannelUsage.requests_fail), 0),
                func.coalesce(func.sum(ChannelUsage.requests_queued), 0),
                func.max(ChannelUsage.p95_first_token_ms),
            )
        )
    ).one()
    ok_count = int(totals[0] or 0)
    rate_limited = int(totals[1] or 0)
    failed = int(totals[2] or 0)
    queued = int(totals[3] or 0)
    p95 = totals[4]
    attempted = ok_count + rate_limited + failed
    enabled_channels = int(
        (
            await session.execute(
                select(func.count()).select_from(ModelChannel).where(ModelChannel.enabled.is_(True))
            )
        ).scalar_one()
    )

    return ok(
        {
            "disk": {**disk, "watermarks": disk_lines},
            "memory": {**memory, "watermarks": memory_lines},
            "ai": {
                **ai,
                "enabled_channels": enabled_channels,
                "requests_ok": ok_count,
                "requests_429": rate_limited,
                "requests_fail": failed,
                "requests_queued": queued,
                "rate_429_percent": round(rate_limited / attempted * 100, 2) if attempted else 0.0,
                "p95_first_token_ms": p95,
            },
        }
    )
