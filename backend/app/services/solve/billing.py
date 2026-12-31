"""大题陪写 / 改错题的计费（v3.2.0 起；v4.6.0 改为「收记住你的钱，不收每判一次的钱」）.

v4.6.0 客户拍板的规则：

* **每天几道免费**：每个账号（试用和已激活都算）每天有 N 道陪写题免费（后台可调，默认 2）。
  全站每天的免费总数另有上限，防止被批量注册薅。
* **题内不再按次收钱**：一道题的价格已经含了判定、提示、补间隙、考场标准、整页批改，
  以及前几次手写识别（后台可调，默认 5 次）。超出的手写识别才按次收。
* **按利润率自动定价**：题价 = 每道题成本 × 安全系数 ÷ 每 Credit 收入 ÷ (1 − 目标利润率)。
  目标利润率默认 30%，后台可调（10%–80%）。
  成本先用估计值；最近 30 天攒够 30 道题的实测成本后改用实测。
  打开「免费成本摊进付费价」时，免费题和通行证超用的成本按实测比例摊进付费价，保证整体不亏。
  也可以切到手动定价，但手动价低于成本（利润率 < 0）时拒绝出题，保证不亏本。
* **考试季通行证**：用 Credits 买 N 天，期间每天 M 道题（陪写、改错都算）不再扣费。
  价格按「天数 × 每天上限 × 预计使用率 × 每道题成本」算到同一利润率；
  攒够 5 张到期通行证后改用实测使用率。

记账：付费题照旧扣 Credits；免费题和通行证用题各写一条 0 Credits 的流水（``solve_free_use`` /
``solve_pass_use``），和出题同一事务——出题失败就一起回滚，学生不会白白用掉一次免费。
这样「今天用了几道免费」「通行证今天用了几道」都按流水数，不依赖缓存。
"""

from __future__ import annotations

import logging
import math
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, Conflict, ServiceUnavailable
from app.models.credit import CreditAccount, CreditTransaction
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
    "PASS_REASON",
    "Charge",
    "CostBasis",
    "Economics",
    "SolveGenerationPricing",
    "billing_summary",
    "buy_pass",
    "charge_generation",
    "charge_problem",
    "configured_price",
    "cost_basis",
    "economics",
    "generation_prices",
    "generation_pricing",
    "ink_included",
    "pass_offer",
    "settings",
    "today_bounds",
]

logger = logging.getLogger("kbsite.solve.billing")

#: 公开挂牌价的保守估计（元 / 百万 tokens），后台可改。
DEFAULT_INPUT_COST_PER_M: Final[float] = 2.0
DEFAULT_OUTPUT_COST_PER_M: Final[float] = 8.0

#: 出题循环上限，与 ``ai_problem.generate_ai_problem`` 共用。
GENERATE_MAX_ATTEMPTS: Final[int] = 2
GENERATE_MAX_POOL_ATTEMPTS: Final[int] = 3
GENERATE_MAX_POOL_CALLS: Final[int] = GENERATE_MAX_POOL_ATTEMPTS + 1
GENERATE_MAX_INPUT_TOKENS: Final[int] = 4096
GENERATE_MAX_OUTPUT_TOKENS: Final[int] = 4096

#: v4.6.0：目标利润率默认 30%，后台可在 10%–80% 之间调。
DEFAULT_SOLVE_TARGET_MARGIN: Final[float] = 0.30
MIN_SOLVE_TARGET_MARGIN: Final[float] = 0.10
MAX_SOLVE_TARGET_MARGIN: Final[float] = 0.80

#: 商品目录读不到时的保守兜底：最便宜套餐 29.90 元 / 20000 Credits。
_FALLBACK_YUAN_PER_CREDIT: Final[float] = 29.90 / 20000

#: 手动定价模式的默认价（v3.5.0 旧价）。
DEFAULT_SOLVE_PRACTICE_PRICE: Final[int] = 170
DEFAULT_SOLVE_CORRECTION_PRICE: Final[int] = 130

#: 实测成本至少要这么多道题才替换估计值。
MEASURED_MIN_SAMPLES: Final[int] = 30
#: 实测通行证使用率至少要这么多张到期的通行证。
PASS_MEASURED_MIN: Final[int] = 5

FREE_REASON: Final[str] = "solve_free_use"
PASS_USE_REASON: Final[str] = "solve_pass_use"  # noqa: S105 - ledger reason
PASS_REASON: Final[str] = "solve_pass_spend"  # noqa: S105 - ledger reason
_SPEND_REASONS: Final[dict[str, str]] = {
    "practice": "solve_practice_spend",
    "correction": "solve_correction_spend",
}


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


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


