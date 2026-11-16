"""后台一键自检：测试邮件与验证码连通性探测。

为什么需要这个文件
----------------
站长配完邮件/验证码后，原本唯一的验证方式是"找个读者试一次"，失败了还分不清
是配置错还是对方邮箱问题。这两个自检把排查变成一次点击。要守住的性质：

1. 探测拿到 F002/F003（故意非法参数的预期应答）必须判为**配置正确** ——
   因为能走到业务判定层就说明签名与密钥已通过认证。
2. 探测拿到 403 类错误必须判为配置错误，并给出可读原因（未开通/无权限/密钥错）。
3. 没填密钥时不发外部请求，直接提示先填密钥。
4. 测试邮件走真实发信通道但正文明确标注"测试"，不含真实验证码。
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.services.captcha_service import CaptchaSettings, probe_captcha

pytestmark = pytest.mark.asyncio

_CFG = CaptchaSettings(enabled=True, scene_id="scene-1", access_key_id="ak", access_key_secret="sk")


def _fake_client(payload: dict[str, Any], status: int = 200):
    """构造一个返回固定 JSON 的 httpx 客户端替身。

    Args:
        payload: 响应体。
        status: HTTP 状态码。

    Returns:
        type: 可替换 httpx.AsyncClient 的类。
    """

    class _FakeClient:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def post(self, *a: Any, **k: Any) -> httpx.Response:
            return httpx.Response(status, json=payload)

    return _FakeClient


async def test_probe_f002_means_config_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    """F002（参数为空）是探测的预期结果，必须判为配置正确。

    会因为这个改动而失败的实现：把一切非 T001 都当作失败。那样站长永远
    看到"配置错误"，即使一切正常。
    """
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        _fake_client(
            {
                "Success": True,
                "Code": "Success",
                "Result": {"VerifyResult": False, "VerifyCode": "F002"},
            }
        ),
    )

    out = await probe_captcha(_CFG)

    assert out["config_ok"] is True
    assert out["reachable"] is True
    assert "配置正确" in out["message"]


async def test_probe_ram_denied_is_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """RAM 无权限必须判为配置错误并说明要授什么权。

    会因为这个改动而失败的实现：只回原始错误码，站长看不懂。
    """
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        _fake_client(
            {"Success": False, "Code": "Forbidden.RAMUserAccessDenied", "Message": "no permission"},
            status=403,
        ),
    )

    out = await probe_captcha(_CFG)

    assert out["config_ok"] is False
    assert "AliyunYundunAFSFullAccess" in out["message"]


async def test_probe_without_credentials_does_not_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """没填密钥时不发外部请求。

    会因为这个改动而失败的实现：照样发请求，拿回一个签名错误让站长困惑。
    """

    def _boom(*a: Any, **k: Any) -> None:
        raise AssertionError("不应发起外部请求")

    monkeypatch.setattr(httpx, "AsyncClient", _boom)

    out = await probe_captcha(
        CaptchaSettings(enabled=True, scene_id="s", access_key_id="", access_key_secret="")
    )

    assert out["config_ok"] is False
    assert out["code"] == "no_credentials"


async def test_test_mail_uses_real_channel_but_labelled(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """测试邮件走真实通道，正文标注测试且不含真实验证码。

    会因为这个改动而失败的实现：测试模式跳过真实发送（那就验证不了链路），
    或把真实验证码当测试信发出去。
    """
    from app.services import email as email_mod

    sent: dict[str, Any] = {}

    class _CaptureBackend:
        async def send(self, to: str, subject: str, body_text: str) -> None:
            sent.update(to=to, subject=subject, body=body_text)

    monkeypatch.setattr(
        email_mod.EmailSender, "_build_backend", staticmethod(lambda cfg: _CaptureBackend())
    )

    await email_mod.send_code_with_db_settings(
        session, "owner@example.com", "123456", test_mode=True
    )

    assert sent["to"] == "owner@example.com"
    assert "测试" in sent["subject"]
    assert "123456" not in sent["body"]
