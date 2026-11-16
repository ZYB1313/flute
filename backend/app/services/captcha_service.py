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
from urllib.parse import urlencode

import httpx

from app.services.aliyun_sign import build_authorization

__all__ = ["CaptchaResult", "CaptchaSettings", "verify_captcha"]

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
