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
EXPR_OUT = ROOT / "frontend" / "src" / "sim" / "__fixtures__" / "expr_vectors.json"
RANDOM_PER_MODEL = 12
#: sim_vectors.json 只覆盖 v3.9.0 的包（历史测试按这个口径核对）；之后的包进 expr_vectors.json。
V390_PACKS = ("starter", "robotics")


def cases() -> list[dict[str, Any]]:
    """Every (model, values) pair worth checking, in a stable order."""
    out: list[dict[str, Any]] = []
    for model in MODELS.values():
        out.append({"model": model.id, "values": model.defaults(), "why": "defaults"})
    for name in V390_PACKS:
        for raw in admin_ops.bundled_pack(name)["micros"]:
            draft, _report = validate_micro(raw)
            if draft is None:
                continue
            for step in draft.content["steps"]:
                if step["kind"] != "sim" or step["model"] not in MODELS:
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


# ---------------------------------------------------------------------------
# v4.0.0：表达式语言、公式模型、模型钩子
# ---------------------------------------------------------------------------

HANDWRITTEN = [
    "1+2*3", "2^3^2", "-x^2", "(-x)^2", "x/y", "x/0", "1/(x-x)", "sqrt(-1)", "sqrt(x*x)",
    "log(0)", "log(e)", "exp(800)", "exp(1)", "2*pi*r", "min(x,y,z)", "max(x,-y)",
    "clamp(x,0,1)", "clamp(x,1,0)", "sign(-3)", "sign(0)", "abs(-x)", "sin(pi/2)",
    "cos(0)+tan(0)", "(-8)^(1/3)", "(-2)^3", "0^-1", "0^0", "10^400", "1e308*10",
    "kp*e+ki*ie-kd*w", "e", "pi", "x--y", "+x", "--x", "x**2", "3×4", "6÷3", "（1+2）*3",
    "π*2", "1.5e-3*x", ".5+x", "x+", "2x", "x y", "foo(1)", "sin", "sin(1,2)", "min(1)",
    "a.b", "__import__", "_x", "x=1", "u = kp*e", "((((x))))", "", "   ", "1 +", ")",
    "(1", "1)", "x^", "x,y", "max(1,2,3,4,5,6,7)", "unknown_var+1", "K*(1-exp(-t/tau))",
    "(exp(k*x)-1)/(k*v0)", "g*((exp(k*x)-1)/(k*v0))^2/2",
]


def _random_expr(rng: random.Random, depth: int = 0) -> str:
    if depth > 4 or rng.random() < 0.25:
        return rng.choice(["x", "y", "z", str(round(rng.uniform(-5, 5), 3)), "2", "pi"])
    pick = rng.random()
    if pick < 0.55:
        op = rng.choice(["+", "-", "*", "/", "^"])
        return f"({_random_expr(rng, depth + 1)}){op}({_random_expr(rng, depth + 1)})"
    if pick < 0.7:
        return f"-{_random_expr(rng, depth + 1)}"
    fn = rng.choice(["sin", "cos", "sqrt", "abs", "exp", "log", "sign", "tan"])
    if rng.random() < 0.2:
        return f"{rng.choice(['min', 'max'])}({_random_expr(rng, depth + 1)},{_random_expr(rng, depth + 1)})"
    return f"{fn}({_random_expr(rng, depth + 1)})"


def expr_cases() -> list[dict[str, Any]]:
    """Expressions with their Python value (None = cannot compute or cannot parse)."""
    from app.services.pbl.expr import compile_expr

    rng = random.Random(400)  # noqa: S311 -- reproducible test inputs
    texts = list(HANDWRITTEN)
    texts += [_random_expr(rng) for _ in range(220)]
    texts.append("x" + "+x" * 210)  # 节点过多
    texts.append("(" * 40 + "x" + ")" * 40)  # 嵌套过深
    texts.append("x+" * 160 + "x")  # 过长
    out: list[dict[str, Any]] = []
    for index, text in enumerate(texts):
        env = {
            "x": round(rng.uniform(-3, 3), 3),
            "y": round(rng.uniform(-3, 3), 3),
            "z": round(rng.uniform(0.1, 3), 3),
            "r": 0.5, "kp": 40.0, "e": 2.0, "ki": 5.0, "ie": 0.1, "kd": 1.5, "w": 3.0,
            "K": 2.0, "t": 0.3, "tau": 0.1, "k": 0.02, "v0": 25.0, "g": 9.8,
        }
        compiled, error = compile_expr(text)
        value = compiled(env) if compiled is not None else None
        out.append(
            {"text": text, "env": env, "ok": compiled is not None, "value": value, "error": error,
             "why": f"expr {index}"}
        )
    return out


