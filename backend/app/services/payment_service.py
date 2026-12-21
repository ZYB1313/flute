"""Own-QR payment orchestration: order creation, status polling, admin confirm.

This is the decision layer for the MANUAL (own collection QR code) channel. It
is transport-agnostic -- no ``Request`` or ``Response`` objects appear here -- so
the same functions are exercised by the HTTP routers and by the database-backed
tests. Rate limiting lives in the router (:mod:`app.api.v1.payments`), because
that is an HTTP concern.

v2.2.1 retired the hupijiao gateway. The site now collects money through its own
QR code (after ICP filing), so there is no payment callback to verify: the buyer
scans, pays, and the payment is confirmed by an operator (or, later, a merchant
callback) through :func:`admin_confirm_manual`. **Polling never settles.** A
buyer claiming "I paid" is not evidence of payment; only a confirmation through
the settle path grants Credits or binds a licence.

THE MONEY PATH, AND WHY ITS ORDER IS NOT NEGOTIABLE
---------------------------------------------------
A confirmation turns real money into real access, so it is written to fail safe
at every step:

1. **Lock the order row** (``SELECT ... FOR UPDATE``) so two concurrent
   confirmations of the same order cannot both proceed.
2. **Check the channel.** Only MANUAL orders can be confirmed by an operator;
   afdian orders settle through their platform re-query, and historical hupijiao
   orders are terminal records.
3. **Idempotency.** An order already ``PAID`` is a duplicate; it returns without
   issuing a second code or granting a second balance. The frontend polls and an
   operator may click twice -- this is what makes that safe.
4. **Settle in one transaction.** Credits go through
   :func:`~app.services.shop_service.settle_topup` (grant keyed by order number,
   unique constraint); licences go through :func:`_settle_paid` → ``bind_code``.
   Every outcome is recorded in the callback log and the audit trail.

WHY ORDER CREATION LOCKS A CODE BEFORE SHOWING THE QR
-----------------------------------------------------
The buyer gets a QR code *before* paying, so the code they will receive must be
reserved at order time. :func:`acquire_code` locks one out of the pool first. If
anything later in the request fails, the whole request rolls back (``get_db``
rolls back on exception), releasing the lock -- no code is stranded by an order
that never existed. The reverse order would risk showing a buyer a QR code with
no code behind it.

An email that already holds a *currently valid* licence is rejected up front:
``licenses.user_id`` is unique, so such a purchase could not grant anything, and
it is better to refuse the order than to take the money and fail to deliver. A
*lapsed* licence is allowed through -- that is a renewal, and
:func:`~app.services.code_pool_service.bind_code` reactivates it.

MANUAL ORDERS ARE EXEMPT FROM THE STALE-ORDER SWEEP
---------------------------------------------------
A buyer may scan the QR hours later (the notice even asks them to quote the
order number in the transfer remark). The daily sweep therefore skips MANUAL
orders; ``expire_at`` is a display window, not a cancellation deadline. An
operator confirms any PENDING MANUAL order regardless of age.
"""

from __future__ import annotations

import json
import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import (
    BadRequest,
    Conflict,
    ErrorCode,
    Forbidden,
    NotFound,
    ServiceUnavailable,
)
from app.models.activation import ActivationCode, License
from app.models.enums import (
    ActivationCodeStatus,
    AuditAction,
    CallbackDirection,
    CallbackResult,
    LicenseStatus,
    PaymentChannel,
    PaymentOrderStatus,
)
from app.models.payment import PaymentCallback, PaymentOrder
from app.models.user import User
from app.schemas.payment import CreateOrderOut, OrderStatusOut
from app.services import config_service
from app.services.audit import write_audit
from app.services.auth import verify_code_row
from app.services.code_pool_service import acquire_code, bind_code
from app.services.shop_service import sanitize_title

__all__ = [
    "admin_confirm_manual",
    "admin_count_orders",
    "admin_get_order",
    "admin_list_orders",
    "admin_pool_status",
    "create_order",
    "get_order_status",
]

