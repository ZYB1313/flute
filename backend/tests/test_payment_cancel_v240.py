"""v2.4.0 buyer cancellation of unpaid Credits QR orders."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, Conflict, NotFound, TooManyRequests
from app.models.credit import CreditAccount
from app.models.enums import (
    CallbackDirection,
    CallbackResult,
    PaymentChannel,
    PaymentOrderStatus,
    UserRole,
    UserStatus,
)
from app.models.payment import PaymentOrder
from app.models.user import User
from app.services import config_service, order_cancel_service, payment_service, shop_service
from app.services.credit_service import get_or_create_account


async def _user(session: AsyncSession, email: str) -> User:
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    await get_or_create_account(session, user_id=user.id)
    await config_service.set_config(session, "manual_pay_enabled", True)
    await config_service.set_config(session, "afdian_enabled", True)
    return user


async def _order(
    session: AsyncSession, user: User, channel: PaymentChannel = PaymentChannel.MANUAL
) -> PaymentOrder:
    return await shop_service.create_topup_order(
        session,
        user_id=user.id,
        email=user.email,
        product_id="credits_5000",
        channel=channel,
        ip=None,
    )


@pytest.mark.asyncio
async def test_preview_and_cancel_consumes_one_weekly_chance(session: AsyncSession) -> None:
    user = await _user(session, "cancel-ok@example.com")
    order = await _order(session, user)
    before = order.status
    preview = await order_cancel_service.cancel_preview(
        session, user_id=user.id, out_trade_no=order.out_trade_no
    )
    assert before is PaymentOrderStatus.PENDING
    assert preview["can_cancel"] is True
    assert preview["credits"] == 5000
    assert preview["amount"] == "9.90"
    assert preview["cancel_quota"]["remaining"] == 3

    result = await order_cancel_service.cancel_topup_order(
        session, user_id=user.id, out_trade_no=order.out_trade_no, ip="203.0.113.5"
    )
    assert result["status"] == "cancelled"
    assert result["already_cancelled"] is False
    assert result["cancel_quota"] == {
        **result["cancel_quota"],
        "limit": 3,
        "used": 1,
        "remaining": 2,
    }
    assert order.status is PaymentOrderStatus.CANCELLED
    assert order.cancelled_at is not None

    again = await order_cancel_service.cancel_topup_order(
        session, user_id=user.id, out_trade_no=order.out_trade_no
    )
    assert again["already_cancelled"] is True
    assert again["cancel_quota"]["used"] == 1
    await session.rollback()


@pytest.mark.asyncio
async def test_paid_order_cannot_be_cancelled_and_late_settlement_is_rejected(
    session: AsyncSession,
) -> None:
    user = await _user(session, "cancel-paid@example.com")
    order = await _order(session, user)
    settled = await shop_service.settle_topup(
        session,
        order=order,
        transaction_id="T1",
        open_order_id="O1",
        platform_status="OD",
        direction=CallbackDirection.MANUAL,
        raw_payload="{}",
        signature_valid=True,
        amount_matched=True,
        ip=None,
    )
    assert settled is CallbackResult.ACCEPTED
    with pytest.raises(Conflict):
        await order_cancel_service.cancel_topup_order(
            session, user_id=user.id, out_trade_no=order.out_trade_no
        )

    cancelled = await _order(session, user)
    await order_cancel_service.cancel_topup_order(
        session, user_id=user.id, out_trade_no=cancelled.out_trade_no
    )
    before_balance = int(
        await session.scalar(select(CreditAccount.balance).where(CreditAccount.user_id == user.id))
        or 0
    )
    confirmed = await payment_service.admin_confirm_manual(
        session, order_id=str(cancelled.id), actor_id=None
    )
    assert confirmed["status"] == "cancelled"
    assert confirmed["result"] == CallbackResult.REJECTED_STATUS.value
    after_balance = int(
        await session.scalar(select(CreditAccount.balance).where(CreditAccount.user_id == user.id))
        or 0
    )
    assert after_balance == before_balance
    assert cancelled.status is PaymentOrderStatus.CANCELLED


@pytest.mark.asyncio
async def test_afdian_pending_is_not_cancellable(session: AsyncSession) -> None:
    user = await _user(session, "cancel-afdian@example.com")
    order = await _order(session, user, PaymentChannel.AFDIAN)
    preview = await order_cancel_service.cancel_preview(
        session, user_id=user.id, out_trade_no=order.out_trade_no
    )
    assert preview["can_cancel"] is False
    assert "爱发电" in (preview["blocked_reason"] or "")
    with pytest.raises(BadRequest):
        await order_cancel_service.cancel_topup_order(
            session, user_id=user.id, out_trade_no=order.out_trade_no
        )


@pytest.mark.asyncio
async def test_weekly_limit_is_atomic_and_resets_next_week(session: AsyncSession) -> None:
    user = await _user(session, "cancel-quota@example.com")
    await config_service.set_config(session, "payment_cancel_weekly_limit", 1)
    first = await _order(session, user)
    second = await _order(session, user)
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)  # Sunday in Asia/Shanghai
    await order_cancel_service.cancel_topup_order(
        session, user_id=user.id, out_trade_no=first.out_trade_no, now=now
    )
    with pytest.raises(TooManyRequests):
        await order_cancel_service.cancel_topup_order(
            session, user_id=user.id, out_trade_no=second.out_trade_no, now=now
        )
    assert second.status is PaymentOrderStatus.PENDING
    preview = await order_cancel_service.cancel_preview(
        session, user_id=user.id, out_trade_no=second.out_trade_no, now=now
    )
    assert preview["can_cancel"] is False
    next_week = await order_cancel_service.cancel_topup_order(
        session,
        user_id=user.id,
        out_trade_no=second.out_trade_no,
        now=now + timedelta(days=1),
    )
    assert next_week["already_cancelled"] is False
    assert next_week["cancel_quota"]["used"] == 1


@pytest.mark.asyncio
async def test_owned_scope_and_unknown_order(session: AsyncSession) -> None:
    owner = await _user(session, "cancel-scope-a@example.com")
    other = await _user(session, "cancel-scope-b@example.com")
    order = await _order(session, owner)
    with pytest.raises(NotFound):
        await order_cancel_service.cancel_preview(
            session, user_id=other.id, out_trade_no=order.out_trade_no
        )
    with pytest.raises(NotFound):
        await order_cancel_service.cancel_topup_order(
            session, user_id=other.id, out_trade_no=order.out_trade_no
        )
    assert order.status is PaymentOrderStatus.PENDING
