"""PBL simulation models: the engine behind the ``sim`` (互动实验) step kind.

对外只有三件事：查模型（:data:`MODELS`）、按一步的内容拼出完整输入
（:func:`values_for`）、跑一次并逐条核对目标（:func:`evaluate`）。新工程场景只需在
``models.py`` 注册一个模型，题型、判题、记录、教练、后台全部复用。
"""

from __future__ import annotations

from typing import Any, Final

from app.services.pbl.sim.core import Input, Metric, SimModel
from app.services.pbl.sim.models import MODELS

__all__ = [
    "GOAL_OPS",
    "MODELS",
    "Input",
    "Metric",
    "SimModel",
    "evaluate",
    "goal_met",
    "values_for",
]

#: 目标比较符；学生看到的是 label，这里只管判。
GOAL_OPS: Final[dict[str, str]] = {"<=": "不超过", ">=": "不低于", "<": "小于", ">": "大于"}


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
    step: dict[str, Any], chosen: dict[str, float] | None = None
) -> tuple[dict[str, float], list[str]]:
    """Run the step's model once and list the goals it misses.

    Returns:
        tuple[dict[str, float], list[str]]: metrics and the ids of unmet goals,
        in authored order.
    """
    model = MODELS[step["model"]]
    metrics = model.run(values_for(model, step, chosen))
    missed = [g["id"] for g in step["goals"] if not goal_met(g, metrics[g["metric"]])]
    return metrics, missed