logger = logging.getLogger("kbsite.payment")

#: Merchant order-number prefix. ``MP`` (manual pay) + a 14-digit timestamp +
#: 8 hex characters is 24 characters, unambiguous in the admin list. Historical
#: hupijiao orders keep their ``HP`` prefix on the row.
_ORDER_PREFIX = "MP"

#: Display window for a MANUAL order. Not a cancellation deadline -- the sweep
#: skips MANUAL orders entirely (see module docstring).
_ORDER_TTL = timedelta(hours=24)

#: Status token recorded on a confirmed order. Kept as ``OD`` ("paid") for
#: continuity with historical rows and the admin console's status column.
_STATUS_PAID = "OD"


def _now() -> datetime:
    """Timezone-aware current UTC time.

    Returns:
        datetime: now, with tzinfo set.
    """
    return datetime.now(UTC)


def _make_out_trade_no() -> str:
    """Generate a merchant order number.

    Returns:
        str: ``MP`` + ``YYYYMMDDHHMMSS`` + 8 hex characters (24 total, using only
        digits and letters). The random suffix is from the CSPRNG, so two orders
        in the same second do not collide; the ``out_trade_no`` unique constraint
        is the final guard.
    """
    stamp = _now().strftime("%Y%m%d%H%M%S")
    return f"{_ORDER_PREFIX}{stamp}{secrets.token_hex(4).upper()}"


