"""虎皮椒凭据一键自检：不创建订单，只问一句"签名对不对"。

为什么需要这个文件
----------------
站长在后台填完 appid/appsecret 后，原本唯一的验证方式是真下一单 —— 要扫码、
要花钱、失败了还分不清是凭据错还是网络问题。自检用一个**不存在的订单号**去查单：
能走到业务层（哪怕是"没有这个订单"）就说明签名与凭据已通过网关认证。

要守住的性质：
1. 查单返回空数据（订单不存在）= **凭据正确**。
2. 网关回签名类错误 = 凭据错误，且翻译成大白话。
3. 连不上网关 = 网络问题，与凭据错误分开。
4. 没填凭据时不发请求，直接提示先填。
"""

from __future__ import annotations

import httpx
import pytest

from app.services.hupijiao_service import HupijiaoClient, HupijiaoError

pytestmark = pytest.mark.asyncio


def _mock(handler):
    """Wrap a handler as an httpx transport.

    Args:
        handler: request -> response callable.

    Returns:
        httpx.MockTransport: usable as the client's transport.
    """
    return httpx.MockTransport(handler)


def _client(handler) -> HupijiaoClient:
    """Build a client whose traffic goes to the mock transport.

    Args:
        handler: request -> response callable.

    Returns:
        HupijiaoClient: ready to call.
    """
    return HupijiaoClient(
        appid="demo-appid",
        appsecret="demo-secret",
        gateway="https://gw.test/pay/do.html",
        query_gateway="https://gw.test/pay/query.html",
        transport=_mock(handler),
    )


async def test_empty_order_data_means_credentials_ok() -> None:
    """查单返回空数据（订单不存在）必须判为凭据正确。

    会因为这个改动而失败的实现：把"没查到订单"当成失败。那样站长永远看到
    报错，即使凭据完全正确。
    """

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"errcode": 0, "errmsg": "success", "data": {}})

    out = await _client(handler).probe_credentials()

    assert out["config_ok"] is True
    assert out["code"] == "ok"


async def test_sign_error_is_translated() -> None:
    """网关回签名错误必须判为凭据错误，并说清要改哪一项。

    会因为这个改动而失败的实现：只回原始 errmsg（如"sign error"），站长看不懂。
    """

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"errcode": 40102, "errmsg": "签名错误", "data": None}
        )

    out = await _client(handler).probe_credentials()

    assert out["config_ok"] is False
    assert out["code"] == "sign"
    assert "密钥" in out["message"]


async def test_appid_error_is_translated() -> None:
    """网关回 appid 类错误时，提示要核对应用 ID。

    会因为这个改动而失败的实现：把 appid 错也归到签名错，站长改错地方。
    """

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"errcode": 40101, "errmsg": "appid不存在", "data": None}
        )

    out = await _client(handler).probe_credentials()

    assert out["config_ok"] is False
    assert out["code"] == "appid"
    assert "appid" in out["message"].lower()


async def test_unreachable_gateway_is_separate_from_bad_credentials() -> None:
    """连不上网关必须单独归类，不能和凭据错误混在一起。

    会因为这个改动而失败的实现：把 HupijiaoError 一律当凭据错误，站长去改
    本来正确的密钥。
    """

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    out = await _client(handler).probe_credentials()

    assert out["config_ok"] is False
    assert out["code"] == "network"


async def test_missing_credentials_does_not_call_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """没填凭据时不发外部请求。

    会因为这个改动而失败的实现：照样发请求，拿回一个签名错误让站长困惑。
    """
    client = HupijiaoClient(
        appid="",
        appsecret="",
        gateway="https://gw.test/pay/do.html",
        query_gateway="https://gw.test/pay/query.html",
    )

    async def _boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("不应发起外部请求")

    monkeypatch.setattr(client, "query_order", _boom)

    out = await client.probe_credentials()

    assert out["config_ok"] is False
    assert out["code"] == "no_credentials"
    # 无凭据路径不应抛异常。
    assert isinstance(out["message"], str) and out["message"]


async def test_probe_never_creates_an_order() -> None:
    """自检全程只调查单接口，绝不下单。

    会因为这个改动而失败的实现：复用 create_order 做探测 —— 那会真扣钱。
    """
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(str(request.url.path))
        return httpx.Response(200, json={"errcode": 0, "errmsg": "success", "data": {}})

    await _client(handler).probe_credentials()

    assert seen_paths == ["/pay/query.html"]


async def test_hupijiao_error_carries_gateway_errmsg() -> None:
    """网关业务错误必须把 errmsg 带出来，供上层翻译。

    会因为这个改动而失败的实现：异常只有一句笼统文案，探针无从分类。
    """

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"errcode": 40102, "errmsg": "签名错误", "data": None}
        )

    with pytest.raises(HupijiaoError) as excinfo:
        await _client(handler).query_order(out_trade_no="whatever")

    assert getattr(excinfo.value, "gateway_errmsg", None) == "签名错误"