def _cfg_bool(raw: Any, default: bool) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        lowered = raw.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off"):
            return False
    if isinstance(raw, int):
        return bool(raw)
    return default


@dataclass(frozen=True, slots=True)
class Settings:
    """后台「大题陪写 → 商业化」的全部开关（都钳在安全范围内）."""

    pricing_mode: str = "auto"
    target_margin: float = DEFAULT_SOLVE_TARGET_MARGIN
    cost_safety: float = 1.2
    amortize_free: bool = True
    input_cost_per_m: float = DEFAULT_INPUT_COST_PER_M
    output_cost_per_m: float = DEFAULT_OUTPUT_COST_PER_M
    #: 出题之外，一道题里预计还要调用几次模型（逐行判定、补间隙、提示、批改）。
    expected_calls: float = 8.0
    daily_free: int = 2
    daily_free_global_cap: int = 1000
    ink_included: int = 5
    ink_unit_cost: float = 0.04
    ink_expected: float = 1.5
    pass_enabled: bool = True
    pass_days: int = 14
    pass_daily_cap: int = 20
    pass_expected_ratio: float = 0.35
    manual_practice_price: int = DEFAULT_SOLVE_PRACTICE_PRICE
    manual_correction_price: int = DEFAULT_SOLVE_CORRECTION_PRICE
    manual_pass_price: int = 9900


async def settings(session: AsyncSession) -> Settings:
    """读后台配置."""
    d = Settings()

    async def raw(key: str, default: Any) -> Any:
        return await get_config(session, key, default=default)

    mode = await raw("solve_pricing_mode", d.pricing_mode)
    return Settings(
        pricing_mode="manual" if str(mode).strip().lower() == "manual" else "auto",
        target_margin=_cfg_float(
            await raw("solve_target_margin", d.target_margin),
            d.target_margin,
            MIN_SOLVE_TARGET_MARGIN,
            MAX_SOLVE_TARGET_MARGIN,
        ),
        cost_safety=_cfg_float(
            await raw("solve_cost_safety", d.cost_safety), d.cost_safety, 1.0, 3.0
        ),
        amortize_free=_cfg_bool(await raw("solve_amortize_free", d.amortize_free), d.amortize_free),
        input_cost_per_m=_cfg_float(
            await raw("solve_input_cost_per_m", d.input_cost_per_m),
            d.input_cost_per_m,
            0.000001,
            1000.0,
        ),
        output_cost_per_m=_cfg_float(
            await raw("solve_output_cost_per_m", d.output_cost_per_m),
            d.output_cost_per_m,
            0.000001,
            1000.0,
        ),
        expected_calls=_cfg_float(
            await raw("solve_expected_calls", d.expected_calls), d.expected_calls, 0.0, 60.0
        ),
        daily_free=_cfg_int(await raw("solve_daily_free", d.daily_free), d.daily_free, 0, 20),
        daily_free_global_cap=_cfg_int(
            await raw("solve_daily_free_global_cap", d.daily_free_global_cap),
            d.daily_free_global_cap,
            0,
            1_000_000,
        ),
        ink_included=_cfg_int(
            await raw("solve_ink_included", d.ink_included), d.ink_included, 0, 50
        ),
        ink_unit_cost=_cfg_float(
            await raw("solve_ink_unit_cost", d.ink_unit_cost), d.ink_unit_cost, 0.0, 10.0
        ),
        ink_expected=_cfg_float(
            await raw("solve_ink_expected", d.ink_expected), d.ink_expected, 0.0, 50.0
        ),
        pass_enabled=_cfg_bool(await raw("solve_pass_enabled", d.pass_enabled), d.pass_enabled),
        pass_days=_cfg_int(await raw("solve_pass_days", d.pass_days), d.pass_days, 1, 120),
        pass_daily_cap=_cfg_int(
            await raw("solve_pass_daily_cap", d.pass_daily_cap), d.pass_daily_cap, 1, 200
        ),
        pass_expected_ratio=_cfg_float(
            await raw("solve_pass_expected_ratio", d.pass_expected_ratio),
            d.pass_expected_ratio,
            0.05,
            1.0,
        ),
        manual_practice_price=_cfg_int(
            await raw("solve_practice_price_credits", d.manual_practice_price),
            d.manual_practice_price,
            1,
            100_000,
        ),
        manual_correction_price=_cfg_int(
            await raw("solve_correction_price_credits", d.manual_correction_price),
            d.manual_correction_price,
            1,
            100_000,
        ),
        manual_pass_price=_cfg_int(
            await raw("solve_pass_price_credits", d.manual_pass_price),
            d.manual_pass_price,
            1,
            10_000_000,
        ),
    )


