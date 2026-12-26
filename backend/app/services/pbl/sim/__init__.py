"""PBL simulation models: the engine behind the ``sim`` (互动实验) step kind.

对外只有三件事：查模型（:data:`MODELS`）、按一步的内容拼出完整输入
（:func:`values_for`）、跑一次并逐条核对目标（:func:`evaluate`）。新工程场景只需在
``models.py`` 注册一个模型，题型、判题、记录、教练、后台全部复用。
"""

from __future__ import annotations

from typing import Any, Final

import json
from functools import lru_cache

from app.services.pbl.sim.core import HOOK_FAILED, Hook, HookFn, Input, Metric, SimModel
from app.services.pbl.sim.formula import FAILED, formula_model
from app.services.pbl.sim.models import MODELS

__all__ = [
    "GOAL_OPS",
    "HOOK_FAILED",
    "MODELS",
    "Hook",
    "HookFn",
    "Input",
    "Metric",
    "SimModel",
    "catalog",
    "catalog_text",
    "evaluate",
    "goal_met",
    "model_for",
    "resolve_carry",
    "run_failed",
    "values_for",
]

#: 目标比较符；学生看到的是 label，这里只管判。
GOAL_OPS: Final[dict[str, str]] = {"<=": "不超过", ">=": "不低于", "<": "小于", ">": "大于"}


@lru_cache(maxsize=64)
def _formula(key: str) -> SimModel:
    return formula_model(json.loads(key))


def model_for(step: dict[str, Any]) -> SimModel:
    """The model a step runs: a registered one, or its inline formula ``spec`` (v4.0.0)."""
    if step.get("model") == "formula":
        return _formula(json.dumps(step.get("spec") or {}, sort_keys=True))
    return MODELS[step["model"]]


def resolve_carry(step: dict[str, Any], carry: dict[str, float] | None) -> dict[str, Any]:
    """Replace ``fixed`` values that come from an earlier step (``fixed_from``).

    ``fixed_from`` maps an input to a ``save_as`` key; the authored ``fixed`` value is the
    fallback (典型值) when the learner has not produced that value yet.
    """
    links = step.get("fixed_from") or {}
    if not links:
        return step
    fixed = dict(step.get("fixed") or {})
    for input_id, key in links.items():
        if carry and key in carry:
            fixed[input_id] = float(carry[key])
    return {**step, "fixed": fixed}


def run_failed(metrics: dict[str, float]) -> bool:
    """Whether a run could not be computed (a learner formula divided by zero, etc.)."""
    return metrics.get(HOOK_FAILED, 0.0) > 0 or any(v == FAILED for v in metrics.values())


def values_for(
    model: SimModel, step: dict[str, Any], chosen: dict[str, float] | None = None
) -> dict[str, float]:
    """Every input of ``model``: defaults, then the author's ``fixed``, then the learner's.

    Args:
        model: the registered model.
        step: the normalised ``sim`` step (``fixed`` / ``params``).
        chosen: the learner's values for the step's ``params``; missing ones use ``start``.

    Returns:
        dict[str, float]: a complete input dict for ``model.run``.
    """
    values = model.defaults()
    values.update({k: float(v) for k, v in step.get("fixed", {}).items()})
    for param in step.get("params", []):
        value = (chosen or {}).get(param["id"], param["start"])
        values[param["id"]] = float(value)
    return values


def goal_met(goal: dict[str, Any], value: float) -> bool:
    """Whether one metric value satisfies one goal (tiny slack against float noise)."""
    target = float(goal["value"])
    slack = 1e-9 * max(1.0, abs(target))
    op = goal["op"]
    if op == "<=":
        return value <= target + slack
    if op == ">=":
        return value >= target - slack
    if op == "<":
        return value < target
    return value > target


def evaluate(
    step: dict[str, Any],
    chosen: dict[str, float] | None = None,
    hooks: dict[str, HookFn] | None = None,
) -> tuple[dict[str, float], list[str]]:
    """Run the step's model once and list the goals it misses.

    Args:
        step: a step carrying ``model`` / ``fixed`` / ``params`` / ``goals``.
        chosen: the learner's parameter values.
        hooks: learner formulas replacing parts of the model (``formula_sim``).

    Returns:
        tuple[dict[str, float], list[str]]: metrics and the ids of unmet goals,
        in authored order. A run that cannot be computed misses every goal.
    """
    model = model_for(step)
    values = values_for(model, step, chosen)
    if hooks and model.run_hooked is not None:
        metrics = model.run_hooked(values, hooks)
    else:
        metrics = model.run(values)
    if run_failed(metrics):
        return metrics, [g["id"] for g in step["goals"]]
    missed = [g["id"] for g in step["goals"] if not goal_met(g, metrics[g["metric"]])]
    return metrics, missed


def catalog() -> list[dict[str, Any]]:
    """Every registered model with its inputs and metrics (for the console and AI drafts)."""
    return [
        {
            "id": m.id,
            "title": m.title,
            "inputs": [
                {
                    "id": i.id,
                    "label": i.label,
                    "unit": i.unit,
                    "default": i.default,
                    "low": i.low,
                    "high": i.high,
                }
                for i in m.inputs
            ],
            "metrics": [{"id": x.id, "label": x.label, "unit": x.unit} for x in m.metrics],
            "hooks": [
                {"id": h.id, "label": h.label, "inputs": list(h.inputs), "outputs": list(h.outputs)}
                for h in m.hooks
            ],
        }
        for m in MODELS.values()
    ]


def _unit(unit: str) -> str:
    return f"（{unit}）" if unit else ""


def catalog_text() -> str:
    """The catalog as compact text, for the engineering draft prompt."""
    lines: list[str] = []
    for m in MODELS.values():
        inputs = "；".join(
            f"{i.id}={i.label}{_unit(i.unit)} 默认{i.default:g} 范围[{i.low:g},{i.high:g}]"
            for i in m.inputs
        )
        metrics = "；".join(
            f"{x.id}={x.label}{_unit(x.unit)}" for x in m.metrics
        )
        line = f"- {m.id}：{m.title}\n  输入：{inputs}\n  指标：{metrics}"
        for h in m.hooks:
            line += f"\n  公式钩子 {h.id}（{h.label}）：可用变量 {', '.join(h.inputs)}"
        lines.append(line)
    return "\n".join(lines)
