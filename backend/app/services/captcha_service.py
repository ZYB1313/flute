"""Aliyun Captcha 2.0 server-side verification.

阿里云验证码 2.0 服务端二次校验。

为什么服务端必须再验一次
----------------------
前端滑块「通过」只是前端的一次自我声明。攻击者完全可以不加载页面，直接
POST 发码接口。真正的判定必须由服务端拿着前端回传的 ``CaptchaVerifyParam``
去问阿里云 —— 这也是官方文档反复强调的一点。

为什么用 2.0 而不是 1.0
----------------------
验证码 1.0 已于 2026-04-01 正式停服，其 AuthenticateSig 接口调用必然失败。
本模块走 2.0 的 VerifyIntelligentCaptcha（版本 2023-03-05）。

「问到了说不通过」与「没问到」必须分开
------------------------------------
这是本模块最重要的设计点：

* 阿里云返回 F0xx（判定不通过）→ **拒绝**。这是安全判定，不能打折。
* 网络异常 / 500 / 超时（没问到）→ **放行并记日志**，标记 degraded。
  这是官方文档的容灾建议：验证服务自身故障不该把登录一起拖垮。

把这两者混为一谈，要么在阿里云抖动时把全站登录锁死，要么在攻击时放行。

默认关闭
--------
站长尚未开通验证码服务时，本功能必须完全不介入 —— 既不发外部请求，也不
拦截任何发码。开通并填好密钥后再打开开关。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

import httpx

from app.services.aliyun_sign import build_authorization

__all__ = ["CaptchaResult", "CaptchaSettings", "probe_captcha", "verify_captcha"]

logger = logging.getLogger("kbsite.captcha")

_ENDPOINT = "captcha.cn-shanghai.aliyuncs.com"
_ACTION = "VerifyIntelligentCaptcha"
_VERSION = "2023-03-05"
_TIMEOUT = 5.0


@dataclass(frozen=True, slots=True)
class CaptchaSettings:
    """Resolved captcha configuration for one verification.

    Attributes:
        enabled: whether human verification is enforced on code sending.
        scene_id: the scenario id created in the captcha console. Sent by the
            SERVER so a tampered client cannot substitute another scenario.
        access_key_id: RAM user's AccessKeyId. Never logged.
        access_key_secret: signing secret. Never logged; excluded from repr.
    """

    enabled: bool
    scene_id: str
    access_key_id: str
    access_key_secret: str

    def __repr__(self) -> str:
        """Return a log-safe representation.

        Returns:
            str: description carrying no secret material.
        """
        return (
            f"CaptchaSettings(enabled={self.enabled!r}, scene_id={self.scene_id!r}, "
            f"access_key_id={self.access_key_id!r}, access_key_secret='***')"
        )


@dataclass(frozen=True, slots=True)
class CaptchaResult:
    """Outcome of one server-side verification.

    Attributes:
        passed: whether the caller may proceed.
        verify_code: Aliyun's result code (T001 / F001 / ...), empty when the
            check was skipped or could not be reached.
        degraded: True when Aliyun could not be reached and we failed open.
            Separated from ``passed`` so monitoring can alert on a captcha
            outage even though users are unaffected.
        reason: short human-readable explanation, safe to log.
    """

    passed: bool
    verify_code: str = ""
    degraded: bool = False
    reason: str = ""


async def verify_captcha(
    cfg: CaptchaSettings, *, verify_param: str, client_ip: str | None = None
) -> CaptchaResult:
    """Ask Aliyun whether this challenge was genuinely solved.

    Args:
        cfg: resolved captcha configuration.
        verify_param: the ``captchaVerifyParam`` handed back by the client
            script. Forwarded **verbatim** -- Aliyun rejects any modification.
        client_ip: caller address, for logging only.

    Returns:
        CaptchaResult: the decision. Never raises: a captcha outage must not
        turn into a 500 on the login page.
    """
    if not cfg.enabled:
        return CaptchaResult(passed=True, reason="captcha_disabled")

    if not verify_param:
        # Do NOT skip when the parameter is absent -- that would let an attacker
        # bypass the whole mechanism simply by omitting the field.
        logger.warning("captcha param missing from ip=%s", client_ip)
        return CaptchaResult(passed=False, reason="missing_param")

    if not cfg.access_key_id or not cfg.access_key_secret:
        # Enabled but unconfigured is an operator mistake, not an attack. Fail
        # open and shout in the log, rather than locking every reader out.
        logger.error("captcha enabled but credentials are missing; failing open")
        return CaptchaResult(passed=True, degraded=True, reason="unconfigured")

    body = urlencode({"CaptchaVerifyParam": verify_param, "SceneId": cfg.scene_id}).encode("utf-8")
    headers = _signed_headers(cfg, body)

    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.post(
                f"https://{_ENDPOINT}/",
                headers=headers,
                content=body,
            )
        payload = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        # Could not reach Aliyun. Official guidance: log and allow, so a captcha
        # outage does not take login down with it.
        logger.error("captcha verify unreachable (%s); failing open", type(exc).__name__)
        return CaptchaResult(passed=True, degraded=True, reason="unreachable")

    result = payload.get("Result") or {}
    verify_code = str(result.get("VerifyCode") or "")
    # Success=false means the API call itself failed (bad credentials, service
    # not activated, arrears). That is an operator/config problem, not a risk
    # verdict about this user -- treat it as degraded rather than blocking them.
    if not payload.get("Success"):
        logger.error(
            "captcha API error code=%s message=%s; failing open",
            payload.get("Code"),
            payload.get("Message"),
        )
        return CaptchaResult(passed=True, degraded=True, reason="api_error")

    passed = bool(result.get("VerifyResult"))
    if not passed:
        logger.info("captcha rejected ip=%s code=%s", client_ip, verify_code)
    return CaptchaResult(passed=passed, verify_code=verify_code)


def _signed_headers(cfg: CaptchaSettings, body: bytes) -> dict[str, str]:
    """Build the signed header set for one captcha API call.

    Args:
        cfg: resolved captcha configuration.
        body: the exact form-encoded bytes that will be sent.

    Returns:
        dict[str, str]: headers including Authorization, ready to send.
    """
    authorization, headers = build_authorization(
        access_key_id=cfg.access_key_id,
        access_key_secret=cfg.access_key_secret,
        method="POST",
        host=_ENDPOINT,
        action=_ACTION,
        version=_VERSION,
        date=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        nonce=uuid.uuid4().hex,
        body=body,
        content_type="application/x-www-form-urlencoded",
    )
    headers["Authorization"] = authorization
    return headers


#: 探测结果码 → 给站长看的大白话。
_PROBE_MESSAGES: dict[str, str] = {
    "F002": "配置正确！密钥、签名、场景都通了（这是故意用空参数探测的预期结果）。",
    "F003": "配置正确！密钥、签名、场景都通了（这是故意用非法参数探测的预期结果）。",
    "F005": "密钥正确，但场景 ID 不对。请到验证码控制台「场景管理」核对场景 ID。",
    "F006": "密钥正确，但场景 ID 不属于这个账号。请核对场景 ID 与 AccessKey 是否同一账号。",
    "F012": "密钥正确，但场景 ID 与前端配置不一致。请核对后台填的场景 ID。",
    "Forbidden.AccountAccessDenied": "服务未开通或已欠费。请到阿里云控制台开通验证码 2.0。",
    "Forbidden.RAMUserAccessDenied": "RAM 子账号没有权限。请授予 AliyunYundunAFSFullAccess。",
    "InvalidAccessKeyId.NotFound": "AccessKey ID 不存在，请核对是否填错。",
    "SignatureDoesNotMatch": "AccessKey Secret 不正确，请重新复制粘贴。",
    "MissingParameter": "请求缺少参数，请把后台各项填完整。",
    "InvalidParameter": "参数不合法，请检查场景 ID 与地域是否匹配。",
}


async def probe_captcha(cfg: CaptchaSettings) -> dict[str, Any]:
    """Probe whether the captcha configuration is correct, without a human.

    用一个**故意非法**的验证参数去问阿里云：若走到业务判定层返回 F002/F003，
    说明签名与密钥已经通过认证 —— 配置正确。若返回 403/签名类错误，则是开通、
    权限或密钥问题，错误码翻译成大白话直接给站长。

    这让"配置对不对"从"找个读者滑一次滑块试试"变成"点一下按钮看结果"。

    Args:
        cfg: resolved captcha configuration.

    Returns:
        dict[str, Any]: ``{reachable, config_ok, code, message}``。

    Raises:
        httpx.HTTPError: 网络不通时向上抛，由调用方转成友好提示。
    """
    if not cfg.access_key_id or not cfg.access_key_secret:
        return {
            "reachable": False,
            "config_ok": False,
            "code": "no_credentials",
            "message": "还没填 AccessKey。请先填 AccessKey ID 与 Secret。",
        }

    body = urlencode({"CaptchaVerifyParam": "probe", "SceneId": cfg.scene_id}).encode("utf-8")
    headers = _signed_headers(cfg, body)
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        resp = await client.post(f"https://{_ENDPOINT}/", headers=headers, content=body)
    payload = resp.json()

    api_code = str(payload.get("Code") or "")
    result = payload.get("Result") or {}
    verify_code = str(result.get("VerifyCode") or "")

    if payload.get("Success"):
        # 走到业务判定层 = 认证已通过。F002/F003 是探测的预期结果。
        ok_codes = {"F002", "F003", "T001"}
        config_ok = verify_code in ok_codes
        message = _PROBE_MESSAGES.get(verify_code, f"服务已连通，返回码 {verify_code}。")
        return {
            "reachable": True,
            "config_ok": config_ok,
            "code": verify_code,
            "message": message,
        }

    fallback = f"阿里云返回错误：{api_code}（{payload.get('Message', '')}）"
    message = _PROBE_MESSAGES.get(api_code, fallback)
    return {"reachable": True, "config_ok": False, "code": api_code, "message": message}
