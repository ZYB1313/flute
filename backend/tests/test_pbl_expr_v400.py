"""v4.0.0 safe expression language, formula models and model hooks."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from app.services.pbl import expr
from app.services.pbl.expr import compile_expr, evaluate
from app.services.pbl.sim import MODELS, evaluate as sim_evaluate, run_failed
from app.services.pbl.sim.formula import run_spec, validate_spec

ROOT = Path(__file__).resolve().parents[2]
VECTORS = ROOT / "frontend" / "src" / "sim" / "__fixtures__" / "expr_vectors.json"


@pytest.mark.parametrize(
    "text",
    [
        "__import__('os')",
        "__class__",
        "x.__class__",
        "a.b",
        "x[0]",
        "x;y",
        "lambda: 1",
        "open('f')",
        "eval(1)",
        "exec(1)",
        "getattr(x, 'y')",
        "x if y else z",
        "x" + "+x" * 250,
        "(" * 80 + "x" + ")" * 80,
        "-" * 500 + "x",
        "x" * 400,
        "1e999",
        "\x00",
        "",
        None,
        42,
        ["x"],
    ],
)
def test_rejects_dangerous_or_bad_input_without_raising(text: object) -> None:
    compiled, error = compile_expr(text)
    assert compiled is None
    assert error


def test_language_never_uses_eval() -> None:
    import ast

    tree = ast.parse(Path(expr.__file__).read_text(encoding="utf-8"))
    called = {
        node.func.id for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    } | {
        node.func.attr for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"sympify", "lambdify", "eval", "exec"}
    }
    imported = {
        alias.name for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    assert not called & {"eval", "exec", "compile", "sympify", "lambdify", "__import__"}
    assert not imported & {"sympy"}


@pytest.mark.parametrize(
    ("text", "env", "value"),
    [
        ("1+2*3", {}, 7.0),
        ("2^3^2", {}, 512.0),
        ("-x^2", {"x": 3}, -9.0),
        ("kp*e-kd*w", {"kp": 2, "e": 3, "kd": 1, "w": 4}, 2.0),
        ("e", {}, 2.718281828459045),
        ("clamp(x,0,1)", {"x": 5}, 1.0),
        ("x/0", {"x": 1}, None),
        ("sqrt(-1)", {}, None),
        ("log(0)", {}, None),
        ("exp(800)", {}, None),
        ("10^400", {}, None),
        ("(-8)^(1/3)", {}, None),
        ("y", {}, None),
    ],
)
def test_evaluates_or_returns_none(text: str, env: dict[str, float], value: float | None) -> None:
    got = evaluate(text, env)
    if value is None:
        assert got is None
    else:
        assert got == pytest.approx(value)


def test_allowed_variables_and_chinese_messages() -> None:
    compiled, error = compile_expr("kp*q", {"kp", "e"})
    assert compiled is None and "q" in error and "能用" in error
    compiled, error = compile_expr("2x")
    assert compiled is None and "乘号" in error
    compiled, error = compile_expr("u = kp*e")
    assert compiled is None and "等号" in error
    compiled, _error = compile_expr("kp*e+ki*ie", {"kp", "e", "ki", "ie"})
    assert compiled is not None
    assert compiled.latex() == r"\mathrm{kp}\cdot e+\mathrm{ki}\cdot \mathrm{ie}"


def test_hook_matches_builtin_law_and_reports_failure() -> None:
    model = MODELS["gimbal_pid"]
    law, _ = compile_expr("kp*e+ki*ie-kd*w")
    values = {**model.defaults(), "kp": 40.0, "kd": 2.0, "ki": 10.0}
    assert model.run_hooked is not None
    hooked = model.run_hooked(values, {"control_law": lambda env: [law(env)]})  # type: ignore[misc]
    assert hooked == model.run(values)
    broken, _ = compile_expr("kp/(e-e)")
    failed = model.run_hooked(values, {"control_law": lambda env: None if broken(env) is None else [0.0]})  # type: ignore[misc]
    assert run_failed(failed)
    step = {"model": "gimbal_pid", "fixed": {}, "params": [], "goals": [
        {"id": "g1", "metric": "overshoot_pct", "op": "<=", "value": 5}]}
    _metrics, missed = sim_evaluate(step, None, {"control_law": lambda env: None})
    assert missed == ["g1"]


def test_formula_spec_validation_and_run() -> None:
    spec, errors = validate_spec(
        {
            "states": [{"id": "w", "init": "0"}],
            "params": [{"id": "K", "default": 2, "low": 0, "high": 10}],
            "derivatives": {"w": "(K-w)/0.1"},
            "outputs": [{"id": "w", "expr": "w"}],
            "metrics": [{"id": "end", "of": "w", "kind": "final"}],
            "dt": 0.001,
            "duration": 1,
        }
    )
    assert not errors
    metrics, trace = run_spec(spec, {"K": 3})
    assert metrics["end"] == pytest.approx(3, rel=1e-3)
    assert len(trace["t"]) == 1001
    _spec, errors = validate_spec(
        {
            "states": [{"id": "t", "init": "0"}],
            "params": [],
            "derivatives": {"q": "__import__"},
            "outputs": [],
            "metrics": [],
            "dt": 0.00001,
            "duration": 10,
        }
    )
    paths = {path for path, _msg in errors}
    assert {"spec.states[1].id", "spec.outputs", "spec.metrics", "spec.dt"} <= paths


def test_shared_v400_vectors_are_current() -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    import gen_sim_vectors  # type: ignore[import-not-found]

    stored = json.loads(VECTORS.read_text(encoding="utf-8"))
    fresh = json.loads(json.dumps(gen_sim_vectors.build_v400()))
    assert len(stored["exprs"]) >= 200
    assert stored == fresh, "expr_vectors.json 过期：重跑 scripts/gen_sim_vectors.py"
