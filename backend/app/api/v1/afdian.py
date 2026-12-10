"""Afdian webhook receiver.

v1.2.4 起渠道可由后台 ``afdian_enabled`` + ``afdian_entry_visible`` 启用。
此 webhook 路由 **必须保持挂载**：无论开关状态，历史订单的回调仍需被处理，
关闭它会导致已在途的爱发电订单掉单。前端入口的显隐由 ``afdian_entry_visible``
控制，与本路由无关。

The platform POSTs here when an order changes. Two things make this route
unlike every other one in the project, and both are dictated by the platform:

**1. The response envelope is theirs, not ours.** The developer guide requires
``{"ec": 200, "em": ""}``; anything else counts as a failed delivery and will be
retried. So this route returns a bare JSONResponse rather than the project's
``ok`` envelope. Wrapping it would cause endless redelivery of every order.

**2. The body is unauthenticated.** The platform does not sign its webhooks, so
this is a public endpoint that anyone can POST to. The defences live in
:func:`app.services.afdian_service.handle_webhook`: a path secret compared in
constant time, and by default a re-query of the signed ``query-order`` API so
that the data which mints a code came from the platform rather than from the
request body.

The secret goes in the URL path because that is what the afdian dashboard asks
for -- a single URL -- so the operator never has to configure a header on the
platform's side.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.core.deps import DbSession
from app.schemas.admin import AfdianWebhookPayload
from app.services import config_service
from app.services.afdian_client import AfdianClient, AfdianCredentials
from app.services.afdian_service import handle_webhook

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.afdian")

router = APIRouter(prefix="/afdian", tags=["afdian"])

#: What the platform requires to consider a delivery successful. Returned for
#: every outcome, including a rejected secret -- see the handler's note on why.
_ACK: dict[str, Any] = {"ec": 200, "em": ""}


def _ack() -> JSONResponse:
    """Build the platform's acknowledgement response.

    Returns:
        JSONResponse: a fresh 200 carrying ``_ACK``. Constructed per call rather
        than shared at module level: a Starlette response caches its encoded
        headers on the instance, and one object reused across concurrent
        requests is exactly the kind of shared mutable state that produces a
        bug nobody can reproduce.
    """
    return JSONResponse(status_code=200, content=_ACK)


async def _build_client(session: DbSession) -> AfdianClient | None:
    """Build a platform client from stored credentials, if configured.

    Args:
        session: request-scoped database session.

    Returns:
        AfdianClient | None: None when the operator has not entered credentials.
        A None client makes ``handle_webhook`` fail closed unless
        ``afdian_trust_webhook`` is on, which is the safe default: no
        credentials means no way to verify, which means no codes minted.
    """
    user_id = await config_service.get_config(session, "afdian_user_id", default="")
    token = await config_service.get_secret(session, "afdian_token")

    if not user_id or not token:
        return None

    return AfdianClient(AfdianCredentials(user_id=str(user_id), token=str(token)))


@router.post("/webhook/{token}", summary="爱发电订单回调", include_in_schema=False)
async def afdian_webhook(
    token: str, payload: AfdianWebhookPayload, session: DbSession
) -> JSONResponse:
    """Receive an order notification from the afdian platform.

    Excluded from the OpenAPI schema: the path carries a secret, and publishing
    the route shape would advertise that a token-bearing URL exists to be
    probed.

    Args:
        token: the webhook path secret, compared against the configured one.
        payload: the platform's envelope, validated for shape only. Its contents
            are still treated as untrusted by the handler.
        session: request-scoped database session.

    Returns:
        JSONResponse: ``{"ec": 200, "em": ""}`` with a 200 status, in EVERY
        case including a rejected secret.

        Returning a non-200 for a bad secret would be the intuitive choice and
        is deliberately not done: the platform retries non-200 deliveries, so a
        rejected secret would generate an endless retry loop against our own
        endpoint. A 200 acknowledges and drops it. The rejection is logged and
        audited, which is where an operator sees it.
    """
    expected = await config_service.get_secret(session, "afdian_webhook_secret")
    trust = bool(await config_service.get_config(session, "afdian_trust_webhook", default=False))
    client = await _build_client(session)

    outcome = await handle_webhook(
        session,
        payload=payload.model_dump(),
        provided_token=token,
        expected_token=expected if isinstance(expected, str) else None,
        client=client,
        trust_webhook=trust,
    )

    if not outcome.accepted:
        # Warning, not error: unverified deliveries are expected in normal
        # operation (the platform also sends test pings here), and logging each
        # at error level would drown out real failures.
        logger.warning("afdian webhook 未处理: reason=%s", outcome.reason)
    elif outcome.result is not None:
        logger.info(
            "afdian webhook 已处理: order=%s status=%s",
            outcome.result.out_trade_no,
            outcome.result.status,
        )

    return _ack()
