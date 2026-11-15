"""Disk / memory watermarks and retention pruning (J3 / J4 / J7).

Why this is a pure-function module
----------------------------------
The previous stage's watermark implementation returned *prose* — the string
"已暂停新增备份并清理日志" — with no code anywhere that actually paused anything.
A page that says "已降级" while the system keeps writing is worse than no page at
all, because an operator trusts it.

So the split here is deliberate:

* this module **decides** (pure, no I/O, exhaustively testable at the boundaries);
* :mod:`app.tasks.resource_tasks` **acts** on the returned action names;
* ``scripts/verify_j_gates.py`` **proves** it happened on a real box.

Decisions return machine-readable action tuples, never sentences. A caller can
dispatch on them; a string would have to be parsed, which is how the previous
implementation ended up doing nothing.

Two different boundary conventions, on purpose
----------------------------------------------
J7 says disk lines trigger at 70/80/90 **percent used**, and memory lines trigger
when available is **less than** 300/150 MB. Those are not the same comparison:
disk is ``>=``, memory is ``<``. Unifying them would silently move a threshold —
at exactly 80% used the disk must already stop backups, while at exactly 150MB
available memory must NOT yet degrade.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

__all__ = [
    "BACKUP_BUDGET_BYTES",
    "BACKUP_KEEP",
    "DEGRADED_AI_CONCURRENCY",
    "DISK_STOP_BACKUP",
    "DISK_STOP_UPLOAD",
    "DISK_WARN",
    "LOG_BUDGET_BYTES",
    "LOG_MAX_AGE_DAYS",
    "MEM_DEGRADE_MB",
    "MEM_WARN_MB",
    "BackupPrunePlan",
    "DiskState",
    "MemoryState",
    "PrunePlan",
    "evaluate_disk",
    "evaluate_memory",
    "plan_backup_prune",
    "plan_log_prune",
]

# --- J7 thresholds ---------------------------------------------------------

DISK_WARN: Final[float] = 0.70
DISK_STOP_BACKUP: Final[float] = 0.80
DISK_STOP_UPLOAD: Final[float] = 0.90

MEM_WARN_MB: Final[int] = 300
MEM_DEGRADE_MB: Final[int] = 150

#: J7: on degrade the AI concurrency ceiling drops to exactly 2. Not "halved" —
#: halving a 64-slot budget still leaves 32, which does not fit in 150MB.
DEGRADED_AI_CONCURRENCY: Final[int] = 2

# --- J3 / J4 retention -----------------------------------------------------

LOG_MAX_AGE_DAYS: Final[int] = 14
LOG_BUDGET_BYTES: Final[int] = 3 * 1024**3

BACKUP_KEEP: Final[int] = 3
BACKUP_BUDGET_BYTES: Final[int] = 5 * 1024**3


@dataclass(frozen=True, slots=True)
class DiskState:
    """Result of evaluating disk usage against the three lines.

    Attributes:
        used_fraction: measured usage in [0, 1], or None when unmeasurable.
        measured: whether a real reading was obtained.
        warn / stop_backup / stop_upload: which lines are crossed.
        actions: machine-readable things the caller must do.
    """

    used_fraction: float | None
    measured: bool
    warn: bool
    stop_backup: bool
    stop_upload: bool
    actions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MemoryState:
    """Result of evaluating available memory against the two lines.

    Attributes:
        available_mb: measured available memory, or None when unmeasurable.
        measured: whether a real reading was obtained.
        warn / degrade: which lines are crossed.
        actions: machine-readable things the caller must do.
        ai_concurrency_cap: the ceiling to enforce, or None for "no override".
    """

    available_mb: int | None
    measured: bool
    warn: bool
    degrade: bool
    actions: tuple[str, ...]
    ai_concurrency_cap: int | None


def evaluate_disk(*, used_fraction: float | None) -> DiskState:
    """Evaluate disk usage against J7's three lines.

    Args:
        used_fraction: used / total in [0, 1]; None when it could not be read.

    Returns:
        DiskState: crossed lines plus the actions to take. An unmeasurable
        reading yields no actions and ``measured=False`` — neither pretending
        the disk is healthy nor panicking over a missing number.
    """
    if used_fraction is None:
        return DiskState(None, False, False, False, False, ())

    warn = used_fraction >= DISK_WARN
    stop_backup = used_fraction >= DISK_STOP_BACKUP
    stop_upload = used_fraction >= DISK_STOP_UPLOAD

    actions: list[str] = []
    if warn:
        actions.append("alert")
    if stop_backup:
        actions.extend(["pause_backup", "purge_logs"])
    if stop_upload:
        actions.extend(["stop_upload", "trigger_cleanup"])

    return DiskState(used_fraction, True, warn, stop_backup, stop_upload, tuple(actions))


def evaluate_memory(*, available_mb: int | None) -> MemoryState:
    """Evaluate available memory against J7's two lines.

    Args:
        available_mb: available memory in MB; None when it could not be read.

    Returns:
        MemoryState: crossed lines, actions, and the AI ceiling to enforce.
        Unmeasurable yields no degrade — otherwise every non-Linux dev box
        would be permanently stuck at 2 concurrent AI requests.
    """
    if available_mb is None:
        return MemoryState(None, False, False, False, (), None)

    warn = available_mb < MEM_WARN_MB
    degrade = available_mb < MEM_DEGRADE_MB

    actions: list[str] = []
    if warn:
        actions.append("alert")
    if degrade:
        actions.extend(["pause_usage_writes", "cap_ai_concurrency"])

    return MemoryState(
        available_mb,
        True,
        warn,
        degrade,
        tuple(actions),
        DEGRADED_AI_CONCURRENCY if degrade else None,
    )


# --- pruning ---------------------------------------------------------------

#: A file entry: (name, size in bytes, age key). The age key is an ordinal day
#: number so the maths stays integer and testable without freezing a clock.
FileEntry = tuple[str, int, int]


@dataclass(frozen=True, slots=True)
class PrunePlan:
    """What to delete to satisfy an age + size budget.

    Attributes:
        delete: entries to remove, oldest first.
        remaining_bytes: total size after the deletions.
        over_budget: still over budget after deleting everything deletable.
            Reported honestly so the caller can alert instead of claiming success.
    """

    delete: list[tuple[str, int]]
    remaining_bytes: int
    over_budget: bool


@dataclass(frozen=True, slots=True)
class BackupPrunePlan:
    """What to delete to satisfy a count + size budget.

    Attributes:
        delete: entries to remove, oldest first.
        keep: entries retained, newest first.
        remaining_bytes: total size of ``keep``.
        over_budget: still over budget with only the newest backup left.
    """

    delete: list[tuple[str, int]]
    keep: list[tuple[str, int]]
    remaining_bytes: int
    over_budget: bool


def plan_log_prune(
    files: Sequence[FileEntry],
    *,
    budget_bytes: int = LOG_BUDGET_BYTES,
    max_age_days: int = LOG_MAX_AGE_DAYS,
    now_day: int,
    active: set[str] | None = None,
) -> PrunePlan:
    """Plan log deletions to satisfy J3's 14-day age AND 3GB total cap.

    Both conditions apply independently: a file can be young enough to keep but
    still be deleted because the total is over budget, and an old file is deleted
    even when there is plenty of room.

    The **active** file (the one a process still holds open) is never deleted.
    Unlinking an open log does not free the space — the inode lives until the
    handle closes — and it silently loses every subsequent line. When the active
    file alone exceeds the budget, the plan reports ``over_budget`` rather than
    pretending the cap was met.

    Args:
        files: (name, bytes, day) entries.
        budget_bytes: total size cap.
        max_age_days: maximum age in days.
        now_day: today's ordinal day number.
        active: names that must not be deleted.

    Returns:
        PrunePlan: deletions oldest-first, remaining size, and whether the cap
        is still exceeded.
    """
    protected = active or set()
    ordered = sorted(files, key=lambda entry: entry[2])  # oldest first

    delete: list[tuple[str, int]] = []
    survivors: list[FileEntry] = []

    # Pass 1: age. Unconditional, regardless of the size budget.
    for name, size, day in ordered:
        if name in protected:
            survivors.append((name, size, day))
            continue
        if now_day - day > max_age_days:
            delete.append((name, size))
        else:
            survivors.append((name, size, day))

    # Pass 2: size. Keep deleting the oldest until under the cap.
    total = sum(size for _, size, _ in survivors)
    for name, size, _day in survivors:
        if total <= budget_bytes:
            break
        if name in protected:
            continue
        delete.append((name, size))
        total -= size

    return PrunePlan(delete=delete, remaining_bytes=total, over_budget=total > budget_bytes)


def plan_backup_prune(
    files: Sequence[FileEntry],
    *,
    keep: int = BACKUP_KEEP,
    budget_bytes: int = BACKUP_BUDGET_BYTES,
) -> BackupPrunePlan:
    """Plan backup deletions to satisfy J4's 3-copy AND 5GB quota.

    The quota wins over the count: three 3GB dumps must be cut down to one,
    because J4 says a full backup directory must never squeeze the data disk.

    But **the newest backup is never deleted**. Zero backups is not a valid
    outcome of a retention policy — it is data loss. When even one copy exceeds
    the quota the plan reports ``over_budget`` so the caller alerts, which is
    exactly J4's "宁可告警也不许挤爆数据盘".

    Args:
        files: (name, bytes, ordinal) entries; larger ordinal = newer.
        keep: maximum copies to retain.
        budget_bytes: total size quota.

    Returns:
        BackupPrunePlan: deletions, retained copies, size, and budget status.
    """
    newest_first = sorted(files, key=lambda entry: entry[2], reverse=True)
    if not newest_first:
        return BackupPrunePlan(delete=[], keep=[], remaining_bytes=0, over_budget=False)

    retained = newest_first[: max(1, keep)]
    delete = [(name, size) for name, size, _ in newest_first[max(1, keep) :]]

    total = sum(size for _, size, _ in retained)
    # Quota pass: drop the oldest retained copy while over budget, but stop at one.
    while total > budget_bytes and len(retained) > 1:
        name, size, _ = retained.pop()  # oldest of the retained set
        delete.append((name, size))
        total -= size

    delete.sort(key=lambda pair: pair[0])
    return BackupPrunePlan(
        delete=delete,
        keep=[(name, size) for name, size, _ in retained],
        remaining_bytes=total,
        over_budget=total > budget_bytes,
    )
