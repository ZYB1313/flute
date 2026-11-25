"""v1.4 Credits top-up: ordering, settlement, idempotency, and the cost guardrail.

What must never break
---------------------
1. **A paid top-up grants exactly once.** The callback is delivered more than once
   and a poll can race it; both must settle through the same idempotent path. The
   unique ``(user_id, ref_key)`` constraint is the real guarantee.
2. **balance == SUM(ledger)** after every grant (the currency invariant).
3. **The price is frozen at order time.** A later catalogue edit cannot change what
   an existing pending order owes.
4. **The guardrail refuses new sales below cost**, but never touches existing
   balances or already-paid orders.
5. **Afdian matching is conservative**: email + exact amount, exactly one pending
   order, otherwise nothing is granted (an ambiguous match must not auto-settle).
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Forbidden, NotFound
from app.models.credit import CreditAccount, CreditTransaction
from app.models.enums import (
    CallbackDirection,
    CallbackResult,
    PaymentChannel,
    PaymentOrderStatus,
    UserRole,
    UserStatus,
)
from app.models.user import User
from app.services import config_service, shop_service
from app.services.credit_service import get_or_create_account


async def _user(session: AsyncSession, email: str) -> User:
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    # Materialise the wallet (and its signup grant) up front, so a later balance
    # delta measures only the top-up, not the first-use allowance.
    await get_or_create_account(session, user_id=user.id)
    return user


async def _balance(session: AsyncSession, user_id) -> int:
    return int(
        await session.scalar(
            select(CreditAccount.balance).where(CreditAccount.user_id == user_id)
        )
        or 0
    )


async def _assert_invariant(session: AsyncSession, user_id) -> None:
    account = await session.scalar(
        select(CreditAccount).where(CreditAccount.user_id == user_id)
    )
    total = await session.scalar(
        select(func.coalesce(func.sum(CreditTransaction.delta), 0)).where(
            CreditTransaction.user_id == user_id
        )
    )
    assert account is not None
    assert account.balance == int(total or 0), "余额与流水之和不一致"


async def _enable(session: AsyncSession, key: str) -> None:
    await config_service.set_config(session, key, True)


@pytest.mark.asyncio
async def test_topup_order_freezes_price_and_targets_account(session: AsyncSession) -> None:
    await _enable(session, "hupijiao_enabled")
    user = await _user(session, "topup-buyer@example.com")

    order = await shop_service.create_topup_order(
        session,
        user_id=user.id,
        email=user.email,
        product_id="credits_5000",
        channel=PaymentChannel.HUPIJIAO,
        ip="203.0.113.9",
    )
    assert order.status is PaymentOrderStatus.PENDING
    assert order.user_id == user.id
    assert order.credits_amount == 5000
    assert order.amount == Decimal("9.90")
    assert order.product_id == "credits_5000"
    assert order.code_id is None  # a top-up locks no activation code

    # A later price edit must not change what this pending order owes.
    await config_service.set_config(
        session,
        "shop_products",
        [{"id": "credits_5000", "label": "Ⅰ", "credits": 5000, "price": "99.00",
          "channels": ["hupijiao"]}],
    )
    assert order.amount == Decimal("9.90")


@pytest.mark.asyncio
async def test_unknown_product_and_wrong_channel_are_refused(session: AsyncSession) -> None:
    await _enable(session, "hupijiao_enabled")
    user = await _user(session, "topup-noexist@example.com")

    with pytest.raises(NotFound):
        await shop_service.create_topup_order(
            session, user_id=user.id, email=user.email,
            product_id="does_not_exist", channel=PaymentChannel.HUPIJIAO, ip=None,
        )
    # credits_5000 default is sold on afdian too, but a product restricted to
    # hupijiao must not be orderable via afdian.
    await config_service.set_config(
        session,
        "shop_products",
        [{"id": "only_hp", "label": "X", "credits": 100, "price": "1.00",
          "channels": ["hupijiao"]}],
    )
    await _enable(session, "afdian_enabled")
    with pytest.raises(NotFound):
        await shop_service.create_topup_order(
            session, user_id=user.id, email=user.email,
            product_id="only_hp", channel=PaymentChannel.AFDIAN, ip=None,
        )


@pytest.mark.asyncio
async def test_disabled_channel_is_refused(session: AsyncSession) -> None:
    user = await _user(session, "topup-off@example.com")
    # hupijiao_enabled defaults to False.
    with pytest.raises(Forbidden):
        await shop_service.create_topup_order(
            session, user_id=user.id, email=user.email,
            product_id="credits_5000", channel=PaymentChannel.HUPIJIAO, ip=None,
        )


@pytest.mark.asyncio
async def test_settle_grants_once_and_keeps_invariant(session: AsyncSession) -> None:
    await _enable(session, "hupijiao_enabled")
    user = await _user(session, "topup-settle@example.com")
    order = await shop_service.create_topup_order(
        session, user_id=user.id, email=user.email,
        product_id="credits_5000", channel=PaymentChannel.HUPIJIAO, ip=None,
    )
    before = await _balance(session, user.id)

    first = await shop_service.settle_topup(
        session, order=order, transaction_id="T1", open_order_id="O1",
        platform_status="OD", direction=CallbackDirection.NOTIFY,
        raw_payload="{}", signature_valid=True, amount_matched=True, ip=None,
    )
    assert first is CallbackResult.ACCEPTED
    assert order.status is PaymentOrderStatus.PAID
    assert await _balance(session, user.id) == before + 5000
    await _assert_invariant(session, user.id)

    # A second delivery of the same callback must grant nothing.
    second = await shop_service.settle_topup(
        session, order=order, transaction_id="T1", open_order_id="O1",
        platform_status="OD", direction=CallbackDirection.NOTIFY,
        raw_payload="{}", signature_valid=True, amount_matched=True, ip=None,
    )
    assert second is CallbackResult.DUPLICATE
    assert await _balance(session, user.id) == before + 5000
    await _assert_invariant(session, user.id)


@pytest.mark.asyncio
async def test_settle_without_target_is_error_not_paid(session: AsyncSession) -> None:
    await _enable(session, "hupijiao_enabled")
    user = await _user(session, "topup-corrupt@example.com")
    order = await shop_service.create_topup_order(
        session, user_id=user.id, email=user.email,
        product_id="credits_5000", channel=PaymentChannel.HUPIJIAO, ip=None,
    )
    order.user_id = None  # corrupt state
    await session.flush()

    result = await shop_service.settle_topup(
        session, order=order, transaction_id=None, open_order_id=None,
        platform_status="OD", direction=CallbackDirection.NOTIFY,
        raw_payload="{}", signature_valid=True, amount_matched=True, ip=None,
    )
    assert result is CallbackResult.ERROR
    assert order.status is not PaymentOrderStatus.PAID


@pytest.mark.asyncio
async def test_guardrail_pauses_new_sales_below_cost(session: AsyncSession) -> None:
    await _enable(session, "hupijiao_enabled")
    await config_service.set_config(session, "selfbuild_pause_on_negative_margin", True)
    # Make the worst-case per-page cost exceed the cheapest package's unit price.
    await config_service.set_config(session, "mineru_cost_per_page", 1.0)
    user = await _user(session, "topup-guard@example.com")

    assert await shop_service.sales_paused(session) is True
    with pytest.raises(Forbidden):
        await shop_service.create_topup_order(
            session, user_id=user.id, email=user.email,
            product_id="credits_5000", channel=PaymentChannel.HUPIJIAO, ip=None,
        )


@pytest.mark.asyncio
async def test_guardrail_off_by_default_allows_sales(session: AsyncSession) -> None:
    await _enable(session, "hupijiao_enabled")
    # Even with a high cost, the pause switch defaults off -> sales proceed.
    await config_service.set_config(session, "mineru_cost_per_page", 1.0)
    assert await shop_service.sales_paused(session) is False


@pytest.mark.asyncio
async def test_afdian_match_settles_unique_pending_order(session: AsyncSession) -> None:
    await _enable(session, "afdian_enabled")
    user = await _user(session, "topup-afdian@example.com")
    order = await shop_service.create_topup_order(
        session, user_id=user.id, email=user.email,
        product_id="credits_5000", channel=PaymentChannel.AFDIAN, ip=None,
    )
    before = await _balance(session, user.id)

    matched = await shop_service.match_afdian_topup(
        session, email=user.email, amount=Decimal("9.90"),
        platform_order_no="AFD123",
    )
    assert matched is not None
    assert matched.out_trade_no == order.out_trade_no
    assert matched.status is PaymentOrderStatus.PAID
    assert await _balance(session, user.id) == before + 5000
    await _assert_invariant(session, user.id)

    # Replaying the same platform payment must not grant again.
    again = await shop_service.match_afdian_topup(
        session, email=user.email, amount=Decimal("9.90"),
        platform_order_no="AFD123",
    )
    assert again is None  # order no longer pending
    assert await _balance(session, user.id) == before + 5000


@pytest.mark.asyncio
async def test_afdian_match_refuses_ambiguous_amount(session: AsyncSession) -> None:
    await _enable(session, "afdian_enabled")
    user = await _user(session, "topup-ambig@example.com")
    # Two pending orders at the same price: an incoming payment cannot be told
    # apart, so neither may be auto-settled.
    for _ in range(2):
        await shop_service.create_topup_order(
            session, user_id=user.id, email=user.email,
            product_id="credits_5000", channel=PaymentChannel.AFDIAN, ip=None,
        )
    before = await _balance(session, user.id)
    matched = await shop_service.match_afdian_topup(
        session, email=user.email, amount=Decimal("9.90"),
        platform_order_no="AFD999",
    )
    assert matched is None
    assert await _balance(session, user.id) == before


@pytest.mark.asyncio
async def test_manual_bind_settles_parked_topup(session: AsyncSession) -> None:
    """An admin binding an email to a paid afdian order settles a matching top-up."""
    from app.models.afdian import AfdianOrder
    from app.models.enums import AfdianOrderStatus
    from app.services.afdian_service import bind_email

    await _enable(session, "afdian_enabled")
    user = await _user(session, "topup-bind@example.com")
    order = await shop_service.create_topup_order(
        session, user_id=user.id, email=user.email,
        product_id="credits_5000", channel=PaymentChannel.AFDIAN, ip=None,
    )
    before = await _balance(session, user.id)

    # A platform order reported paid but with no parseable email -> parked.
    parked = AfdianOrder(
        out_trade_no="AFD-PARKED-1",
        status=AfdianOrderStatus.PENDING_EMAIL,
        buyer_email=None,
        total_amount=Decimal("9.90"),
    )
    session.add(parked)
    await session.flush()

    result = await bind_email(
        session, order_id=str(parked.id), email=user.email, actor_id=None
    )
    # The top-up matched and settled; no licence code was minted.
    assert result.code is None
    assert result.out_trade_no == order.out_trade_no
    assert await _balance(session, user.id) == before + 5000
    await _assert_invariant(session, user.id)


@pytest.mark.asyncio
async def test_afdian_match_wrong_amount_grants_nothing(session: AsyncSession) -> None:
    await _enable(session, "afdian_enabled")
    user = await _user(session, "topup-wrongamt@example.com")
    await shop_service.create_topup_order(
        session, user_id=user.id, email=user.email,
        product_id="credits_5000", channel=PaymentChannel.AFDIAN, ip=None,
    )
    before = await _balance(session, user.id)
    matched = await shop_service.match_afdian_topup(
        session, email=user.email, amount=Decimal("8.88"),
        platform_order_no="AFD000",
    )
    assert matched is None
    assert await _balance(session, user.id) == before
