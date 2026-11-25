"""Hupijiao payment orchestration: order creation, callback, poll fallback.

This is the decision layer for the hupijiao channel. It is transport-agnostic --
no ``Request`` or ``Response`` objects appear here -- so the same functions are
exercised by the HTTP routers and by the database-backed tests. Rate limiting and
the ``success`` acknowledgement the gateway demands live in the router
(:mod:`app.api.v1.payments`), because those are HTTP concerns.

THE MONEY PATH, AND WHY ITS ORDER IS NOT NEGOTIABLE
---------------------------------------------------
A paid callback turns real money into real access, so it is written to fail safe
at every step. The checks run in a fixed order, and each failure is recorded
before the next is attempted:

1. **Record the raw payload first.** :func:`handle_notify` writes a
   ``payment_callbacks`` row for every attempt, including ones it will reject. A
   rejected notification that left no trace is undiagnosable -- you cannot tell a
   lost callback from a forged one.
2. **Verify the signature.** The callback is an unauthenticated POST from the
   internet; anyone who learns the notify URL can forge one. A bad hash is fatal.
3. **Lock the order row** (``SELECT ... FOR UPDATE``) so two concurrent
   deliveries of the same notification cannot both proceed.
4. **Check the amount** with exact ``Decimal`` arithmetic. Never float: a payment
   confirmed against a slightly-wrong amount is a financial bug.
5. **Check the status.** Only ``OD`` (paid) issues a code; ``CD``/``RD``/``UD``
   are recorded and ignored.
6. **Idempotency.** An order already ``PAID`` is a duplicate; it returns without
   issuing a second code. The gateway retries any callback it does not hear
   ``success`` for, and the frontend also polls, so the same payment can be
   confirmed from two directions -- this is what makes that safe.
7. **Bind the code**, granting the licence, in the same transaction.

Every branch returns a :class:`~app.models.enums.CallbackResult` and the router
always answers the gateway ``success``. Returning an error for a rejected
callback would make the platform retry six more times, amplifying a forged or
malformed request into log spam; the rejection is recorded in the callback log
and the audit trail instead, which is where an operator looks.

WHY ORDER CREATION LOCKS A CODE BEFORE CALLING THE GATEWAY
----------------------------------------------------------
The buyer gets a QR code *before* paying, so the code they will receive must be
reserved at order time. :func:`acquire_code` locks one out of the pool first;
only then is the gateway called. If the gateway call fails, the whole request
rolls back (``get_db`` rolls back on exception), releasing the lock -- no code is
stranded by an order that never existed. The reverse order would risk showing a
buyer a QR code with no code behind it.

An email that already holds a *currently valid* licence is rejected up front:
``licenses.user_id`` is unique, so such a purchase could not grant anything, and
it is better to refuse the order than to take the money and fail to deliver. A
*lapsed* licence is allowed through -- that is a renewal, and
:func:`~app.services.code_pool_service.bind_code` reactivates it.
"""

from __future__ import annotations

import json
import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import (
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
from app.services.config_service import HupijiaoSettings
from app.services.hupijiao_service import (
    STATUS_PAID,
    HupijiaoClient,
    HupijiaoError,
    sanitize_title,
    verify_sign,
)

__all__ = [
    "admin_count_orders",
    "admin_get_order",
    "admin_list_orders",
    "admin_pool_status",
    "admin_recheck_order",
    "create_order",
    "get_order_status",
    "handle_notify",
]

logger = logging.getLogger("kbsite.payment")

#: Merchant order-number prefix. The gateway restricts ``trade_order_id`` to
#: digits, letters and ``_-*`` and to 32 characters; ``HP`` + a 14-digit
#: timestamp + 8 hex characters is 24 and unambiguous in the admin list.
_ORDER_PREFIX = "HP"


def _now() -> datetime:
    """Timezone-aware current UTC time.

    Returns:
        datetime: now, with tzinfo set.
    """
    return datetime.now(UTC)


def _make_out_trade_no() -> str:
    """Generate a merchant order number conforming to the gateway's rules.

    Returns:
        str: ``HP`` + ``YYYYMMDDHHMMSS`` + 8 hex characters (24 total, within the
        32-character limit, using only digits and letters). The random suffix is
        from the CSPRNG, so two orders in the same second do not collide; the
        ``out_trade_no`` unique constraint is the final guard.
    """
    stamp = _now().strftime("%Y%m%d%H%M%S")
    return f"{_ORDER_PREFIX}{stamp}{secrets.token_hex(4).upper()}"


def _amounts_match(claimed: Any, expected: Decimal) -> bool:
    """Compare a gateway-reported amount against the order's, exactly.

    Args:
        claimed: the ``total_fee`` string from the callback.
        expected: the order amount, a ``Numeric(12, 2)`` loaded as ``Decimal``.

    Returns:
        bool: True only when both quantise to the same cents value. Decimal, never
        float, so ``19.90`` is not compared through binary approximation. A
        missing or unparseable claim is a mismatch (fail closed).
    """
    if claimed is None:
        return False
    try:
        value = Decimal(str(claimed).strip()).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, ArithmeticError):
        return False
    return value == expected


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


