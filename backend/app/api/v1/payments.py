"""Own-QR (manual) payment routes: buyer ordering and status polling.

Two endpoints, both for the buyer's browser and both rate-limited. There is no
gateway callback: the site collects through its own QR and an operator confirms
receipt in the admin console (:func:`app.services.payment_service.admin_confirm_manual`).
Polling is strictly read-only — it can never settle an order on the buyer's word.

WHY THE BUYER FILLS THE EMAIL BEFORE PAYING
-------------------------------------------
Order creation locks an activation code out of a finite pool *before* any money
moves and binds it to the buyer's mailbox. Proving control of the address (a code
sent with ``purpose="purchase"``) makes each order cost the attacker a real
mailbox, so an unthrottled caller cannot drain the pool with orders addressed to
emails they do not control. Once the operator confirms payment, the code is bound
to that email and the buyer signs in rather than re-entering it to query. The
email-based lookup stays open as a fallback for a lost confirmation.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.core.deps import DbSession, request_ip
from app.core.ratelimit import check_rate
from app.schemas.common import ok
from app.schemas.payment import CreateOrderIn, CreateOrderOut, OrderStatusOut
from app.services.payment_service import create_order, get_order_status

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.payments")

router = APIRouter(prefix="/payments", tags=["payments"])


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


@router.post("/orders", summary="创建收款码支付订单", dependencies=[Depends(_rate_create)])
async def create_payment_order(
    payload: CreateOrderIn, session: DbSession, request: Request
) -> dict[str, Any]:
    """Create a pending order and return the site collection QR.

    Args:
        payload: the buyer's email and the verification code sent to it.
        session: request-scoped database session.
        request: the incoming request, for the client IP.

    Returns:
        dict[str, Any]: ``ok`` envelope with a :class:`CreateOrderOut` -- order
        number, amount, the collection QR, payee name, notice and expiry.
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
    """Report an order's status. Read-only: it never settles a manual order.

    Args:
        out_trade_no: the merchant order number the buyer was given.
        session: request-scoped database session.
        request: the incoming request, for the client IP.

    Returns:
        dict[str, Any]: ``ok`` envelope with an :class:`OrderStatusOut` -- order
        number, status and, once paid, the buyer's own activation code. A pending
        order carries no code, so polling cannot preview codes not yet bought.
    """
    result: OrderStatusOut = await get_order_status(
        session, out_trade_no=out_trade_no, ip=request_ip(request)
    )
    return ok(result.model_dump())