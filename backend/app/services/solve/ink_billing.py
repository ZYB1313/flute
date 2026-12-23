"""V3.5.0 手写识别计费：每次成功识别扣一次，试用账号累计 3 次且同样扣费.

默认价按轻量模型较贵一档（0.04 元/次）、最便宜套餐的每 Credit 收入和 40% 毛利率倒推：
0.04 / 0.6 / (29.90 / 20000) ≈ 45。运营可在后台改价或整体关闭。
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import NotFound, SolveTrialLimit
from app.models.credit import CreditAccount, CreditTransaction
from app.services import credit_service
from app.services.config_service import get_config

__all__ = [
    "DEFAULT_INK_PRICE",
    "INK_TRIAL_LIMIT",
    "InkQuote",
    "charge_ink",
    "ink_price",
    "ink_quote",
    "reserve_ink",
]

DEFAULT_INK_PRICE: Final[int] = 45
INK_TRIAL_LIMIT: Final[int] = 3
_REASON: Final[str] = "solve_ink_spend"


@dataclass(frozen=True, slots=True)
class InkQuote:
    """What one recognition costs this account right now.

    Attributes:
        enabled: switched on by the operator and credentials are present.
        price: Credits per successful recognition.
        balance: current wallet balance.
        trial_left: remaining lifetime uses for a trial account, else None.
    """

    enabled: bool
    price: int
    balance: int
    trial_left: int | None

    def as_dict(self) -> dict[str, Any]:
        """Return the wire shape."""
        return asdict(self)


async def ink_price(session: AsyncSession) -> int:
    """Credits per successful recognition (never below 1: the ledger counts uses)."""
    raw = await get_config(session, "solve_ink_price_credits", default=DEFAULT_INK_PRICE)
    try:
        return max(1, min(100_000, int(raw)))
    except (TypeError, ValueError):
        return DEFAULT_INK_PRICE


async def _enabled(session: AsyncSession) -> bool:
    settings = get_settings()
    switched_on = await get_config(session, "solve_ink_enabled", default=True)
    return bool(switched_on and settings.simpletex_app_id and settings.simpletex_app_secret)


async def _trial_left(session: AsyncSession, user: Any) -> int | None:
    from app.services.access_service import STATE_TRIAL, get_access

    if (await get_access(session, user)).state != STATE_TRIAL:
        return None
    used = await session.scalar(
        select(func.count())
        .select_from(CreditTransaction)
        .where(CreditTransaction.user_id == user.id, CreditTransaction.reason == _REASON)
    )
    return max(0, INK_TRIAL_LIMIT - int(used or 0))


async def ink_quote(session: AsyncSession, user: Any) -> InkQuote:
    """Price, balance and remaining trial uses, for display before spending."""
    view = await credit_service.credit_view(session, user_id=user.id)
    return InkQuote(
        enabled=await _enabled(session),
        price=await ink_price(session),
        balance=view.balance,
        trial_left=await _trial_left(session, user),
    )


async def reserve_ink(session: AsyncSession, user: Any) -> int:
    """Lock the wallet and make sure one recognition may be paid for.

    The row lock is held until the caller commits, so two quick taps can
    neither overdraw the wallet nor slip past the trial limit.

    Args:
        session: request transaction.
        user: authenticated account.

    Returns:
        int: the price to charge once something was recognised.

    Raises:
        NotFound: the feature is switched off.
        SolveTrialLimit: a trial account used its three recognitions.
        BadRequest: not enough Credits.
    """
    if not await _enabled(session):
        raise NotFound("手写识别尚未开通")
    await credit_service.get_or_create_account(session, user_id=user.id)
    await session.execute(
        select(CreditAccount)
        .where(CreditAccount.user_id == user.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if await _trial_left(session, user) == 0:
        raise SolveTrialLimit(f"试用期的 {INK_TRIAL_LIMIT} 次手写识别已用完，激活后可继续使用")
    price = await ink_price(session)
    await credit_service.can_afford(session, user_id=user.id, amount=price)
    return price


async def charge_ink(session: AsyncSession, user: Any, price: int) -> None:
    """Charge one successful recognition; the ledger row is also the use counter."""
    await credit_service.spend(
        session,
        user_id=user.id,
        amount=price,
        reason=_REASON,
        ref_key=f"solve_ink:{uuid.uuid4().hex}",
        detail={"feature": credit_service.FEATURE_SOLVE_INK, "credits": price},
    )