async def _yuan_per_credit(session: AsyncSession) -> float:
    """用最便宜的套餐算每个 Credit 值多少钱（保守的收入口径）."""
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


def today_bounds(now: datetime | None = None) -> tuple[datetime, datetime]:
    """北京时间今天的起止（UTC）."""
    from app.services.access_service import _BEIJING, beijing_date

    instant = now or datetime.now(UTC)
    today = beijing_date(instant)
    start = datetime.combine(today, time.min, tzinfo=_BEIJING).astimezone(UTC)
    return start, start + timedelta(days=1)


# ---------------------------------------------------------------------------
# 成本
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CostBasis:
    """一道题的成本口径.

    Attributes:
        estimated_cny: 估计成本（出题 + 题内调用 + 预计手写识别）。
        measured_cny: 最近 30 天实测平均成本；样本不够为 None。
        samples: 实测样本数。
        used_cny: 定价真正用的成本（实测或估计）× 安全系数 × 摊入系数。
        amortize_factor: 免费题和通行证超用成本摊进来的系数（≥1）。
        source: ``measured`` 或 ``estimated``。
    """

    estimated_cny: float
    measured_cny: float | None
    samples: int
    used_cny: float
    amortize_factor: float
    source: str


def _estimated_cost(cfg: Settings) -> float:
    """一道题的估计成本：出题一次（偶尔修正一次）+ 题内若干次短调用 + 预计手写识别."""
    gen_in, gen_out = 3000, 2200
    gen = (gen_in / 1e6 * cfg.input_cost_per_m + gen_out / 1e6 * cfg.output_cost_per_m) * 1.3
    call_in, call_out = 1500, 450
    calls = (
        call_in / 1e6 * cfg.input_cost_per_m + call_out / 1e6 * cfg.output_cost_per_m
    ) * cfg.expected_calls
    ink = min(cfg.ink_expected, float(cfg.ink_included)) * cfg.ink_unit_cost
    return gen + calls + ink


async def _measured(session: AsyncSession, cfg: Settings, mode: str) -> tuple[float | None, int]:
    """最近 30 天每道题的实测平均成本：题目 meta 里的出题成本 + 它所有作答事件里的题内成本."""
    from app.models.solve import SolveAttempt, SolveEvent, SolveProblem

    since = datetime.now(UTC) - timedelta(days=30)
    rows = (
        await session.execute(
            select(SolveProblem.id, SolveProblem.meta).where(
                SolveProblem.source == "ai", SolveProblem.created_at >= since
            )
        )
    ).all()
    gen: dict[Any, float] = {}
    for pid, meta in rows:
        if not isinstance(meta, dict) or meta.get("quota_mode") != mode:
            continue
        cost = meta.get("cost")
        if isinstance(cost, dict) and isinstance(cost.get("cost_cny"), int | float):
            gen[pid] = float(cost["cost_cny"])
    if len(gen) < MEASURED_MIN_SAMPLES:
        return None, len(gen)
    events = (
        await session.execute(
            select(SolveAttempt.problem_id, SolveEvent.payload)
            .join(SolveAttempt, SolveAttempt.id == SolveEvent.attempt_id)
            .where(SolveEvent.kind == "ai_cost", SolveAttempt.problem_id.in_(list(gen)))
        )
    ).all()
    total = dict(gen)
    for pid, payload in events:
        if isinstance(payload, dict) and isinstance(payload.get("cost_cny"), int | float):
            total[pid] = total.get(pid, 0.0) + float(payload["cost_cny"])
    return sum(total.values()) / len(total), len(total)


async def _amortize_factor(session: AsyncSession, cfg: Settings) -> float:
    """最近 30 天：所有出题次数 ÷ 付费出题次数（免费题与通行证题的成本摊进付费价），钳 1–2."""
    if not cfg.amortize_free:
        return 1.0
    since = datetime.now(UTC) - timedelta(days=30)
    rows = (
        await session.execute(
            select(CreditTransaction.reason, func.count())
            .where(
                CreditTransaction.created_at >= since,
                CreditTransaction.reason.in_(
                    [FREE_REASON, PASS_USE_REASON, *_SPEND_REASONS.values()]
                ),
            )
            .group_by(CreditTransaction.reason)
        )
    ).all()
    counts = {reason: int(n) for reason, n in rows}
    paid = sum(counts.get(r, 0) for r in _SPEND_REASONS.values())
    unpaid = counts.get(FREE_REASON, 0)
    if paid < MEASURED_MIN_SAMPLES:
        return 1.0
    # 通行证题已经由通行证价覆盖，不摊；只摊免费题。
    return max(1.0, min(2.0, (paid + unpaid) / paid))


