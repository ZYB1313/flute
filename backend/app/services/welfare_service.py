"""Site-wide welfare campaign: one configurable Credits gift per account and round.

The campaign lives in ``site_config``; a successful claim writes the normal
Credit ledger with a campaign-scoped ``ref_key``. The ledger's unique
``(user_id, ref_key)`` constraint is the idempotency guarantee, so no extra
claim table is needed and repeated clicks cannot grant twice.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, ErrorCode
from app.models.credit import CreditAccount, CreditTransaction
from app.services import credit_service
from app.services.config_service import get_config

__all__ = [
    "DEFAULT_WELFARE_BUTTON_TEXT",
    "DEFAULT_WELFARE_CREDITS",
    "DEFAULT_WELFARE_MESSAGE",
    "DEFAULT_WELFARE_TITLE",
    "WELFARE_AUDIENCES",
    "WELFARE_REASON",
    "claim",
    "current_campaign",
    "status_for_user",
]

WELFARE_REASON: Final[str] = "welfare_grant"
WELFARE_AUDIENCES: Final[tuple[str, ...]] = ("all", "trial", "activated")
DEFAULT_WELFARE_CREDITS: Final[int] = 200
DEFAULT_WELFARE_TITLE: Final[str] = "福利来啦"
DEFAULT_WELFARE_MESSAGE: Final[str] = "感谢你的支持，点击领取专属 Credits 福利。"
DEFAULT_WELFARE_BUTTON_TEXT: Final[str] = "领取福利"
MAX_WELFARE_CREDITS: Final[int] = 1_000_000


def _int_value(raw: Any, default: int) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _ref_key(campaign_id: str) -> str:
    return f"welfare:{campaign_id}"


async def current_campaign(session: AsyncSession) -> dict[str, Any] | None:
    """Return the active campaign configuration, or None when closed/expired."""
    enabled = bool(await get_config(session, "welfare_enabled", default=False))
    campaign_id = str(await get_config(session, "welfare_campaign_id", default="") or "").strip()
    if not enabled or not campaign_id:
        return None
    expires_at = _int_value(
        await get_config(session, "welfare_expires_at", default=0),
        0,
    )
    if expires_at > 0 and int(datetime.now(UTC).timestamp() * 1000) >= expires_at:
        return None
    credits_amount = _int_value(
        await get_config(session, "welfare_credits", default=DEFAULT_WELFARE_CREDITS),
        DEFAULT_WELFARE_CREDITS,
    )
    credits_amount = max(1, min(MAX_WELFARE_CREDITS, credits_amount))
    audience = str(
        await get_config(session, "welfare_audience", default="all") or "all"
    ).strip()
    if audience not in WELFARE_AUDIENCES:
        audience = "all"
    title = str(await get_config(session, "welfare_title", default="") or "").strip()
    message = str(await get_config(session, "welfare_message", default="") or "").strip()
    button_text = str(
        await get_config(session, "welfare_button_text", default="") or ""
    ).strip()
    return {
        "campaign_id": campaign_id,
        "title": title[:80] or DEFAULT_WELFARE_TITLE,
        "message": message[:1000] or DEFAULT_WELFARE_MESSAGE,
        "button_text": button_text[:30] or DEFAULT_WELFARE_BUTTON_TEXT,
        "credits": credits_amount,
        "audience": audience,
        "expires_at": expires_at if expires_at > 0 else None,
    }


async def _is_eligible(session: AsyncSession, user: Any, audience: str) -> bool:
    if audience == "all":
        return True
    from app.services.access_service import get_access

    return (await get_access(session, user)).state == audience


async def _claim_transaction(
    session: AsyncSession, user_id: uuid.UUID, campaign_id: str
) -> CreditTransaction | None:
    return await session.scalar(
        select(CreditTransaction).where(
            CreditTransaction.user_id == user_id,
            CreditTransaction.ref_key == _ref_key(campaign_id),
        )
    )


def _claimed_result(tx: CreditTransaction, balance: int) -> dict[str, Any]:
    return {
        "claimed": True,
        "already_claimed": True,
        "credits": tx.delta,
        "balance": balance,
        "reason": WELFARE_REASON,
    }


async def status_for_user(session: AsyncSession, user: Any) -> dict[str, Any]:
    """Project the active campaign for one account without clearing a claim."""
    campaign = await current_campaign(session)
    if campaign is None:
        return {"active": False}
    if not await _is_eligible(session, user, campaign["audience"]):
        return {"active": False}
    claimed_tx = await _claim_transaction(session, user.id, campaign["campaign_id"])
    return {
        "active": True,
        **campaign,
        "claimed": claimed_tx is not None,
        "credits": claimed_tx.delta if claimed_tx is not None else campaign["credits"],
    }


async def claim(session: AsyncSession, user: Any, *, campaign_id: str) -> dict[str, Any]:
    """Grant the current campaign's Credits to one account at most once.

    Raises:
        BadRequest: campaign closed, replaced, expired, or audience mismatch.
    """
    user_id = user.id
    campaign = await current_campaign(session)
    if campaign is None or campaign["campaign_id"] != campaign_id:
        raise BadRequest("福利活动已结束或已更新", code=ErrorCode.BAD_REQUEST)
    if not await _is_eligible(session, user, campaign["audience"]):
        raise BadRequest("当前账号不符合领取条件", code=ErrorCode.BAD_REQUEST)
    existing = await _claim_transaction(session, user_id, campaign_id)
    if existing is None:
        await credit_service.get_or_create_account(session, user_id=user_id)
        # Serialise two simultaneous clicks from the same account before the
        # ledger idempotency check, so the balance cache cannot lose an update.
        await session.execute(
            select(CreditAccount)
            .where(CreditAccount.user_id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        existing = await _claim_transaction(session, user_id, campaign_id)
    if existing is not None:
        view = await credit_service.credit_view(session, user_id=user_id)
        return _claimed_result(existing, view.balance)

    moved = await credit_service.grant(
        session,
        user_id=user_id,
        amount=campaign["credits"],
        reason=WELFARE_REASON,
        ref_key=_ref_key(campaign_id),
        detail={
            "campaign_id": campaign_id,
            "title": campaign["title"],
            "credits": campaign["credits"],
        },
    )
    if not moved:
        existing = await _claim_transaction(session, user_id, campaign_id)
        if existing is not None:
            view = await credit_service.credit_view(session, user_id=user_id)
            return _claimed_result(existing, view.balance)
        raise BadRequest("福利领取失败，请稍后再试", code=ErrorCode.BAD_REQUEST)
    view = await credit_service.credit_view(session, user_id=user_id)
    return {
        "claimed": True,
        "already_claimed": False,
        "credits": campaign["credits"],
        "balance": view.balance,
        "reason": WELFARE_REASON,
    }
