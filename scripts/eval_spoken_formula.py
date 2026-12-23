"""电脑端口述公式识别率评测（V3.5.0）。

用法（仓库根目录）::

    backend/.venv/Scripts/python.exe scripts/eval_spoken_formula.py          # 只列开发题失败
    backend/.venv/Scripts/python.exe scripts/eval_spoken_formula.py --all    # 连盲测题一起列
    backend/.venv/Scripts/python.exe scripts/eval_spoken_formula.py --fresh  # 第二批换说法的复测题

首选命中=第一候选正确；候选命中=任一候选正确。判对口径：规范化后逐字相同，
或符号判定等价且大型运算符（积分/极限/求和…）个数一致——后者避免「值相等但没写出来」。
"""

from __future__ import annotations

import io
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.services.solve import symbolic_worker  # noqa: E402

BIG = ("\\int", "\\lim", "\\sum", "\\sqrt", "\\log", "\\frac", "'", "\\partial", "|")


def cases() -> list[tuple[str, str]]:
    name = "spoken_calculus_v350"
    if "--fresh" in sys.argv:
        name = "spoken_calculus_fresh_v350"
    if "--final" in sys.argv:
        name = "spoken_calculus_final_v350"
    path = ROOT / f"backend/tests/fixtures/{name}.txt"
    rows = [r for r in path.read_text(encoding="utf-8").splitlines() if " => " in r and not r.startswith("#")]
    return [tuple(r.split(" => ", 1)) for r in rows]  # type: ignore[misc]


def norm(tex: str) -> str:
    tex = re.sub(r"\\(?:left|right|,|;|!|quad|mathrm|cdot)(?![a-zA-Z])", "", tex)
    tex = tex.replace("\\leqslant", "\\leq").replace("^{\\prime}", "'").replace("\\dfrac", "\\frac")
    tex = re.sub(r"\{d\}", "d", re.sub(r"\s+", "", tex))
    return re.sub(r"\{([^{}])\}", r"\1", re.sub(r"\{([^{}])\}", r"\1", tex))


def judge(a: str, b: str) -> bool:
    old = sys.stdin, sys.stdout
    sys.stdin, sys.stdout = io.StringIO(json.dumps({"left": a, "right": b})), io.StringIO()
    try:
        symbolic_worker.main()
        return json.loads(sys.stdout.getvalue())["verdict"] == "correct"
    finally:
        sys.stdin, sys.stdout = old


def same(got: str, want: str) -> bool:
    if norm(got) == norm(want):
        return True
    if any(norm(got).count(t) != norm(want).count(t) for t in BIG):
        return False
    # 等式两边对调、移项都不算「照着写」，所以关系式要求两侧各自等价。
    left, right = re.split(r"=|<|>|\\leq|\\geq", got), re.split(r"=|<|>|\\leq|\\geq", want)
    return len(left) == len(right) and all(
        norm(x) == norm(y) or (x.strip() and y.strip() and judge(x, y))
        for x, y in zip(left, right, strict=True)
    )


def main() -> None:
    rows = cases()
    out = subprocess.run(
        ["node", str(ROOT / "scripts/spoken_formula_cli.mjs")],
        input=json.dumps([r[0] for r in rows]), capture_output=True, encoding="utf-8", check=True,
    ).stdout
    answers = json.loads(out)
    score = {"开发题": [0, 0, 0], "盲测题": [0, 0, 0]}
    for i, ((said, want), got) in enumerate(zip(rows, answers, strict=True)):
        blind = i % 3 == 2
        rank = next((k for k, tex in enumerate(got) if same(tex, want)), None)
        s = score["盲测题" if blind else "开发题"]
        s[0] += 1
        s[1] += rank == 0
        s[2] += rank is not None
        if rank != 0 and (not blind or "--all" in sys.argv):
            print(f"{'盲' if blind else '  '} {'空' if not got else '次' if rank else '错'} {said}\n      应为 {want}\n      得到 {got[0] if got else ''}")
    for name, (n, first, any_) in score.items():
        print(f"{name} {n} 条：首选命中 {first / n:.1%}，候选命中 {any_ / n:.1%}")


if __name__ == "__main__":
    main()
