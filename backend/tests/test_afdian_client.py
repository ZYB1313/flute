"""Tests for the afdian HTTP client.

Every test injects an ``httpx.MockTransport``, so nothing here reaches the
network. That is not just for speed: the client's whole job is to build a
correctly *signed* request, and the only way to prove that is to capture the
request it actually sends and re-verify the signature against the platform's
published rule. A mock transport hands us that request object.

What is pinned:

* the signature on the wire matches ``build_sign`` for the exact params/ts sent;
* the token never appears in the transmitted body;
* ``ec == 200`` yields the ``data`` object;
* the platform's signature-failure code surfaces as a distinct, actionable
  error rather than a generic 500;
* a transport-level failure (DNS, timeout) is also a clean ``AfdianClientError``.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.services.afdian_client import AfdianClient, AfdianClientError, AfdianCredentials
from app.services.afdian_service import build_sign

_CREDS = AfdianCredentials(user_id="abc", token="secret-token-123")


def _mock(handler: Any) -> httpx.MockTransport:
    """Wrap a request handler in a mock transport.

    Args:
        handler: a callable taking an httpx.Request and returning a Response.

    Returns:
        httpx.MockTransport: usable as the client's transport.
    """
    return httpx.MockTransport(handler)


async def test_query_orders_signs_the_request_correctly() -> None:
    """Capture the sent request and re-derive its signature independently."""
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        captured.update(body)
        return httpx.Response(
            200, json={"ec": 200, "em": "", "data": {"list": [], "total_count": 0}}
        )

    client = AfdianClient(_CREDS, transport=_mock(handler))
    await client.query_orders(page=1)

    # The transmitted body carries exactly the four protocol fields...
    assert set(captured) == {"user_id", "params", "ts", "sign"}
    # ...and never the token.
    assert "secret-token-123" not in json.dumps(captured)

    # Re-derive the signature from what was actually sent and compare. If the
    # client concatenated in the wrong order, this fails.
    expected = build_sign(
        token=_CREDS.token,
        params=captured["params"],
        ts=captured["ts"],
        user_id=captured["user_id"],
    )
    assert captured["sign"] == expected


async def test_query_order_returns_the_matching_order() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "ec": 200,
                "em": "",
                "data": {
                    "list": [
                        {"out_trade_no": "OTHER", "status": 2},
                        {"out_trade_no": "TARGET", "status": 2},
                    ]
                },
            },
        )

    client = AfdianClient(_CREDS, transport=_mock(handler))
    order = await client.query_order("TARGET")
    assert order is not None
    assert order["out_trade_no"] == "TARGET"


async def test_query_order_returns_none_when_absent() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ec": 200, "em": "", "data": {"list": []}})

    client = AfdianClient(_CREDS, transport=_mock(handler))
    assert await client.query_order("NOPE") is None


async def test_ping_succeeds_on_ec_200() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ec": 200, "em": "pong", "data": {}})

    client = AfdianClient(_CREDS, transport=_mock(handler))
    assert await client.ping() is True


async def test_ping_sends_the_platform_required_ping_param() -> None:
    """ping 的 params 必须是 ``{"ping":""}``，空 ``{}`` 会被平台拒绝。

    真机实测：params 为 ``{}`` 时平台回「params was not valid json string」，
    连通自检按钮因此永远报错。会让这条测试失败的生产改动：继续用空字典调 ping。
    """
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(200, json={"ec": 200, "em": "pong", "data": {}})

    client = AfdianClient(_CREDS, transport=_mock(handler))
    await client.ping()

    assert json.loads(captured["params"]) == {"ping": ""}
    # 签名仍须覆盖实际发送的 params 字符串。
    assert captured["sign"] == build_sign(
        token=_CREDS.token,
        params=captured["params"],
        ts=captured["ts"],
        user_id=captured["user_id"],
    )


async def test_signature_failure_surfaces_as_a_distinct_error() -> None:
    """The platform's 400005 means bad credentials -- an actionable message."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ec": 400005, "em": "sign validation failed", "data": {}})

    client = AfdianClient(_CREDS, transport=_mock(handler))
    with pytest.raises(AfdianClientError) as exc_info:
        await client.ping()
    assert "签名" in str(exc_info.value.msg) or "Token" in str(exc_info.value.msg)


async def test_platform_error_code_surfaces() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ec": 400002, "em": "time was expired", "data": {}})

    client = AfdianClient(_CREDS, transport=_mock(handler))
    with pytest.raises(AfdianClientError):
        await client.query_orders()


async def test_transport_failure_is_a_clean_error() -> None:
    """A DNS or timeout failure must not escape as a raw httpx exception."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    client = AfdianClient(_CREDS, transport=_mock(handler))
    with pytest.raises(AfdianClientError):
        await client.query_orders()


async def test_http_error_status_is_a_clean_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="bad gateway")

    client = AfdianClient(_CREDS, transport=_mock(handler))
    with pytest.raises(AfdianClientError):
        await client.query_orders()


def test_credentials_repr_hides_the_token() -> None:
    """repr lands in logs; the token must not."""
    assert "secret-token-123" not in repr(_CREDS)
    assert "abc" in repr(_CREDS)