GIMBAL_LAWS = ["kp*e+ki*ie-kd*w", "kp*e-kd*w", "kp*e", "kp*e/0", "kp*e+kd*w", "clamp(kp*e,-800,800)-kd*w"]
SPIN_LAWS = ["-kp*aim-kff*w_meas", "-kp*aim", "-kp*aim-w_meas"]
PREDICT_AIMS = ["x_est+v_est*lead", "x_est", "x_est+v_est*lead*1.2"]
MECANUM_WHEELS = [
    ["(vx-vy-wz*L)/r", "(vx+vy+wz*L)/r", "(vx+vy-wz*L)/r", "(vx-vy+wz*L)/r"],
    ["vx/r", "vx/r", "vx/r", "vx/r"],
]


def _hook_fns(texts: list[str]) -> dict[str, Any]:
    from app.services.pbl.expr import compile_expr

    fns = [compile_expr(t)[0] for t in texts]

    def call(env: dict[str, float]) -> list[float] | None:
        out = []
        for fn in fns:
            value = fn(env) if fn is not None else None
            if value is None:
                return None
            out.append(value)
        return out

    return call


def hook_cases() -> list[dict[str, Any]]:
    """Registered models run with learner formulas in their hooks."""
    out: list[dict[str, Any]] = []
    plans: list[tuple[str, str, list[list[str]], list[dict[str, float]]]] = [
        ("gimbal_pid", "control_law", [[t] for t in GIMBAL_LAWS],
         [{"kp": 40, "kd": 2}, {"kp": 80, "ki": 30, "kd": 3, "load": 60}, {"kp": 15}]),
        ("spin_top", "control_law", [[t] for t in SPIN_LAWS], [{"kp": 20, "kff": 1.0}, {"kp": 40}]),
        ("predict_shot", "aim", [[t] for t in PREDICT_AIMS],
         [{"alpha": 0.4, "beta": 0.1, "lead_ms": 250}, {"alpha": 0.8, "beta": 0.05, "lead_ms": 100}]),
        ("mecanum", "wheel_speeds", MECANUM_WHEELS,
         [{"cmd_vx": 0.5, "cmd_vy": 0.3, "cmd_wz": 0.4}, {"cmd_vx": 1.0}]),
    ]
    for model_id, hook, laws, overrides in plans:
        model = MODELS[model_id]
        for law in laws:
            for k, extra in enumerate(overrides):
                values = {**model.defaults(), **{key: float(v) for key, v in extra.items()}}
                assert model.run_hooked is not None
                metrics = model.run_hooked(values, {hook: _hook_fns(law)})
                out.append({"model": model_id, "hook": hook, "exprs": law, "values": values,
                            "metrics": metrics, "why": f"hook {model_id} {k}"})
    return out


