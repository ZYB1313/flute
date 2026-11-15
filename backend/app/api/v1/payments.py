"""Hupijiao payment routes: buyer ordering, status polling, gateway callback.

Three endpoints, two audiences. Ordering and polling are for the buyer's browser
and are rate-limited; the callback is for the gateway, is public and unsigned at
the transport layer, and is protected by signature verification inside
:func:`app.services.payment_service.handle_notify`.

WHY THE CALLBACK READS THE RAW FORM, NOT A PYDANTIC MODEL
---------------------------------------------------------
The signature is computed over *every* parameter the gateway sends, including any
field we do not know about yet (the gateway adds them over time). A Pydantic model
with ``extra="ignore"`` would drop unknown fields, and the digest we recomputed
would then differ from the one the gateway signed -- every callback would fail
verification after the platform's next update. So the handler receives
``dict(await request.form())`` verbatim and verification runs over exactly what
arrived. ``HupijiaoNotify`` exists to *document* the expected shape, not to filter
it.

WHY THE CALLBACK ALWAYS ANSWERS ``success``
-------------------------------------------
The gateway retries any callback it does not hear ``success`` for, six times. A
rejected notification (bad signature, wrong amount, unknown order, non-paid
status, duplicate) is recorded in ``payment_callbacks`` and the audit trail, and
still answered ``success`` -- returning an error would turn one forged or stale
request into seven. The rejection is visible to an operator through the logs, not
through the HTTP status.

The one thing NOT swallowed here is an exception from the *fulfilment* step
(binding the code, writing the licence). If that raises -- a database error mid
transaction -- it propagates, ``get_db`` rolls the whole request back (including
the callback-log row), and the gateway gets a 500 and retries. That is the correct
behaviour: a transient failure should be retried, and if it keeps failing the
frontend's query fallback is the safety net. Swallowing it and answering
``success`` would silently drop a paid order.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse

from app.core.deps import DbSession, request_ip
from app.core.ratelimit import check_rate
from app.models.enums import CallbackResult
from app.schemas.common import ok
from app.schemas.payment import CreateOrderIn, CreateOrderOut, OrderStatusOut
from app.services.payment_service import create_order, get_order_status, handle_notify

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.payments")

router = APIRouter(prefix="/payments", tags=["payments"])

#: Exactly what the gateway requires to consider a delivery handled. Anything
#: else triggers six retries. Returned for every outcome -- see module docstring.
_NOTIFY_ACK = "success"


async def _rate_create(request: Request) -> None:
    """Throttle order creation.

    Each order locks a code out of a finite pool, so an unthrottled caller could
    drain it with unpaid orders. The limit is per IP and generous enough that a
    real buyer (who orders once, maybe refreshes the QR) is never affected.

    Args:
        request: the incoming request, used to derive the IP.

    Raises:
        TooManyRequests: when the per-IP limit is exceeded.
    """
    await check_rate("payment_create", request, "rate_limit_payment_create")


async def _rate_query(request: Request) -> None:
    """Throttle status polling.

    The payment page polls every few seconds, so this gets a looser per-minute
    budget than ordering -- enough for a legitimate poll loop, tight enough to
    bound a runaway client.

    Args:
        request: the incoming request.

    Raises:
        TooManyRequests: when the per-IP limit is exceeded.
    """
    await check_rate("payment_query", request, "rate_limit_payment_query")


@router.post("/orders", summary="创建虎皮椒支付订单", dependencies=[Depends(_rate_create)])
async def create_payment_order(
    payload: CreateOrderIn, session: DbSession, request: Request
) -> dict[str, Any]:
    """Create a pending order and return the payment URLs.

    Args:
        payload: the buyer's email and the verification code sent to it.
        session: request-scoped database session.
        request: the incoming request, for the client IP.

    Returns:
        dict[str, Any]: ``ok`` envelope with a :class:`CreateOrderOut` -- order
        number, amount, QR / H5 URLs and expiry.
    """
    result: CreateOrderOut = await create_order(
        session, email=payload.email, code=payload.code, ip=request_ip(request)
    )
    return ok(result.model_dump())


@router.get(
    "/orders/{out_trade_no}",
    summary="查询支付订单状态",
    dependencies=[Depends(_rate_query)],
)
async def poll_payment_order(
    out_trade_no: str, session: DbSession, request: Request
) -> dict[str, Any]:
    """Report an order's status, querying the gateway as a callback fallback.

    Args:
        out_trade_no: the merchant order number the buyer was given.
        session: request-scoped database session.
        request: the incoming request, for the client IP.

    Returns:
        dict[str, Any]: ``ok`` envelope with an :class:`OrderStatusOut` -- order
        number and status. Carries no code: a paid order has already bound the
        licence to the buyer's email, so they sign in rather than copy a code.
    """
    result: OrderStatusOut = await get_order_status(
        session, out_trade_no=out_trade_no, ip=request_ip(request)
    )
    return ok(result.model_dump())


@router.post(
    "/hupijiao/notify",
    summary="虎皮椒支付回调",
    include_in_schema=False,
)
async def hupijiao_notify(session: DbSession, request: Request) -> PlainTextResponse:
    """Receive the gateway's payment notification.

    Excluded from the OpenAPI schema: publishing the exact callback shape would
    only help an attacker craft a forged notification. The route is protected by
    signature verification, not by obscurity, but there is no reason to advertise
    it either.

    The body is read as a raw form so verification sees every field the gateway
    sent, including unknown ones (see module docstring).

    Args:
        session: request-scoped database session.
        request: the incoming request, for the raw form and client IP.

    Returns:
        PlainTextResponse: the literal string ``success`` with a 200 status, in
        every handled case. An exception from fulfilment is deliberately NOT
        caught, so it becomes a 500 and the gateway retries.
    """
    form = await request.form()
    params: dict[str, Any] = {str(key): value for key, value in form.items()}

    result = await handle_notify(session, params=params, ip=request_ip(request))
    if result != CallbackResult.ACCEPTED:
        # Warning, not error: rejections are expected in normal operation (the
        # gateway also sends duplicate deliveries and test pings), and logging
        # each at error level would drown out real failures.
        logger.warning("hupijiao notify not accepted: result=%s", result.value)

    return PlainTextResponse(_NOTIFY_ACK)
