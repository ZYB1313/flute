"""V3.5.0 手写识别：签名、图片校验、限流重试、错误不外泄。全部不联网。"""

from __future__ import annotations

import base64
import io
from typing import Any

import httpx
import pytest
from PIL import Image

from app.core.config import Settings
from app.core.errors import BadRequest, ServiceUnavailable, TooManyRequests
from app.services.solve import ink


def _png(size: tuple[int, int] = (40, 20)) -> bytes:
    buffer = io.BytesIO()
    Image.new("L", size, 255).save(buffer, "PNG")
    return buffer.getvalue()


def _settings(**extra: Any) -> Settings:
    return Settings(simpletex_app_id="id", simpletex_app_secret="top-secret", **extra)


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Replace the network with scripted ``(status, json)`` replies."""
    state: dict[str, Any] = {"replies": [], "requests": []}

    def handler(request: httpx.Request) -> httpx.Response:
        state["requests"].append(request)
        reply = state["replies"].pop(0)
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(reply[0], json=reply[1])

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def no_slot(*_: Any) -> bool:
        return False

    monkeypatch.setattr(ink, "_client", lambda: client)
    monkeypatch.setattr(ink, "acquire_slot", no_slot)
    monkeypatch.setattr(ink, "_RETRY_DELAYS", (0.0, 0.0))
    return state


def test_signature_matches_the_providers_algorithm() -> None:
    headers = ink.sign_headers("A", "S", now=1675550577, nonce="mSkYSY28N4WkvidB")
    # md5("app-id=A&random-str=mSkYSY28N4WkvidB&timestamp=1675550577&secret=S")
    assert headers["sign"] == "1fb399b1f9154acadf46a2ef113e275f"
    assert "S" not in headers.values()


async def test_success_and_confidence(server: Any) -> None:
    server["replies"] = [(200, {"status": True, "res": {"latex": "$x^{2}$", "conf": 0.5}})]
    out = await ink.recognize_ink(_png(), _settings())
    assert (out.latex, out.doubtful) == ("x^{2}", True)
    assert b"top-secret" not in server["requests"][0].content
    assert "top-secret" not in str(server["requests"][0].headers)


async def test_empty_and_unsafe_results_are_blank(server: Any) -> None:
    for latex in ("[EMPTY]", r"\href{javascript:1}{x}"):
        server["replies"] = [(200, {"status": True, "res": {"latex": latex, "conf": 0.9}})]
        assert (await ink.recognize_ink(_png(), _settings())).latex == ""


async def test_throttling_retries_then_gives_up(server: Any) -> None:
    fine = (200, {"status": True, "res": {"latex": "x", "conf": 1}})
    server["replies"] = [(429, {}), (429, {}), fine]
    assert (await ink.recognize_ink(_png(), _settings())).latex == "x"
    server["replies"] = [(429, {})] * 3
    with pytest.raises(TooManyRequests):
        await ink.recognize_ink(_png(), _settings())


@pytest.mark.parametrize(
    "reply", [(402, {}), (401, {}), (200, {"status": False}), httpx.ConnectError("x")]
)
async def test_provider_failures_never_leak_details(server: Any, reply: Any) -> None:
    server["replies"] = [reply]
    with pytest.raises(ServiceUnavailable) as err:
        await ink.recognize_ink(_png(), _settings())
    assert "SimpleTex" not in str(err.value) and "余额" not in str(err.value)


async def test_unconfigured_is_reported() -> None:
    with pytest.raises(ServiceUnavailable):
        await ink.recognize_ink(_png(), Settings(simpletex_app_id="", simpletex_app_secret=""))


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        (r"\mathbf{a}_1+\mathbf{a}_2", "a_1+a_2"),
        (r"\mathcal{H}_2\mathcal{SO}_4", "H_2SO_4"),
        (r"\mathbf{y=\frac{1}{x}}", r"y=\frac{1}{x}"),
        (r"\mathrm{e}^{-\mathbf{X}^2}", "e^{-x^2}"),
        ("f'(X)=6X-6", "f'(x)=6x-6"),
        ("P(X=1)", "P(X=1)"),
        ("X=x+1", "X=x+1"),
        (r"\mathrm{d}x", r"\mathrm{d}x"),
    ],
)
def test_pen_strokes_have_no_typeface(raw: str, want: str) -> None:
    assert ink.tidy_style(raw) == want


def test_only_reasonable_pngs_are_accepted() -> None:
    good = base64.b64encode(_png()).decode()
    assert ink.decode_ink(f"data:image/png;base64,{good}") == _png()
    huge = base64.b64encode(_png((5000, 10))).decode()
    for bad in ("not base64!", base64.b64encode(b"GIF89a" * 9).decode(), huge):
        with pytest.raises(BadRequest):
            ink.decode_ink(bad)