async def cost_basis(session: AsyncSession, mode: str, cfg: Settings | None = None) -> CostBasis:
    """定价用的每道题成本."""
    cfg = cfg or await settings(session)
    estimated = _estimated_cost(cfg)
    measured, samples = await _measured(session, cfg, mode)
    factor = await _amortize_factor(session, cfg)
    base = measured if measured is not None else estimated
    return CostBasis(
        estimated_cny=estimated,
        measured_cny=measured,
        samples=samples,
        used_cny=base * cfg.cost_safety * factor,
        amortize_factor=factor,
        source="measured" if measured is not None else "estimated",
    )


# ---------------------------------------------------------------------------
# 价格
# ---------------------------------------------------------------------------


def _price_for(cost_cny: float, ypc: float, margin: float) -> int:
    if ypc <= 0:
        return 1
    return max(1, math.ceil(cost_cny / ypc / (1.0 - margin)))


@dataclass(frozen=True, slots=True)
class SolveGenerationPricing:
    """一道题的价格与成本.

    Attributes:
        mode: ``practice`` 或 ``correction``。
        feature: 费率表里的功能标识。
        price: 一道新题收多少 Credits。
        pricing_mode: ``auto``（按利润率）或 ``manual``。
        target_margin: 目标利润率。
        estimated_cost_cny: 定价用的每道题成本（含安全系数与摊入）。
        break_even_credits: 达到目标利润率的最低价。
        floor_credits: 不亏本（利润率 0）的最低价。
        below_cost: 价格低于不亏本价（手动价设低了）。
        yuan_per_credit: 每个 Credit 的保守收入。
        cost: 成本口径明细。
    """

    mode: str
    feature: str
    price: int
    pricing_mode: str
    target_margin: float
    estimated_cost_cny: float
    break_even_credits: int
    floor_credits: int
    below_cost: bool
    yuan_per_credit: float
    cost: CostBasis | None = field(default=None, compare=False)

    @property
    def margin(self) -> float:
        """按当前价格算的利润率."""
        revenue = self.price * self.yuan_per_credit
        if revenue <= 0:
            return 0.0
        return (revenue - self.estimated_cost_cny) / revenue

    def as_dict(self) -> dict[str, Any]:
        """接口里用的形状."""
        return {
            "mode": self.mode,
            "feature": self.feature,
            "price": self.price,
            "pricing_mode": self.pricing_mode,
            "estimated_cost_cny": round(self.estimated_cost_cny, 6),
            "break_even_credits": self.break_even_credits,
            "floor_credits": self.floor_credits,
            "target_margin": self.target_margin,
            "margin": round(self.margin, 4),
            "below_cost": self.below_cost,
        }


def _feature_for_mode(mode: str) -> str:
    if mode == "practice":
        return credit_service.FEATURE_SOLVE_PRACTICE
    if mode == "correction":
        return credit_service.FEATURE_SOLVE_CORRECTION
    raise ValueError(f"unknown solve billing mode: {mode}")


async def generation_pricing(
    session: AsyncSession, mode: str, cfg: Settings | None = None
) -> SolveGenerationPricing:
    """当前生效的题价、成本和利润率."""
    feature = _feature_for_mode(mode)
    cfg = cfg or await settings(session)
    ypc = await _yuan_per_credit(session)
    basis = await cost_basis(session, mode, cfg)
    break_even = _price_for(basis.used_cny, ypc, cfg.target_margin)
    floor = _price_for(basis.used_cny, ypc, 0.0)
    if cfg.pricing_mode == "manual":
        price = cfg.manual_practice_price if mode == "practice" else cfg.manual_correction_price
    else:
        price = break_even
    return SolveGenerationPricing(
        mode=mode,
        feature=feature,
        price=price,
        pricing_mode=cfg.pricing_mode,
        target_margin=cfg.target_margin,
        estimated_cost_cny=basis.used_cny,
        break_even_credits=break_even,
        floor_credits=floor,
        below_cost=price < floor,
        yuan_per_credit=ypc,
        cost=basis,
    )


