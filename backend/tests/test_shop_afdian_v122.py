"""v1.2.2: afdian top-up channel end-to-end resilience + admin JSON config coercion.

Pinned behaviours
-----------------
1. Admin textareas submit JSON-typed keys as *strings*; they must be parsed on
   write, not stored verbatim (a stored string is silently ignored by readers).
2. Afdian top-up orders get a 24h window (buyers sponsor hours later) and are
   exempt from the stale-order canceller (a slow payment must not drop).
3. A lost webhook is recoverable: polling pulls the platform order list and
   settles by email + exact amount, scoped to the signed-in buyer.
4. ``GET /shop/my-orders`` returns only the caller's own top-up orders.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest
from app.models.enums import PaymentChannel, PaymentOrderStatus, UserRole, UserStatus
from app.models.payment import PaymentOrder
from app.models.user import User
from app.services import afdian_service, config_service, shop_service
from app.services.credit_service import get_or_create_account


async def _user(session: AsyncSession, email: str) -> User:
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    await get_or_create_account(session, user_id=user.id)
    return user


# ---------------------------------------------------------------------------
# 1. JSON-typed config keys accept string submissions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_blacklist_string_submission_is_parsed(session: AsyncSession) -> None:
    await config_service.set_config(
        session, "trial_email_domain_blacklist", '["mailinator.com", "yopmail.com"]'
    )
    stored = await config_service.get_config(session, "trial_email_domain_blacklist")
    assert stored == ["mailinator.com", "yopmail.com"]


@pytest.mark.asyncio
async def test_mail_template_string_submission_is_parsed(session: AsyncSession) -> None:
    await config_service.set_config(
        session,
        "trial_mail_expiring_template",
        '{"subject": "hi {site}", "body": "left {days_left}"}',
    )
    stored = await config_service.get_config(session, "trial_mail_expiring_template")
    assert isinstance(stored, dict)
    assert stored["subject"] == "hi {site}"


@pytest.mark.asyncio
async def test_invalid_json_string_is_rejected(session: AsyncSession) -> None:
    with pytest.raises(BadRequest):
        await config_service.set_config(session, "trial_email_domain_blacklist", "not json")
    with pytest.raises(BadRequest):
        await config_service.set_config(session, "trial_mail_expired_template", '"scalar"')


@pytest.mark.asyncio
async def test_batch_write_coerces_before_validate(session: AsyncSession) -> None:
    written = await config_service.set_many(
        session,
        {"trial_email_domain_blacklist": '["x.com"]', "trial_days": 7},
    )
    assert "trial_email_domain_blacklist" in written
    assert await config_service.get_config(session, "trial_email_domain_blacklist") == ["x.com"]


# ---------------------------------------------------------------------------
# 2. Afdian order window + stale-canceller exemption
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_afdian_order_gets_24h_window(session: AsyncSession) -> None:
    await config_service.set_config(session, "afdian_enabled", True)
    user = await _user(session, "afdian-ttl@example.com")
    order = await shop_service.create_topup_order(
        session,
        user_id=user.id,
        email=user.email,
        product_id="credits_5000",
        channel=PaymentChannel.AFDIAN,
        ip=None,
    )
    assert order.expire_at is not None
    hours = (order.expire_at - datetime.now(UTC)).total_seconds() / 3600
    assert 23 < hours <= 24


@pytest.mark.asyncio
async def test_stale_canceller_spares_afdian_topups(session: AsyncSession) -> None:
    from app.tasks.maintenance_tasks import _cancel_stale_orders_async

    user = await _user(session, "afdian-stale@example.com")
    old = datetime.now(UTC) - timedelta(hours=48)
    afdian = PaymentOrder(
        channel=PaymentChannel.AFDIAN,
        out_trade_no="CRSTALEAFDIAN0001",
        status=PaymentOrderStatus.PENDING,
        buyer_email=user.email,
        amount=Decimal("9.90"),
        product_id="credits_5000",
        credits_amount=5000,
        user_id=user.id,
        expire_at=old + timedelta(hours=24),
    )
    # v2.2.1: the own-QR channel has no callback -- a stale pending order waits
    # for admin confirmation and must NOT be auto-cancelled.
    manual = PaymentOrder(
        channel=PaymentChannel.MANUAL,
        out_trade_no="CRSTALEMANUAL0001",
        status=PaymentOrderStatus.PENDING,
        buyer_email=user.email,
        amount=Decimal("9.90"),
        product_id="credits_5000",
        credits_amount=5000,
        user_id=user.id,
        expire_at=old + timedelta(minutes=10),
    )
    # Historical hupijiao rows keep the old sweep behaviour.
    legacy = PaymentOrder(
        channel=PaymentChannel.HUPIJIAO,
        out_trade_no="CRSTALEHUPIJIAO01",
        status=PaymentOrderStatus.PENDING,
        buyer_email=user.email,
        amount=Decimal("9.90"),
        product_id="credits_5000",
        credits_amount=5000,
        user_id=user.id,
        expire_at=old + timedelta(minutes=10),
    )
    session.add_all([afdian, manual, legacy])
    await session.flush()
    # TimestampMixin sets created_at on write; force all into the past.
    for row in (afdian, manual, legacy):
        row.created_at = old
    await session.flush()

    result = await _cancel_stale_orders_async(24, session)
    assert result["cancelled_count"] == 1
    await session.refresh(afdian)
    await session.refresh(manual)
    await session.refresh(legacy)
    assert afdian.status is PaymentOrderStatus.PENDING  # slow afdian payment survives
    assert manual.status is PaymentOrderStatus.PENDING  # awaits admin confirmation
    assert legacy.status is PaymentOrderStatus.CANCELLED


# ---------------------------------------------------------------------------
# 3. Polling fallback settles a lost-webhook afdian payment
# ---------------------------------------------------------------------------


class _FakeClient:
    def __init__(self, orders: list[dict]) -> None:
        self._orders = orders

    async def query_orders(self, page: int = 1) -> dict:
        return {"list": self._orders, "total_page": 1}


@pytest.mark.asyncio
async def test_poll_settle_topup_matches_email_and_amount(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await config_service.set_config(session, "afdian_enabled", True)
    await config_service.set_config(session, "afdian_user_id", "u1")
    await config_service.set_config(session, "afdian_token", "t1")
    user = await _user(session, "afdian-poll@example.com")
    order = await shop_service.create_topup_order(
        session,
        user_id=user.id,
        email=user.email,
        product_id="credits_5000",
        channel=PaymentChannel.AFDIAN,
        ip=None,
    )
    platform_order = {
        "out_trade_no": "AFD123",
        "status": 2,
        "total_amount": "9.90",
        "remark": f"buyer {user.email}",
    }
    from app.services import afdian_client

    monkeypatch.setattr(
        afdian_client, "AfdianClient", lambda creds: _FakeClient([platform_order])
    )
    settled = await afdian_service.poll_settle_topup(
        session, user_id=user.id, email=user.email, amount=Decimal("9.90")
    )
    assert settled is True
    await session.refresh(order)
    assert order.status is PaymentOrderStatus.PAID


@pytest.mark.asyncio
async def test_poll_settle_topup_ignores_wrong_amount(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await config_service.set_config(session, "afdian_enabled", True)
    await config_service.set_config(session, "afdian_user_id", "u1")
    await config_service.set_config(session, "afdian_token", "t1")
    user = await _user(session, "afdian-poll2@example.com")
    order = await shop_service.create_topup_order(
        session,
        user_id=user.id,
        email=user.email,
        product_id="credits_5000",
        channel=PaymentChannel.AFDIAN,
        ip=None,
    )
    platform_order = {
        "out_trade_no": "AFD124",
        "status": 2,
        "total_amount": "19.90",  # different package: must NOT settle the 9.90 order
        "remark": f"buyer {user.email}",
    }
    from app.services import afdian_client

    monkeypatch.setattr(
        afdian_client, "AfdianClient", lambda creds: _FakeClient([platform_order])
    )
    settled = await afdian_service.poll_settle_topup(
        session, user_id=user.id, email=user.email, amount=Decimal("9.90")
    )
    assert settled is False
    await session.refresh(order)
    assert order.status is PaymentOrderStatus.PENDING


# ---------------------------------------------------------------------------
# 4. /shop/my-orders is owner-scoped
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_my_orders_endpoint_returns_only_own_topups(session: AsyncSession) -> None:
    from httpx import ASGITransport, AsyncClient

    from app.db.session import get_db
    from app.main import create_app
    from app.services.auth import create_session_pair, get_user_by_email

    mine = await _user(session, "mine-orders@example.com")
    other = await _user(session, "other-orders@example.com")
    for owner, no in ((mine, "CRMINE0000000001"), (other, "CROTHER000000001")):
        session.add(
            PaymentOrder(
                channel=PaymentChannel.AFDIAN,
                out_trade_no=no,
                status=PaymentOrderStatus.PENDING,
                buyer_email=owner.email,
                amount=Decimal("9.90"),
                product_id="credits_5000",
                credits_amount=5000,
                user_id=owner.id,
                expire_at=datetime.now(UTC) + timedelta(hours=24),
            )
        )
    await session.flush()

    app = create_app()

    async def _override_db():
        yield session

    app.dependency_overrides[get_db] = _override_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        anon = await client.get("/api/v1/shop/my-orders")
        assert anon.status_code == 401

        # Re-fetch the way production login does (eager-load entitlement).
        reader = await get_user_by_email(session, mine.email)
        assert reader is not None
        pair = await create_session_pair(
            session, user=reader, audience="kb-site-user", request_ip="127.0.0.1"
        )
        resp = await client.get(
            "/api/v1/shop/my-orders",
            headers={"Authorization": f"Bearer {pair.access_token}"},
        )
        assert resp.status_code == 200
        rows = resp.json()["data"]
        assert [r["out_trade_no"] for r in rows] == ["CRMINE0000000001"]
    app.dependency_overrides.clear()