FORMULA_SPECS: list[dict[str, Any]] = [
    {
        "states": [{"id": "x", "init": "0"}, {"id": "y", "init": "0"},
                   {"id": "vx", "init": "v0*cos(a*pi/180)"}, {"id": "vy", "init": "v0*sin(a*pi/180)"}],
        "params": [{"id": "k", "default": 0.02, "low": 0, "high": 0.2},
                   {"id": "v0", "default": 25, "low": 5, "high": 40},
                   {"id": "a", "default": 3, "low": -10, "high": 30}],
        "derivatives": {"x": "vx", "y": "vy", "vx": "-k*sqrt(vx^2+vy^2)*vx",
                        "vy": "-9.8-k*sqrt(vx^2+vy^2)*vy"},
        "outputs": [{"id": "x", "expr": "x"}, {"id": "y", "expr": "y"}],
        "metrics": [{"id": "x_end", "of": "x", "kind": "final"},
                    {"id": "y_min", "of": "y", "kind": "min"},
                    {"id": "y_max", "of": "y", "kind": "max"},
                    {"id": "t_x6", "of": "x", "kind": "time_to", "level": 6},
                    {"id": "fit", "of": "y", "kind": "rmse_to", "data": [[0.1, 0.1], [0.2, 0.15]]}],
        "dt": 0.001, "duration": 0.4,
    },
    {
        "states": [{"id": "w", "init": "0"}],
        "params": [{"id": "K", "default": 2, "low": 0, "high": 10},
                   {"id": "tau", "default": 0.1, "low": 0.01, "high": 1}],
        "derivatives": {"w": "(K-w)/tau"},
        "outputs": [{"id": "w", "expr": "w"}, {"id": "bad", "expr": "1/(w-w)"}],
        "metrics": [{"id": "w_end", "of": "w", "kind": "final"},
                    {"id": "t63", "of": "w", "kind": "time_to", "level": 1.26}],
        "dt": 0.002, "duration": 1.0,
    },
    {
        "states": [{"id": "w", "init": "0"}],
        "params": [{"id": "K", "default": 2, "low": 0, "high": 10},
                   {"id": "tau", "default": 0.1, "low": 0.01, "high": 1}],
        "derivatives": {"w": "(K-w)/tau"},
        "outputs": [{"id": "w", "expr": "w"}],
        "metrics": [{"id": "w_end", "of": "w", "kind": "final"},
                    {"id": "t63", "of": "w", "kind": "time_to", "level": 1.26},
                    {"id": "fit", "of": "w", "kind": "rmse_to",
                     "data": [[0.05, 0.8], [0.1, 1.25], [0.3, 1.9], [0.55, 1.99]]}],
        "dt": 0.002, "duration": 1.0,
    },
]


def formula_cases() -> list[dict[str, Any]]:
    """Formula-model specs with Python metrics."""
    from app.services.pbl.sim.formula import run_spec, validate_spec

    rng = random.Random(401)  # noqa: S311 -- reproducible test inputs
    out: list[dict[str, Any]] = []
    for index, raw in enumerate(FORMULA_SPECS):
        spec, errors = validate_spec(raw)
        assert not errors, errors
        for k in range(6):
            values = {
                p["id"]: (p["default"] if k == 0 else round(rng.uniform(p["low"], p["high"]), 4))
                for p in spec["params"]
            }
            metrics, _trace = run_spec(spec, values)
            out.append({"spec": spec, "values": values, "metrics": metrics,
                        "why": f"formula {index} {k}"})
    return out


def pack_sim_cases() -> list[dict[str, Any]]:
    """Experiments in the packs added after v3.9.0 (start and reference values)."""
    from app.services.pbl.sim import model_for

    out: list[dict[str, Any]] = []
    for name in admin_ops.BUNDLED_PACKS:
        if name in V390_PACKS:
            continue
        for raw in admin_ops.bundled_pack(name)["micros"]:
            draft, _report = validate_micro(raw)
            if draft is None:
                continue
            for step in draft.content["steps"]:
                if step["kind"] != "sim" or step["model"] not in MODELS:
                    continue
                model = model_for(step)
                for label, chosen in (("start", None), ("reference", step["reference"])):
                    values = values_for(model, step, chosen)
                    out.append({"model": model.id, "values": values, "metrics": model.run(values),
                                "why": f"{raw['code']}/{step['id']} {label}"})
    return out


def build_v400() -> dict[str, Any]:
    """The v4.0.0 vectors: expressions, hooks, formula models, layers, later packs' experiments."""
    from app.services.pbl.sim.layers import LAYERS

    return {
        "exprs": expr_cases(),
        "hooks": hook_cases(),
        "formulas": formula_cases(),
        "sims": pack_sim_cases(),
        "layers": LAYERS,
    }


def main() -> None:
    """Write the vectors files."""
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(build(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {len(build())} vectors -> {OUT.relative_to(ROOT)}")
    extra = build_v400()
    EXPR_OUT.write_text(json.dumps(extra, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    sizes = ", ".join(f"{k} {len(v)}" for k, v in extra.items())
    print(f"wrote {sizes} -> {EXPR_OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
