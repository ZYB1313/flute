"""Hupijiao (虎皮椒 / xunhupay) V3 gateway: signing, ordering, verification.

Split the same way :mod:`app.services.afdian_client` is: the *pure* functions
(sign, verify, sanitise) live at module level and are unit-testable with no
network and no database, while :class:`HupijiaoClient` is the only thing that
performs I/O and takes an injectable transport so tests can assert on the exact
signed request without a live gateway.

THE SIGNATURE (verified against xunhupay.com/doc)
-------------------------------------------------
One algorithm covers ordering, callbacks and queries:

1. take every parameter with a non-empty value,
2. drop ``hash`` itself,
3. sort the remaining keys by ASCII ascending (Python's default ``str`` sort),
4. join as ``key1=value1&key2=value2...`` using the RAW values (not
   URL-encoded -- encoding happens later, when the form is transmitted),
5. append the ``appsecret`` DIRECTLY, with no ``&`` separator,
6. MD5, lowercase hex, 32 characters.

Two details that silently break signing if gotten wrong:

* **Empty values are excluded**, not sent as ``key=``. A parameter the caller
  left blank must not participate, or the digest will not match the gateway's.
* **Unknown/extra keys ARE included.** The gateway may add fields over time; the
  rule is "sort whatever you received", so verification recomputes over the
  received set rather than a hard-coded field list. Hard-coding the fields would
  make every future gateway addition fail verification.

WHY CALLBACKS ARE VERIFIED BUT QUERY RESPONSES ARE NOT
------------------------------------------------------
The inbound callback is the forgeable surface: it is an unauthenticated POST from
the internet, so anyone who learns the notify URL can fabricate a "paid"
notification. Verifying its hash with the shared secret is what makes it
trustworthy, and :func:`verify_sign` failure is fatal there.

The create-order and query-order responses are the opposite: *we* opened a TLS
connection to a fixed gateway host and read what came back. Trusting them does
not depend on the hash, and the gateway's documented construction of a response
hash over a nested ``data`` object is ambiguous enough that enforcing it risks
rejecting legitimate payments. Those paths therefore check ``errcode`` and parse
fields, but do not gate on a response hash. This is a deliberate, documented
asymmetry, not an omission.

SECRET HYGIENE
--------------
``appsecret`` is never logged, never placed in an exception message, and never
returned. The client holds it only for the duration of a call, and error logs
carry the exception *class* rather than its message (an httpx message can embed a
URL). Signature comparison uses :func:`hmac.compare_digest` so a rejected
callback does not leak, through timing, how many leading characters matched.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from app.core.errors import ErrorCode, ServiceUnavailable

__all__ = [
    "HupijiaoClient",
    "HupijiaoError",
    "QueryResult",
    "build_sign",
    "sanitize_title",
    "verify_sign",
]

logger = logging.getLogger("kbsite.hupijiao")

#: The gateway reports ``errcode == 0`` on success. Anything else is an error,
#: with ``errmsg`` carrying the reason.
_ERRCODE_OK = 0

#: Order statuses we care about. ``OD`` is the only one that means "paid";
#: the rest are recorded for the operator but never trigger code issuance.
STATUS_PAID = "OD"
STATUS_WAITING = "WP"
STATUS_CANCELLED = "CD"

#: Maximum title length enforced before sending. The gateway documents a limit
#: of 127 characters / 42 hanzi; 42 satisfies both (42 <= 127) and every real
#: title is far shorter, so the conservative bound is never a practical limit.
_MAX_TITLE_CHARS = 42


class HupijiaoError(ServiceUnavailable):
    """The gateway was unreachable or rejected the request.

    Derives from ``ServiceUnavailable`` (503) rather than a 500: the failure is
    upstream, and that distinction tells an operator to check the gateway or
    their credentials rather than our code.

    Attributes:
        gateway_errcode: the gateway's own ``errcode`` when it answered with a
            business error; None for transport/parse failures. The probe
            endpoint classifies on this instead of parsing message text.
        gateway_errmsg: the gateway's own ``errmsg``, likewise.
    """

    def __init__(
        self,
        message: str,
        *,
        code: int = 0,
        gateway_errcode: int | None = None,
        gateway_errmsg: str | None = None,
    ) -> None:
        """Attach the gateway's raw error identifiers, if any.

        Args:
            message: operator-facing message.
            code: business error code for the API envelope.
            gateway_errcode: upstream ``errcode``.
            gateway_errmsg: upstream ``errmsg``.
        """
        super().__init__(message, code=code)
        self.gateway_errcode = gateway_errcode
        self.gateway_errmsg = gateway_errmsg


#: 网关错误码 → (站长能看懂的话, 短代码)。只覆盖凭据/签名/账户这类
#: 「填错或没开通」的错误；其余归到 gateway_<n> 原样报号。
_PROBE_MESSAGES: dict[int, tuple[str, str]] = {
    40101: ("商户 appid 不存在。请核对后台填的商户 ID 与虎皮椒后台一致。", "appid"),
    40102: ("通信密钥不正确（签名校验失败）。请重新复制粘贴通信密钥，注意首尾别带空格。", "sign"),
    40103: ("商户账户被禁用或已欠费。请登录虎皮椒商户后台查看账户状态。", "account"),
    40301: ("商户账户被禁用或已欠费。请登录虎皮椒商户后台查看账户状态。", "account"),
}


def _signable_items(params: dict[str, Any]) -> list[tuple[str, str]]:
    """Flatten params to the ``(key, value)`` pairs that take part in signing.

    Args:
        params: the raw parameter mapping.

    Returns:
        list[tuple[str, str]]: ``(key, str(value))`` for every entry whose value
        is not ``hash``, not None, and not the empty string. Values are used RAW
        (no stripping) so the digest matches the gateway's, which signs what it
        received. Booleans are rendered as ``true``/``false`` because the gateway
        signs the lowercase JSON-style token, not Python's ``True``/``False``.
    """
    items: list[tuple[str, str]] = []
    for key, value in params.items():
        if key == "hash":
            continue
        if value is None:
            continue
        if isinstance(value, bool):
            text = "true" if value else "false"
        else:
            text = str(value)
        if text == "":
            continue
        items.append((key, text))
    return items


def build_sign(params: dict[str, Any], appsecret: str) -> str:
    """Compute the gateway signature for a parameter set.

    Args:
        params: the parameters being sent (or received). ``hash`` is ignored if
            present; empty values are excluded.
        appsecret: the shared signing secret.

    Returns:
        str: 32-character lowercase MD5 hex digest.

    The construction is exactly the documented one: ASCII-sorted ``key=value``
    pairs joined by ``&``, the secret appended with no separator, MD5. See the
    module docstring for the two details that must not drift.
    """
    items = sorted(_signable_items(params), key=lambda kv: kv[0])
    joined = "&".join(f"{key}={value}" for key, value in items)
    material = f"{joined}{appsecret}"
    return hashlib.md5(material.encode("utf-8")).hexdigest()


def verify_sign(params: dict[str, Any], appsecret: str, provided_hash: str) -> bool:
    """Check a received payload's signature in constant time.

    Args:
        params: the received parameters (including ``hash``; it is excluded from
            the recomputation).
        appsecret: the shared secret.
        provided_hash: the ``hash`` value the sender included.

    Returns:
        bool: True when the recomputed digest matches. A missing or malformed
        ``provided_hash`` returns False rather than raising, because verification
        failure is an expected outcome for forged callbacks and must be handled
        as data, not as an exception.
    """
    if not provided_hash or not isinstance(provided_hash, str):
        return False
    expected = build_sign(params, appsecret)
    # compare_digest, not ``==``: a plain comparison short-circuits on the first
    # differing byte, leaking through timing how much of a forged hash was
    # right. Cheap to do correctly here, so there is no reason not to.
    return hmac.compare_digest(expected, provided_hash.strip().lower())


#: Characters the gateway rejects in a title. ``%`` breaks its URL decoding;
#: emoji and other symbols are outside what the field accepts.
_TITLE_FORBIDDEN = re.compile(r"[%\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")


def sanitize_title(text: str) -> str:
    """Coerce a product title into something the gateway will accept.

    Strips control characters and combining marks, removes ``%`` and emoji,
    collapses whitespace, and truncates to :data:`_MAX_TITLE_CHARS`. A title that
    trips the gateway's limits fails the *whole* order call, so sanitising here
    turns a hard failure into a slightly shorter product name.

    Args:
        text: the raw title from configuration.

    Returns:
        str: a safe title. Empty input yields ``"Flute 会员"`` so a title is
        always present (the field is required).
    """
    if not text:
        return "Flute 会员"
    # NFKC folds full-width and compatibility forms to their canonical shape,
    # then strip combining marks so nothing renders as a stray diacritic.
    normalised = unicodedata.normalize("NFKC", text)
    normalised = "".join(ch for ch in normalised if not unicodedata.combining(ch))
    normalised = "".join(ch for ch in normalised if ch.isprintable())
    cleaned = _TITLE_FORBIDDEN.sub("", normalised)
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return "Flute 会员"
    return cleaned[:_MAX_TITLE_CHARS]


def _nonce() -> str:
    """Generate a 32-character random nonce from the CSPRNG.

    Returns:
        str: hex nonce. Random per call, as the gateway requires; a fixed nonce
        would allow replay.
    """
    return secrets.token_hex(16)


@dataclass(frozen=True, slots=True)
class CreateOrderResult:
    """What the gateway returned for an order-creation call.

    Attributes:
        order_id: the gateway's order id (``openid`` in its response -- a
            historical misnomer, it is an order id, not a user id).
        qrcode_url: the PC scan-to-pay URL. Valid for about five minutes.
        mobile_url: the H5 payment URL for a phone browser.
    """

    order_id: str
    qrcode_url: str
    mobile_url: str


@dataclass(frozen=True, slots=True)
class QueryResult:
    """What the gateway returned for a status query.

    Attributes:
        status: the gateway's status token -- ``OD`` paid, ``WP`` waiting,
            ``CD`` cancelled. Empty when the query failed.
        open_order_id: the gateway's internal order id, if present.
        found: whether the gateway recognised the order at all.
    """

    status: str
    open_order_id: str
    found: bool


class HupijiaoClient:
    """Signed HTTP client for the hupijiao gateway.

    The transport is injectable so tests can supply an
    :class:`httpx.MockTransport` and assert on the exact signed request without
    any network access -- the same contract :class:`AfdianClient` offers.
    """

    def __init__(
        self,
        *,
        appid: str,
        appsecret: str,
        gateway: str,
        query_gateway: str,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 10.0,
    ) -> None:
        """Build a client for one operator's credentials.

        Args:
            appid: public application id.
            appsecret: signing secret. Never logged or returned.
            gateway: order-creation endpoint.
            query_gateway: order-status endpoint.
            transport: httpx transport override, for tests.
            timeout: read timeout in seconds.
        """
        self._appid = appid
        self._appsecret = appsecret
        self._gateway = gateway
        self._query_gateway = query_gateway
        self._transport = transport
        self._timeout = timeout

    def __repr__(self) -> str:
        """Return a log-safe representation.

        Returns:
            str: appid and gateway only; the secret is omitted.
        """
        return f"<HupijiaoClient appid={self._appid!r} gateway={self._gateway!r}>"

    async def _post(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        """Sign and send one form-encoded request, returning the parsed body.

        Args:
            url: the endpoint.
            params: the parameters WITHOUT ``hash``; it is computed here.

        Returns:
            dict[str, Any]: the decoded JSON response body.

        Raises:
            HupijiaoError: the gateway was unreachable, returned a non-JSON
                body, or reported a non-zero ``errcode``.
        """
        signed = dict(params)
        signed["hash"] = build_sign(signed, self._appsecret)

        client_kwargs: dict[str, Any] = {"timeout": self._timeout}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                # Form-encoded, not JSON: the gateway signs raw values and reads
                # ``application/x-www-form-urlencoded``.
                response = await client.post(url, data=signed)
                response.raise_for_status()
                body = response.json()
        except httpx.HTTPError as exc:
            # Log the class, not the message: an httpx error string can embed the
            # request URL, and we keep URLs -- and anything derived from the
            # secret -- out of logs.
            logger.error("hupijiao 请求失败: %s", exc.__class__.__name__)
            raise HupijiaoError(
                "无法连接虎皮椒支付网关", code=ErrorCode.UPSTREAM_ERROR
            ) from exc
        except ValueError as exc:
            # response.json() raises on a non-JSON body (an HTML error page, a
            # captive portal). Same handling: upstream problem, no secret leak.
            logger.error("hupijiao 响应非 JSON: %s", exc.__class__.__name__)
            raise HupijiaoError(
                "虎皮椒支付网关返回了无法解析的响应", code=ErrorCode.UPSTREAM_ERROR
            ) from exc

        if not isinstance(body, dict):
            logger.error("hupijiao 响应结构异常: %s", type(body).__name__)
            raise HupijiaoError(
                "虎皮椒支付网关返回了非预期的响应结构", code=ErrorCode.UPSTREAM_ERROR
            )

        errcode = body.get("errcode")
        if errcode != _ERRCODE_OK:
            errmsg = str(body.get("errmsg") or "")
            logger.error("hupijiao 返回错误 errcode=%s errmsg=%s", errcode, errmsg)
            try:
                gateway_code: int | None = int(errcode)
            except (TypeError, ValueError):
                gateway_code = None
            raise HupijiaoError(
                f"虎皮椒支付网关返回错误：{errmsg or errcode}",
                code=ErrorCode.UPSTREAM_ERROR,
                gateway_errcode=gateway_code,
                gateway_errmsg=errmsg or None,
            )
        return body

    async def create_order(
        self,
        *,
        out_trade_no: str,
        total_fee: str,
        title: str,
        notify_url: str,
        return_url: str = "",
    ) -> CreateOrderResult:
        """Create a payment order and get its QR / H5 URLs.

        Args:
            out_trade_no: our merchant order number, sent as ``trade_order_id``
                and echoed back in the callback. Restricted by the gateway to
                digits, letters and ``_-*``; the caller must already conform.
            total_fee: the amount in yuan as a decimal string (e.g. ``"19.90"``).
            title: product description, already sanitised by the caller.
            notify_url: where the gateway posts the callback.
            return_url: optional browser return URL after payment.

        Returns:
            CreateOrderResult: the order id and payment URLs.

        Raises:
            HupijiaoError: the gateway rejected the order or was unreachable.
        """
        params: dict[str, Any] = {
            "version": "1.1",
            "appid": self._appid,
            "trade_order_id": out_trade_no,
            "total_fee": total_fee,
            "title": title,
            "time": int(datetime.now(UTC).timestamp()),
            "notify_url": notify_url,
            "nonce_str": _nonce(),
        }
        if return_url:
            params["return_url"] = return_url

        body = await self._post(self._gateway, params)
        return CreateOrderResult(
            order_id=str(body.get("openid") or ""),
            qrcode_url=str(body.get("url_qrcode") or ""),
            mobile_url=str(body.get("url") or ""),
        )

    async def query_order(self, *, out_trade_no: str) -> QueryResult:
        """Ask the gateway for an order's current status.

        This is the fallback when a callback never arrives: the frontend polls,
        and a still-pending order is re-checked here rather than assumed unpaid.

        Args:
            out_trade_no: our merchant order number.

        Returns:
            QueryResult: the status token and gateway order id. ``found`` is
            False when the gateway has no such order, which the caller treats as
            "keep waiting", not as "cancelled".

        Raises:
            HupijiaoError: the gateway was unreachable or rejected the query.
        """
        params: dict[str, Any] = {
            "appid": self._appid,
            "out_trade_order": out_trade_no,
            "time": int(datetime.now(UTC).timestamp()),
            "nonce_str": _nonce(),
        }
        body = await self._post(self._query_gateway, params)
        data = body.get("data")
        # A missing OR empty data object means the gateway recognised the call
        # but has nothing to report for this order -- not found, or created but
        # not yet visible. Both are "keep waiting", so found is False; the caller
        # must not read that as "cancelled".
        if not isinstance(data, dict) or not data:
            return QueryResult(status="", open_order_id="", found=False)
        return QueryResult(
            status=str(data.get("status") or ""),
            open_order_id=str(data.get("open_order_id") or ""),
            found=True,
        )

    async def probe_credentials(self) -> dict[str, Any]:
        """Check whether the stored credentials actually authenticate, cheaply.

        Uses a query for a deliberately non-existent order: the gateway verifies
        appid + signature BEFORE looking the order up, so an empty ``data``
        (order not found) is exactly the "credentials are fine" answer. This is
        the payment equivalent of the captcha probe -- the operator learns
        "did I paste the secret right" without paying for a real order.

        Returns:
            dict[str, Any]: ``{reachable, config_ok, code, message}``.
            ``code`` is one of ``no_credentials`` / ``network`` / ``sign`` /
            ``appid`` / ``ok`` / ``gateway_<n>``.
        """
        if not self._appid or not self._appsecret:
            return {
                "reachable": False,
                "config_ok": False,
                "code": "no_credentials",
                "message": "还没填商户 ID 或通信密钥。请先填这两项再检测。",
            }
        try:
            result = await self.query_order(out_trade_no="selfcheck-nonexistent-order")
        except HupijiaoError as exc:
            gc = exc.gateway_errcode
            if gc is None:
                return {
                    "reachable": False,
                    "config_ok": False,
                    "code": "network",
                    "message": (
                        "连不上虎皮椒网关。请检查服务器网络、网关地址是否填对"
                        f"（当前错误：{exc}）。"
                    ),
                }
            message, code = _PROBE_MESSAGES.get(
                gc, (f"网关返回错误 {gc}：{exc.gateway_errmsg or '未说明'}。", f"gateway_{gc}")
            )
            return {"reachable": True, "config_ok": False, "code": code, "message": message}
        except Exception:  # 任何意外都归为网络类，绝不泄漏凭据
            logger.exception("hupijiao probe unexpected failure")
            return {
                "reachable": False,
                "config_ok": False,
                "code": "network",
                "message": "检测时出现意外错误，请稍后重试或检查后台日志。",
            }
        # 网关正常应答（订单不存在正是预期结果）= 签名与凭据通过认证。
        _ = result
        return {
            "reachable": True,
            "config_ok": True,
            "code": "ok",
            "message": "配置正确！签名与商户凭据已通过虎皮椒网关验证，可以收款。",
        }
