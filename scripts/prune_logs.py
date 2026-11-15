"""Enforce J3's 3GB total log cap (the part logrotate cannot express).

logrotate's `rotate 14` bounds the COUNT of kept files, not their total size.
Fourteen 1GB days is 14GB — three times the J10 log budget. `size`/`maxsize`
only decide when to rotate a single file; neither looks at the directory total.

So this script does the byte accounting, using the SAME decision function the
app uses (`resource_guard.plan_log_prune`), which means the behaviour is unit
tested rather than living only in a shell one-liner.

Two rules it enforces that a naive `find -mtime +14 -delete` does not:

* the total-size cap, deleting oldest-first until under budget;
* never unlinking the ACTIVE log — the writing process holds that inode, so
  deleting it frees nothing and silently loses every subsequent line.

Usage::

    python scripts/prune_logs.py --dir /data/kbsite/logs
    python scripts/prune_logs.py --dir /data/kbsite/logs --dry-run

Exit code is 0 even when still over budget (the active file alone can exceed
it); that case is printed as OVER_BUDGET so the caller can alert. A non-zero
exit is reserved for "could not read the directory at all".
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.services.resource_guard import (  # noqa: E402
    LOG_BUDGET_BYTES,
    LOG_MAX_AGE_DAYS,
    plan_log_prune,
)


def collect(directory: Path) -> tuple[list[tuple[str, int, int]], set[str]]:
    """List log files with size and age, and identify the active ones.

    Args:
        directory: the log directory.

    Returns:
        tuple: (entries, active names). Entries are (name, bytes, ordinal day).
        A file is "active" when it has no rotation suffix — i.e. it is the one
        currently being written (``app.log`` rather than ``app.log-2026-11-14.gz``).
    """
    entries: list[tuple[str, int, int]] = []
    active: set[str] = set()
    for path in directory.iterdir():
        if not path.is_file():
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        day = int(stat.st_mtime // 86400)
        entries.append((path.name, stat.st_size, day))
        # Rotated files carry a date suffix or a compression extension.
        if not (path.name.endswith(".gz") or "-" in path.name.rsplit(".", 1)[-1]):
            if path.suffix == ".log":
                active.add(path.name)
    return entries, active


def main() -> int:
    """Run the prune and report what happened.

    Returns:
        int: 0 on success (including "still over budget", which is reported),
        1 when the directory could not be read.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", required=True, help="日志目录")
    parser.add_argument("--budget-gb", type=float, default=LOG_BUDGET_BYTES / 1024**3)
    parser.add_argument("--max-age-days", type=int, default=LOG_MAX_AGE_DAYS)
    parser.add_argument("--dry-run", action="store_true", help="只打印不删除")
    args = parser.parse_args()

    directory = Path(args.dir)
    if not directory.is_dir():
        print(f"SKIP 目录不存在：{directory}")
        return 0

    try:
        entries, active = collect(directory)
    except OSError as exc:
        print(f"FAIL 无法读取目录（{exc.__class__.__name__}）")
        return 1

    plan = plan_log_prune(
        entries,
        budget_bytes=int(args.budget_gb * 1024**3),
        max_age_days=args.max_age_days,
        now_day=int(time.time() // 86400),
        active=active,
    )

    freed = 0
    for name, size in plan.delete:
        target = directory / name
        if args.dry_run:
            print(f"WOULD_DELETE {name} ({size / 1024**2:.1f} MB)")
            freed += size
            continue
        try:
            target.unlink()
        except OSError:
            # A file that vanished between listing and deleting is fine.
            continue
        freed += size
        print(f"DELETED {name} ({size / 1024**2:.1f} MB)")

    print(
        f"LOG_TOTAL remaining_mb={plan.remaining_bytes / 1024**2:.1f} "
        f"freed_mb={freed / 1024**2:.1f} "
        f"budget_mb={args.budget_gb * 1024:.0f} "
        f"files={len(entries)}"
    )
    if plan.over_budget:
        # Honest reporting: the active file alone can exceed the cap, and
        # deleting it would lose data without freeing space. Alert instead.
        print("OVER_BUDGET 活动日志单份即超上限，需要调小单文件轮转阈值")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())