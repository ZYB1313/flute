"""One-off self-check for the feynman transcription table (D2 / D4 red lines).

Not a deliverable and not part of the test suite: it verifies the table's own
arithmetic and, more importantly, that no D4-protected rule landed in the
「被删除」column. D4 states those rules must never be deleted, so this is the
assertion that would catch a transcription mistake before the user reads it.

Run from the repo root:  python scripts/_check_feynman_table.py
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from pathlib import Path

TABLE = Path(__file__).resolve().parent.parent / "docs" / "转写对照表_费曼讲解.md"

#: D4 protected rules -> the table rows that carry them.
PROTECTED: dict[str, list[str]] = {
    "角色反转": ["F04", "F10", "F16", "F41"],
    "一次一题": ["F11", "F31", "F41", "F42"],
    "四档判定": ["F14", "F46", "F47"],
    "讲解四步": ["F16", "F48"],
    "零提示铁律": ["F25", "F36", "F37", "F42"],
    "题型配比": ["F33", "F34"],
    "收尾清单": ["F54", "F55", "F56", "F57"],
}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    text = TABLE.read_text(encoding="utf-8")
    rows = re.findall(r"^\| (F\d\d) \| (.*?) \| (【[^|]*) \|", text, re.M)
    verdict = {rid: dest for rid, _clause, dest in rows}

    failures: list[str] = []

    ids = [r[0] for r in rows]
    expected = [f"F{i:02d}" for i in range(1, len(ids) + 1)]
    if ids != expected:
        failures.append(f"编号不连续或有缺号：{len(ids)} 行")
    print(f"条款总数: {len(rows)}")

    def kind(dest: str) -> str:
        tags = re.findall(r"【(保留|改写|删除|冲突)", dest)
        return "+".join(dict.fromkeys(tags))

    counts = Counter(kind(r[2]) for r in rows)
    for label, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        print(f"  {label}: {n}")
    if sum(counts.values()) != len(rows):
        failures.append("归宿分布合计与条款数不符")

    print("\nD4 保护项核对:")
    for name, row_ids in PROTECTED.items():
        marks = []
        for rid in row_ids:
            dest = verdict.get(rid)
            if dest is None:
                failures.append(f"{name}: 条款 {rid} 在表中不存在")
                marks.append(f"{rid}=缺失")
                continue
            if dest.startswith("【删除】"):
                failures.append(f"{name}: 条款 {rid} 落入【删除】列（违反 D4）")
            marks.append(f"{rid}={kind(dest)}")
        print(f"  {name}: {', '.join(marks)}")

    print()
    if failures:
        for item in failures:
            print(f"FAIL  {item}")
        return 1
    print("PASS  编号连续、统计自洽、D4 保护项无一落入删除列")
    return 0


if __name__ == "__main__":
    sys.exit(main())