async def configured_price(session: AsyncSession, mode: str) -> int:
    """当前一道题的价格（费率表、报价都用它）."""
    return (await generation_pricing(session, mode)).price


async def ink_extra_price(session: AsyncSession, cfg: Settings | None = None) -> int:
    """超出每题赠送次数后，一次手写识别的价格（同一利润率）."""
    cfg = cfg or await settings(session)
    if cfg.pricing_mode == "manual":
        from app.services.solve.ink_billing import DEFAULT_INK_PRICE

        raw = await get_config(session, "solve_ink_price_credits", default=DEFAULT_INK_PRICE)
        return _cfg_int(raw, DEFAULT_INK_PRICE, 1, 100_000)
    ypc = await _yuan_per_credit(session)
    return _price_for(cfg.ink_unit_cost * cfg.cost_safety, ypc, cfg.target_margin)


async def generation_prices(session: AsyncSession) -> dict[str, int]:
    """公开价格：两种题和一次额外手写识别."""
    cfg = await settings(session)
    return {
        "practice": (await generation_pricing(session, "practice", cfg)).price,
        "correction": (await generation_pricing(session, "correction", cfg)).price,
        "ink": await ink_extra_price(session, cfg),
    }


# ---------------------------------------------------------------------------
# 通行证
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PassOffer:
    """通行证报价."""

    enabled: bool
    days: int
    daily_cap: int
    price: int
    expected_ratio: float
    ratio_source: str
    margin: float
    worst_margin: float

    def as_dict(self) -> dict[str, Any]:
        """接口形状."""
        return {
            "enabled": self.enabled,
            "days": self.days,
            "daily_cap": self.daily_cap,
            "price": self.price,
            "expected_ratio": round(self.expected_ratio, 3),
            "ratio_source": self.ratio_source,
            "margin": round(self.margin, 4),
            "worst_margin": round(self.worst_margin, 4),
        }


async def _measured_pass_ratio(session: AsyncSession) -> tuple[float | None, int]:
    """到期通行证的实测使用率：用掉的题数 ÷ (天数 × 每天上限)."""
    now = datetime.now(UTC)
    passes = (
        await session.execute(
            select(
                CreditTransaction.user_id, CreditTransaction.created_at, CreditTransaction.detail
            )
            .where(CreditTransaction.reason == PASS_REASON)
            .order_by(CreditTransaction.created_at.desc())
            .limit(200)
        )
    ).all()
    ratios: list[float] = []
    for user_id, created_at, detail in passes:
        info = detail if isinstance(detail, dict) else {}
        try:
            expires = datetime.fromisoformat(str(info.get("expires_at")))
        except ValueError:
            continue
        if expires > now:
            continue
        capacity = int(info.get("days") or 0) * int(info.get("daily_cap") or 0)
        if capacity <= 0:
            continue
        used = await session.scalar(
            select(func.count())
            .select_from(CreditTransaction)
            .where(
                CreditTransaction.user_id == user_id,
                CreditTransaction.reason == PASS_USE_REASON,
                CreditTransaction.created_at >= created_at,
                CreditTransaction.created_at < expires,
            )
        )
        ratios.append(min(1.0, int(used or 0) / capacity))
    if len(ratios) < PASS_MEASURED_MIN:
        return None, len(ratios)
    return sum(ratios) / len(ratios), len(ratios)


async def pass_offer(session: AsyncSession, cfg: Settings | None = None) -> PassOffer:
    """考试季通行证的价格：按预计用量算到目标利润率；实测使用率够了就用实测（多留 10%）."""
    cfg = cfg or await settings(session)
    ypc = await _yuan_per_credit(session)
    basis = await cost_basis(session, "practice", cfg)
    measured, _n = await _measured_pass_ratio(session)
    ratio = min(1.0, measured * 1.1) if measured is not None else cfg.pass_expected_ratio
    capacity = cfg.pass_days * cfg.pass_daily_cap
    expected_cost = capacity * ratio * basis.used_cny
    if cfg.pricing_mode == "manual":
        price = cfg.manual_pass_price
    else:
        price = _price_for(expected_cost, ypc, cfg.target_margin)
    revenue = price * ypc
    margin = (revenue - expected_cost) / revenue if revenue > 0 else 0.0
    worst_cost = capacity * basis.used_cny
    worst = (revenue - worst_cost) / revenue if revenue > 0 else 0.0
    return PassOffer(
        enabled=cfg.pass_enabled,
        days=cfg.pass_days,
        daily_cap=cfg.pass_daily_cap,
        price=price,
        expected_ratio=ratio,
        ratio_source="measured" if measured is not None else "estimated",
        margin=margin,
        worst_margin=worst,
    )


