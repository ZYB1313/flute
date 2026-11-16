"""Admin routes for the hupijiao payment channel.

The operator's side of paid access: watch orders arrive, investigate a disputed
payment through its callback log, recheck a dropped callback against the gateway,
and -- the step everything else depends on -- keep the activation-code pool
stocked.

Everything here is behind ``CurrentAdmin``, declared per handler to match
:mod:`app.api.v1.admin.router`'s convention (a router-level dependency would be
invisible at the call site).

WHY "RECHECK" AND NOT "FORCE ISSUE"
-----------------------------------
:func:`app.services.payment_service.admin_recheck_order` re-asks the gateway and
settles only on a confirmed paid status. There is deliberately no endpoint that
issues a code on the operator's word alone: a genuine payment is always
confirmable from the gateway, so an override would add nothing except a way to
mint free access from a mistaken belief. What an operator actually needs after a
dropped callback is "ask the gateway again", and that is what this provides.

WHY POOL STOCK IS ITS OWN ENDPOINT
----------------------------------
Ordering fails with a 503 when the pool is empty, and unlike afdian -- which
minted a code per order -- hupijiao sells from a pre-generated pool. "How many
codes are left?" is therefore a stock question an operator must be able to answer
before buyers hit the wall, so it is surfaced directly rather than inferred from
an order list.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, Query

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession, Pagination, parse_uuid_param
from app.core.errors import BadRequest, ErrorCode
from app.models.enums import CodeKind, PaymentOrderStatus
from app.schemas.common import ok, page_of
from app.schemas.payment import CodePoolGenerateIn
from app.services.code_pool_service import generate_pool
from app.services.payment_service import (
    admin_count_orders,
    admin_get_order,
    admin_list_orders,
    admin_pool_status,
    admin_recheck_order,
)

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.admin.payments")

router = APIRouter(prefix="/payments", tags=["admin-payments"])


@router.get("/orders", summary="支付订单列表")
async def orders(
    session: DbSession,
    current: CurrentAdmin,
    paging: Pagination,
    status: str | None = Query(default=None, description="按状态筛选"),
) -> dict[str, Any]:
    """List payment orders, newest first, with a real total for pagination.

    Args:
        session: request-scoped database session.
        current: the admin principal.
        paging: page and size.
        status: optional lifecycle filter (``pending`` / ``paid`` / ``cancelled``).

    Returns:
        dict[str, Any]: paginated ``ok`` envelope of order projections. The code
        plaintext is never present; the prefix is, for matching a buyer's report.

    Raises:
        BadRequest: the status filter is not a known value. Rejected explicitly
        rather than silently returning an empty page, because an operator
        filtering on a typo would otherwise conclude there are no orders.
    """
    status_filter: PaymentOrderStatus | None = None
    if status:
        try:
            status_filter = PaymentOrderStatus(status)
        except ValueError:
            allowed = ", ".join(member.value for member in PaymentOrderStatus)
            raise BadRequest(
                f"未知的订单状态：{status}（可选值：{allowed}）",
                code=ErrorCode.BAD_REQUEST,
            ) from None

    rows = await admin_list_orders(
        session, status=status_filter, limit=paging.limit, offset=paging.offset
    )
    total = await admin_count_orders(session, status=status_filter)
    return page_of(rows, page=paging.page, size=paging.size, total=total)


@router.post("/probe", summary="虎皮椒凭据一键自检")
async def probe_hupijiao(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """Check the stored hupijiao credentials without creating an order.

    站长填完 appid/密钥后最想知道的就是「填对没有」。真下一单要扫码、要花钱、
    失败还分不清是凭据错还是网络问题。这里用不存在的订单号查单：网关先验
    appid 与签名再找订单，所以「订单不存在」恰恰证明凭据正确。

    Args:
        session: request-scoped database session.
        current: the acting admin (audit subject).

    Returns:
        dict[str, Any]: ``ok`` envelope with ``{reachable, config_ok, code, message}``.
    """
    from app.services.config_service import hupijiao_settings
    from app.services.hupijiao_service import HupijiaoClient

    cfg = await hupijiao_settings(session)
    client = HupijiaoClient(
        appid=cfg.appid,
        appsecret=cfg.appsecret,
        gateway=cfg.gateway,
        query_gateway=cfg.query_gateway,
    )
    result = await client.probe_credentials()
    logger.info("admin=%s probed hupijiao: %s", current.user.email, result["code"])
    return ok(result)


@router.get("/pool", summary="激活码池存量")
async def pool_status(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """Report activation-code pool stock by status.

    Args:
        session: request-scoped database session.
        current: the admin principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with counts per status plus a total. An
        ``available`` count of zero means ordering will fail until codes are
        generated.
    """
    return ok(await admin_pool_status(session))


@router.post("/pool/generate", summary="批量生成激活码入池")
async def generate_codes(
    payload: CodePoolGenerateIn, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Generate a batch of codes into the allocatable pool.

    The plaintext codes are returned here and nowhere else: only their digests are
    stored, so this response is the operator's single chance to save them. In
    practice they need not be handed to anyone -- a pool code is consumed
    automatically when its order is paid -- but generating them is what makes the
    pool non-empty, and the plaintexts let an operator issue a code by hand if
    they ever need to.

    Args:
        payload: count, tier, expiry, an optional batch label, and B2's seat limit,
            bound space and validity start.
        session: request-scoped database session.
        current: the admin principal, recorded as the generator.

    Returns:
        dict[str, Any]: ``ok`` envelope with the count, batch label and the
        plaintext codes.

    Raises:
        BadRequest: ``space_id`` is present but not a UUID. Parsed explicitly so a
            malformed id is a readable 400 rather than a 500 (K4).
    """
    # Parsed here rather than typed as uuid.UUID on the schema so the error is our
    # own readable BadRequest; a pydantic UUID failure would surface as a generic
    # validation message the operator cannot act on.
    bound_space: uuid.UUID | None = None
    if payload.space_id:
        bound_space = parse_uuid_param(payload.space_id, what="绑定的知识库 id")

    codes = await generate_pool(
        session,
        count=payload.count,
        kind=CodeKind(payload.kind),
        expire_days=payload.expire_days,
        label=payload.label,
        created_by=current.user.id,
        seats=payload.seats,
        space_id=bound_space,
        valid_from_days=payload.valid_from_days,
    )
    batch = f"hupijiao:{payload.label}" if payload.label else "hupijiao"
    logger.info(
        "admin=%s generated %d pool codes (batch=%s)",
        current.user.email,
        len(codes),
        batch,
    )
    return ok({"count": len(codes), "batch": batch, "codes": codes})


