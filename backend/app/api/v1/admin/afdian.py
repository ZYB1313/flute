"""Admin routes for the afdian sales channel.

The operator's side of code sales: watch orders arrive, resolve the ones that
parked for a missing email, pull history from the platform on demand, and record
payments that arrived outside afdian at all.

Everything here is behind ``CurrentAdmin``. Two routes make outbound calls to the
platform and therefore fail with a 503 rather than a 500 when the platform is
unreachable -- that distinction matters because it tells the operator to look at
afdian or at their credentials, not at our logs.

WHY "QUERY ORDERS NOW" EXISTS ALONGSIDE THE WEBHOOK
---------------------------------------------------
The webhook is push and can be missed (the guide says delivery is not guaranteed
when our server is down). :func:`sync_orders` is the pull counterpart: it walks
recent pages through the *signed* query-order API and intakes anything new.
Because intake is idempotent on ``out_trade_no``, running it after a webhook
arrived is harmless -- it just finds nothing to do.

This is also the recovery path when the webhook secret was misconfigured: the
orders are still on the platform, and pulling them mints the codes that were
never issued.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Query

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession, Pagination
from app.core.errors import BadRequest, ErrorCode, ServiceUnavailable
from app.models.enums import AfdianOrderStatus, CodeKind
from app.schemas.admin import (
    AfdianManualOrderIn,
    AfdianQueryIn,
    BindEmailIn,
)
from app.schemas.common import ok, page_of
from app.services import config_service
from app.services.afdian_client import AfdianClient, AfdianClientError, AfdianCredentials
from app.services.afdian_service import (
    bind_email,
    count_orders,
    create_manual_order,
    get_order,
    intake_order,
    list_orders,
)

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.admin.afdian")

router = APIRouter(prefix="/afdian", tags=["admin-afdian"])

#: How many pages ``sync_orders`` walks at most. The platform returns 50 orders
#: per page, so this caps one sync at 500 orders -- far more than a quiet site
#: accumulates between syncs, and short enough that the request cannot run away
#: if the platform's ``total_page`` is wrong.
_MAX_SYNC_PAGES = 10


async def _client_or_400(session: DbSession) -> AfdianClient:
    """Build a platform client, or explain that credentials are missing.

    Args:
        session: request-scoped database session.

    Returns:
        AfdianClient: configured from the stored user id and token.

    Raises:
        BadRequest: either credential is absent. A 400 rather than a 500 because
        this is a configuration step the operator must complete, and the message
        says so in terms they can act on.
    """
    user_id = await config_service.get_config(session, "afdian_user_id", default="")
    token = await config_service.get_secret(session, "afdian_token")

    if not user_id or not token:
        raise BadRequest(
            "尚未配置爱发电 user_id 或 API Token，请先在站点配置中填写",
            code=ErrorCode.BAD_REQUEST,
        )

    return AfdianClient(AfdianCredentials(user_id=str(user_id), token=str(token)))


@router.get("/orders", summary="订单列表")
async def orders(
    session: DbSession,
    current: CurrentAdmin,
    paging: Pagination,
    status: str | None = Query(default=None, description="按状态筛选"),
) -> dict[str, Any]:
    """List sales orders, newest first, with a real total for pagination.

    Args:
        session: request-scoped database session.
        current: the admin principal.
        paging: page and size.
        status: optional lifecycle filter, e.g. ``pending_email`` to see only the
            orders that need an address bound.

    Returns:
        dict[str, Any]: paginated ``ok`` envelope of order projections. The code
        plaintext is never present; the prefix is, for matching a screenshot.

    Raises:
        BadRequest: the status filter is not a known value. Rejected explicitly
        rather than silently returning an empty page, because an operator
        filtering on a typo would otherwise conclude they have no orders.
    """
    status_filter: AfdianOrderStatus | None = None
    if status:
        try:
            status_filter = AfdianOrderStatus(status)
        except ValueError:
            allowed = ", ".join(member.value for member in AfdianOrderStatus)
            raise BadRequest(
                f"未知的订单状态：{status}（可选值：{allowed}）",
                code=ErrorCode.BAD_REQUEST,
            ) from None

    rows = await list_orders(
        session, status=status_filter, limit=paging.limit, offset=paging.offset
    )
    total = await count_orders(session, status=status_filter)
    return page_of(rows, page=paging.page, size=paging.size, total=total)


@router.get("/orders/{order_id}", summary="订单详情")
async def order_detail(
    order_id: str, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """One order in full, including the raw platform payload.

    The raw payload is the reason this route exists separately from the list:
    when email extraction failed, the operator needs to see exactly what the
    platform sent in order to either configure ``afdian_email_field`` correctly
    or bind the address by hand.

    Args:
        order_id: the local order id.
        session: request-scoped database session.
        current: the admin principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with the projection plus ``raw_payload``.

    Raises:
        NotFound: no such order.
    """
    return ok(await get_order(session, order_id, include_raw=True))


@router.post("/orders/{order_id}/bind-email", summary="为挂起订单绑定邮箱并发码")
async def bind_order_email(
    order_id: str,
    payload: BindEmailIn,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Bind an email to a parked order and mint its code.

    This is the manual recovery path for a paid order from which no address could
    be parsed -- the buyer paid, the platform reported it, but the remark carried
    no usable address, so nobody could be given the code automatically.

    Args:
        order_id: the local order id.
        payload: the address to bind, plus optional code-shape overrides.
        session: request-scoped database session.
        current: the admin principal, recorded as the binder.

    Returns:
        dict[str, Any]: ``ok`` envelope with ``{order_id, out_trade_no, email,
        code, status}``.

        The plaintext ``code`` is available from exactly the three endpoints that
        MINT one (this one, ``POST /afdian/orders`` and ``POST /afdian/sync``) and
        from nowhere else: the list and detail routes return only the prefix. So
        if the operator closes this dialog without copying it, the buyer's own
        lookup at ``POST /site/my-codes`` is the remaining way to read it -- which
        is why the code is stored encrypted rather than digest-only.

    Raises:
        NotFound: no such order.
        BadRequest: the address is malformed, or the order is not paid.
        Conflict: the order already has a code.
    """
    result = await bind_email(
        session,
        order_id=order_id,
        email=str(payload.email),
        actor_id=current.user.id,
        code_length=payload.code_length,
        code_kind=(
            CodeKind(payload.code_kind) if payload.code_kind else None
        ),
        code_expire_days=payload.code_expire_days,
    )
    return ok(
        {
            "order_id": result.order_id,
            "out_trade_no": result.out_trade_no,
            "email": result.email,
            "code": result.code,
            "status": result.status,
        }
    )