async def active_pass(session: AsyncSession, user_id: uuid.UUID) -> dict[str, Any] | None:
    """本人正在生效的通行证（最晚到期的那张），没有为 None."""
    now = datetime.now(UTC)
    rows = (
        await session.execute(
            select(CreditTransaction.detail)
            .where(CreditTransaction.user_id == user_id, CreditTransaction.reason == PASS_REASON)
            .order_by(CreditTransaction.created_at.desc())
            .limit(20)
        )
    ).scalars()
    best: dict[str, Any] | None = None
    for detail in rows:
        info = detail if isinstance(detail, dict) else {}
        try:
            expires = datetime.fromisoformat(str(info.get("expires_at")))
        except ValueError:
            continue
        if expires > now and (best is None or expires > datetime.fromisoformat(best["expires_at"])):
            best = {
                "expires_at": expires.isoformat(),
                "daily_cap": int(info.get("daily_cap") or 0),
                "days": int(info.get("days") or 0),
            }
    return best


async def _count_today(session: AsyncSession, reason: str, user_id: uuid.UUID | None = None) -> int:
    start, end = today_bounds()
    stmt = (
        select(func.count())
        .select_from(CreditTransaction)
        .where(
            CreditTransaction.reason == reason,
            CreditTransaction.created_at >= start,
            CreditTransaction.created_at < end,
        )
    )
    if user_id is not None:
        stmt = stmt.where(CreditTransaction.user_id == user_id)
    return int(await session.scalar(stmt) or 0)


