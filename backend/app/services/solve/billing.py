"""Credits billing and cost guardrail for AI-composed solve problems (v3.2.0).

Each successful ``generate(mode=solve|correct)`` or new auto-composed
correction costs one published Credits price. Trial accounts keep their
lifetime free quota (``solve_trial_service``), while activated accounts pay
per newly created problem. A failed generation rolls the charge back with the
request transaction, so users only pay for delivered problems.
"""

from __future__ import annotations

import logging
import math
import uuid
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, ServiceUnavailable
from app.models.credit import CreditAccount
from app.services import credit_service
from app.services.config_service import get_config

__all__ = [
    "DEFAULT_SOLVE_CORRECTION_PRICE",
    "DEFAULT_SOLVE_PRACTICE_PRICE",
    "DEFAULT_SOLVE_TARGET_MARGIN",
    "GENERATE_MAX_ATTEMPTS",
    "GENERATE_MAX_INPUT_TOKENS",
    "GENERATE_MAX_OUTPUT_TOKENS",
    "GENERATE_MAX_POOL_ATTEMPTS",
    "GENERATE_MAX_POOL_CALLS",
    "SolveGenerationPricing",
    "charge_generation",
    "configured_price",
    "generation_prices",
    "generation_pricing",
]

logger = logging.getLogger("kbsite.solve.billing")

#: Conservative public list prices used for the cost ceiling (CNY / 1M tokens).
DEFAULT_INPUT_COST_PER_M: Final[float] = 2.0
DEFAULT_OUTPUT_COST_PER_M: Final[float] = 8.0

#: Generation loop limits shared with ``ai_problem.generate_ai_problem``. Each
#: logical attempt can try up to three dedicated-pool entries plus one
#: default-gateway fallback. The normal budget bills one call per logical
#: attempt (initial + one repair); rare pool failover is not prepaid.
GENERATE_MAX_ATTEMPTS: Final[int] = 2
GENERATE_MAX_POOL_ATTEMPTS: Final[int] = 3
GENERATE_MAX_POOL_CALLS: Final[int] = GENERATE_MAX_POOL_ATTEMPTS + 1

#: Actual per-call caps enforced by the generation path. The input cap covers
#: the system contract, sampled book material and the repair instruction.
GENERATE_MAX_INPUT_TOKENS: Final[int] = 4096
GENERATE_MAX_OUTPUT_TOKENS: Final[int] = 4096

#: Minimum acceptable gross margin. Operators may raise the target, not lower
#: it below the product requirement.
DEFAULT_SOLVE_TARGET_MARGIN: Final[float] = 0.40
MIN_SOLVE_TARGET_MARGIN: Final[float] = 0.40
MAX_SOLVE_TARGET_MARGIN: Final[float] = 0.70

#: Conservative fallback when the shop catalogue is unavailable: the default
#: cheapest pack (29.90 CNY / 20000 Credits).
_FALLBACK_YUAN_PER_CREDIT: Final[float] = 29.90 / 20000

DEFAULT_SOLVE_PRACTICE_PRICE: Final[int] = 170
DEFAULT_SOLVE_CORRECTION_PRICE: Final[int] = 130