@router.post("/sync", summary="主动拉取平台订单")
async def sync_orders(
    payload: AfdianQueryIn, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Pull recent orders from the platform and intake anything new.

    Args:
        payload: a page to pull, or one specific order number to resolve.
        session: request-scoped database session.
        current: the admin principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with ``{fetched, created, codes_issued,
        orders}``. ``orders`` carries the plaintext code for each order this call
        newly issued, which is the operator's chance to relay it -- a later sync
        will report the order as a duplicate and disclose nothing.

    Raises:
        BadRequest: the platform credentials are not configured.
        ServiceUnavailable: the platform could not be reached or rejected the
        signature.
    """
    client = await _client_or_400(session)

    fetched: list[dict[str, Any]] = []
    try:
        if payload.out_trade_no:
            single = await client.query_order(payload.out_trade_no)
            if single is not None:
                fetched.append(single)
        else:
            page = max(1, payload.page)
            for offset in range(_MAX_SYNC_PAGES):
                data = await client.query_orders(page=page + offset)
                batch = data.get("list")
                if not isinstance(batch, list) or not batch:
                    break
                fetched.extend(item for item in batch if isinstance(item, dict))
                # Stop at the last page rather than walking to the cap: the
                # platform tells us how many there are.
                total_page = data.get("total_page")
                if isinstance(total_page, int) and page + offset >= total_page:
                    break
    except AfdianClientError as exc:
        # Already a 503 with an operator-facing message; re-raise unchanged so
        # the distinction from a bug in our code survives to the client.
        raise ServiceUnavailable(exc.msg, code=exc.code) from exc

    created = 0
    codes_issued = 0
    orders_out: list[dict[str, Any]] = []
    for order in fetched:
        result = await intake_order(session, order, actor_id=current.user.id)
        if result.status == "duplicate":
            continue
        created += 1
        if result.code:
            codes_issued += 1
        orders_out.append(
            {
                "order_id": result.order_id,
                "out_trade_no": result.out_trade_no,
                "status": result.status,
                "email": result.email,
                "code": result.code,
            }
        )

    logger.info(
        "afdian sync: admin=%s fetched=%d created=%d issued=%d",
        current.user.email,
        len(fetched),
        created,
        codes_issued,
    )
    return ok(
        {
            "fetched": len(fetched),
            "created": created,
            "codes_issued": codes_issued,
            "orders": orders_out,
        }
    )


@router.post("/orders", summary="手动登记订单并发码")
async def create_order(
    payload: AfdianManualOrderIn, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Record a payment that arrived outside afdian and mint its code.

    Reuses the same minting path as a platform order, so the code is retrievable
    by the buyer through the public ``/site/my-codes`` endpoint exactly like a
    paid one. There is one kind of code, not two.

    Args:
        payload: reference, buyer address and optional amount and code shape.
        session: request-scoped database session.
        current: the admin principal, recorded as the creator.

    Returns:
        dict[str, Any]: ``ok`` envelope with the created order and its plaintext
        code, shown once.

    Raises:
        Conflict: the reference is already in use.
        BadRequest: the address is malformed.
    """
    result = await create_manual_order(
        session,
        out_trade_no=payload.out_trade_no,
        email=str(payload.email),
        actor_id=current.user.id,
        total_amount=payload.total_amount,
        code_length=payload.code_length,
        code_kind=(
            CodeKind(payload.code_kind) if payload.code_kind else None
        ),
        code_expire_days=payload.code_expire_days,
        note=payload.note,
    )
    return ok(
        {
            "order_id": result.order_id,
            "out_trade_no": result.out_trade_no,
            "email": result.email,
            "code": result.code,
            "status": result.status,
        }
    )


@router.post("/test-connection", summary="测试爱发电连接")
async def test_connection(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """Verify the stored credentials by hitting the platform's ping endpoint.

    Args:
        session: request-scoped database session.
        current: the admin principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with ``{ok: true, user_id}``. The token
        is never echoed.

    Raises:
        BadRequest: credentials are not configured.
        ServiceUnavailable: the ping failed. The platform's own message is
        surfaced when it is actionable -- a signature failure means the token or
        user id is wrong, which the operator can fix immediately.
    """
    client = await _client_or_400(session)
    user_id = await config_service.get_config(session, "afdian_user_id", default="")

    try:
        await client.ping()
    except AfdianClientError as exc:
        raise ServiceUnavailable(exc.msg, code=exc.code) from exc

    return ok({"ok": True, "user_id": str(user_id)})
