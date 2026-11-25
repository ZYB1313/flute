"""Referral / invite (v1.5).

Design (see docs/付费体系与渠道预留方案.md §7, adapted to Credits)
------------------------------------------------------------------
* Rewards are **Credits**, never cash: bounded compute cost, and the invitee
  stays in-product to spend them.
* The invitee's bonus lands at registration; the **inviter is only paid after
  the invitee's FIRST successful parse**, so empty signups earn nothing.
* A per-inviter cumulative cap bounds total campaign cost.
* Every movement goes through :func:`credit_service.grant` with a stable
  ``ref_key``, so a retried registration or a re-delivered parse completion can
  never pay twice.

The invite code is the user's own reusable share code (one per account), minted
lazily the first time they open the invite panel. Registration accepts it as an
OPTIONAL field; an unknown code is ignored, never a hard error, so a typo cannot
block a paying signup.
"""

from __future__ import annotations

import logging
import secrets
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.credit import (
    DEFAULT_INVITE_INVITEE_CREDITS,
    DEFAULT_INVITE_INVITER_CAP_CREDITS,
    DEFAULT_INVITE_INVITER_CREDITS,
    CreditTransaction,
)
from app.models.self_build import ParseJob
from app.models.user import User
from app.services import credit_service
from app.services.config_service import get_config

logger = logging.getLogger("kbsite.invite")

__all__ = [
    "REASON_INVITEE",
    "REASON_INVITER",
    "apply_invite_at_registration",
    "ensure_invite_code",
    "invite_overview",
    "maybe_reward_inviter",
    "resolve_inviter",
]

REASON_INVITEE = "invite_bonus_invitee"
REASON_INVITER = "invite_bonus_inviter"

#: Unambiguous alphabet (no 0/O/1/I) so a code read aloud or retyped survives.
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_CODE_LEN = 8


async def _int_cfg(session: AsyncSession, key: str, default: int) -> int:
    raw = await get_config(session, key, default=default)
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return default


async def _enabled(session: AsyncSession) -> bool:
    raw = await get_config(session, "invite_enabled", default=True)
    return str(raw).lower() not in ("0", "false", "off", "no")


async def ensure_invite_code(session: AsyncSession, *, user: User) -> str:
    """Return the user's share code, minting one on first use.

    Args:
        session: database session.
        user: the owner.

    Returns:
        str: the (unique) invite code.
    """
    if user.invite_code:
        return user.invite_code
    for _ in range(8):
        candidate = "".join(secrets.choice(_ALPHABET) for _ in range(_CODE_LEN))
        clash = await session.scalar(
            select(User.id).where(User.invite_code == candidate)
        )
        if clash is None:
            user.invite_code = candidate
            await session.flush()
            return candidate
    # Astronomically unlikely; fall back to a uuid-derived code.
    user.invite_code = uuid.uuid4().hex[:_CODE_LEN].upper()
    await session.flush()
    return user.invite_code


async def resolve_inviter(session: AsyncSession, *, code: str) -> User | None:
    """Look up an inviter by share code; None when blank/unknown/disabled."""
    code = (code or "").strip().upper()
    if not code or not await _enabled(session):
        return None
    return (
        await session.execute(select(User).where(User.invite_code == code))
    ).scalar_one_or_none()


async def apply_invite_at_registration(
    session: AsyncSession, *, user: User, invite_code: str
) -> dict[str, Any]:
    """Bind the inviter and grant the invitee bonus at signup.

    An unknown/blank code, a self-reference, or a disabled campaign is a no-op
    (registration must never fail on the optional field).

    Returns:
        dict: ``{"inviter_id", "invitee_credits"}`` for the response/audit.
    """
    result: dict[str, Any] = {"inviter_id": None, "invitee_credits": 0}
    inviter = await resolve_inviter(session, code=invite_code)
    if inviter is None or inviter.id == user.id:
        return result
    user.invited_by_id = inviter.id
    bonus = await _int_cfg(
        session, "invite_invitee_credits", DEFAULT_INVITE_INVITEE_CREDITS
    )
    if bonus:
        await credit_service.grant(
            session,
            user_id=user.id,
            amount=bonus,
            reason=REASON_INVITEE,
            ref_key="invite:invitee",
            detail={"inviter_id": str(inviter.id), "credits": bonus},
        )
        result["invitee_credits"] = bonus
    result["inviter_id"] = str(inviter.id)
    return result


