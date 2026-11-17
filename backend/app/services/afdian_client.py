"""HTTP client for the afdian (爱发电) open API.

This module owns every outbound call to the platform. It is separate from
:mod:`app.services.afdian_service` for one reason: the service is pure database
logic that must stay unit-testable without a network, while this client is the
only thing that touches ``afdian.com``. Keeping them apart means the service
tests never need a stubbed transport, and the client tests can inject one
without dragging in a database.

WHY THE CLIENT EXISTS AT ALL, GIVEN THERE IS A WEBHOOK
------------------------------------------------------
The webhook is push and unauthenticated -- the platform does not sign its
webhook bodies, so anyone who learns the URL can POST a fake paid order. The
client is pull and authenticated: it signs each request with the operator's API
token, and the platform verifies that signature. So the trustworthy path for
turning a payment into a code is:

    webhook (or a buyer's "I paid" email)  ->  query-order via this client
                                            ->  the platform confirms status==2
                                            ->  only then mint a code

A deployment may still accept webhooks for speed, but it should treat them as a
hint to re-query, not as proof of payment. ``afdian_trust_webhook`` makes that
policy explicit and defaults to the safe setting.

TIMEOUTS AND RETRY
------------------
Every call is bounded (5s connect, 10s read). A hung platform must not tie up a
web request indefinitely. Retries are left to the caller (the Celery task in a
later batch, or a manual re-query from the admin UI) rather than baked in here,
because the right retry policy differs between "scheduled sync" and "operator
clicked refresh".
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.core.errors import ErrorCode, ServiceUnavailable
from app.services.afdian_service import build_payload

__all__ = [
    "AfdianClient",
    "AfdianClientError",
    "AfdianCredentials",
]

logger = logging.getLogger("kbsite.afdian.client")

#: Platform endpoints, from the developer guide.
_PING_URL = "https://afdian.com/api/open/ping"
_QUERY_ORDER_URL = "https://afdian.com/api/open/query-order"

#: The platform reports ``ec == 200`` on success. Anything else is an error,
#: with ``em`` carrying the reason (e.g. "sign validation failed").
_EC_OK = 200

#: The platform's own signature-invalid code. Surfaced distinctly because it
#: almost always means the operator pasted the wrong token, which is a
#: configuration problem they can fix, not a transient failure to retry.
_EC_SIGN_FAILED = 400005


class AfdianClientError(ServiceUnavailable):
    """The platform could not be reached, or rejected the request.

    Derives from ``ServiceUnavailable`` (503) rather than ``InternalError``
    (500): a failure here is an upstream problem, and the distinction tells the
    operator to check the afdian side or their credentials, not our code.
    """


class AfdianCredentials:
    """The two values needed to sign a request.

    Attributes:
        user_id: the creator's afdian user id.
        token: the API token. Secret -- never logged, never returned by an API.
    """

    __slots__ = ("token", "user_id")

    def __init__(self, *, user_id: str, token: str) -> None:
        """Store credentials.

        Args:
            user_id: creator user id.
            token: API token.
        """
        self.user_id = user_id
        self.token = token

    def __repr__(self) -> str:
        """Return a log-safe representation.

        Returns:
            str: user id only. The token is omitted because repr output lands in
            logs, and a leaked token mints no codes directly but does allow
            reading the operator's sales data.
        """
        return f"<AfdianCredentials user_id={self.user_id} token=***>"


class AfdianClient:
    """Signed HTTP client for the afdian open API.

    The transport is injectable so tests can supply an
    :class:`httpx.MockTransport` and assert on the exact request the client
    builds -- including the signature -- without any network access.
    """

    def __init__(
        self,
        credentials: AfdianCredentials,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 10.0,
    ) -> None:
        """Build a client for one operator's credentials.

        Args:
            credentials: user id and token.
            transport: httpx transport override, for tests.
            timeout: read timeout in seconds.
        """
        self._credentials = credentials
        self._transport = transport
        self._timeout = timeout

    async def _post(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        """Sign and send one request, returning the platform's ``data``.

        Args:
            url: the endpoint.
            params: the interface arguments, signed into the body.

        Returns:
            dict[str, Any]: the ``data`` object from the response.

        Raises:
            AfdianClientError: the platform was unreachable, returned a
                non-200 ``ec``, or rejected the signature.
        """
        from datetime import UTC, datetime

        payload = build_payload(
            token=self._credentials.token,
            user_id=self._credentials.user_id,
            params=params,
            ts=int(datetime.now(UTC).timestamp()),
        )

        client_kwargs: dict[str, Any] = {"timeout": self._timeout}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                response = await client.post(url, json=payload)
                response.raise_for_status()
                body = response.json()
        except httpx.HTTPError as exc:
            # Log the class, not the message: an httpx error string can embed
            # the request URL, and we keep URLs out of logs as a habit.
            logger.error("afdian 请求失败: %s", exc.__class__.__name__)
            raise AfdianClientError(
                "无法连接爱发电平台", code=ErrorCode.UPSTREAM_ERROR
            ) from exc

        ec = body.get("ec")
        if ec != _EC_OK:
            em = body.get("em", "")
            if ec == _EC_SIGN_FAILED:
                logger.error("afdian 签名校验失败，请检查 API Token 与 user_id")
                raise AfdianClientError(
                    "爱发电签名校验失败，请检查后台配置的 API Token 与 user_id",
                    code=ErrorCode.UPSTREAM_ERROR,
                )
            logger.error("afdian 返回错误 ec=%s em=%s", ec, em)
            raise AfdianClientError(
                f"爱发电平台返回错误：{em or ec}", code=ErrorCode.UPSTREAM_ERROR
            )

        data = body.get("data")
        return data if isinstance(data, dict) else {}

    async def ping(self) -> bool:
        """Verify the credentials by hitting the platform's test endpoint.

        Returns:
            bool: True when the signature is accepted.

        Raises:
            AfdianClientError: the platform was unreachable or rejected the
                signature -- which is exactly what the admin "test connection"
                button needs to surface.
        """
        # 平台要求 params 为 {"ping":""}；空 {} 会被拒「params was not valid
        # json string」（真机实测）。签名覆盖的正是这个字符串。
        await self._post(_PING_URL, {"ping": ""})
        return True

    async def query_orders(self, page: int = 1) -> dict[str, Any]:
        """Pull one page of orders, newest first (50 per page).

        Args:
            page: 1-based page number.

        Returns:
            dict[str, Any]: ``{list, total_count, total_page}`` as the platform
            returns it.
        """
        return await self._post(_QUERY_ORDER_URL, {"page": page})

    async def query_order(self, out_trade_no: str) -> dict[str, Any] | None:
        """Look up one order by its platform number.

        This is the authoritative "did this payment really happen?" check. A
        webhook says a buyer claims to have paid; this asks the platform.

        Args:
            out_trade_no: the platform order number.

        Returns:
            dict[str, Any] | None: the order object, or None when the platform
            has no such order.
        """
        data = await self._post(_QUERY_ORDER_URL, {"out_trade_no": out_trade_no})
        orders = data.get("list")
        if isinstance(orders, list):
            for order in orders:
                if isinstance(order, dict) and str(order.get("out_trade_no")) == out_trade_no:
                    return order
        return None
