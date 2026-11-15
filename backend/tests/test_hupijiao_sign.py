"""Tests for the hupijiao (虎皮椒) gateway signing and HTTP client.

The signing tests are the important ones. They pin the algorithm against the
WORKED EXAMPLE published in the gateway's own documentation, so a future edit
that changes sort order, empty-value handling, or where the secret is appended
fails here rather than silently rejecting every real callback.

Client tests inject an ``httpx.MockTransport`` -- nothing reaches the network --
and assert two properties that are easy to regress:

* the request the client builds carries a ``hash`` that re-verifies against the
  exact parameters it sent (proof the wire signature is correct, not just that
  ``build_sign`` is self-consistent);
* the ``appsecret`` never appears anywhere in the transmitted body.
"""

from __future__ import annotations

import hashlib
from typing import Any
from urllib.parse import parse_qsl

import httpx
import pytest

from app.services.hupijiao_service import (
    HupijiaoClient,
    HupijiaoError,
    QueryResult,
    build_sign,
    sanitize_title,
    verify_sign,
)

# The appid, secret and every parameter below are copied verbatim from the
# gateway's public documentation example. They are throwaway sample values, not
# credentials.
_DOC_APPID = "202109091580"
_DOC_SECRET = "f2d0d3f75b6d16fa46d7c9531e054a59"
_DOC_PARAMS: dict[str, Any] = {
    "version": "1.1",
    "appid": _DOC_APPID,
    "trade_order_id": "123123",
    "total_fee": "0.1",
    "title": "测试商品名称",
    "time": 1579862559,
    "notify_url": "http://www.abc.com/api/pay",
    "nonce_str": "999",
    "callback_url": "http://www.abc.com/api/pay",
    "plugins": "3025",
    "attach": "abc",
}
# The exact concatenation the documentation shows for those params, before the
# secret is appended. Asserting against this literal is what makes the test a
# real check of the algorithm rather than a tautology.
_DOC_JOINED = (
    "appid=202109091580&attach=abc&callback_url=http://www.abc.com/api/pay"
    "&nonce_str=999&notify_url=http://www.abc.com/api/pay&plugins=3025"
    "&time=1579862559&title=测试商品名称&total_fee=0.1&trade_order_id=123123&version=1.1"
)


# ---------------------------------------------------------------------------
# build_sign / verify_sign
# ---------------------------------------------------------------------------
def test_build_sign_matches_documented_example() -> None:
    """The digest must equal the one derived from the doc's literal string."""
    expected = hashlib.md5(  # noqa: S324 - independently recomputes the gateway's documented MD5 example to cross-check build_sign
        (_DOC_JOINED + _DOC_SECRET).encode("utf-8")
    ).hexdigest()
    assert build_sign(_DOC_PARAMS, _DOC_SECRET) == expected


def test_sign_excludes_hash_field() -> None:
    """``hash`` is never part of its own input."""
    digest = build_sign(_DOC_PARAMS, _DOC_SECRET)
    assert build_sign({**_DOC_PARAMS, "hash": digest}, _DOC_SECRET) == digest


def test_sign_excludes_empty_and_none_values() -> None:
    """A blank or missing optional field must not participate in signing."""
    # Add optional fields left empty/None on top of the full doc params. The
    # digest must be unchanged, because empty values are dropped before signing.
    # A whitespace-only value is NOT dropped (it is a non-empty string, matching
    # the gateway's own PHP ``empty()`` check), so it is not exercised here.
    padded = {**_DOC_PARAMS, "return_url": "", "extra_a": None}
    assert build_sign(padded, _DOC_SECRET) == build_sign(_DOC_PARAMS, _DOC_SECRET)


def test_sign_includes_unknown_extra_keys() -> None:
    """The gateway may add fields; signing sorts whatever it received."""
    base = build_sign(_DOC_PARAMS, _DOC_SECRET)
    assert build_sign({**_DOC_PARAMS, "new_field": "x"}, _DOC_SECRET) != base


def test_sign_is_order_independent() -> None:
    """Insertion order does not matter -- keys are ASCII-sorted."""
    reversed_params = dict(reversed(list(_DOC_PARAMS.items())))
    assert build_sign(reversed_params, _DOC_SECRET) == build_sign(_DOC_PARAMS, _DOC_SECRET)


def test_verify_sign_accepts_a_correct_hash() -> None:
    digest = build_sign(_DOC_PARAMS, _DOC_SECRET)
    assert verify_sign({**_DOC_PARAMS, "hash": digest}, _DOC_SECRET, digest) is True


def test_verify_sign_rejects_a_wrong_hash() -> None:
    digest = build_sign(_DOC_PARAMS, _DOC_SECRET)
    assert verify_sign({**_DOC_PARAMS, "hash": digest}, _DOC_SECRET, "0" * 32) is False


def test_verify_sign_rejects_a_missing_hash() -> None:
    assert verify_sign(_DOC_PARAMS, _DOC_SECRET, "") is False