async def _has_active_licence(session: AsyncSession, email: str) -> bool:
    """Whether an email already holds a currently-valid licence.

    Args:
        session: database session.
        email: the buyer's address.

    Returns:
        bool: True when an ACTIVE, unexpired licence exists for this address. A
        lapsed one returns False, so a renewal is not mistaken for a duplicate.
    """
    addr = email.strip().lower()
    now = _now()
    stmt = (
        select(License.id)
        .join(User, User.id == License.user_id)
        .where(
            User.email == addr,
            License.status == LicenseStatus.ACTIVE,
            or_(License.expire_at.is_(None), License.expire_at > now),
        )
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none() is not None


async def _log_callback(
    session: AsyncSession,
    *,
    channel: PaymentChannel,
    order_id: Any | None,
    out_trade_no: str | None,
    direction: CallbackDirection,
    raw_payload: str,
    signature_valid: bool,
    amount_matched: bool | None,
    result: CallbackResult,
    error_detail: str | None,
    ip: str | None,
) -> None:
    """Append one row to the callback log.

    Args:
        session: database session.
        channel: the order's payment channel (no longer hardcoded -- afdian and
            MANUAL confirmations must be distinguishable in the log).
        order_id: the matched order, or None when unmatched.
        out_trade_no: the merchant order number as claimed by the payload.
        direction: notify (platform pushed), query (we polled) or manual
            (operator confirmed).
        raw_payload: the verbatim parameters, for dispute evidence.
        signature_valid: whether the confirmation source was trusted.
        amount_matched: whether the amount matched, or None if not evaluated.
        result: the verdict.
        error_detail: why it was rejected, if it was. Never a credential.
        ip: source address.
    """
    session.add(
        PaymentCallback(
            order_id=order_id,
            out_trade_no=out_trade_no,
            channel=channel,
            direction=direction,
            raw_payload=raw_payload,
            signature_valid=signature_valid,
            amount_matched=amount_matched,
            result=result,
            error_detail=error_detail,
            request_ip=ip,
        )
    )
    await session.flush()


async def _settle_paid(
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
    """Confirm a paid order: bind the code, or record a duplicate.

    Shared by the operator confirmation and any future merchant callback so all
    sources confirm a payment identically. Assumes the caller has already locked
    the order row and established that the payment is genuine; it re-checks only
    idempotency, because a concurrent path may have settled this order between
    the caller's read and this call.

    Args:
        session: database session.
        order: the order row, already locked ``FOR UPDATE`` by the caller.
        transaction_id: the confirming source's transaction number, if known.
        open_order_id: the confirming source's internal order id, if known.
        platform_status: the paid status token (``OD``).
        direction: how this confirmation reached us.
        raw_payload: the verbatim parameters, for the callback log.
        signature_valid: recorded on the log row.
        amount_matched: recorded on the log row. None when the confirming source
            carried no amount to compare -- an operator confirms against the
            order's own frozen amount -- recorded as "not evaluated", distinct
            from a mismatch.
        ip: source address.

    Returns:
        CallbackResult: ``ACCEPTED`` if this call issued the code, ``DUPLICATE``
        if the order was already paid, or ``ERROR`` if the order had no code to
        bind (a corrupt state, logged for an operator).
    """
    if order.status == PaymentOrderStatus.CANCELLED:
        # Cancelled is terminal for both licence and Credits products. Reject a
        # late confirmation instead of binding a code or granting credits.
        await _log_callback(
            session,
            channel=order.channel,
            order_id=order.id,
            out_trade_no=order.out_trade_no,
            direction=direction,
            raw_payload=raw_payload,
            signature_valid=signature_valid,
            amount_matched=amount_matched,
            result=CallbackResult.REJECTED_STATUS,
            error_detail="order already cancelled",
            ip=ip,
        )
        return CallbackResult.REJECTED_STATUS

    # v1.4: a Credits top-up settles through its own path -- grant the balance to
    # the account, not bind a licence code. The discriminator is credits_amount,
    # NOT product_id: licence orders carry product_id="licence" by default, so a
    # truthy product_id check would misroute every licence.
    if order.credits_amount > 0:
        from app.services.shop_service import settle_topup

        return await settle_topup(
            session,
            order=order,
            transaction_id=transaction_id,
            open_order_id=open_order_id,
            platform_status=platform_status,
            direction=direction,
            raw_payload=raw_payload,
            signature_valid=signature_valid,
            amount_matched=amount_matched,
            ip=ip,
        )

    if order.status == PaymentOrderStatus.PAID:
        # Idempotent: already settled by an earlier confirmation. Record the
        # duplicate and issue nothing.
        await _log_callback(
            session,
            channel=order.channel,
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

    if order.code_id is None:
        # An order with no locked code cannot be fulfilled. This should be
        # impossible (creation locks a code before the order is usable), so it is
        # a corrupt state: log it loudly and do NOT mark the order paid, leaving
        # it for an operator rather than silently taking money for nothing.
        logger.error("paid order %s has no code_id; cannot fulfil", order.out_trade_no)
        await _log_callback(
            session,
            channel=order.channel,
            order_id=order.id,
            out_trade_no=order.out_trade_no,
            direction=direction,
            raw_payload=raw_payload,
            signature_valid=signature_valid,
            amount_matched=amount_matched,
            result=CallbackResult.ERROR,
            error_detail="order has no locked code",
            ip=ip,
        )
        return CallbackResult.ERROR

    # Bind first, then flip the order to PAID, in one transaction. bind_code is
    # itself idempotent and reactivates a lapsed licence, so a renewal works.
    await bind_code(session, code_id=order.code_id, email=order.buyer_email, request_ip=ip)

    order.status = PaymentOrderStatus.PAID
    order.paid_at = _now()
    order.transaction_id = transaction_id or order.transaction_id
    order.open_order_id = open_order_id or order.open_order_id
    order.platform_status = platform_status
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.PAYMENT_PAID,
        target_type="payment_order",
        target_id=order.out_trade_no,
        ip=ip,
        detail={"channel": order.channel.value, "amount": str(order.amount)},
    )
    await _log_callback(
        session,
        channel=order.channel,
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
    logger.info("payment settled: order=%s via=%s", order.out_trade_no, direction.value)
    return CallbackResult.ACCEPTED


async def create_order(
    session: AsyncSession, *, email: str, code: str, ip: str | None
) -> CreateOrderOut:
    """Create a pending MANUAL order, lock a code, and return the site's QR.

    The buyer proves control of the mailbox *before* paying (email + verification
    code at order time), so on confirmation the licence binds straight to that
    address -- no post-payment email lookup needed. The email lookup channel
    (``/site/my-codes``) stays open as a fallback.

    Args:
        session: database session.
        email: the buyer's address; the licence will be bound to it on payment.
        code: the verification code sent to that address with
            ``purpose="purchase"``. Checked before a code leaves the pool.
        ip: client address, for the audit trail.

    Returns:
        CreateOrderOut: the order number, amount, site QR code and expiry.

    Raises:
        Forbidden: the own-QR channel is switched off.
        ServiceUnavailable: the QR code or price is not configured, or the code
            pool is empty (nothing to sell).
        Conflict: the email already holds a currently-valid licence.
        NotFound / Unauthorized: the verification code was never issued, or is
            wrong, expired or exhausted.
    """
    if not bool(await config_service.get_config(session, "manual_pay_enabled", default=False)):
        raise Forbidden("支付渠道未开启", code=ErrorCode.FORBIDDEN)
    qr_url = str(
        await config_service.get_config(session, "manual_pay_qr_url", default="") or ""
    ).strip()
    if not qr_url:
        raise ServiceUnavailable("收款码未配置", code=ErrorCode.SERVICE_UNAVAILABLE)
    price = config_service._as_price(
        await config_service.get_config(session, "manual_pay_price", default=None)
    )
    if price is None:
        raise ServiceUnavailable("支付价格未配置", code=ErrorCode.SERVICE_UNAVAILABLE)

    addr = email.strip().lower()
    if await _has_active_licence(session, addr):
        # Refuse before taking money: a unique-constraint licence means this
        # purchase could grant nothing. A lapsed licence is NOT caught here, so a
        # renewal proceeds and bind_code reactivates it.
        raise Conflict(
            "该邮箱已开通，无需重复购买",
            code=ErrorCode.EMAIL_ALREADY_REGISTERED,
        )

    # Prove control of the mailbox BEFORE a code leaves the pool.
    #
    # This is a denial-of-service control, not a payment control. Order creation
    # locks a real code, so an endpoint that accepted a bare email would let
    # anyone drain the pool with orders addressed to mailboxes they do not own --
    # and the per-IP rate limit cannot stop that, because IPs are cheap to rotate
    # while a receiving mailbox is not.
    #
    # Consuming the code here is safe against a later failure: verify_code_row
    # flushes into THIS transaction, so if anything below raises, get_db rolls
    # the whole request back and the buyer's code is still live for a retry.
    await verify_code_row(session, email=addr, purpose="purchase", code=code)

    # Lock a code first. Creating the order row before acquiring gives
    # acquire_code a real order id to point its foreign key at; if the pool is
    # empty the exception rolls the row back.
    title_raw = str(
        await config_service.get_config(session, "manual_pay_title", default="Flute 知识库会员")
        or "Flute 知识库会员"
    )
    order = PaymentOrder(
        channel=PaymentChannel.MANUAL,
        out_trade_no=_make_out_trade_no(),
        status=PaymentOrderStatus.PENDING,
        buyer_email=addr,
        amount=price,
        title=sanitize_title(title_raw),
        expire_at=_now() + _ORDER_TTL,
    )
    session.add(order)
    await session.flush()

    pool_code = await acquire_code(session, order_id=order.id, email=addr)
    if pool_code is None:
        # Pool exhausted. The order row rolls back with the request; nothing is
        # stranded. Surface as 503 so the buyer knows to retry later and the
        # operator sees it is a stocking problem, not a buyer error.
        logger.error("manual order failed: code pool empty (order=%s)", order.out_trade_no)
        raise ServiceUnavailable(
            "暂无可用激活码，请稍后再试或联系管理员",
            code=ErrorCode.SERVICE_UNAVAILABLE,
        )
    order.code_id = pool_code.id
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.PAYMENT_ORDER_CREATED,
        target_type="payment_order",
        target_id=order.out_trade_no,
        ip=ip,
        detail={"channel": PaymentChannel.MANUAL.value, "amount": str(price)},
    )
    logger.info("manual order created: order=%s amount=%s", order.out_trade_no, price)

    payee_name = str(
        await config_service.get_config(session, "manual_pay_payee_name", default="") or ""
    ).strip()
    notice = str(
        await config_service.get_config(session, "manual_pay_notice", default="") or ""
    ).strip()
    return CreateOrderOut(
        out_trade_no=order.out_trade_no,
        status=order.status.value,
        amount=str(order.amount),
        qrcode_url=qr_url,
        mobile_url="",
        channel=PaymentChannel.MANUAL.value,
        payee_name=payee_name,
        notice=notice,
        expires_at=order.expire_at.isoformat() if order.expire_at else None,
    )


async def get_order_status(
    session: AsyncSession, *, out_trade_no: str, ip: str | None
) -> OrderStatusOut:
    """Report an order's status to the polling frontend. READ-ONLY.

    The frontend polls this every few seconds while the QR code is displayed.
    Polling **never settles**: the own-QR channel has no callback to verify, so a
    status read cannot establish that money arrived. Only an operator
    confirmation (:func:`admin_confirm_manual`) -- or a future merchant callback
    through the same settle path -- flips the order to paid. This is the security
    boundary that stops "I paid, trust me" from granting access.

    Args:
        session: database session.
        out_trade_no: the merchant order number the buyer was given.
        ip: client address (unused for settlement; kept for signature stability).

    Returns:
        OrderStatusOut: the current status, plus the buyer's own activation code
        once (and only once) the order is actually paid.

    Raises:
        NotFound: no such order.
    """
    stmt = select(PaymentOrder).where(PaymentOrder.out_trade_no == out_trade_no)
    order = (await session.execute(stmt)).scalar_one_or_none()
    if order is None:
        raise NotFound("订单不存在", code=ErrorCode.NOT_FOUND)

    return OrderStatusOut(
        out_trade_no=order.out_trade_no,
        status=order.status.value,
        activation_code=await _code_for_paid_order(session, order),
    )


async def _code_for_paid_order(
    session: AsyncSession, order: PaymentOrder
) -> str | None:
    """The buyer's own code, but ONLY once the order is actually paid.

    Args:
        session: database session.
        order: the order being reported.

    Returns:
        str | None: plaintext for a paid order with a recoverable code; None for
        pending/cancelled orders and for codes minted before migration 0017.

    The guard on ``status`` is the security boundary: without it, anyone holding
    an order number could poll a PENDING order and read the code that was merely
    reserved for it -- i.e. take the goods without paying.
    """
    if order.status != PaymentOrderStatus.PAID or order.code_id is None:
        return None
    from app.services.code_pool_service import code_plaintext_for_order

    return await code_plaintext_for_order(session, code_id=order.code_id)


# ---------------------------------------------------------------------------
# admin console queries (E-series)
# ---------------------------------------------------------------------------


def _project_order(order: PaymentOrder, *, include_raw: bool = False) -> dict[str, Any]:
    """Render an order row for the admin console.

    Args:
        order: the order, with its ``code`` relationship eagerly loaded when a
            code exists (the list query passes ``selectinload``).
        include_raw: include the stored gateway response.

    Returns:
        dict[str, Any]: the projection. ``code_plaintext`` is always None -- a
        pool code's plaintext is unrecoverable after generation, and the prefix
        is enough to match a buyer's report.
    """
    projected: dict[str, Any] = {
        "id": str(order.id),
        "channel": order.channel.value,
        "out_trade_no": order.out_trade_no,
        "status": order.status.value,
        "buyer_email": order.buyer_email,
        "amount": str(order.amount) if order.amount is not None else None,
        "title": order.title,
        "transaction_id": order.transaction_id,
        "open_order_id": order.open_order_id,
        "platform_status": order.platform_status,
        "code_prefix": order.code.code_prefix if order.code is not None else None,
        "code_id": str(order.code_id) if order.code_id else None,
        "paid_at": order.paid_at.isoformat() if order.paid_at else None,
        "cancelled_at": order.cancelled_at.isoformat() if order.cancelled_at else None,
        "created_at": order.created_at.isoformat() if order.created_at else None,
        "code_plaintext": None,
    }
    if include_raw:
        projected["raw_response"] = order.raw_response
    return projected


def _project_callback(row: PaymentCallback) -> dict[str, Any]:
    """Render one callback-log row for the order detail view.

    Args:
        row: the callback log entry.

    Returns:
        dict[str, Any]: the projection. The raw payload is included here because
        this view is admin-only and the payload is the evidence an operator needs
        when investigating a disputed payment.
    """
    return {
        "id": row.id,
        "direction": row.direction.value,
        "signature_valid": row.signature_valid,
        "amount_matched": row.amount_matched,
        "result": row.result.value,
        "error_detail": row.error_detail,
        "raw_payload": row.raw_payload,
        "request_ip": row.request_ip,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def admin_list_orders(
    session: AsyncSession,
    *,
    status: PaymentOrderStatus | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """List payment orders for the admin console, newest first.

    Args:
        session: database session.
        status: optional lifecycle filter.
        limit: page size.
        offset: rows to skip.

    Returns:
        list[dict[str, Any]]: order projections.
    """
    stmt = (
        select(PaymentOrder)
        .options(selectinload(PaymentOrder.code))
        .order_by(PaymentOrder.created_at.desc())
    )
    if status is not None:
        stmt = stmt.where(PaymentOrder.status == status)
    stmt = stmt.limit(limit).offset(offset)
    rows = (await session.execute(stmt)).scalars().all()
    return [_project_order(row) for row in rows]


async def admin_count_orders(
    session: AsyncSession, *, status: PaymentOrderStatus | None = None
) -> int:
    """Count payment orders, optionally filtered by lifecycle state.

    Exists so the admin list returns a real total for pagination rather than the
    length of the current page.

    Args:
        session: database session.
        status: filter to one lifecycle state.

    Returns:
        int: matching row count.
    """
    stmt = select(func.count()).select_from(PaymentOrder)
    if status is not None:
        stmt = stmt.where(PaymentOrder.status == status)
    return int((await session.execute(stmt)).scalar_one())


async def admin_get_order(session: AsyncSession, order_id: str) -> dict[str, Any]:
    """One order in full, plus every callback/query attempt against it.

    The callback log is the reason this route exists separately from the list:
    when a buyer says "I paid and got nothing", this is the screen that answers
    whether a confirmation never happened, or was recorded as a duplicate.

    Args:
        session: database session.
        order_id: the local order id.

    Returns:
        dict[str, Any]: the order projection (with raw response) plus a
        ``callbacks`` list, newest first.

    Raises:
        NotFound: no such order.
    """
    order = (
        await session.execute(
            select(PaymentOrder)
            .options(selectinload(PaymentOrder.code))
            .where(PaymentOrder.id == uuid.UUID(order_id))
        )
    ).scalar_one_or_none()
    if order is None:
        raise NotFound("订单不存在", code=ErrorCode.NOT_FOUND)

    logs = (
        await session.execute(
            select(PaymentCallback)
            .where(PaymentCallback.order_id == order.id)
            .order_by(PaymentCallback.created_at.desc())
            .limit(200)
        )
    ).scalars().all()

    projected = _project_order(order, include_raw=True)
    projected["callbacks"] = [_project_callback(row) for row in logs]
    return projected


async def admin_pool_status(session: AsyncSession) -> dict[str, int]:
    """Report activation-code pool stock, so an operator knows to restock.

    Counts by status across the sellable pool only -- afdian-minted and
    historical codes are excluded by batch prefix, matching the scope
    :func:`~app.services.code_pool_service.acquire_code` can draw from. The
    prefix is still ``hupijiao`` for historical compatibility: existing batches
    were minted under that name and renaming them would orphan the stock count.

    Args:
        session: database session.

    Returns:
        dict[str, int]: counts keyed by status name, plus a ``total``.
    """
    prefix = "hupijiao"
    stmt = (
        select(ActivationCode.status, func.count())
        .where(ActivationCode.batch.startswith(prefix))
        .group_by(ActivationCode.status)
    )
    rows = (await session.execute(stmt)).all()
    counts: dict[str, int] = {member.value: 0 for member in ActivationCodeStatus}
    for status_value, count in rows:
        key = status_value.value if hasattr(status_value, "value") else str(status_value)
        counts[key] = int(count)
    counts["total"] = sum(counts.values())
    return counts


async def admin_confirm_manual(
    session: AsyncSession, *, order_id: str, actor_id: Any | None = None
) -> dict[str, Any]:
    """Operator confirms an own-QR payment: settle it, idempotently.

    The recovery path for a channel with no callback: the buyer scanned the
    site's QR code, paid, and quoted the order number (in the transfer remark or
    to the operator). The operator verifies the money arrived in their own
    account, then clicks confirm. Settlement goes through the same
    :func:`_settle_paid` / ``settle_topup`` path as any future merchant callback,
    so idempotency holds: confirming an already-paid order changes nothing and
    reports ``duplicate``.

    Only MANUAL orders can be confirmed here. Afdian orders settle through their
    platform re-query (a real payment is always confirmable from the platform);
    historical hupijiao orders are terminal records. This is deliberately NOT an
    "issue the code regardless" override for other channels.

    Args:
        session: database session.
        order_id: the local order id.
        actor_id: the admin who confirmed, for the audit trail.

    Returns:
        dict[str, Any]: ``{order_id, out_trade_no, status, result}`` where
        ``result`` is the :class:`CallbackResult` value.

    Raises:
        NotFound: no such order.
        BadRequest: the order is not on the MANUAL channel.
    """
    order = (
        await session.execute(
            select(PaymentOrder).where(PaymentOrder.id == uuid.UUID(order_id)).with_for_update()
        )
    ).scalar_one_or_none()
    if order is None:
        raise NotFound("订单不存在", code=ErrorCode.NOT_FOUND)

    if order.channel != PaymentChannel.MANUAL:
        raise BadRequest(
            "仅收款码订单可人工确认",
            code=ErrorCode.BAD_REQUEST,
            detail={"channel": order.channel.value},
        )

    if order.status == PaymentOrderStatus.CANCELLED:
        return {
            "order_id": str(order.id),
            "out_trade_no": order.out_trade_no,
            "status": order.status.value,
            "result": CallbackResult.REJECTED_STATUS.value,
        }
    if order.status != PaymentOrderStatus.PENDING:
        # Already terminal. Nothing to confirm; report the state as-is so the
        # operator sees why nothing changed.
        return {
            "order_id": str(order.id),
            "out_trade_no": order.out_trade_no,
            "status": order.status.value,
            "result": CallbackResult.DUPLICATE.value,
        }

    raw = json.dumps({"confirmed_by": str(actor_id) if actor_id else None}, ensure_ascii=False)
    result = await _settle_paid(
        session,
        order=order,
        transaction_id=None,
        open_order_id=None,
        platform_status=_STATUS_PAID,
        direction=CallbackDirection.MANUAL,
        raw_payload=raw,
        # The operator verified receipt in their own account; there is no
        # response hash to check and the amount is the one frozen at order time.
        signature_valid=True,
        amount_matched=None,
        ip=None,
    )
    await write_audit(
        session,
        action=AuditAction.PAYMENT_PAID,
        actor_user_id=actor_id,
        target_type="payment_order",
        target_id=order.out_trade_no,
        detail={"via": "admin_confirm"},
    )
    return {
        "order_id": str(order.id),
        "out_trade_no": order.out_trade_no,
        "status": order.status.value,
        "result": result.value,
    }
