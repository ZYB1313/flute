"""发福利：配置、可见性与每轮每人一次 Credits 发放。"""

from __future__ import annotations

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest
from app.models.credit import CreditTransaction
from app.models.enums import UserRole, UserStatus
from app.models.user import User
from app.services import config_service, credit_service, welfare_service


async def _user(session: AsyncSession, email: str) -> User:
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    return user


async def _enable(session: AsyncSession, campaign_id: str, credits_amount: int = 321) -> None:
    await config_service.set_config(session, "welfare_enabled", True)
    await config_service.set_config(session, "welfare_campaign_id", campaign_id)
    await config_service.set_config(session, "welfare_credits", credits_amount)
    await config_service.set_config(session, "welfare_title", "测试福利")
    await config_service.set_config(session, "welfare_message", "点一下领取")
    await config_service.set_config(session, "welfare_audience", "all")
    await config_service.set_config(session, "welfare_expires_at", 0)


@pytest.mark.asyncio
async def test_welfare_claim_is_idempotent_and_new_round_regrants(session: AsyncSession) -> None:
    user = await _user(session, email="welfare-once@example.com")
    await _enable(session, "round-1")
    before = await credit_service.credit_view(session, user_id=user.id)
    status = await welfare_service.status_for_user(session, user)
    assert status["active"] is True
    assert status["claimed"] is False
    assert status["credits"] == 321
    assert status["title"] == "测试福利"

    first = await welfare_service.claim(session, user, campaign_id="round-1")
    assert first["claimed"] is True
    assert first["already_claimed"] is False
    assert first["credits"] == 321
    assert first["balance"] == before.balance + 321

    second = await welfare_service.claim(session, user, campaign_id="round-1")
    assert second["already_claimed"] is True
    assert second["credits"] == 321
    assert second["balance"] == first["balance"]
    count = await session.scalar(
        select(func.count())
        .select_from(CreditTransaction)
        .where(
            CreditTransaction.user_id == user.id,
            CreditTransaction.reason == welfare_service.WELFARE_REASON,
        )
    )
    assert count == 1

    await _enable(session, "round-2", credits_amount=88)
    assert (await welfare_service.status_for_user(session, user))["claimed"] is False
    third = await welfare_service.claim(session, user, campaign_id="round-2")
    assert third["already_claimed"] is False
    assert third["balance"] == first["balance"] + 88


@pytest.mark.asyncio
async def test_welfare_closed_expired_or_stale_round_is_rejected(session: AsyncSession) -> None:
    user = await _user(session, email="welfare-expired@example.com")
    await _enable(session, "round-1")
    await config_service.set_config(session, "welfare_expires_at", 1)
    assert await welfare_service.current_campaign(session) is None
    assert (await welfare_service.status_for_user(session, user)) == {"active": False}
    with pytest.raises(BadRequest):
        await welfare_service.claim(session, user, campaign_id="round-1")

    await _enable(session, "round-2")
    with pytest.raises(BadRequest):
        await welfare_service.claim(session, user, campaign_id="round-1")

    await config_service.set_config(session, "welfare_enabled", False)
    assert (await welfare_service.status_for_user(session, user)) == {"active": False}


def test_welfare_endpoints_are_mounted() -> None:
    from app.core.config import get_settings
    from app.main import create_app

    prefix = get_settings().api_prefix
    paths = {r.path for r in create_app().routes if isinstance(r, APIRoute)}
    assert f"{prefix}/welfare/current" in paths
    assert f"{prefix}/welfare/claim" in paths