def _client(cfg: HupijiaoSettings) -> HupijiaoClient:
    """Build a gateway client from resolved settings.

    Args:
        cfg: the hupijiao configuration snapshot for this request.

    Returns:
        HupijiaoClient: a client holding the secret only for this call.
    """
    return HupijiaoClient(
        appid=cfg.appid,
        appsecret=cfg.appsecret,
        gateway=cfg.gateway,
        query_gateway=cfg.query_gateway,
    )


async def _log_callback(
    session: AsyncSession,
    *,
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
        order_id: the matched order, or None when unmatched.
        out_trade_no: the merchant order number as claimed by the payload.
        direction: notify (gateway pushed) or query (we polled).
        raw_payload: the verbatim parameters, for dispute evidence.
        signature_valid: whether the hash matched.
        amount_matched: whether the amount matched, or None if not evaluated.
        result: the verdict.
        error_detail: why it was rejected, if it was. Never a credential.
        ip: source address.
    """
    session.add(
        PaymentCallback(
            order_id=order_id,
            out_trade_no=out_trade_no,
            channel=PaymentChannel.HUPIJIAO,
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

    Shared by the callback, the poll fallback and an operator-triggered recheck so
    all three confirm a payment identically. Assumes the caller has already locked
    the order row and established that the payment is genuine; it re-checks only
    idempotency, because a concurrent path may have settled this order between
    the caller's read and this call.

    Args:
        session: database session.
        order: the order row, already locked ``FOR UPDATE`` by the caller.
        transaction_id: the gateway's transaction number, if known.
        open_order_id: the gateway's internal order id, if known.
        platform_status: the gateway's status token (``OD``).
        direction: how this confirmation reached us.
        raw_payload: the verbatim parameters, for the callback log.
        signature_valid: recorded on the log row.
        amount_matched: recorded on the log row. None when the confirming source
            carried no amount to compare -- the query and recheck paths report
            only a status -- which is recorded as "not evaluated", distinct from
            a mismatch.
        ip: source address.

    Returns:
        CallbackResult: ``ACCEPTED`` if this call issued the code, ``DUPLICATE``
        if the order was already paid, or ``ERROR`` if the order had no code to
        bind (a corrupt state, logged for an operator).
    """
    # v1.4: a Credits top-up settles through its own path -- grant the balance to
    # the account, not bind a licence code. The discriminator is credits_amount,
    # NOT product_id: licence orders carry product_id="licence" by default, so a
    # truthy product_id check would misroute every licence. The signature/amount/
    # status checks above already ran, so the payment is genuine.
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
        # Idempotent: already settled by an earlier callback or poll. Record the
        # duplicate and issue nothing.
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

    if order.code_id is None:
        # An order with no locked code cannot be fulfilled. This should be
        # impossible (creation locks a code before the order is usable), so it is
        # a corrupt state: log it loudly and do NOT mark the order paid, leaving
        # it for an operator rather than silently taking money for nothing.
        logger.error("paid order %s has no code_id; cannot fulfil", order.out_trade_no)
        await _log_callback(
            session,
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
        detail={"channel": PaymentChannel.HUPIJIAO.value, "amount": str(order.amount)},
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
    logger.info("payment settled: order=%s via=%s", order.out_trade_no, direction.value)
    return CallbackResult.ACCEPTED


async def create_order(
    session: AsyncSession, *, email: str, code: str, ip: str | None
) -> CreateOrderOut:
    """Create a pending order, lock a code, and get the gateway's pay URLs.

    Args:
        session: database session.
        email: the buyer's address; the licence will be bound to it on payment.
        code: the verification code sent to that address with
            ``purpose="purchase"``. Checked before a code leaves the pool.
        ip: client address, for the audit trail.

    Returns:
        CreateOrderOut: the order number, amount, QR / H5 URLs and expiry.

    Raises:
        Forbidden: the gateway is switched off.
        ServiceUnavailable: the gateway is not fully configured, or the code pool
            is empty (nothing to sell).
        Conflict: the email already holds a currently-valid licence.
        NotFound / Unauthorized: the verification code was never issued, or is
            wrong, expired or exhausted.
        HupijiaoError: the gateway rejected the order or was unreachable.
    """
    cfg = await config_service.hupijiao_settings(session)
    if not cfg.enabled:
        raise Forbidden("支付渠道未开启", code=ErrorCode.FORBIDDEN)
    if not cfg.appid or not cfg.appsecret:
        raise ServiceUnavailable("支付渠道未配置", code=ErrorCode.SERVICE_UNAVAILABLE)
    if not cfg.notify_url:
        raise ServiceUnavailable("支付回调地址未配置", code=ErrorCode.SERVICE_UNAVAILABLE)
    if cfg.price is None:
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
    # It is checked here rather than earlier so the cheap configuration and
    # duplicate-purchase checks give their own specific errors first, and rather
    # than later so no code is ever reserved for an unverified caller.
    #
    # Consuming the code here is safe against a later failure: verify_code_row
    # flushes into THIS transaction, so if the gateway call below raises,
    # get_db rolls the whole request back and the buyer's code is still live for
    # a retry. Nothing is burned by a gateway outage.
    await verify_code_row(session, email=addr, purpose="purchase", code=code)

    # Lock a code first. Creating the order row before acquiring gives
    # acquire_code a real order id to point its foreign key at; if the pool is
    # empty the exception rolls the row back.
    order = PaymentOrder(
        channel=PaymentChannel.HUPIJIAO,
        out_trade_no=_make_out_trade_no(),
        status=PaymentOrderStatus.PENDING,
        buyer_email=addr,
        amount=cfg.price,
        title=sanitize_title(cfg.title),
        expire_at=_now() + timedelta(minutes=cfg.order_ttl_minutes),
    )
    session.add(order)
    await session.flush()

    pool_code = await acquire_code(session, order_id=order.id, email=addr)
    if pool_code is None:
        # Pool exhausted. The order row rolls back with the request; nothing is
        # stranded. Surface as 503 so the buyer knows to retry later and the
        # operator sees it is a stocking problem, not a buyer error.
        logger.error("hupijiao order failed: code pool empty (order=%s)", order.out_trade_no)
        raise ServiceUnavailable(
            "暂无可用激活码，请稍后再试或联系管理员",
            code=ErrorCode.SERVICE_UNAVAILABLE,
        )
    order.code_id = pool_code.id
    await session.flush()

    # Now call the gateway. A failure here raises, rolling back the order and its
    # code lock together -- the buyer is never shown a QR code with no code
    # behind it.
    result = await _client(cfg).create_order(
        out_trade_no=order.out_trade_no,
        total_fee=str(cfg.price),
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

    await write_audit(
        session,
        action=AuditAction.PAYMENT_ORDER_CREATED,
        target_type="payment_order",
        target_id=order.out_trade_no,
        ip=ip,
        detail={"channel": PaymentChannel.HUPIJIAO.value, "amount": str(cfg.price)},
    )
    logger.info("hupijiao order created: order=%s amount=%s", order.out_trade_no, cfg.price)

    return CreateOrderOut(
        out_trade_no=order.out_trade_no,
        status=order.status.value,
        amount=str(order.amount),
        qrcode_url=result.qrcode_url,
        mobile_url=result.mobile_url,
        expires_at=order.expire_at.isoformat() if order.expire_at else None,
    )


async def handle_notify(
    session: AsyncSession, *, params: dict[str, Any], ip: str | None
) -> CallbackResult:
    """Process a gateway payment notification.

    The order of checks and the reason for each are in the module docstring. This
    function never raises for a bad payload -- every outcome is a recorded
    :class:`CallbackResult`, and the router answers the gateway ``success``
    regardless, because a non-success response triggers six retries.

    Args:
        session: database session.
        params: the callback's form fields, as received. Treated as untrusted.
        ip: source address, for the callback log and audit.

    Returns:
        CallbackResult: what happened, for logging by the router.
    """
    cfg = await config_service.hupijiao_settings(session)
    raw = json.dumps(params, ensure_ascii=False, default=str)
    out_trade_no = str(params.get("trade_order_id") or "")
    provided_hash = str(params.get("hash") or "")

    # 1-2. Verify the signature before trusting anything. Without an appsecret we
    # cannot verify, so every callback is rejected -- fail closed.
    signature_valid = bool(cfg.appsecret) and verify_sign(params, cfg.appsecret, provided_hash)
    if not signature_valid:
        await _log_callback(
            session,
            order_id=None,
            out_trade_no=out_trade_no or None,
            direction=CallbackDirection.NOTIFY,
            raw_payload=raw,
            signature_valid=False,
            amount_matched=None,
            result=CallbackResult.REJECTED_SIGNATURE,
            error_detail="signature mismatch" if cfg.appsecret else "appsecret not configured",
            ip=ip,
        )
        await write_audit(
            session,
            action=AuditAction.PAYMENT_NOTIFY_REJECTED,
            target_type="payment_order",
            target_id=out_trade_no or None,
            ip=ip,
            detail={"reason": "signature"},
        )
        logger.warning("hupijiao notify rejected: bad signature order=%s", out_trade_no)
        return CallbackResult.REJECTED_SIGNATURE

    # 3. Lock the order row so concurrent deliveries serialise.
    stmt = (
        select(PaymentOrder)
        .where(PaymentOrder.out_trade_no == out_trade_no)
        .with_for_update()
    )
    order = (await session.execute(stmt)).scalar_one_or_none()
    if order is None:
        await _log_callback(
            session,
            order_id=None,
            out_trade_no=out_trade_no or None,
            direction=CallbackDirection.NOTIFY,
            raw_payload=raw,
            signature_valid=True,
            amount_matched=None,
            result=CallbackResult.NOT_FOUND,
            error_detail="no such order",
            ip=ip,
        )
        logger.warning("hupijiao notify: unknown order=%s", out_trade_no)
        return CallbackResult.NOT_FOUND

    # 4. Amount, with exact decimal arithmetic.
    if not _amounts_match(params.get("total_fee"), order.amount):
        await _log_callback(
            session,
            order_id=order.id,
            out_trade_no=out_trade_no,
            direction=CallbackDirection.NOTIFY,
            raw_payload=raw,
            signature_valid=True,
            amount_matched=False,
            result=CallbackResult.REJECTED_AMOUNT,
            error_detail=f"claimed={params.get('total_fee')} expected={order.amount}",
            ip=ip,
        )
        await write_audit(
            session,
            action=AuditAction.PAYMENT_NOTIFY_REJECTED,
            target_type="payment_order",
            target_id=out_trade_no,
            ip=ip,
            detail={"reason": "amount"},
        )
        logger.warning("hupijiao notify rejected: amount mismatch order=%s", out_trade_no)
        return CallbackResult.REJECTED_AMOUNT

    # 5. Status. Only OD issues a code.
    platform_status = str(params.get("status") or "")
    if platform_status != STATUS_PAID:
        await _log_callback(
            session,
            order_id=order.id,
            out_trade_no=out_trade_no,
            direction=CallbackDirection.NOTIFY,
            raw_payload=raw,
            signature_valid=True,
            amount_matched=True,
            result=CallbackResult.REJECTED_STATUS,
            error_detail=f"status={platform_status}",
            ip=ip,
        )
        order.platform_status = platform_status or order.platform_status
        await session.flush()
        logger.info("hupijiao notify: non-paid status=%s order=%s", platform_status, out_trade_no)
        return CallbackResult.REJECTED_STATUS

    # 6-7. Settle: idempotent bind + audit + accepted log.
    return await _settle_paid(
        session,
        order=order,
        transaction_id=str(params.get("transaction_id") or "") or None,
        open_order_id=str(params.get("open_order_id") or "") or None,
        platform_status=platform_status,
        direction=CallbackDirection.NOTIFY,
        raw_payload=raw,
        signature_valid=True,
        amount_matched=True,
        ip=ip,
    )


async def get_order_status(
    session: AsyncSession, *, out_trade_no: str, ip: str | None
) -> OrderStatusOut:
    """Report an order's status to the polling frontend, with a query fallback.

    The frontend polls this every few seconds while a QR code is displayed. If
    the order is still pending and within its window, we ask the gateway directly
    -- this is the safety net for a callback that never arrived (a lost webhook,
    a misconfigured notify URL). A confirmed payment settles through the same
    :func:`_settle_paid` path as a callback, so the two can never disagree.

    Polling is bounded by the order's own ``expire_at``: once it passes, we stop
    querying and let the daily sweep cancel the order and release its code. The
    frontend also stops at ten minutes per the gateway's guidance.

    Args:
        session: database session.
        out_trade_no: the merchant order number the buyer was given.
        ip: client address, for the callback log.

    Returns:
        OrderStatusOut: the current status. Carries no code -- a pool code's
        plaintext is unrecoverable and the buyer needs only to sign in.

    Raises:
        NotFound: no such order.
    """
    stmt = select(PaymentOrder).where(PaymentOrder.out_trade_no == out_trade_no)
    order = (await session.execute(stmt)).scalar_one_or_none()
    if order is None:
        raise NotFound("订单不存在", code=ErrorCode.NOT_FOUND)

    # Terminal or expired: report as-is, do not query the gateway.
    if order.status != PaymentOrderStatus.PENDING or order.expire_at <= _now():
        return OrderStatusOut(
            out_trade_no=order.out_trade_no,
            status=order.status.value,
            activation_code=await _code_for_paid_order(session, order),
        )

    cfg = await config_service.hupijiao_settings(session)
    if not cfg.appid or not cfg.appsecret:
        # Cannot query without credentials; the callback path may still settle it.
        return OrderStatusOut(out_trade_no=order.out_trade_no, status=order.status.value)

    try:
        query = await _client(cfg).query_order(out_trade_no=out_trade_no)
    except HupijiaoError:
        # Gateway unreachable on a poll is not fatal: the callback may still
        # arrive, and the next poll retries. Report the unchanged status.
        logger.warning("hupijiao query failed during poll: order=%s", out_trade_no)
        return OrderStatusOut(out_trade_no=order.out_trade_no, status=order.status.value)

    if not (query.found and query.status == STATUS_PAID):
        # Still waiting, cancelled, or unknown. Nothing to settle; do not log a
        # callback row for every poll (that would be dozens of rows per order).
        # The daily sweep handles a genuinely abandoned order.
        return OrderStatusOut(out_trade_no=order.out_trade_no, status=order.status.value)

    # The gateway confirms payment but our callback never arrived. Re-read the
    # order under a lock (another poll or a late callback may have settled it in
    # the meantime) and settle through the shared path.
    locked = (
        await session.execute(
            select(PaymentOrder)
            .where(PaymentOrder.out_trade_no == out_trade_no)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if locked is None:  # pragma: no cover - raced away; nothing to settle
        return OrderStatusOut(out_trade_no=out_trade_no, status=order.status.value)

    raw = json.dumps(
        {"status": query.status, "open_order_id": query.open_order_id, "found": query.found},
        ensure_ascii=False,
    )
    await _settle_paid(
        session,
        order=locked,
        transaction_id=None,
        open_order_id=query.open_order_id or None,
        platform_status=query.status,
        direction=CallbackDirection.QUERY,
        raw_payload=raw,
        # An outbound query over TLS to the fixed gateway host is trusted without
        # a response-hash check (see hupijiao_service's docstring on the
        # notify/query asymmetry); the amount is the one we set at order time.
        signature_valid=True,
        amount_matched=True,
        ip=ip,
    )
    return OrderStatusOut(
        out_trade_no=locked.out_trade_no,
        status=locked.status.value,
        activation_code=await _code_for_paid_order(session, locked),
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
    whether the notification never arrived, failed verification, or was rejected
    for an amount mismatch.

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

    Counts by status across the hupijiao pool only -- afdian-minted and
    historical codes are excluded by batch prefix, matching the scope
    :func:`~app.services.code_pool_service.acquire_code` can draw from. An empty
    ``available`` count means ordering will fail, which is the single most
    important operational fact about this channel.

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


async def admin_recheck_order(
    session: AsyncSession, *, order_id: str, actor_id: Any | None = None
) -> dict[str, Any]:
    """Re-ask the gateway about an order and settle it if genuinely paid.

    The recovery path for a dropped callback: the buyer paid, the notification
    never arrived, and the frontend's polling window has closed. An operator
    clicks this instead of hand-editing data.

    Deliberately NOT an "issue the code regardless" override. It asks the gateway
    and settles only on a confirmed ``OD`` status, so an operator cannot mint
    access from a mistaken belief that someone paid -- a real payment is always
    confirmable, and if the gateway cannot confirm it, the honest answer is "not
    paid yet", not "here is a free licence". The settlement goes through the same
    :func:`_settle_paid` path as a callback, so idempotency holds: re-checking an
    order that is already paid changes nothing and reports ``duplicate``.

    Args:
        session: database session.
        order_id: the local order id.
        actor_id: the admin who triggered the recheck, for the audit trail.

    Returns:
        dict[str, Any]: ``{order_id, out_trade_no, status, result}`` where
        ``result`` is the :class:`CallbackResult` value.

    Raises:
        NotFound: no such order.
        ServiceUnavailable: the gateway is unconfigured or unreachable.
    """
    order = (
        await session.execute(
            select(PaymentOrder).where(PaymentOrder.id == uuid.UUID(order_id)).with_for_update()
        )
    ).scalar_one_or_none()
    if order is None:
        raise NotFound("订单不存在", code=ErrorCode.NOT_FOUND)

    if order.status != PaymentOrderStatus.PENDING:
        # Already terminal. Nothing to recheck; report the state as-is so the
        # operator sees why nothing changed.
        return {
            "order_id": str(order.id),
            "out_trade_no": order.out_trade_no,
            "status": order.status.value,
            "result": CallbackResult.DUPLICATE.value,
        }

    cfg = await config_service.hupijiao_settings(session)
    if not cfg.appid or not cfg.appsecret:
        raise ServiceUnavailable("支付渠道未配置", code=ErrorCode.SERVICE_UNAVAILABLE)

    try:
        query = await _client(cfg).query_order(out_trade_no=order.out_trade_no)
    except HupijiaoError as exc:
        raise ServiceUnavailable(exc.msg, code=exc.code) from exc

    if not (query.found and query.status == STATUS_PAID):
        # The gateway does not confirm payment. Log the attempt as a query so the
        # operator can see the recheck happened and what the gateway said.
        await _log_callback(
            session,
            order_id=order.id,
            out_trade_no=order.out_trade_no,
            direction=CallbackDirection.MANUAL,
            raw_payload=json.dumps(
                {"status": query.status, "found": query.found}, ensure_ascii=False
            ),
            signature_valid=True,
            amount_matched=None,
            result=CallbackResult.REJECTED_STATUS,
            error_detail=f"recheck found status={query.status or 'none'}",
            ip=None,
        )
        return {
            "order_id": str(order.id),
            "out_trade_no": order.out_trade_no,
            "status": order.status.value,
            "result": CallbackResult.REJECTED_STATUS.value,
        }

    result = await _settle_paid(
        session,
        order=order,
        transaction_id=None,
        open_order_id=query.open_order_id or None,
        platform_status=query.status,
        direction=CallbackDirection.MANUAL,
        raw_payload=json.dumps(
            {"status": query.status, "open_order_id": query.open_order_id}, ensure_ascii=False
        ),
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
        detail={"via": "admin_recheck"},
    )
    return {
        "order_id": str(order.id),
        "out_trade_no": order.out_trade_no,
        "status": order.status.value,
        "result": result.value,
    }
