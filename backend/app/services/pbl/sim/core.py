"""Shared building blocks of the PBL simulation models (v3.9.0).

一个模型 = 声明（输入、指标）+ 一个纯函数 ``run``。声明给内容校验和学生端用，``run``
给判题用。**服务器上的这一份是唯一裁决**；前端 ``frontend/src/sim`` 的同名模型只负责
实时预览，两边由共享测试向量（``scripts/gen_sim_vectors.py``）核对。

写模型的纪律：

* 只用 ``+ - * /``、``sqrt``、``sin``、``cos``、``log``、``exp``、``atan2``，逐行能对照
  TypeScript；不用 numpy，不用随机库（要噪声用 :class:`Lcg`）。
* 定步长积分，步数有上限：一次运行必须在毫秒级完成（2GB 单 worker）。
* 不抛异常：输入越界由调用方挡住，模型内部遇到除零等情况返回有限数值。
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Final

__all__ = ["HOOK_FAILED", "MAX_STEPS", "Hook", "HookFn", "Input", "Lcg", "Metric", "SimModel", "clamp"]

#: 任何模型单次运行的积分步数上限。
MAX_STEPS: Final[int] = 20_000


@dataclass(frozen=True, slots=True)
class Input:
    """One model input: tunable by the learner or fixed by the author.

    Attributes:
        id: key in the values dict.
        label: Chinese name shown to learners.
        unit: display unit ('' when dimensionless).
        default: value used when neither the author nor the learner sets it.
        low: hard lower bound (content outside is rejected).
        high: hard upper bound.
    """

    id: str
    label: str
    unit: str
    default: float
    low: float
    high: float


@dataclass(frozen=True, slots=True)
class Metric:
    """One model output a goal can be written against."""

    id: str
    label: str
    unit: str


#: 学生公式算不出来（除零等）时，带钩子的运行在指标里放这个键 = 1.0。
HOOK_FAILED: Final[str] = "_hook_failed"

#: 一个钩子的实现：读环境变量，返回各输出值；算不出来返回 None。
HookFn = Callable[[dict[str, float]], "list[float] | None"]


@dataclass(frozen=True, slots=True)
class Hook:
    """A formula hook: a piece of the model the learner may write (v4.0.0).

    Attributes:
        id: key used in content (``hook`` of a ``formula_sim`` step).
        label: Chinese name.
        inputs: variable names the expression may read.
        outputs: what the hook returns (one expression per output).
        labels: Chinese label per input variable.
    """

    id: str
    label: str
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    labels: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SimModel:
    """A registered simulation model.

    Attributes:
        id: stable key used in content (``model`` field of a ``sim`` step).
        title: what it simulates, for the operator console.
        inputs: every value ``run`` reads.
        metrics: every value ``run`` returns.
        run: pure function ``values -> metrics``; ``values`` holds every input.
    """

    id: str
    title: str
    inputs: tuple[Input, ...]
    metrics: tuple[Metric, ...]
    run: Callable[[dict[str, float]], dict[str, float]] = field(repr=False)
    hooks: tuple[Hook, ...] = ()
    run_hooked: Callable[[dict[str, float], dict[str, HookFn]], dict[str, float]] | None = field(
        default=None, repr=False
    )

    def hook(self, key: str) -> Hook | None:
        """The hook declared under ``key``, if any."""
        return next((h for h in self.hooks if h.id == key), None)

    def input(self, key: str) -> Input | None:
        """The input declared under ``key``, if any."""
        return next((i for i in self.inputs if i.id == key), None)

    def metric(self, key: str) -> Metric | None:
        """The metric declared under ``key``, if any."""
        return next((m for m in self.metrics if m.id == key), None)

    def defaults(self) -> dict[str, float]:
        """Every input at its default."""
        return {i.id: i.default for i in self.inputs}


def clamp(value: float, low: float, high: float) -> float:
    """Bound ``value`` to ``[low, high]``."""
    return low if value < low else high if value > high else value


class Lcg:
    """Deterministic 32-bit LCG + Box-Muller, bit-identical to ``frontend/src/sim/core.ts``.

    Numerical Recipes constants. Good enough for sensor noise in a lesson; not for
    anything statistical.
    """

    def __init__(self, seed: int) -> None:
        """Start from ``seed`` (any integer, reduced mod 2**32)."""
        self.state = int(seed) & 0xFFFFFFFF

    def uniform(self) -> float:
        """Next value in the open interval (0, 1)."""
        self.state = (1664525 * self.state + 1013904223) & 0xFFFFFFFF
        return (self.state + 0.5) / 4294967296.0

    def gauss(self) -> float:
        """Next standard normal sample (one per two uniforms, no caching)."""
        u1 = self.uniform()
        u2 = self.uniform()
        return math.sqrt(-2.0 * math.log(u1)) * math.cos(2.0 * math.pi * u2)
