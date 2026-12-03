"""Product catalogue, cost guardrail, and Credits top-up settlement (v1.4).

Why a service rather than living in the shop route
--------------------------------------------------
The catalogue is read by three places that must agree: the subscription page
(display), the admin economics guardrail (margin), and the order-creation path
(what is actually charged). Keeping one reader here means a price edit in the
console propagates to all three without a deploy, and none of them can drift.

The top-up settlement is deliberately separate from the activation-code flow in
:mod:`app.services.payment_service`. A licence order locks a code out of a finite
pool and binds it to an email; a Credits order locks nothing and grants a balance
to an *existing* account. Sharing one ``_settle_paid`` would have meant branching
on product type inside the licence logic and risking the pool invariant. Instead
the two flows share the order table, the callback log, the signature/amount checks
and the idempotency discipline, but settle through their own functions.

Idempotency
-----------
Every grant goes through :func:`app.services.credit_service.grant` with
``ref_key = out_trade_no``. The unique ``(user_id, ref_key)`` constraint is the
real guarantee: a callback delivered twice, or a poll that races a callback,
grants once. The order row is also flipped to PAID under a ``FOR UPDATE`` lock,
so the two confirmations serialise exactly as the licence flow does.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import (
    ErrorCode,
    Forbidden,
    NotFound,
    ServiceUnavailable,
)
from app.models.enums import (
    AuditAction,
    CallbackDirection,
    CallbackResult,
    PaymentChannel,
    PaymentOrderStatus,
)
from app.models.payment import PaymentOrder
from app.services import config_service, credit_service
from app.services.audit import write_audit
from app.services.config_service import HupijiaoSettings
from app.services.hupijiao_service import HupijiaoClient, sanitize_title

__all__ = [
    "catalogue",
    "create_topup_order",
    "find_product",
    "match_afdian_topup",
    "sales_paused",
    "settle_topup",
]

logger = logging.getLogger("kbsite.shop")

#: Fallback catalogue, used when the operator has not configured one yet.
#: Prices follow the ratified plan (500/1200/2000 pages at 9.9/19.9/29.9):
#: unit price stays above the licence's implied per-page price, or buying a
#: second licence would beat buying Credits.
_DEFAULT_PRODUCTS: list[dict[str, Any]] = [
    {
        "id": "credits_5000",
        "label": "加量包 Ⅰ",
        "credits": 5000,
        "price": "9.90",
        "highlight": False,
        "channels": ["hupijiao", "afdian", "manual"],
    },
    {
        "id": "credits_12000",
        "label": "加量包 Ⅱ",
        "credits": 12000,
        "price": "19.90",
        "highlight": True,
        "channels": ["hupijiao", "afdian", "manual"],
    },
    {
        "id": "credits_20000",
        "label": "加量包 Ⅲ",
        "credits": 20000,
        "price": "29.90",
        "highlight": False,
        "channels": ["hupijiao", "afdian", "manual"],
    },
]

#: Order-number prefix for Credits top-ups. Distinct from the licence flow's
#: ``HP`` so an operator can tell the two apart in the order list at a glance.
_TOPUP_PREFIX = "CR"


async def catalogue(session: AsyncSession) -> list[dict[str, Any]]:
    """Read the configured catalogue, falling back to the ratified defaults.

    Args:
        session: database session.

    Returns:
        list[dict[str, Any]]: sellable products, each with id/label/credits/
        price/highlight/channels. Never empty.
    """
    raw = await config_service.get_config(session, "shop_products", default=None)
    if not raw:
        return [dict(p) for p in _DEFAULT_PRODUCTS]
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return [dict(p) for p in _DEFAULT_PRODUCTS]
    if not isinstance(raw, list) or not raw:
        return [dict(p) for p in _DEFAULT_PRODUCTS]
    cleaned: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("id") or "").strip()
        try:
            amount = int(item.get("credits") or 0)
        except (TypeError, ValueError):
            continue
        if not pid or amount <= 0:
            continue
        cleaned.append(
            {
                "id": pid,
                "label": str(item.get("label") or pid),
                "credits": amount,
                "price": str(item.get("price") or "0"),
                "highlight": bool(item.get("highlight")),
                "channels": [
                    str(c) for c in (item.get("channels") or []) if isinstance(c, str)
                ],
            }
        )
    return cleaned or [dict(p) for p in _DEFAULT_PRODUCTS]


async def find_product(session: AsyncSession, product_id: str) -> dict[str, Any] | None:
    """Look up one product by id.

    Args:
        session: database session.
        product_id: the catalogue id the buyer chose.

    Returns:
        dict[str, Any] | None: the product, or None when no such id exists.
    """
    pid = (product_id or "").strip()
    for product in await catalogue(session):
        if product["id"] == pid:
            return product
    return None


def _price_decimal(value: Any) -> Decimal | None:
    """Coerce a catalogue price to an exact Decimal, or None when unusable."""
    try:
        price = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError):
        return None
    if price <= 0:
        return None
    return price.quantize(Decimal("0.01"))


async def sales_paused(session: AsyncSession) -> bool:
    """Whether the cost guardrail is currently pausing NEW purchases.

    Reads the same worst-case economics the admin ``/economics`` endpoint shows:
    per-page token BUDGET (not the observed average) times the model price, plus
    the MinerU per-page cost. If the operator has armed the pause switch and the
    worst margin across the catalogue is negative, new sales stop. Existing
    balances and already-paid orders are never affected.

    Args:
        session: database session.

    Returns:
        bool: True when new purchases must be refused.
    """
    pause = bool(
        await config_service.get_config(
            session, "selfbuild_pause_on_negative_margin", default=False
        )
    )
    if not pause:
        return False
    model_price = float(
        await config_service.get_config(
            session, "selfbuild_cost_per_1k_tokens", default=0.00145
        )
        or 0.00145
    )
    mineru_price = float(
        await config_service.get_config(session, "mineru_cost_per_page", default=0.0) or 0.0
    )
    budget = int(
        await config_service.get_config(
            session, "selfbuild_token_budget_per_page", default=6000
        )
        or 6000
    )
    rate = await credit_service.credits_per_page(session)
    cost_per_page = budget / 1000.0 * model_price + mineru_price
    for product in await catalogue(session):
        pages = max(1, product["credits"] // rate)
        price = _price_decimal(product["price"])
        if price is None:
            continue
        cost = Decimal(str(pages)) * Decimal(str(cost_per_page))
        if Decimal(str(price)) - cost < 0:
            return True
    return False


def _make_topup_trade_no() -> str:
    """A merchant order number for a Credits top-up (digits/letters, <=32 chars)."""
    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    return f"{_TOPUP_PREFIX}{stamp}{uuid.uuid4().hex[:8].upper()}"


async def create_topup_order(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    email: str,
    product_id: str,
    channel: PaymentChannel,
    ip: str | None,
) -> PaymentOrder:
    """Create a pending Credits top-up order for an existing account.

    Unlike the licence flow this locks no code and verifies no mailbox code: the
    buyer is already signed in, so the account is proven by the session, and the
    grant target is ``user_id`` (not the email, which is only a matching hint for
    the afdian channel). The price is read from the catalogue at order time and
    frozen on the row, so a later price edit cannot change what this buyer owes.

    Args:
        session: database session.
        user_id: the account that will receive the Credits.
        email: the account's address, stored for afdian matching and display.
        product_id: chosen catalogue id.
        channel: which gateway will collect the money.
        ip: client address, for the audit trail.

    Returns:
        PaymentOrder: the flushed, pending order row.

    Raises:
        Forbidden: the channel is off, or the guardrail has paused new sales.
        NotFound: no such product, or it is not sold on this channel.
        ServiceUnavailable: the gateway is not configured.
    """
    if await sales_paused(session):
        raise Forbidden(
            "成本护栏已暂停新购：当前定价低于成本，请联系站长调整后再试",
            code=ErrorCode.FORBIDDEN,
        )

    product = await find_product(session, product_id)
    if product is None:
        raise NotFound("商品不存在", code=ErrorCode.NOT_FOUND)
    if channel.value not in product["channels"]:
        raise NotFound("该商品不支持此支付渠道", code=ErrorCode.NOT_FOUND)
    price = _price_decimal(product["price"])
    if price is None:
        raise ServiceUnavailable("商品价格未配置", code=ErrorCode.SERVICE_UNAVAILABLE)

    enabled_key = {
        PaymentChannel.HUPIJIAO: "hupijiao_enabled",
        PaymentChannel.AFDIAN: "afdian_enabled",
        PaymentChannel.MANUAL: "manual_pay_enabled",
    }[channel]
    if not bool(await config_service.get_config(session, enabled_key, default=False)):
        raise Forbidden("支付渠道未开启", code=ErrorCode.FORBIDDEN)

    if channel is PaymentChannel.AFDIAN:
        # 爱发电是「跳转赞助 + 邮箱/金额匹配」，买家可能几小时后才付；
        # 10 分钟虎皮椒 TTL 会让订单早早过期、匹配不上。给 24h，与清理窗口对齐。
        ttl = 24 * 60
    else:
        ttl = int(
            await config_service.get_config(session, "hupijiao_order_ttl_minutes", default=10)
            or 10
        )
    order = PaymentOrder(
        channel=channel,
        out_trade_no=_make_topup_trade_no(),
        status=PaymentOrderStatus.PENDING,
        buyer_email=email.strip().lower(),
        amount=price,
        title=sanitize_title(product["label"]),
        product_id=product["id"],
        credits_amount=int(product["credits"]),
        user_id=user_id,
        expire_at=datetime.now(UTC) + timedelta(minutes=ttl),
    )
    session.add(order)
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.PAYMENT_ORDER_CREATED,
        actor_user_id=user_id,
        target_type="payment_order",
        target_id=order.out_trade_no,
        ip=ip,
        detail={
            "channel": channel.value,
            "amount": str(price),
            "product_id": product["id"],
            "credits": int(product["credits"]),
            "kind": "credits_topup",
        },
    )
    logger.info(
        "topup order created: order=%s channel=%s credits=%s",
        order.out_trade_no,
        channel.value,
        product["credits"],
    )
    return order


async def topup_pay_urls(
    session: AsyncSession, order: PaymentOrder, cfg: HupijiaoSettings
) -> tuple[str, str]:
    """Ask hupijiao for the QR / H5 URLs of a top-up order.

    Args:
        session: database session.
        order: the pending top-up order (amount already frozen on the row).
        cfg: gateway settings.

    Returns:
        tuple[str, str]: ``(qrcode_url, mobile_url)``.

    Raises:
        ServiceUnavailable: the gateway is not fully configured.
        HupijiaoError: the gateway rejected the order or was unreachable.
    """
    if not cfg.appid or not cfg.appsecret or not cfg.notify_url:
        raise ServiceUnavailable("支付渠道未配置", code=ErrorCode.SERVICE_UNAVAILABLE)
    client = HupijiaoClient(
        appid=cfg.appid,
        appsecret=cfg.appsecret,
        gateway=cfg.gateway,
        query_gateway=cfg.query_gateway,
    )
    result = await client.create_order(
        out_trade_no=order.out_trade_no,
        total_fee=str(order.amount),
        title=order.title,
        notify_url=cfg.notify_url,
        return_url=cfg.return_url,
    )
    order.open_order_id = result.order_id or None
    order.raw_response = json.dumps(
        {
            "openid": result.order_id,
            "url_qrcode": result.qrcode_url,
            "url": result.mobile_url,
        },
        ensure_ascii=False,
    )
    await session.flush()
    return result.qrcode_url, result.mobile_url


async def settle_topup(
    session: AsyncSession,
    *,
    order: PaymentOrder,
    transaction_id: str | None,
    open_order_id: str | None,
    platform_status: str,
    direction: CallbackDirection,
    raw_payload: str,
    signature_valid: bool,
    amount_matched: bool | None,
    ip: str | None,
) -> CallbackResult:
    """Confirm a paid Credits top-up: grant the balance, idempotently.

    The caller has already locked the order row and verified the payment is
    genuine (signature + amount for hupijiao; platform re-query for afdian). This
    re-checks only idempotency, because a concurrent path may have settled it.

    Args:
        session: database session.
        order: the top-up order row, locked FOR UPDATE by the caller.
        transaction_id: gateway transaction number, if known.
        open_order_id: gateway internal order id, if known.
        platform_status: the gateway's paid status token.
        direction: how this confirmation reached us.
        raw_payload: verbatim parameters, for the callback log.
        signature_valid: recorded on the log row.
        amount_matched: recorded on the log row (None when not evaluated).
        ip: source address.

    Returns:
        CallbackResult: ACCEPTED if this call granted, DUPLICATE if already paid,
        ERROR if the order carries no grant target (a corrupt state).
    """
    from app.services.payment_service import _log_callback

    if order.status == PaymentOrderStatus.PAID:
        await _log_callback(
            session,
            order_id=order.id,
            out_trade_no=order.out_trade_no,
            direction=direction,
            raw_payload=raw_payload,
            signature_valid=signature_valid,
            amount_matched=amount_matched,
            result=CallbackResult.DUPLICATE,
            error_detail="order already paid",
            ip=ip,
        )
        return CallbackResult.DUPLICATE

    if order.user_id is None or order.credits_amount <= 0:
        # A top-up with no target account or no amount cannot be fulfilled. Log
        # loudly and leave it for an operator rather than taking money for nothing.
        logger.error("paid topup %s has no grant target; cannot fulfil", order.out_trade_no)
        await _log_callback(
            session,
            order_id=order.id,
            out_trade_no=order.out_trade_no,
            direction=direction,
            raw_payload=raw_payload,
            signature_valid=signature_valid,
            amount_matched=amount_matched,
            result=CallbackResult.ERROR,
            error_detail="topup has no user_id or credits_amount",
            ip=ip,
        )
        return CallbackResult.ERROR

    granted = await credit_service.grant(
        session,
        user_id=order.user_id,
        amount=order.credits_amount,
        reason="purchase",
        ref_key=order.out_trade_no,
        detail={
            "product_id": order.product_id,
            "channel": order.channel.value,
            "amount": str(order.amount),
        },
    )

    order.status = PaymentOrderStatus.PAID
    order.paid_at = datetime.now(UTC)
    order.transaction_id = transaction_id or order.transaction_id
    order.open_order_id = open_order_id or order.open_order_id
    order.platform_status = platform_status
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.PAYMENT_PAID,
        actor_user_id=order.user_id,
        target_type="payment_order",
        target_id=order.out_trade_no,
        ip=ip,
        detail={
            "channel": order.channel.value,
            "amount": str(order.amount),
            "credits": order.credits_amount,
            "kind": "credits_topup",
            "granted": granted,
        },
    )
    await _log_callback(
        session,
        order_id=order.id,
        out_trade_no=order.out_trade_no,
        direction=direction,
        raw_payload=raw_payload,
        signature_valid=signature_valid,
        amount_matched=amount_matched,
        result=CallbackResult.ACCEPTED,
        error_detail=None,
        ip=ip,
    )
    logger.info(
        "topup settled: order=%s credits=%s via=%s granted=%s",
        order.out_trade_no,
        order.credits_amount,
        direction.value,
        granted,
    )
    return CallbackResult.ACCEPTED


async def match_afdian_topup(
    session: AsyncSession,
    *,
    email: str | None,
    amount: Decimal | None,
    platform_order_no: str,
    actor_id: Any | None = None,
) -> PaymentOrder | None:
    """Try to settle a pending afdian Credits order from a platform payment.

    Afdian does not echo our order number back, so a top-up bought there is
    matched by **email + exact amount** against the buyer's own pending orders.
    The platform re-query in ``handle_webhook`` has already established that the
    money is real and the email/amount came from the platform, not the request
    body, so this match cannot be redirected by a forged remark.

    Matching is conservative: exactly one pending order for this email at this
    amount, otherwise nothing is granted and the order stays pending for an
    operator to bind manually. Two pending orders at the same price are ambiguous
    and must not be auto-settled -- granting the wrong one would credit an order
    the buyer may not have paid for.

    Args:
        session: database session.
        email: the buyer address parsed from the platform order.
        amount: what the platform reports was paid.
        platform_order_no: the platform's order number, for the audit trail.
        actor_id: admin who triggered a manual sync, if any.

    Returns:
        PaymentOrder | None: the settled order, or None when no unambiguous match.
    """
    if not email or amount is None:
        return None
    addr = email.strip().lower()
    stmt = (
        select(PaymentOrder)
        .where(
            PaymentOrder.channel == PaymentChannel.AFDIAN,
            PaymentOrder.status == PaymentOrderStatus.PENDING,
            PaymentOrder.buyer_email == addr,
            PaymentOrder.amount == amount,
            PaymentOrder.credits_amount > 0,
        )
        .with_for_update()
    )
    candidates = list((await session.execute(stmt)).scalars().all())
    if len(candidates) != 1:
        if candidates:
            logger.info(
                "afdian topup match ambiguous: email=%s amount=%s count=%s",
                addr,
                amount,
                len(candidates),
            )
        return None
    order = candidates[0]
    raw = json.dumps(
        {"platform_order_no": platform_order_no, "email": addr, "amount": str(amount)},
        ensure_ascii=False,
    )
    await settle_topup(
        session,
        order=order,
        transaction_id=platform_order_no,
        open_order_id=platform_order_no,
        platform_status="OD",
        direction=CallbackDirection.NOTIFY,
        raw_payload=raw,
        signature_valid=True,
        amount_matched=True,
        ip=None,
    )
    await write_audit(
        session,
        action=AuditAction.AFDIAN_ORDER_RECEIVED,
        actor_user_id=actor_id,
        target_type="payment_order",
        target_id=order.out_trade_no,
        detail={
            "kind": "credits_topup_match",
            "platform_order_no": platform_order_no,
            "credits": order.credits_amount,
        },
    )
    return order