@router.get("/orders/{order_id}", summary="支付订单详情")
async def order_detail(
    order_id: str, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """One order in full, plus every callback and query attempt against it.

    This is the screen for "the buyer says they paid". The callback log shows
    whether the notification never arrived, failed its signature check, failed the
    amount comparison, or was a duplicate -- which is what turns a dispute into a
    diagnosis.

    Args:
        order_id: the local order id.
        session: request-scoped database session.
        current: the admin principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with the order projection (including the
        raw gateway response) and a ``callbacks`` list, newest first.

    Raises:
        NotFound: no such order.
    """
    return ok(await admin_get_order(session, order_id))


@router.post("/orders/{order_id}/recheck", summary="向网关复查订单")
async def recheck_order(
    order_id: str, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Re-ask the gateway about a pending order and settle it if genuinely paid.

    The recovery path for a dropped callback. Settles only on a gateway-confirmed
    payment -- see the module docstring for why there is no unconditional
    "force issue". Idempotent: rechecking an already-paid order changes nothing.

    Args:
        order_id: the local order id.
        session: request-scoped database session.
        current: the admin principal, recorded in the audit trail.

    Returns:
        dict[str, Any]: ``ok`` envelope with ``{order_id, out_trade_no, status,
        result}``.

    Raises:
        NotFound: no such order.
        ServiceUnavailable: the gateway is unconfigured or unreachable.
    """
    result = await admin_recheck_order(session, order_id=order_id, actor_id=current.user.id)
    logger.info(
        "admin=%s rechecked order=%s result=%s",
        current.user.email,
        result["out_trade_no"],
        result["result"],
    )
    return ok(result)
