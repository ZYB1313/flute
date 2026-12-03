"""Subscription page: Credits balance, the published rate table, and packages.

Why the rate table is served by the API
---------------------------------------
The operator asked for the page↔Credit relationship to be **written out** in the
subscription menu. Hard-coding it in the frontend would let the display drift from
the rate actually charged — the worst kind of bug in a paid product. So the table
comes from :func:`credit_service.rate_table`, i.e. from the same config the billing
path reads. What you see is what you are charged.

Products are config-driven
--------------------------
``shop_products`` is a JSON list in site_config, so adding or repricing a package
is a console edit rather than a deploy. The catalogue reader lives in
:mod:`app.services.shop_service` so the display, the admin economics guardrail and
the order-creation path all read the same prices.

Top-up ordering
---------------
``POST /shop/orders`` creates a Credits top-up for the *signed-in* account. Unlike
the activation-code purchase (which happens before an account exists and therefore
verifies a mailbox code), a top-up is authenticated by the session and grants to
``user_id`` directly. Hupijiao returns a QR to poll; afdian returns the author page
plus the email/amount the buyer must use so the webhook can match the payment back
to this order. The own-QR (manual) channel is reserved and not yet wired.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.api.deps import CurrentUser
from app.core.deps import DbSession, request_ip
from app.core.errors import BadRequest, ErrorCode, NotFound
from app.core.ratelimit import check_rate
from app.models.enums import PaymentChannel, PaymentOrderStatus
from app.schemas.common import ok
from app.services import config_service, shop_service
from app.services.config_service import get_config
from app.services.credit_service import credit_view, list_transactions, rate_table

router = APIRouter(prefix="/shop", tags=["shop"])

__all__ = ["router"]


async def _products(session: Any) -> list[dict[str, Any]]:
    """Back-compat alias: the catalogue now lives in shop_service.

    The admin economics endpoint imports this name; keeping the alias means that
    module need not change while the single reader stays in the service.
    """
    return await shop_service.catalogue(session)


@router.get("/overview", summary="订阅总览")
async def overview(session: DbSession, current: CurrentUser) -> dict[str, Any]:
    """Everything the subscription page shows, in one request.

    Args:
        session: request-scoped database session.
        current: the authenticated reader.

    Returns:
        dict[str, Any]: wallet, rate table, packages, channel availability, notice.
    """
    wallet = await credit_view(session, user_id=current.user_id)
    products = await shop_service.catalogue(session)
    rate = wallet.credits_per_page
    for product in products:
        product["pages"] = product["credits"] // rate
        # Unit price per 100 pages, so the buyer can compare packages honestly.
        try:
            price = float(product["price"])
        except (TypeError, ValueError):
            price = 0.0
        pages = product["pages"] or 1
        product["price_per_100_pages"] = round(price / pages * 100, 2)

    channels = {
        "hupijiao": bool(await get_config(session, "hupijiao_enabled", default=False)),
        "afdian": bool(await get_config(session, "afdian_enabled", default=False)),
        "manual": bool(await get_config(session, "manual_pay_enabled", default=False)),
    }
    notice = await get_config(session, "shop_notice", default="")
    manual = {
        "qr_url": await get_config(session, "manual_pay_qr_url", default=""),
        "payee_name": await get_config(session, "manual_pay_payee_name", default=""),
        "notice": await get_config(session, "manual_pay_notice", default=""),
    }
    return ok(
        {
            "wallet": wallet.as_dict(),
            "rates": await rate_table(session),
            "products": products,
            "channels": channels,
            "manual": manual,
            "notice": str(notice or ""),
            "sales_paused": await shop_service.sales_paused(session),
            "afdian_home_url": str(
                await get_config(session, "afdian_home_url", default="") or ""
            ),
        }
    )


@router.get("/transactions", summary="我的 Credits 流水")
async def my_transactions(session: DbSession, current: CurrentUser) -> dict[str, Any]:
    """The reader's own ledger, newest first.

    Args:
        session: request-scoped database session.
        current: the authenticated reader.

    Returns:
        dict[str, Any]: recent movements with the balance after each.
    """
    return ok(await list_transactions(session, user_id=current.user_id))


class TopupOrderIn(BaseModel):
    """Start a Credits top-up: which package, and which channel collects.

    Attributes:
        product_id: the catalogue id chosen on the subscription page.
        channel: ``hupijiao`` or ``afdian``. ``manual`` is reserved.
    """

    product_id: str = Field(min_length=1, max_length=64)
    channel: str = Field(min_length=1, max_length=16)


async def _rate_topup(request: Request) -> None:
    """Throttle top-up order creation (per IP), reusing the payment budget."""
    await check_rate("payment_create", request, "rate_limit_payment_create")


@router.post("/orders", summary="创建加量包订单", dependencies=[Depends(_rate_topup)])
async def create_topup(
    payload: TopupOrderIn, session: DbSession, current: CurrentUser, request: Request
) -> dict[str, Any]:
    """Create a pending Credits top-up for the signed-in account.

    Args:
        payload: chosen product and channel.
        session: request-scoped database session.
        current: the authenticated reader; the grant target is this account.
        request: the incoming request, for the client IP and rate limit.

    Returns:
        dict[str, Any]: ``ok`` envelope. For hupijiao: order number, amount,
        QR / H5 URLs and expiry. For afdian: order number, amount, the author
        page URL and the exact email/amount the buyer must use when sponsoring.
    """
    try:
        channel = PaymentChannel(payload.channel)
    except ValueError:
        raise BadRequest("不支持的支付渠道", code=ErrorCode.BAD_REQUEST) from None
    if channel is PaymentChannel.MANUAL:
        raise BadRequest("自有收款码渠道暂未开放", code=ErrorCode.BAD_REQUEST)

    email = current.user.email or ""
    order = await shop_service.create_topup_order(
        session,
        user_id=current.user_id,
        email=email,
        product_id=payload.product_id,
        channel=channel,
        ip=request_ip(request),
    )

    if channel is PaymentChannel.HUPIJIAO:
        cfg = await config_service.hupijiao_settings(session)
        qrcode_url, mobile_url = await shop_service.topup_pay_urls(session, order, cfg)
        return ok(
            {
                "out_trade_no": order.out_trade_no,
                "status": order.status.value,
                "amount": str(order.amount),
                "credits": order.credits_amount,
                "channel": channel.value,
                "qrcode_url": qrcode_url,
                "mobile_url": mobile_url,
                "expires_at": order.expire_at.isoformat() if order.expire_at else None,
            }
        )

    # Afdian: the buyer sponsors on the author page, filling this email and this
    # exact amount. The webhook matches the platform payment back to this order.
    home_url = str(await get_config(session, "afdian_home_url", default="") or "")
    return ok(
        {
            "out_trade_no": order.out_trade_no,
            "status": order.status.value,
            "amount": str(order.amount),
            "credits": order.credits_amount,
            "channel": channel.value,
            "afdian_home_url": home_url,
            "match_email": order.buyer_email,
            "match_amount": str(order.amount),
            "expires_at": order.expire_at.isoformat() if order.expire_at else None,
        }
    )


@router.get("/my-orders", summary="我的最近加量包订单")
async def my_topup_orders(session: DbSession, current: CurrentUser) -> dict[str, Any]:
    """The reader's own recent top-up orders, newest first.

    The subscription page uses this to resume polling after a refresh or a
    return from the afdian author page, and to show the last purchase result
    even when the dialog was closed. Owner-scoped: only this account's rows.

    Args:
        session: request-scoped database session.
        current: the authenticated reader.

    Returns:
        dict[str, Any]: ``ok`` envelope with up to 10 orders.
    """
    from sqlalchemy import select

    from app.models.payment import PaymentOrder

    stmt = (
        select(PaymentOrder)
        .where(
            PaymentOrder.user_id == current.user_id,
            PaymentOrder.credits_amount > 0,
        )
        .order_by(PaymentOrder.created_at.desc())
        .limit(10)
    )
    rows = list((await session.execute(stmt)).scalars().all())
    return ok(
        [
            {
                "out_trade_no": r.out_trade_no,
                "status": r.status.value,
                "credits": r.credits_amount,
                "channel": r.channel.value,
                "amount": str(r.amount),
                "product_id": r.product_id,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "paid_at": r.paid_at.isoformat() if r.paid_at else None,
            }
            for r in rows
        ]
    )


@router.get("/orders/{out_trade_no}", summary="查询加量包订单状态")
async def topup_status(
    out_trade_no: str, session: DbSession, current: CurrentUser, request: Request
) -> dict[str, Any]:
    """Report a top-up order's status, scoped to its owner.

    Unlike the public licence poll, a top-up belongs to a signed-in account, so
    this requires the session and refuses an order owned by someone else — the
    order number alone is not a capability here.

    For a still-pending hupijiao order inside its window, asks the gateway as a
    callback fallback and settles through the shared top-up path.

    Args:
        out_trade_no: the merchant order number returned at creation.
        session: request-scoped database session.
        current: the authenticated reader.
        request: the incoming request, for the client IP.

    Returns:
        dict[str, Any]: ``ok`` envelope with order number, status and credits.
    """
    from sqlalchemy import select

    from app.models.payment import PaymentOrder

    stmt = select(PaymentOrder).where(PaymentOrder.out_trade_no == out_trade_no)
    order = (await session.execute(stmt)).scalar_one_or_none()
    if order is None or order.user_id != current.user_id:
        raise NotFound("订单不存在", code=ErrorCode.NOT_FOUND)

    # Hupijiao callback fallback: a still-pending order inside its window is
    # re-queried at the gateway, exactly as the licence poll does.
    if (
        order.channel is PaymentChannel.HUPIJIAO
        and order.status is PaymentOrderStatus.PENDING
        and order.expire_at > _utcnow()
    ):
        await _fallback_query_topup(session, order, ip=request_ip(request))
    elif (
        order.channel is PaymentChannel.AFDIAN
        and order.status is PaymentOrderStatus.PENDING
    ):
        # 爱发电回调丢失/延迟时的兜底：拉平台近期订单按邮箱+金额匹配结算，
        # 让订阅页轮询能自己看到「已到账」，不依赖管理员手动 sync。
        from app.services.afdian_service import poll_settle_topup

        settled = await poll_settle_topup(
            session,
            user_id=current.user_id,
            email=order.buyer_email or "",
            amount=order.amount,
        )
        if settled:
            await session.refresh(order)

    return ok(
        {
            "out_trade_no": order.out_trade_no,
            "status": order.status.value,
            "credits": order.credits_amount,
            "channel": order.channel.value,
        }
    )


def _utcnow() -> Any:
    from datetime import UTC, datetime

    return datetime.now(UTC)


async def _fallback_query_topup(session: Any, order: Any, *, ip: str | None) -> None:
    """Re-query hupijiao for a pending top-up and settle if paid.

    Mirrors the licence poll's safety net for a lost callback. A gateway outage
    is not fatal: the callback may still arrive and the next poll retries.
    """
    import json

    from sqlalchemy import select

    from app.models.enums import CallbackDirection
    from app.models.payment import PaymentOrder
    from app.services.hupijiao_service import STATUS_PAID, HupijiaoClient, HupijiaoError

    cfg = await config_service.hupijiao_settings(session)
    if not cfg.appid or not cfg.appsecret:
        return
    client = HupijiaoClient(
        appid=cfg.appid,
        appsecret=cfg.appsecret,
        gateway=cfg.gateway,
        query_gateway=cfg.query_gateway,
    )
    try:
        query = await client.query_order(out_trade_no=order.out_trade_no)
    except HupijiaoError:
        return
    if not (query.found and query.status == STATUS_PAID):
        return
    locked = (
        await session.execute(
            select(PaymentOrder)
            .where(PaymentOrder.out_trade_no == order.out_trade_no)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if locked is None:
        return
    raw = json.dumps(
        {"status": query.status, "open_order_id": query.open_order_id, "found": query.found},
        ensure_ascii=False,
    )
    await shop_service.settle_topup(
        session,
        order=locked,
        transaction_id=None,
        open_order_id=query.open_order_id or None,
        platform_status=query.status,
        direction=CallbackDirection.QUERY,
        raw_payload=raw,
        signature_valid=True,
        amount_matched=True,
        ip=ip,
    )
