"""v4.6.0 成本计：记下一次请求里大题模型池真正发出的调用，折成人民币.

为什么要有它：v4.6.0 起题价按「这道题实际花了多少钱 ÷ (1 − 利润率)」自动算，
不能再只按出题那一次的最坏上限估。网关只按「天 × 通道 × 模型」聚合 token，分不出是哪道题，
所以这里在 ``ai_problem._pooled_call`` 出口把每次调用的输入、输出 token 估出来，
记到当前请求的计数器里；
端点再把这一笔写进题目 meta（出题）或作答事件（题内判定、补间隙、批改）。

估算口径：输入按发出的全部消息、输出按拿回的全文，用与 RAG 预算相同的 ``estimate_tokens``。
单价用后台「每百万 tokens 输入 / 输出单价」。它是估计值，后台页面会写明。
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

__all__ = [
    "CostMeter",
    "add_call",
    "add_ink",
    "meter_payload",
    "metering",
    "record_attempt_cost",
    "tokens_cost_cny",
]


@dataclass(slots=True)
class CostMeter:
    """一次请求里累计的模型调用.

    Attributes:
        calls: 模型调用次数（失败的也算，失败也花钱）。
        tokens_in: 估算输入 token。
        tokens_out: 估算输出 token。
        ink: 手写识别次数。
    """

    calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    ink: int = 0

    def cost_cny(self, *, in_per_m: float, out_per_m: float, ink_unit: float) -> float:
        """按单价折成人民币."""
        return tokens_cost_cny(self.tokens_in, self.tokens_out, in_per_m, out_per_m) + (
            self.ink * ink_unit
        )

    def as_payload(self, *, in_per_m: float, out_per_m: float, ink_unit: float) -> dict[str, Any]:
        """写进事件 / meta 的形状."""
        return {
            "calls": self.calls,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "ink": self.ink,
            "cost_cny": round(
                self.cost_cny(in_per_m=in_per_m, out_per_m=out_per_m, ink_unit=ink_unit), 6
            ),
        }


_CURRENT: ContextVar[CostMeter | None] = ContextVar("solve_cost_meter", default=None)


def tokens_cost_cny(tokens_in: int, tokens_out: int, in_per_m: float, out_per_m: float) -> float:
    """Token 数折人民币."""
    return tokens_in / 1_000_000 * in_per_m + tokens_out / 1_000_000 * out_per_m


@contextlib.contextmanager
def metering() -> Iterator[CostMeter]:
    """在 with 块里记账；块内（含 ``asyncio.wait_for`` 派生的任务）的调用都记到同一个计数器."""
    meter = CostMeter()
    token = _CURRENT.set(meter)
    try:
        yield meter
    finally:
        _CURRENT.reset(token)


def add_call(messages: list[dict[str, Any]], reply: str) -> None:
    """记一次模型调用；不在 with 块里时什么也不做."""
    meter = _CURRENT.get()
    if meter is None:
        return
    from app.services.rag_context import estimate_tokens

    meter.calls += 1
    meter.tokens_in += sum(estimate_tokens(str(m.get("content") or "")) for m in messages)
    meter.tokens_out += estimate_tokens(reply or "")


def add_ink(count: int = 1) -> None:
    """记一次手写识别."""
    meter = _CURRENT.get()
    if meter is not None:
        meter.ink += count


async def meter_payload(session: Any, meter: CostMeter) -> dict[str, Any]:
    """按后台单价把计数器折成要存的形状."""
    from app.services.solve import billing

    cfg = await billing.settings(session)
    return meter.as_payload(
        in_per_m=cfg.input_cost_per_m, out_per_m=cfg.output_cost_per_m, ink_unit=cfg.ink_unit_cost
    )


async def record_attempt_cost(
    session: Any, attempt_id: Any, meter: CostMeter, *, what: str
) -> None:
    """把题内这次请求花的钱记成一条 ``ai_cost`` 事件（没调用模型就不记）."""
    if meter.calls <= 0 and meter.ink <= 0:
        return
    from app.models.solve import SolveEvent

    payload = await meter_payload(session, meter)
    session.add(
        SolveEvent(attempt_id=attempt_id, kind="ai_cost", payload={**payload, "what": what})
    )
