"""Generate the shared test vectors for the PBL simulation models (v3.9.0).

服务器上的 Python 模型是裁决，浏览器里的 TypeScript 模型是预览；两边必须算出同样的
数。本脚本用 Python 模型跑一批输入，写成 JSON，前端 vitest 读它核对 TS 实现，后端
pytest 读它确认文件没过期。**改了任何一个模型的公式，都要重跑本脚本。**

输入来源：每个模型的默认值、内置内容包里每个互动实验的起始与参考参数、再加一批
固定种子的随机点（覆盖边界附近）。

用法（仓库根目录）::

    PYTHONPATH=backend backend/.venv/Scripts/python.exe scripts/gen_sim_vectors.py
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.pbl import admin_ops  # noqa: E402
from app.services.pbl.schema import validate_micro  # noqa: E402
from app.services.pbl.sim import MODELS, values_for  # noqa: E402

OUT = ROOT / "frontend" / "src" / "sim" / "__fixtures__" / "sim_vectors.json"
RANDOM_PER_MODEL = 12


def cases() -> list[dict[str, Any]]:
    """Every (model, values) pair worth checking, in a stable order."""
    out: list[dict[str, Any]] = []
    for model in MODELS.values():
        out.append({"model": model.id, "values": model.defaults(), "why": "defaults"})
    for name in admin_ops.BUNDLED_PACKS:
        for raw in admin_ops.bundled_pack(name)["micros"]:
            draft, _report = validate_micro(raw)
            if draft is None:
                continue
            for step in draft.content["steps"]:
                if step["kind"] != "sim":
                    continue
                model = MODELS[step["model"]]
                where = f"{raw['code']}/{step['id']}"
                out.append(
                    {"model": model.id, "values": values_for(model, step), "why": f"{where} start"}
                )
                out.append(
                    {
                        "model": model.id,
                        "values": values_for(model, step, step["reference"]),
                        "why": f"{where} reference",
                    }
                )
    rng = random.Random(390)  # noqa: S311 -- reproducible test inputs, not security
    for model in MODELS.values():
        for index in range(RANDOM_PER_MODEL):
            values = model.defaults()
            for spec in model.inputs:
                if spec.id in ("seed", "duration", "shots"):
                    continue
                values[spec.id] = round(rng.uniform(spec.low, spec.high), 4)
            if model.id == "armor_ranging" and values["bottom_px"] < values["top_px"]:
                values["top_px"], values["bottom_px"] = values["bottom_px"], values["top_px"]
            out.append({"model": model.id, "values": values, "why": f"random {index}"})
    return out


def build() -> list[dict[str, Any]]:
    """Cases with the Python model's metrics attached."""
    return [{**case, "metrics": MODELS[case["model"]].run(case["values"])} for case in cases()]


def main() -> None:
    """Write the vectors file."""
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(build(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {len(build())} vectors -> {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
