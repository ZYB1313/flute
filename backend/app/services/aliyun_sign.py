"""Aliyun OpenAPI V3 signing (ACS3-HMAC-SHA256).

阿里云 OpenAPI V3 签名。

为什么自己实现而不用官方 SDK
--------------------------
本项目跑在 2GB 内存的小机器上，且只需要**一个**接口
（VerifyIntelligentCaptcha）。阿里云 Python SDK 会连带拉进
alibabacloud-tea / credentials / openapi-util 等一串依赖，为一个 POST 请求
增加十几 MB 镜像与相应的内存占用，不划算。V3 签名本身是纯 HMAC-SHA256 加
字符串拼接，标准库即可完成。

正确性怎么保证
------------
签名写错的表现是「阿里云返回 401，验证码永远通不过」，而且很难肉眼查。
所以本模块附了一组**官方文档给出的测试向量**（见 tests/test_aliyun_sign.py），
用文档里那组假设参数算出的中间结果与最终签名逐字节比对。这比"看起来对"可靠。

参考：阿里云「V3 请求结构与签名机制」文档的签名示例章节。
"""

from __future__ import annotations

import hashlib
import hmac
from urllib.parse import quote

__all__ = ["ALGORITHM", "build_authorization", "percent_code", "sha256_hex"]

#: 目前阿里云 V3 只支持这一种签名算法。
ALGORITHM = "ACS3-HMAC-SHA256"


def percent_code(value: str) -> str:
    """Percent-encode per RFC3986 with Aliyun's three special cases.

    Python 的 ``quote`` 默认把 ``/`` 视为安全字符，而签名要求每一段都编码，
    所以这里显式传 ``safe=""``。另外阿里云明确要求：空格编码为 ``%20``
    而不是 ``+``，星号编码为 ``%2A``，波浪号 ``~`` 保持原样。

    Args:
        value: 待编码的原始字符串。

    Returns:
        str: 编码后的字符串。
    """
    return quote(value, safe="-_.~").replace("+", "%20").replace("*", "%2A")


def sha256_hex(data: bytes) -> str:
    """Lowercase hex SHA-256 digest (Base16).

    Args:
        data: 待摘要的字节串。

    Returns:
        str: 64 个字符的小写十六进制串。
    """
    return hashlib.sha256(data).hexdigest()


def _canonical_query(params: dict[str, str]) -> str:
    """Build the canonical query string: sorted, encoded, joined.

    Args:
        params: 查询参数。空字典表示没有查询串。

    Returns:
        str: 规范化查询字符串；无参数时为空串。
    """
    if not params:
        return ""
    return "&".join(f"{percent_code(k)}={percent_code(str(v))}" for k, v in sorted(params.items()))


def _canonical_headers(headers: dict[str, str]) -> tuple[str, str]:
    r"""Build canonical headers and the signed-header list.

    只纳入 ``x-acs-`` 前缀、``host``、``content-type`` 三类头 —— 这是阿里云
    规定的参与签名范围。把 user-agent 之类也算进去会导致签名不匹配。

    Args:
        headers: 全部请求头（键大小写不敏感）。

    Returns:
        tuple[str, str]: ``(规范化头串, 分号分隔的已签名头名)``。
        规范化头串每行以 ``\\n`` 结尾，包括最后一行。
    """
    selected = {
        k.lower(): str(v).strip()
        for k, v in headers.items()
        if k.lower().startswith("x-acs-") or k.lower() in {"host", "content-type"}
    }
    names = sorted(selected)
    canonical = "".join(f"{name}:{selected[name]}\n" for name in names)
    return canonical, ";".join(names)


def build_authorization(
    *,
    access_key_id: str,
    access_key_secret: str,
    method: str,
    host: str,
    action: str,
    version: str,
    date: str,
    nonce: str,
    body: bytes = b"",
    query: dict[str, str] | None = None,
    content_type: str | None = None,
    canonical_uri: str = "/",
    security_token: str | None = None,
) -> tuple[str, dict[str, str]]:
    """Compute the Authorization header and the headers to send.

    把 date 与 nonce 作为**入参**而不是在函数内部取当前时间：签名必须可复现，
    否则无法用官方测试向量验证实现是否正确。调用方负责生成它们。

    Args:
        access_key_id: RAM 用户的 AccessKeyId。
        access_key_secret: 对应的 Secret。只在本次计算中使用，不记录。
        method: HTTP 方法，大写。
        host: 服务接入点，不含协议。
        action: API 名称，如 VerifyIntelligentCaptcha。
        version: API 版本，如 2023-03-05。
        date: ISO8601 UTC 时间，形如 2023-10-26T10:22:32Z。
        nonce: 每次请求不同的随机串，防重放。
        body: 请求体字节串；无体时传空。
        query: 查询参数；RPC 接口通常为空。
        content_type: 有请求体时必填，如 application/x-www-form-urlencoded。
        canonical_uri: RPC 接口固定为 "/"。
        security_token: 使用 STS 临时凭证时传入。

    Returns:
        tuple[str, dict[str, str]]: ``(Authorization 头的值, 请求头字典)``。
        返回的头字典已包含 host / x-acs-* / content-type，可直接用于发请求。
    """
    hashed_payload = sha256_hex(body)
    headers: dict[str, str] = {
        "host": host,
        "x-acs-action": action,
        "x-acs-version": version,
        "x-acs-date": date,
        "x-acs-signature-nonce": nonce,
        "x-acs-content-sha256": hashed_payload,
    }
    if content_type:
        headers["content-type"] = content_type
    if security_token:
        headers["x-acs-security-token"] = security_token

    canonical_header_str, signed_headers = _canonical_headers(headers)
    canonical_request = "\n".join(
        [
            method.upper(),
            canonical_uri,
            _canonical_query(query or {}),
            canonical_header_str,
            signed_headers,
            hashed_payload,
        ]
    )
    string_to_sign = f"{ALGORITHM}\n{sha256_hex(canonical_request.encode('utf-8'))}"
    signature = hmac.new(
        access_key_secret.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    authorization = (
        f"{ALGORITHM} Credential={access_key_id},"
        f"SignedHeaders={signed_headers},Signature={signature}"
    )
    return authorization, headers
