"""阿里云验证码 2.0 的服务端二次校验。

为什么需要这个文件
----------------
前端弹出滑块并「通过」了，**不代表任何安全**：攻击者可以跳过前端直接打
发码接口。真正的判定必须由服务端拿着前端回传的验证参数去问阿里云。

这里要证明的是几条会在真实运营中出事的性质：

1. 开关关闭时**完全不调用阿里云**，也不拦截 —— 站长还没开通服务时，
   站点必须照常能用。这是本功能默认关闭的原因。
2. 开关打开但前端没带验证参数时**拒绝** —— 否则攻击者只要不传这个字段
   就绕过了整个人机验证。
3. 阿里云明确判定不通过（F0xx）时**拒绝**。
4. 阿里云自身故障（网络异常、500）时**放行并记日志** —— 这是官方文档的
   容灾建议：验证服务挂了不该连带把登录也挂掉。注意这与第 3 条的区别：
   「问到了，答案是不通过」和「没问到」是两回事，绝不能混为一谈。
5. 场景 ID 由服务端写入，防止前端被篡改成别的场景。
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.services.captcha_service import CaptchaSettings, verify_captcha

pytestmark = pytest.mark.asyncio

_OFF = CaptchaSettings(enabled=False, scene_id="", access_key_id="", access_key_secret="")
_ON = CaptchaSettings(
    enabled=True,
    scene_id="scene-abc",
    access_key_id="ak-id",
    access_key_secret="ak-secret",
)


def _ok_response(verify: bool, code: str) -> dict[str, Any]:
    """构造一个阿里云风格的成功响应体。

    Args:
        verify: 验证是否通过。
        code: 验证结果码，如 T001 / F001。

    Returns:
        dict: 响应 JSON。
    """
    return {
        "RequestId": "req-1",
        "Success": True,
        "Code": "Success",
        "Result": {"VerifyResult": verify, "VerifyCode": code},
    }


async def test_disabled_does_not_call_aliyun(monkeypatch: pytest.MonkeyPatch) -> None:
    """开关关闭时不发起任何外部请求，直接放行。

    会因为这个改动而失败的实现：无论开关都去调阿里云。站长没开通服务时
    每次发码都会失败。
    """
    called = False

    def _boom(*a: Any, **k: Any) -> None:
        nonlocal called
        called = True
        raise AssertionError("开关关闭时不应发起外部请求")

    monkeypatch.setattr(httpx, "AsyncClient", _boom)

    result = await verify_captcha(_OFF, verify_param="", client_ip="1.2.3.4")

    assert result.passed is True
    assert called is False


async def test_enabled_but_missing_param_is_rejected() -> None:
    """开关打开却没带验证参数，必须拒绝。

    会因为这个改动而失败的实现：参数为空就跳过校验。那等于攻击者不传这个
    字段即可绕过人机验证。
    """
    result = await verify_captcha(_ON, verify_param="", client_ip="1.2.3.4")

    assert result.passed is False


async def test_aliyun_says_no_means_no(monkeypatch: pytest.MonkeyPatch) -> None:
    """阿里云判定不通过时必须拒绝。

    会因为这个改动而失败的实现：只看 HTTP 200 就放行，不看 Result.VerifyResult。
    """

    class _FakeClient:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def post(self, *a: Any, **k: Any) -> httpx.Response:
            return httpx.Response(200, json=_ok_response(False, "F001"))

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    result = await verify_captcha(_ON, verify_param="token-xyz", client_ip="1.2.3.4")

    assert result.passed is False
    assert result.verify_code == "F001"


async def test_aliyun_says_yes_means_yes(monkeypatch: pytest.MonkeyPatch) -> None:
    """阿里云判定通过时放行。

    会因为这个改动而失败的实现：把 VerifyResult 的布尔判断写反。
    """

    class _FakeClient:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def post(self, *a: Any, **k: Any) -> httpx.Response:
            return httpx.Response(200, json=_ok_response(True, "T001"))

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    result = await verify_captcha(_ON, verify_param="token-xyz", client_ip="1.2.3.4")

    assert result.passed is True
    assert result.verify_code == "T001"


async def test_transport_failure_fails_open(monkeypatch: pytest.MonkeyPatch) -> None:
    """网络异常时放行并标注降级，而不是把登录一起拖垮。

    会因为这个改动而失败的实现：异常直接向上抛，或一律判为不通过。
    官方文档明确建议此时默认放行以保障业务可用。
    """

    class _FakeClient:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def post(self, *a: Any, **k: Any) -> httpx.Response:
            raise httpx.ConnectError("boom")

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    result = await verify_captcha(_ON, verify_param="token-xyz", client_ip="1.2.3.4")

    assert result.passed is True
    assert result.degraded is True


async def test_scene_id_is_sent_by_server(monkeypatch: pytest.MonkeyPatch) -> None:
    """场景 ID 必须由服务端写入请求体，防止前端篡改场景。

    会因为这个改动而失败的实现：只转发前端的参数，不带 SceneId。
    """
    seen: dict[str, Any] = {}

    class _FakeClient:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def post(self, url: str, **k: Any) -> httpx.Response:
            seen["url"] = url
            # 实现用 content= 发送已编码的表单字节串（签名要求 body 与摘要一致）。
            raw = k.get("content") or b""
            seen["form"] = dict(
                part.split("=", 1) for part in raw.decode("utf-8").split("&") if part
            )
            seen["headers"] = k.get("headers", {})
            return httpx.Response(200, json=_ok_response(True, "T001"))

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    await verify_captcha(_ON, verify_param="token-xyz", client_ip="1.2.3.4")

    assert seen["form"]["SceneId"] == "scene-abc"
    # 验证参数必须原样转发，不能做任何改写。
    assert seen["form"]["CaptchaVerifyParam"] == "token-xyz"
    assert "captcha.cn-shanghai.aliyuncs.com" in seen["url"]
    assert seen["headers"]["x-acs-action"] == "VerifyIntelligentCaptcha"