async def _lock_wallet(session: AsyncSession, user_id: uuid.UUID) -> CreditAccount:
    await credit_service.get_or_create_account(session, user_id=user_id)
    row = (
        await session.execute(
            select(CreditAccount)
            .where(CreditAccount.user_id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    return row


async def _zero_row(
    session: AsyncSession, *, user_id: uuid.UUID, reason: str, detail: dict[str, Any]
) -> None:
    """写一条 0 Credits 的用量流水（余额不变，「余额 == 流水之和」仍成立）."""
    account = await credit_service.get_or_create_account(session, user_id=user_id)
    session.add(
        CreditTransaction(
            user_id=user_id,
            delta=0,
            balance_after=account.balance,
            reason=reason,
            ref_key=f"{reason}:{uuid.uuid4().hex}",
            detail=detail,
        )
    )
    await session.flush()


async def buy_pass(session: AsyncSession, *, user: Any) -> dict[str, Any]:
    """用 Credits 买一张考试季通行证；已有通行证时从它到期那天接着算."""
    from app.services.access_service import STATE_TRIAL, get_access

    cfg = await settings(session)
    if not cfg.pass_enabled:
        raise BadRequest("考试季通行证暂未开放")
    if (await get_access(session, user)).state == STATE_TRIAL:
        raise BadRequest("激活账号后才能购买通行证；试用期每天的免费题照常可用")
    offer = await pass_offer(session, cfg)
    await _lock_wallet(session, user.id)
    await credit_service.can_afford(session, user_id=user.id, amount=offer.price)
    current = await active_pass(session, user.id)
    start = datetime.fromisoformat(current["expires_at"]) if current else datetime.now(UTC)
    expires = start + timedelta(days=offer.days)
    moved = await credit_service.spend(
        session,
        user_id=user.id,
        amount=offer.price,
        reason=PASS_REASON,
        ref_key=f"{PASS_REASON}:{uuid.uuid4().hex}",
        detail={
            "credits": offer.price,
            "days": offer.days,
            "daily_cap": offer.daily_cap,
            "expires_at": expires.isoformat(),
        },
    )
    if not moved:
        raise Conflict("刚才的请求还在处理，请再点一次")
    return {
        "expires_at": expires.isoformat(),
        "days": offer.days,
        "daily_cap": offer.daily_cap,
        "credits": offer.price,
    }


# ---------------------------------------------------------------------------
# 扣费
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Charge:
    """这一道题怎么付的.

    Attributes:
        kind: ``trial``（试用终身额度）/ ``free``（每日免费）/ ``pass``（通行证）/ ``paid``。
        credits: 实际扣了多少 Credits。
        mode: ``practice`` 或 ``correction``。
    """

    kind: str
    credits: int
    mode: str

    @property
    def skips_trial_gate(self) -> bool:
        """每日免费和通行证不再受试用终身额度限制."""
        return self.kind in ("free", "pass")

    def as_meta(self) -> dict[str, Any]:
        """写进题目 meta 的形状."""
        return {"kind": self.kind, "credits": self.credits, "mode": self.mode}


async def charge_problem(
    session: AsyncSession,
    *,
    user: Any,
    mode: str,
    ref_key: str | None = None,
) -> Charge:
    """一道新题怎么付：每日免费 → 通行证 → 扣 Credits（试用账号走终身额度，不扣钱）.

    钱包行先加锁，两次快速点击不会都算成同一道免费题。调用方在题目交付后提交事务；
    任何失败都随事务回滚（包括 0 Credits 的用量流水），学生不会白白用掉一次。

    Raises:
        ServiceUnavailable: 手动价低于成本（会亏本）。
        BadRequest: 余额不足或超出本月上限。
        Conflict: 同一个幂等键已经用过。
    """
    from app.services.access_service import STATE_TRIAL, get_access

    _feature_for_mode(mode)
    cfg = await settings(session)
    await _lock_wallet(session, user.id)
    trial = (await get_access(session, user)).state == STATE_TRIAL
    if mode == "practice" and cfg.daily_free > 0:
        mine = await _count_today(session, FREE_REASON, user.id)
        if (
            mine < cfg.daily_free
            and await _count_today(session, FREE_REASON) < cfg.daily_free_global_cap
        ):
            await _zero_row(session, user_id=user.id, reason=FREE_REASON, detail={"mode": mode})
            return Charge(kind="free", credits=0, mode=mode)
    if trial:
        return Charge(kind="trial", credits=0, mode=mode)
    current = await active_pass(session, user.id) if cfg.pass_enabled else None
    if current is not None and await _count_today(session, PASS_USE_REASON, user.id) < int(
        current["daily_cap"]
    ):
        await _zero_row(session, user_id=user.id, reason=PASS_USE_REASON, detail={"mode": mode})
        return Charge(kind="pass", credits=0, mode=mode)
    pricing = await generation_pricing(session, mode, cfg)
    if pricing.below_cost:
        raise ServiceUnavailable("AI 出题暂不可用：当前定价低于成本，请稍后再试")
    await credit_service.can_afford(session, user_id=user.id, amount=pricing.price)
    request_id = uuid.uuid4().hex
    moved = await credit_service.spend(
        session,
        user_id=user.id,
        amount=pricing.price,
        reason=_SPEND_REASONS[mode],
        ref_key=ref_key or f"solve_generate:{mode}:{request_id}:spend",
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
    return Charge(kind="paid", credits=pricing.price, mode=mode)


async def charge_generation(
    session: AsyncSession,
    *,
    user: Any,
    mode: str,
    ref_key: str | None = None,
) -> int:
    """旧调用形状：只返回扣了多少 Credits."""
    return (await charge_problem(session, user=user, mode=mode, ref_key=ref_key)).credits


async def ink_included(session: AsyncSession) -> int:
    """每道题赠送几次手写识别."""
    return (await settings(session)).ink_included


# ---------------------------------------------------------------------------
# 学生看到的与后台看到的
# ---------------------------------------------------------------------------


async def billing_summary(session: AsyncSession, user: Any) -> dict[str, Any]:
    """学生端：今天还剩几道免费、通行证、题价."""
    from app.services.access_service import STATE_TRIAL, get_access

    cfg = await settings(session)
    used = await _count_today(session, FREE_REASON, user.id)
    current = await active_pass(session, user.id) if cfg.pass_enabled else None
    pass_used = await _count_today(session, PASS_USE_REASON, user.id) if current else 0
    view = await credit_service.credit_view(session, user_id=user.id)
    offer = await pass_offer(session, cfg)
    return {
        "trial": (await get_access(session, user)).state == STATE_TRIAL,
        "daily_free": cfg.daily_free,
        "free_left": max(0, cfg.daily_free - used),
        "prices": await generation_prices(session),
        "ink_included": cfg.ink_included,
        "balance": view.balance,
        "pass": (
            {
                **current,
                "used_today": pass_used,
                "left_today": max(0, current["daily_cap"] - pass_used),
            }
            if current
            else None
        ),
        "pass_offer": {
            "enabled": offer.enabled,
            "days": offer.days,
            "daily_cap": offer.daily_cap,
            "price": offer.price,
        },
    }


@dataclass(frozen=True, slots=True)
class Economics:
    """后台看板."""

    data: dict[str, Any]


async def economics(session: AsyncSession) -> dict[str, Any]:
    """后台：定价明细，以及最近 30 天的真实收入、成本与利润率."""
    cfg = await settings(session)
    ypc = await _yuan_per_credit(session)
    practice = await generation_pricing(session, "practice", cfg)
    correction = await generation_pricing(session, "correction", cfg)
    offer = await pass_offer(session, cfg)
    since = datetime.now(UTC) - timedelta(days=30)
    rows = (
        await session.execute(
            select(
                CreditTransaction.reason,
                func.count(),
                func.coalesce(func.sum(CreditTransaction.delta), 0),
            )
            .where(
                CreditTransaction.created_at >= since,
                CreditTransaction.reason.in_(
                    [
                        FREE_REASON,
                        PASS_USE_REASON,
                        PASS_REASON,
                        "solve_ink_spend",
                        *_SPEND_REASONS.values(),
                    ]
                ),
            )
            .group_by(CreditTransaction.reason)
        )
    ).all()
    by_reason = {reason: (int(n), -int(total)) for reason, n, total in rows}
    revenue_credits = sum(
        by_reason.get(r, (0, 0))[1]
        for r in (*_SPEND_REASONS.values(), PASS_REASON, "solve_ink_spend")
    )
    problems = sum(
        by_reason.get(r, (0, 0))[0]
        for r in (*_SPEND_REASONS.values(), FREE_REASON, PASS_USE_REASON)
    )
    measured_cost = await _real_cost_30d(session, cfg)
    revenue_cny = revenue_credits * ypc
    margin = (revenue_cny - measured_cost) / revenue_cny if revenue_cny > 0 else None
    return {
        "settings": {
            "pricing_mode": cfg.pricing_mode,
            "target_margin": cfg.target_margin,
            "cost_safety": cfg.cost_safety,
            "amortize_free": cfg.amortize_free,
            "daily_free": cfg.daily_free,
            "ink_included": cfg.ink_included,
        },
        "yuan_per_credit": ypc,
        "practice": _pricing_view(practice),
        "correction": _pricing_view(correction),
        "ink_extra_price": await ink_extra_price(session, cfg),
        "pass": offer.as_dict(),
        "last_30_days": {
            "paid_problems": sum(by_reason.get(r, (0, 0))[0] for r in _SPEND_REASONS.values()),
            "free_problems": by_reason.get(FREE_REASON, (0, 0))[0],
            "pass_problems": by_reason.get(PASS_USE_REASON, (0, 0))[0],
            "passes_sold": by_reason.get(PASS_REASON, (0, 0))[0],
            "problems": problems,
            "revenue_credits": revenue_credits,
            "revenue_cny": round(revenue_cny, 4),
            "cost_cny": round(measured_cost, 4),
            "margin": None if margin is None else round(margin, 4),
            "below_target": margin is not None and margin < cfg.target_margin,
        },
    }


def _pricing_view(p: SolveGenerationPricing) -> dict[str, Any]:
    basis = p.cost
    return {
        **p.as_dict(),
        "cost_source": basis.source if basis else "estimated",
        "estimated_raw_cny": round(basis.estimated_cny, 6) if basis else None,
        "measured_raw_cny": (
            round(basis.measured_cny, 6) if basis and basis.measured_cny is not None else None
        ),
        "samples": basis.samples if basis else 0,
        "amortize_factor": round(basis.amortize_factor, 3) if basis else 1.0,
    }


async def _real_cost_30d(session: AsyncSession, cfg: Settings) -> float:
    """最近 30 天记下的全部模型与手写识别成本（出题 meta + 题内事件）."""
    from app.models.solve import SolveEvent, SolveProblem

    since = datetime.now(UTC) - timedelta(days=30)
    total = 0.0
    for meta in (
        await session.execute(
            select(SolveProblem.meta).where(
                SolveProblem.source == "ai", SolveProblem.created_at >= since
            )
        )
    ).scalars():
        cost = meta.get("cost") if isinstance(meta, dict) else None
        if isinstance(cost, dict) and isinstance(cost.get("cost_cny"), int | float):
            total += float(cost["cost_cny"])
    for payload in (
        await session.execute(
            select(SolveEvent.payload).where(
                SolveEvent.kind == "ai_cost", SolveEvent.created_at >= since
            )
        )
    ).scalars():
        if isinstance(payload, dict) and isinstance(payload.get("cost_cny"), int | float):
            total += float(payload["cost_cny"])
    return total