@dataclass(frozen=True, slots=True)
class SolveGenerationPricing:
    """Price and planned model cost for one generated problem.

    Attributes:
        mode: ``practice`` or ``correction``.
        feature: rate-table feature identifier.
        price: Credits charged for one newly delivered problem.
        max_input_tokens: Input-token ceiling per model call.
        max_output_tokens: Output-token ceiling per model call.
        max_attempts: Logical generation attempts (initial + repair retry).
        max_pool_calls: Model calls one logical attempt can make at most.
        total_calls: ``max_attempts * max_pool_calls`` hard retry ceiling.
        priced_calls: Calls covered by the cost budget (initial + one repair).
        input_cost_per_m: Input price in CNY per million tokens.
        output_cost_per_m: Output price in CNY per million tokens.
        target_margin: Required gross margin (at least 40%).
        estimated_cost_cny: Model spend covered by the normal generation budget.
        break_even_credits: Lowest price meeting ``target_margin``.
        below_cost: True when the configured price is below that floor.
        yuan_per_credit: Conservative revenue value of one Credit.
    """

    mode: str
    feature: str
    price: int
    max_input_tokens: int
    max_output_tokens: int
    max_attempts: int
    max_pool_calls: int
    total_calls: int
    priced_calls: int
    input_cost_per_m: float
    output_cost_per_m: float
    target_margin: float
    estimated_cost_cny: float
    break_even_credits: int
    below_cost: bool
    yuan_per_credit: float

    @property
    def margin(self) -> float:
        """Gross margin at the configured price, using the conservative yuan/credit."""
        revenue = self.price * self.yuan_per_credit
        if revenue <= 0:
            return 0.0
        return (revenue - self.estimated_cost_cny) / revenue

    def as_dict(self) -> dict[str, Any]:
        """Wire shape used by ``GET /solve/trial-quota`` pricing metadata."""
        return {
            "mode": self.mode,
            "feature": self.feature,
            "price": self.price,
            "estimated_cost_cny": round(self.estimated_cost_cny, 6),
            "break_even_credits": self.break_even_credits,
            "target_margin": self.target_margin,
            "margin": round(self.margin, 4),
            "below_cost": self.below_cost,
        }


def _cfg_int(raw: Any, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(high, int(raw)))
    except (TypeError, ValueError):
        return default


def _cfg_float(raw: Any, default: float, low: float, high: float) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(value):
        return default
    return max(low, min(high, value))


async def _yuan_per_credit(session: AsyncSession) -> float:
    """Use the cheapest catalogue pack as a conservative revenue base."""
    from app.services import shop_service

    best: float | None = None
    try:
        for product in await shop_service.catalogue(session):
            pack_credits = int(product.get("credits") or 0)
            try:
                price = float(product.get("price") or 0)
            except (TypeError, ValueError):
                continue
            if pack_credits > 0 and price > 0:
                unit = price / pack_credits
                if best is None or unit < best:
                    best = unit
    except Exception:  # pragma: no cover - defensive catalogue fallback
        logger.debug("solve billing: catalogue read failed", exc_info=True)
    return best if best and best > 0 else _FALLBACK_YUAN_PER_CREDIT


def _feature_for_mode(mode: str) -> str:
    if mode == "practice":
        return credit_service.FEATURE_SOLVE_PRACTICE
    if mode == "correction":
        return credit_service.FEATURE_SOLVE_CORRECTION
    raise ValueError(f"unknown solve billing mode: {mode}")


def _default_price(mode: str) -> int:
    if mode == "practice":
        return DEFAULT_SOLVE_PRACTICE_PRICE
    if mode == "correction":
        return DEFAULT_SOLVE_CORRECTION_PRICE
    raise ValueError(f"unknown solve billing mode: {mode}")


async def configured_price(session: AsyncSession, mode: str) -> int:
    """Return the effective Credits price for one solve generation mode."""
    key = (
        "solve_practice_price_credits"
        if mode == "practice"
        else "solve_correction_price_credits"
    )
    raw = await get_config(session, key, default=_default_price(mode))
    return _cfg_int(raw, _default_price(mode), 1, 100_000)