async def maybe_reward_inviter(
    session: AsyncSession, *, invitee: User, exclude_job_id: uuid.UUID | None = None
) -> int:
    """Pay the inviter once, on the invitee's FIRST successful parse.

    Idempotent via ``ref_key=invite:inviter:{invitee_id}`` and gated on "no OTHER
    success job exists", so retries / re-deliveries pay nothing extra. The caller
    (parse task) passes ``exclude_job_id`` because it invokes this right after
    marking the current job success. Respects the per-inviter cumulative cap.

    Returns:
        int: Credits actually granted this call (0 when not applicable).
    """
    if invitee.invited_by_id is None or not await _enabled(session):
        return 0
    # Must have at least one successful parse at all.
    any_success = await session.scalar(
        select(func.count())
        .select_from(ParseJob)
        .where(ParseJob.user_id == invitee.id, ParseJob.status == "success")
    )
    if int(any_success or 0) == 0:
        return 0
    # Only the FIRST successful parse triggers the reward.
    cond = [ParseJob.user_id == invitee.id, ParseJob.status == "success"]
    if exclude_job_id is not None:
        cond.append(ParseJob.id != exclude_job_id)
    earlier = await session.scalar(select(func.count()).select_from(ParseJob).where(*cond))
    if int(earlier or 0) > 0:
        return 0
    inviter_id = invitee.invited_by_id
    already = await session.scalar(
        select(CreditTransaction.id).where(
            CreditTransaction.user_id == inviter_id,
            CreditTransaction.ref_key == f"invite:inviter:{invitee.id}",
        )
    )
    if already is not None:
        return 0
    per = await _int_cfg(
        session, "invite_inviter_credits", DEFAULT_INVITE_INVITER_CREDITS
    )
    cap = await _int_cfg(
        session, "invite_inviter_cap_credits", DEFAULT_INVITE_INVITER_CAP_CREDITS
    )
    earned = await session.scalar(
        select(func.coalesce(func.sum(CreditTransaction.delta), 0)).where(
            CreditTransaction.user_id == inviter_id,
            CreditTransaction.reason == REASON_INVITER,
        )
    )
    room = max(0, cap - int(earned or 0))
    amount = min(per, room)
    if amount <= 0:
        return 0
    moved = await credit_service.grant(
        session,
        user_id=inviter_id,
        amount=amount,
        reason=REASON_INVITER,
        ref_key=f"invite:inviter:{invitee.id}",
        detail={"invitee_id": str(invitee.id), "credits": amount},
    )
    return amount if moved else 0


async def invite_overview(session: AsyncSession, *, user: User) -> dict[str, Any]:
    """The invite panel payload: my code, link, counts and earned Credits."""
    code = await ensure_invite_code(session, user=user)
    invitees = (
        await session.execute(
            select(User.id).where(User.invited_by_id == user.id)
        )
    ).scalars().all()
    invitee_ids = list(invitees)
    converted = 0
    if invitee_ids:
        converted = int(
            await session.scalar(
                select(func.count(func.distinct(ParseJob.user_id)))
                .where(
                    ParseJob.user_id.in_(invitee_ids),
                    ParseJob.status == "success",
                )
            )
            or 0
        )
    earned = int(
        await session.scalar(
            select(func.coalesce(func.sum(CreditTransaction.delta), 0)).where(
                CreditTransaction.user_id == user.id,
                CreditTransaction.reason == REASON_INVITER,
            )
        )
        or 0
    )
    cap = await _int_cfg(
        session, "invite_inviter_cap_credits", DEFAULT_INVITE_INVITER_CAP_CREDITS
    )
    per = await _int_cfg(
        session, "invite_inviter_credits", DEFAULT_INVITE_INVITER_CREDITS
    )
    invitee_bonus = await _int_cfg(
        session, "invite_invitee_credits", DEFAULT_INVITE_INVITEE_CREDITS
    )
    return {
        "enabled": await _enabled(session),
        "code": code,
        "invitee_count": len(invitee_ids),
        "converted_count": converted,
        "earned_credits": earned,
        "cap_credits": cap,
        "inviter_credits_per_invite": per,
        "invitee_credits": invitee_bonus,
    }
