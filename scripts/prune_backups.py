"""Enforce J4's backup retention: newest 3 copies AND a 5GB quota.

Delegates the decision to ``resource_guard.plan_backup_prune`` — the same
function the unit tests exercise — so the rule is not re-implemented in shell
where it cannot be tested.

Two guarantees a `find -mtime +N -delete` cannot give:

* the newest backup is NEVER deleted (zero backups is data loss);
* the quota wins over the count, because J4 says a full backup directory must
  never squeeze the data disk.

Usage::

    python scripts/prune_backups.py --dir /data/backup --keep 3 --quota-gb 5
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.services.resource_guard import (  # noqa: E402
    BACKUP_BUDGET_BYTES,
    BACKUP_KEEP,
    plan_backup_prune,
)

#: Only our own dumps are candidates. Attachment tarballs are pruned alongside
#: their dump by matching the same timestamp, handled below.
_DUMP_GLOB = "kbsite-db-*.dump"
_LEGACY_GLOB = "kbsite-db-*.sql.gz"


def main() -> int:
    """Prune and report.

    Returns:
        int: 0 on success (including "still over quota", which is reported).
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", required=True)
    parser.add_argument("--keep", type=int, default=BACKUP_KEEP)
    parser.add_argument("--quota-gb", type=float, default=BACKUP_BUDGET_BYTES / 1024**3)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    directory = Path(args.dir)
    if not directory.is_dir():
        print(f"SKIP 目录不存在：{directory}")
        return 0

    files = sorted(directory.glob(_DUMP_GLOB)) + sorted(directory.glob(_LEGACY_GLOB))
    entries: list[tuple[str, int, int]] = []
    for path in files:
        try:
            stat = path.stat()
        except OSError:
            continue
        entries.append((path.name, stat.st_size, int(stat.st_mtime)))

    plan = plan_backup_prune(
        entries, keep=args.keep, budget_bytes=int(args.quota_gb * 1024**3)
    )

    for name, size in plan.delete:
        target = directory / name
        if args.dry_run:
            print(f"WOULD_DELETE {name} ({size / 1024**2:.1f} MB)")
        else:
            try:
                target.unlink()
                print(f"DELETED {name} ({size / 1024**2:.1f} MB)")
            except OSError:
                continue
        # Drop the matching attachment archive too, so a pruned dump does not
        # leave an orphan tarball consuming the same quota.
        stamp = name.removeprefix("kbsite-db-").split(".")[0]
        companion = directory / f"kbsite-files-{stamp}.tar.gz"
        if companion.exists() and not args.dry_run:
            try:
                companion.unlink()
                print(f"DELETED {companion.name}")
            except OSError:
                pass

    print(
        f"BACKUP_TOTAL kept={len(plan.keep)} "
        f"remaining_mb={plan.remaining_bytes / 1024**2:.1f} "
        f"quota_mb={args.quota_gb * 1024:.0f}"
    )
    if plan.over_budget:
        print("OVER_QUOTA 最新一份即超配额，需要检查数据库体积或提高配额")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())