def test_verify_sign_rejects_a_tampered_amount() -> None:
    """Changing the money after signing must break verification."""
    digest = build_sign(_DOC_PARAMS, _DOC_SECRET)
    tampered = {**_DOC_PARAMS, "total_fee": "0.2", "hash": digest}
    assert verify_sign(tampered, _DOC_SECRET, digest) is False


def test_verify_sign_is_case_insensitive_on_the_hash() -> None:
    """The gateway may upper-case the hex; we must still match."""
    digest = build_sign(_DOC_PARAMS, _DOC_SECRET)
    assert verify_sign({**_DOC_PARAMS, "hash": digest}, _DOC_SECRET, digest.upper()) is True


# ---------------------------------------------------------------------------
# sanitize_title
# ---------------------------------------------------------------------------
def test_sanitize_title_strips_percent_and_emoji() -> None:
    assert "%" not in sanitize_title("100% 会员")
    assert sanitize_title("会员😀测试") == "会员测试"


def test_sanitize_title_bounds_length() -> None:
    assert len(sanitize_title("A" * 200)) <= 42


def test_sanitize_title_falls_back_when_empty() -> None:
    assert sanitize_title("") == "Flute 会员"
    assert sanitize_title("%%%") == "Flute 会员"


# ---------------------------------------------------------------------------
# client: the request on the wire
# ---------------------------------------------------------------------------
def _mock(handler: Any) -> httpx.MockTransport:
    """Wrap a request handler in a mock transport.

    Args:
        handler: a callable taking an httpx.Request and returning a Response.

    Returns:
        httpx.MockTransport: usable as the client's transport.
    """
    return httpx.MockTransport(handler)


def _client(handler: Any) -> HupijiaoClient:
    """Build a client wired to a mock handler with throwaway credentials."""
    return HupijiaoClient(
        appid=_DOC_APPID,
        appsecret=_DOC_SECRET,
        gateway="https://gw.example/payment/do.html",
        query_gateway="https://gw.example/payment/query.html",
        transport=_mock(handler),
    )


async def test_create_order_signs_the_request_and_hides_the_secret() -> None:
    """Capture the sent form, re-derive its hash, and confirm no secret leaks."""
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(dict(parse_qsl(request.content.decode("utf-8"))))
        return httpx.Response(
            200, json={"errcode": 0, "openid": "OID1", "url_qrcode": "qr", "url": "mob"}
        )

    result = await _client(handler).create_order(
        out_trade_no="T123", total_fee="19.90", title="Flute 会员", notify_url="https://n/x"
    )

    assert result.order_id == "OID1"
    assert result.qrcode_url == "qr"
    assert result.mobile_url == "mob"

    # The wire hash re-verifies against exactly the params that were sent.
    assert "hash" in captured
    body_without_hash = {k: v for k, v in captured.items() if k != "hash"}
    assert build_sign(body_without_hash, _DOC_SECRET) == captured["hash"]
    # The secret is never transmitted.
    assert _DOC_SECRET not in request_content_str(captured)
    # Required protocol fields are present.
    assert captured["appid"] == _DOC_APPID
    assert captured["trade_order_id"] == "T123"
    assert captured["total_fee"] == "19.90"
    assert captured["version"] == "1.1"


def request_content_str(captured: dict[str, str]) -> str:
    """Serialise captured form fields for a substring search."""
    return "&".join(f"{k}={v}" for k, v in captured.items())


async def test_create_order_surfaces_a_gateway_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"errcode": 1, "errmsg": "金额不合法"})

    with pytest.raises(HupijiaoError):
        await _client(handler).create_order(
            out_trade_no="T1", total_fee="0", title="x", notify_url="https://n/x"
        )


async def test_query_order_parses_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"errcode": 0, "data": {"status": "OD", "open_order_id": "OO1"}},
        )

    result = await _client(handler).query_order(out_trade_no="T1")
    assert isinstance(result, QueryResult)
    assert result.status == "OD"
    assert result.found is True
    assert result.open_order_id == "OO1"


async def test_query_order_reports_not_found() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"errcode": 0, "data": {}})

    result = await _client(handler).query_order(out_trade_no="NOPE")
    assert result.found is False


async def test_transport_failure_is_a_clean_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(HupijiaoError):
        await _client(handler).query_order(out_trade_no="T1")


async def test_non_json_body_is_a_clean_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>error page</html>")

    with pytest.raises(HupijiaoError):
        await _client(handler).query_order(out_trade_no="T1")


def test_client_repr_hides_the_secret() -> None:
    """repr lands in logs; the appsecret must not."""
    client = HupijiaoClient(
        appid=_DOC_APPID,
        appsecret=_DOC_SECRET,
        gateway="https://gw/do",
        query_gateway="https://gw/query",
    )
    rendered = repr(client)
    assert _DOC_SECRET not in rendered
    assert _DOC_APPID in rendered
