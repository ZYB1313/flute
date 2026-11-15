"""Live resource state shared by the guard task and the AI gateway (J7).

The problem this solves
-----------------------
J7's degrade must change two things that live in different places: the AI
concurrency ceiling (in the gateway's hot path) and whether usage counters are
written (in the metrics recorder). Neither can poll ``/proc/meminfo`` on every
request — that is a syscall per token on a box that is already short of memory.

So a periodic task measures once and publishes the result here; the hot path
reads a cached value. The cache has a **staleness bound**: if the guard task
dies, the state expires and the gateway falls back to "no override" rather than
staying capped at 2 forever.

Why fail-open on staleness
--------------------------
The alternative (fail-closed, stay degraded) would mean a crashed maintenance
worker permanently throttles AI to 2 concurrent requests, and nobody notices
because the system looks like it is "protecting itself". A stale reading is not
evidence of low memory. The guard task's own alerting covers the "worker died"
case; this module refuses to invent a memory emergency from missing data.

Process-local, not Redis
------------------------
Deliberately in-process: the box runs a single uvicorn worker (J-group premise),
and putting this in Redis would make the degrade depend on the very component
whose failure A12 already handles. Two independent degrade paths that do not
share a failure mode.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from app.services.resource_guard import (
    DiskState,
    MemoryState,
    evaluate_disk,
    evaluate_memory,
)

__all__ = [
    "STALE_AFTER_SECONDS",
    "ResourceSnapshot",
    "current_state",
    "measure",
    "publish",
    "read_disk_fraction",
    "read_memory_mb",
]

#: A snapshot older than this is ignored. The guard task runs every 60s, so
#: 5 minutes means "five consecutive misses" — comfortably beyond a slow tick,
#: short enough that a dead worker does not throttle the site for long.
STALE_AFTER_SECONDS = 300.0


@dataclass(frozen=True, slots=True)
class ResourceSnapshot:
    """One measurement of disk and memory, with its timestamp.

    Attributes:
        disk: evaluated disk state.
        memory: evaluated memory state.
        taken_at: monotonic timestamp of the measurement.
    """

    disk: DiskState
    memory: MemoryState
    taken_at: float


_latest: ResourceSnapshot | None = None


def read_memory_mb() -> int | None:
    """Read available memory from procfs.

    Returns:
        int | None: available MB, or None where procfs is absent (non-Linux).
        Reported honestly rather than guessed — a fabricated number here would
        either mask a real emergency or invent one.
    """
    path = Path("/proc/meminfo")
    if not path.is_file():
        return None
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            key, _, rest = line.partition(":")
            if key.strip() in ("MemAvailable", "MemFree"):
                parts = rest.split()
                if parts:
                    return int(parts[0]) // 1024
    except (OSError, ValueError):
        return None
    return None


def read_disk_fraction(path: str | Path) -> float | None:
    """Read used fraction of the filesystem holding ``path``.

    Args:
        path: any path on the target filesystem.

    Returns:
        float | None: used / total in [0, 1], or None when it cannot be read.
    """
    import shutil

    try:
        usage = shutil.disk_usage(str(path))
    except OSError:
        return None
    if not usage.total:
        return None
    return usage.used / usage.total


def measure(*, disk_path: str | Path) -> ResourceSnapshot:
    """Take a fresh measurement.

    Args:
        disk_path: the data root whose filesystem should be measured.

    Returns:
        ResourceSnapshot: evaluated state plus timestamp.
    """
    return ResourceSnapshot(
        disk=evaluate_disk(used_fraction=read_disk_fraction(disk_path)),
        memory=evaluate_memory(available_mb=read_memory_mb()),
        taken_at=time.monotonic(),
    )


def publish(snapshot: ResourceSnapshot) -> None:
    """Make a measurement visible to the hot path.

    Args:
        snapshot: the measurement to publish.
    """
    global _latest
    _latest = snapshot


def current_state() -> ResourceSnapshot | None:
    """Return the latest fresh measurement, or None.

    Returns:
        ResourceSnapshot | None: None when nothing was published yet or the
        last reading is stale. See the module docstring for why staleness
        fails open.
    """
    if _latest is None:
        return None
    if time.monotonic() - _latest.taken_at > STALE_AFTER_SECONDS:
        return None
    return _latest