async def generation_pricing(session: AsyncSession, mode: str) -> SolveGenerationPricing:
    """Compute the effective price, worst-case cost and margin guardrail.

    Args:
        session: database session used for runtime configuration.
        mode: ``practice`` (大题陪写) or ``correction`` (改错题).

    Returns:
        SolveGenerationPricing: effective price and conservative cost ceiling.
    """
    feature = _feature_for_mode(mode)
    price = await configured_price(session, mode)
    max_in = GENERATE_MAX_INPUT_TOKENS
    max_out = GENERATE_MAX_OUTPUT_TOKENS
    attempts = GENERATE_MAX_ATTEMPTS
    pool_calls = GENERATE_MAX_POOL_CALLS
    in_cost = _cfg_float(
        await get_config(session, "solve_input_cost_per_m", default=DEFAULT_INPUT_COST_PER_M),
        DEFAULT_INPUT_COST_PER_M,
        0.000001,
        1000.0,
    )
    out_cost = _cfg_float(
        await get_config(session, "solve_output_cost_per_m", default=DEFAULT_OUTPUT_COST_PER_M),
        DEFAULT_OUTPUT_COST_PER_M,
        0.000001,
        1000.0,
    )
    margin = _cfg_float(
        await get_config(session, "solve_target_margin", default=DEFAULT_SOLVE_TARGET_MARGIN),
        DEFAULT_SOLVE_TARGET_MARGIN,
        MIN_SOLVE_TARGET_MARGIN,
        MAX_SOLVE_TARGET_MARGIN,
    )
    ypc = await _yuan_per_credit(session)
    total_calls = attempts * pool_calls
    # 站主的陪写/改错题走专属 deepseek-flash 池，正常首次调用即可交付；
    # 最多按「首次 + 一次修正」两次调用计成本，不把罕见的池故障转移全部转嫁进题价。
    priced_calls = attempts
    cost = (max_in / 1_000_000 * in_cost + max_out / 1_000_000 * out_cost) * priced_calls
    break_even = math.ceil(cost / ypc / (1.0 - margin)) if ypc > 0 else price
    return SolveGenerationPricing(
        mode=mode,
        feature=feature,
        price=price,
        max_input_tokens=max_in,
        max_output_tokens=max_out,
        max_attempts=attempts,
        max_pool_calls=pool_calls,
        total_calls=total_calls,
        priced_calls=priced_calls,
        input_cost_per_m=in_cost,
        output_cost_per_m=out_cost,
        target_margin=margin,
        estimated_cost_cny=cost,
        break_even_credits=break_even,
        below_cost=price < break_even,
        yuan_per_credit=ypc,
    )


async def generation_prices(session: AsyncSession) -> dict[str, int]:
    """Published prices: both solve modes plus one handwriting recognition."""
    from app.services.solve.ink_billing import ink_price

    return {
        "practice": await configured_price(session, "practice"),
        "correction": await configured_price(session, "correction"),
        "ink": await ink_price(session),
    }


async def charge_generation(
    session: AsyncSession,
    *,
    user: Any,
    mode: str,
    ref_key: str | None = None,
) -> int:
    """Charge one new problem generation for an activated account.

    The wallet row is locked before the affordability check, so concurrent
    clicks cannot both pass against the same balance. Trial accounts keep
    their free lifetime quota and pay nothing here. The caller commits after
    the problem is delivered; any failure rolls the deduction back with it.

    Args:
        session: request transaction.
        user: authenticated database user.
        mode: ``practice`` or ``correction``.
        ref_key: optional stable idempotency key for a known output row.

    Returns:
        int: Credits charged (0 for a trial account).

    Raises:
        ServiceUnavailable: configured price is below the 40% margin floor.
        BadRequest: insufficient balance or monthly headroom.
        Conflict: the idempotency key was already used.
    """
    from app.services.access_service import STATE_TRIAL, get_access

    info = await get_access(session, user)
    if info.state == STATE_TRIAL:
        return 0
    pricing = await generation_pricing(session, mode)
    if pricing.below_cost:
        raise ServiceUnavailable("AI 出题暂不可用：当前定价低于成本，请稍后再试")
    await credit_service.get_or_create_account(session, user_id=user.id)
    await session.execute(
        select(CreditAccount)
        .where(CreditAccount.user_id == user.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    await credit_service.can_afford(session, user_id=user.id, amount=pricing.price)
    reason = (
        "solve_practice_spend" if mode == "practice" else "solve_correction_spend"
    )
    request_id = uuid.uuid4().hex
    spend_key = ref_key or f"solve_generate:{mode}:{request_id}:spend"
    moved = await credit_service.spend(
        session,
        user_id=user.id,
        amount=pricing.price,
        reason=reason,
        ref_key=spend_key,
        detail={
            "mode": mode,
            "feature": pricing.feature,
            "credits": pricing.price,
            "estimated_cost_cny": round(pricing.estimated_cost_cny, 6),
            "request_id": request_id,
        },
    )
    if not moved:
        raise Conflict("刚才的请求还在处理，请再点一次")
    return pricing.price
