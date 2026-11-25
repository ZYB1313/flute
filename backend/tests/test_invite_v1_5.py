"""v1.5 referral: optional invite code, Credits bonuses, first-parse gate, caps."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.main import create_app
from app.models.credit import CreditAccount, CreditTransaction
from app.models.enums import UserRole, UserStatus
from app.models.self_build import ParseJob
from app.models.user import User
from app.services import invite_service
from app.services.credit_service import get_or_create_account


async def _user(session: AsyncSession, email: str) -> User:
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    return user


async def _success_job(session: AsyncSession, user: User) -> ParseJob:
    job = ParseJob(user_id=user.id, status="success", stage="done")
    session.add(job)
    await session.flush()
    return job


async def _balance(session: AsyncSession, user_id) -> int:
    row = await session.scalar(
        select(CreditAccount).where(CreditAccount.user_id == user_id)
    )
    return row.balance if row else 0


async def _invariant(session: AsyncSession, user_id) -> None:
    account = await session.scalar(
        select(CreditAccount).where(CreditAccount.user_id == user_id)
    )
    total = await session.scalar(
        select(func.coalesce(func.sum(CreditTransaction.delta), 0)).where(
            CreditTransaction.user_id == user_id
        )
    )
    assert account is not None
    assert account.balance == int(total or 0)


@pytest.mark.asyncio
async def test_ensure_code_unique_and_stable(session: AsyncSession) -> None:
    a = await _user(session, "inv-a@example.com")
    b = await _user(session, "inv-b@example.com")
    ca = await invite_service.ensure_invite_code(session, user=a)
    cb = await invite_service.ensure_invite_code(session, user=b)
    assert ca and cb and ca != cb
    # Re-read returns the same code (no churn).
    assert await invite_service.ensure_invite_code(session, user=a) == ca


@pytest.mark.asyncio
async def test_registration_binds_and_grants_invitee(session: AsyncSession) -> None:
    inviter = await _user(session, "inviter@example.com")
    code = await invite_service.ensure_invite_code(session, user=inviter)
    invitee = await _user(session, "invitee@example.com")
    await get_or_create_account(session, user_id=invitee.id)
    before = await _balance(session, invitee.id)
    res = await invite_service.apply_invite_at_registration(
        session, user=invitee, invite_code=code
    )
    assert res["inviter_id"] == str(inviter.id)
    assert invitee.invited_by_id == inviter.id
    after = await _balance(session, invitee.id)
    assert after - before == res["invitee_credits"] > 0
    await _invariant(session, invitee.id)


@pytest.mark.asyncio
async def test_unknown_or_blank_code_is_noop(session: AsyncSession) -> None:
    invitee = await _user(session, "noop@example.com")
    await get_or_create_account(session, user_id=invitee.id)
    before = await _balance(session, invitee.id)
    for bad in ("", "   ", "ZZZZZZZZ"):
        res = await invite_service.apply_invite_at_registration(
            session, user=invitee, invite_code=bad
        )
        assert res["inviter_id"] is None
    assert await _balance(session, invitee.id) == before
    assert invitee.invited_by_id is None


@pytest.mark.asyncio
async def test_self_invite_is_noop(session: AsyncSession) -> None:
    u = await _user(session, "self@example.com")
    code = await invite_service.ensure_invite_code(session, user=u)
    res = await invite_service.apply_invite_at_registration(
        session, user=u, invite_code=code
    )
    assert res["inviter_id"] is None
    assert u.invited_by_id is None


@pytest.mark.asyncio
async def test_inviter_paid_only_on_first_success(session: AsyncSession) -> None:
    inviter = await _user(session, "pay-inviter@example.com")
    code = await invite_service.ensure_invite_code(session, user=inviter)
    invitee = await _user(session, "pay-invitee@example.com")
    await invite_service.apply_invite_at_registration(
        session, user=invitee, invite_code=code
    )
    await get_or_create_account(session, user_id=inviter.id)
    before = await _balance(session, inviter.id)
    # No success job yet -> nothing.
    assert await invite_service.maybe_reward_inviter(session, invitee=invitee) == 0
    job1 = await _success_job(session, invitee)
    paid = await invite_service.maybe_reward_inviter(
        session, invitee=invitee, exclude_job_id=job1.id
    )
    assert paid > 0
    assert await _balance(session, inviter.id) - before == paid
    # Re-delivery / retry of the SAME job pays nothing extra.
    assert (
        await invite_service.maybe_reward_inviter(
            session, invitee=invitee, exclude_job_id=job1.id
        )
        == 0
    )
    job2 = await _success_job(session, invitee)  # second success
    assert (
        await invite_service.maybe_reward_inviter(
            session, invitee=invitee, exclude_job_id=job2.id
        )
        == 0
    )
    await _invariant(session, inviter.id)


@pytest.mark.asyncio
async def test_inviter_cap_bounds_total(session: AsyncSession) -> None:
    from app.services.config_service import set_config

    await set_config(session, "invite_inviter_cap_credits", 100)
    inviter = await _user(session, "cap-inviter@example.com")
    code = await invite_service.ensure_invite_code(session, user=inviter)
    await get_or_create_account(session, user_id=inviter.id)
    total = 0
    for i in range(3):
        invitee = await _user(session, f"cap-invitee{i}@example.com")
        await invite_service.apply_invite_at_registration(
            session, user=invitee, invite_code=code
        )
        job = await _success_job(session, invitee)
        total += await invite_service.maybe_reward_inviter(
            session, invitee=invitee, exclude_job_id=job.id
        )
    assert total <= 100
    await _invariant(session, inviter.id)


@pytest.mark.asyncio
async def test_overview_counts(session: AsyncSession) -> None:
    inviter = await _user(session, "ov-inviter@example.com")
    code = await invite_service.ensure_invite_code(session, user=inviter)
    converted = await _user(session, "ov-conv@example.com")
    pending = await _user(session, "ov-pend@example.com")
    for u in (converted, pending):
        await invite_service.apply_invite_at_registration(
            session, user=u, invite_code=code
        )
    job = await _success_job(session, converted)
    await invite_service.maybe_reward_inviter(
        session, invitee=converted, exclude_job_id=job.id
    )
    ov = await invite_service.invite_overview(session, user=inviter)
    assert ov["code"] == code
    assert ov["invitee_count"] == 2
    assert ov["converted_count"] == 1
    assert ov["earned_credits"] > 0


@pytest.fixture
async def client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db] = _override_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_overview_route_returns_code(client: AsyncClient, session: AsyncSession) -> None:
    """Route-level: CurrentUser is an AuthContext, the handler must load the ORM row."""
    user = await _user(session, "route-invitee@example.com")
    sent = await client.post(
        "/api/v1/auth/send-code", json={"email": user.email, "purpose": "login"}
    )
    assert sent.status_code == 200, sent.text
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": user.email, "code": sent.json()["data"]["dev_code"]},
    )
    assert login.status_code == 200, login.text
    tok = login.json()["data"]["access_token"]
    ov = await client.get(
        "/api/v1/invite/overview", headers={"Authorization": f"Bearer {tok}"}
    )
    assert ov.status_code == 200, ov.text
    data = ov.json()["data"]
    assert data["code"]
    assert data["enabled"] is True
