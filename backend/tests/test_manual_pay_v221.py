"""v2.2.1 收款码（MANUAL）渠道：删除虎皮椒后的支付闭环。

What must never break
---------------------
1. **轮询绝不自结算。** 收款码没有支付回调，买家"自称已付"不能变成到账；
   唯一确认入口是管理员确认（或未来的商户回调），走同一条幂等结算路径。
2. **管理员确认幂等。** 同一订单确认两次只加一次 Credits / 只绑一次码。
3. **过期清扫跳过 MANUAL。** 买家可能隔天扫码付款，订单不能被定时任务取消，
   否则晚到的付款无法确认。
4. **激活码先填邮箱。** 下单时验证码证明邮箱控制权，确认后码直接绑到该邮箱，
   轮询返回激活码；按邮箱查询的兜底通道不受影响。
5. **全站不再有虎皮椒入口。** 渠道总览只暴露 afdian / manual。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, Forbidden, NotFound, ServiceUnavailable
from app.core.security import hash_verification_code
from app.models.activation import ActivationCode, License
from app.models.credit import CreditAccount
from app.models.enums import (
    ActivationCodeStatus,
    CallbackDirection,
    CallbackResult,
    CodeKind,
    PaymentChannel,
    PaymentOrderStatus,
    UserRole,
    UserStatus,
)
from app.models.payment import PaymentCallback, PaymentOrder
from app.models.session import VerificationCode
from app.models.user import User
from app.services import config_service, payment_service, shop_service
from app.services.code_pool_service import generate_pool
from app.services.credit_service import get_or_create_account

_QR = "https://pay.example.com/qr.png"
_PAYEE = "Flute 工作室"
_NOTICE = "转账请备注订单号"
_PRICE = "19.90"


async def _user(session: AsyncSession, email: str) -> User:
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    await get_or_create_account(session, user_id=user.id)
    return user


async def _balance(session: AsyncSession, user_id: Any) -> int:
    return int(
        await session.scalar(
            select(CreditAccount.balance).where(CreditAccount.user_id == user_id)
        )
        or 0
    )


async def _enable_manual(session: AsyncSession, *, price: str | None = _PRICE) -> None:
    await config_service.set_config(session, "manual_pay_enabled", True)
    await config_service.set_config(session, "manual_pay_qr_url", _QR)
    await config_service.set_config(session, "manual_pay_payee_name", _PAYEE)
    await config_service.set_config(session, "manual_pay_notice", _NOTICE)
    if price is not None:
        await config_service.set_config(session, "manual_pay_price", price)


async def _buyer_code(session: AsyncSession, email: str, code: str = "123456") -> None:
    now = datetime.now(UTC)
    session.add(
        VerificationCode(
            email=email,
            code_hash=hash_verification_code(email, code),
            purpose="purchase",
            expire_at=now + timedelta(minutes=5),
            created_at=now,
        )
    )
    await session.flush()


async def _pool(session: AsyncSession, count: int = 3) -> None:
    await generate_pool(session, count=count, kind=CodeKind.FULL, expire_days=365)
    await session.flush()


def _request() -> Any:
    """A minimal request stand-in: the handlers only read the client IP."""
    return SimpleNamespace(headers={}, client=None)


def _principal(user: User) -> Any:
    return SimpleNamespace(user_id=user.id, user=user)


# ---------------------------------------------------------------------------
# 激活码购买（payments.create_order）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_manual_licence_order_returns_qr_and_locks_code(session: AsyncSession) -> None:
    await _enable_manual(session)
    await _pool(session)
    email = "manual-buyer@example.com"
    await _buyer_code(session, email)

    out = await payment_service.create_order(session, email=email, code="123456", ip=None)

    assert out.qrcode_url == _QR
    assert out.channel == "manual"
    assert out.payee_name == _PAYEE
    assert out.notice == _NOTICE
    assert out.amount == _PRICE
    assert out.status == "pending"

    order = (
        await session.execute(
            select(PaymentOrder).where(PaymentOrder.out_trade_no == out.out_trade_no)
        )
    ).scalar_one()
    assert order.channel is PaymentChannel.MANUAL
    assert order.status is PaymentOrderStatus.PENDING
    assert order.buyer_email == email
    assert order.amount == Decimal(_PRICE)
    assert order.code_id is not None  # 下单即锁码，付款才有货可发


@pytest.mark.asyncio
async def test_manual_order_refused_when_channel_off(session: AsyncSession) -> None:
    await _pool(session)
    email = "manual-off@example.com"
    await _buyer_code(session, email)
    with pytest.raises(Forbidden):
        await payment_service.create_order(session, email=email, code="123456", ip=None)


@pytest.mark.asyncio
async def test_manual_order_requires_qr_and_price(session: AsyncSession) -> None:
    await _enable_manual(session, price=None)
    await _pool(session)
    email = "manual-noconf@example.com"
    await _buyer_code(session, email)
    # 价格未配置：不能收钱。
    with pytest.raises(ServiceUnavailable):
        await payment_service.create_order(session, email=email, code="123456", ip=None)

    await config_service.set_config(session, "manual_pay_price", _PRICE)
    await config_service.set_config(session, "manual_pay_qr_url", "")
    # 收款码未配置：同样不能收钱。
    with pytest.raises(ServiceUnavailable):
        await payment_service.create_order(session, email=email, code="123456", ip=None)


@pytest.mark.asyncio
async def test_licence_poll_never_self_settles(session: AsyncSession) -> None:
    await _enable_manual(session)
    await _pool(session)
    email = "manual-poll@example.com"
    await _buyer_code(session, email)
    out = await payment_service.create_order(session, email=email, code="123456", ip=None)

    status = await payment_service.get_order_status(
        session, out_trade_no=out.out_trade_no, ip=None
    )
    assert status.status == "pending"
    assert status.activation_code is None

    order = (
        await session.execute(
            select(PaymentOrder).where(PaymentOrder.out_trade_no == out.out_trade_no)
        )
    ).scalar_one()
    assert order.status is PaymentOrderStatus.PENDING
    assert (await session.execute(select(func.count()).select_from(License))).scalar_one() == 0


@pytest.mark.asyncio
async def test_admin_confirm_binds_licence_and_poll_returns_code(session: AsyncSession) -> None:
    await _enable_manual(session)
    await _pool(session)
    email = "manual-confirm@example.com"
    await _buyer_code(session, email)
    admin = await _user(session, "manual-admin@example.com")
    out = await payment_service.create_order(session, email=email, code="123456", ip=None)
    order = (
        await session.execute(
            select(PaymentOrder).where(PaymentOrder.out_trade_no == out.out_trade_no)
        )
    ).scalar_one()

    result = await payment_service.admin_confirm_manual(
        session, order_id=str(order.id), actor_id=admin.id
    )
    assert result["result"] == CallbackResult.ACCEPTED.value
    assert result["status"] == "paid"
    assert order.status is PaymentOrderStatus.PAID

    lic = (
        await session.execute(select(License).join(User, User.id == License.user_id).where(User.email == email))
    ).scalar_one()
    assert lic.expire_at > datetime.now(UTC)

    status = await payment_service.get_order_status(
        session, out_trade_no=out.out_trade_no, ip=None
    )
    assert status.status == "paid"
    assert status.activation_code  # 买家自己的码，付了才给看


@pytest.mark.asyncio
async def test_admin_confirm_restores_expired_trial_data(session: AsyncSession) -> None:
    """试用到期后扫码付款：逻辑删除的学习数据要和兑换激活码一样恢复。"""
    from app.models.learning import LearningEntry
    from app.models.space import Space

    await _enable_manual(session)
    await _pool(session)
    email = "manual-restore@example.com"
    buyer = await _user(session, email)
    space = Space(name="t", slug="manual-restore")
    session.add(space)
    await session.flush()
    entry = LearningEntry(
        user_id=buyer.id, space_id=space.id, entry_type="quiz", deleted_at=datetime.now(UTC)
    )
    session.add(entry)
    await _buyer_code(session, email)
    admin = await _user(session, "manual-admin3@example.com")
    out = await payment_service.create_order(session, email=email, code="123456", ip=None)
    order = (
        await session.execute(
            select(PaymentOrder).where(PaymentOrder.out_trade_no == out.out_trade_no)
        )
    ).scalar_one()

    await payment_service.admin_confirm_manual(
        session, order_id=str(order.id), actor_id=admin.id
    )

    await session.refresh(entry)
    assert entry.deleted_at is None


@pytest.mark.asyncio
async def test_admin_confirm_twice_is_duplicate(session: AsyncSession) -> None:
    await _enable_manual(session)
    await _pool(session)
    email = "manual-dup@example.com"
    await _buyer_code(session, email)
    out = await payment_service.create_order(session, email=email, code="123456", ip=None)
    order = (
        await session.execute(
            select(PaymentOrder).where(PaymentOrder.out_trade_no == out.out_trade_no)
        )
    ).scalar_one()

    first = await payment_service.admin_confirm_manual(session, order_id=str(order.id))
    second = await payment_service.admin_confirm_manual(session, order_id=str(order.id))
    assert first["result"] == CallbackResult.ACCEPTED.value
    assert second["result"] == CallbackResult.DUPLICATE.value
    assert (await session.execute(select(func.count()).select_from(License))).scalar_one() == 1


@pytest.mark.asyncio
async def test_admin_confirm_rejects_non_manual_channel(session: AsyncSession) -> None:
    await config_service.set_config(session, "afdian_enabled", True)
    user = await _user(session, "manual-afdian@example.com")
    order = await shop_service.create_topup_order(
        session,
        user_id=user.id,
        email=user.email,
        product_id="credits_5000",
        channel=PaymentChannel.AFDIAN,
        ip=None,
    )
    with pytest.raises(BadRequest):
        await payment_service.admin_confirm_manual(session, order_id=str(order.id))


@pytest.mark.asyncio
async def test_admin_confirm_unknown_order_is_not_found(session: AsyncSession) -> None:
    import uuid

    with pytest.raises(NotFound):
        await payment_service.admin_confirm_manual(session, order_id=str(uuid.uuid4()))


# ---------------------------------------------------------------------------
# Credits 加油包（shop_service / shop 路由）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_manual_topup_order_gets_24h_window(session: AsyncSession) -> None:
    await _enable_manual(session)
    user = await _user(session, "manual-topup@example.com")
    before = datetime.now(UTC)
    order = await shop_service.create_topup_order(
        session,
        user_id=user.id,
        email=user.email,
        product_id="credits_5000",
        channel=PaymentChannel.MANUAL,
        ip=None,
    )
    assert order.channel is PaymentChannel.MANUAL
    assert order.status is PaymentOrderStatus.PENDING
    assert order.credits_amount == 5000
    # 收款码没有 10 分钟网关 TTL：买家可能晚些才扫码，给足 24 小时展示窗口。
    assert order.expire_at >= before + timedelta(hours=23, minutes=59)


@pytest.mark.asyncio
async def test_admin_confirm_grants_credits_once_with_manual_log(session: AsyncSession) -> None:
    await _enable_manual(session)
    user = await _user(session, "manual-grant@example.com")
    order = await shop_service.create_topup_order(
        session,
        user_id=user.id,
        email=user.email,
        product_id="credits_5000",
        channel=PaymentChannel.MANUAL,
        ip=None,
    )
    before = await _balance(session, user.id)

    first = await payment_service.admin_confirm_manual(session, order_id=str(order.id))
    assert first["result"] == CallbackResult.ACCEPTED.value
    assert order.status is PaymentOrderStatus.PAID
    assert await _balance(session, user.id) == before + 5000

    log = (
        await session.execute(
            select(PaymentCallback).where(PaymentCallback.order_id == order.id)
        )
    ).scalar_one()
    assert log.channel is PaymentChannel.MANUAL
    assert log.direction is CallbackDirection.MANUAL
    assert log.result is CallbackResult.ACCEPTED

    second = await payment_service.admin_confirm_manual(session, order_id=str(order.id))
    assert second["result"] == CallbackResult.DUPLICATE.value
    assert await _balance(session, user.id) == before + 5000


@pytest.mark.asyncio
async def test_topup_poll_never_self_settles(session: AsyncSession) -> None:
    from app.api.v1 import shop as shop_api

    await _enable_manual(session)
    user = await _user(session, "manual-toppoll@example.com")
    order = await shop_service.create_topup_order(
        session,
        user_id=user.id,
        email=user.email,
        product_id="credits_5000",
        channel=PaymentChannel.MANUAL,
        ip=None,
    )
    before = await _balance(session, user.id)

    resp = await shop_api.topup_status(
        order.out_trade_no, session, _principal(user), _request()
    )
    assert resp["data"]["status"] == "pending"
    assert order.status is PaymentOrderStatus.PENDING
    assert await _balance(session, user.id) == before


@pytest.mark.asyncio
async def test_create_topup_route_returns_qr_for_manual(session: AsyncSession) -> None:
    from app.api.v1 import shop as shop_api

    await _enable_manual(session)
    user = await _user(session, "manual-route@example.com")
    payload = shop_api.TopupOrderIn(product_id="credits_5000", channel="manual")

    resp = await shop_api.create_topup(payload, session, _principal(user), _request())
    data = resp["data"]
    assert data["channel"] == "manual"
    assert data["qr_url"] == _QR
    assert data["payee_name"] == _PAYEE
    assert data["notice"] == _NOTICE
    assert data["credits"] == 5000
    assert data["amount"] == "9.90"
    assert data["status"] == "pending"


@pytest.mark.asyncio
async def test_overview_channels_have_no_hupijiao(session: AsyncSession) -> None:
    from app.api.v1 import shop as shop_api

    await _enable_manual(session)
    user = await _user(session, "manual-overview@example.com")
    resp = await shop_api.overview(session, _principal(user))
    channels = resp["data"]["channels"]
    assert "hupijiao" not in channels
    assert channels["manual"] is True
    assert "afdian" in channels
    assert resp["data"]["manual"]["qr_url"] == _QR


# ---------------------------------------------------------------------------
# 过期清扫：MANUAL 不参与
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stale_sweep_skips_manual_orders(session: AsyncSession) -> None:
    from app.tasks.maintenance_tasks import _cancel_stale_orders_async

    await _enable_manual(session)
    user = await _user(session, "manual-stale@example.com")
    manual_order = await shop_service.create_topup_order(
        session,
        user_id=user.id,
        email=user.email,
        product_id="credits_5000",
        channel=PaymentChannel.MANUAL,
        ip=None,
    )
    # 一笔历史渠道的待付订单作对照：清扫仍应取消它。虎皮椒已下线，
    # 历史订单只能直接构造行，不再走下单接口。
    legacy_order = PaymentOrder(
        channel=PaymentChannel.HUPIJIAO,
        out_trade_no="HPSTALE0001",
        status=PaymentOrderStatus.PENDING,
        buyer_email=user.email,
        amount=Decimal("9.90"),
        product_id="credits_5000",
        credits_amount=5000,
        user_id=user.id,
        expire_at=datetime.now(UTC) - timedelta(hours=24),
    )
    session.add(legacy_order)
    await session.flush()
    old = datetime.now(UTC) - timedelta(hours=48)
    manual_order.created_at = old
    legacy_order.created_at = old
    await session.flush()

    result = await _cancel_stale_orders_async(hours=24, session=session)
    assert result["cancelled_count"] == 1
    await session.refresh(manual_order)
    await session.refresh(legacy_order)
    assert manual_order.status is PaymentOrderStatus.PENDING
    assert legacy_order.status is PaymentOrderStatus.CANCELLED