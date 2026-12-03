"""v1.2.2 stability: transient transport failures must not kill a whole build.

The live site repeatedly showed "（失败阶段：上传）平台内部处理异常": a single
reset TCP connection during the presigned PUT (or a non-httpx transport exception
escaping the catch) failed the entire job with no retry. These tests pin the fix:

* upload / url-request / download retry transient failures in place;
* credential / bad-file errors are NOT retried (pointless and wasteful);
* any transport exception classifies as retryable network, never a raw crash;
* the task's HTTP client ignores host proxy env (trust_env=False).
"""

from __future__ import annotations

import httpx
import pytest

from app.services import mineru_client


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the suite fast: retries happen, the sleep does not."""
    monkeypatch.setattr(mineru_client, "_TRANSIENT_BACKOFF", 0.0)


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_upload_retries_a_reset_then_succeeds() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("connection reset", request=request)
        return httpx.Response(200)

    async with _client(handler) as client:
        err = await mineru_client.upload_bytes(client, url="https://oss/x", data=b"pdf")
    assert err is None
    assert calls["n"] == 2  # retried exactly once, then succeeded


@pytest.mark.asyncio
async def test_upload_retries_503_then_succeeds() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503 if calls["n"] < 3 else 200)

    async with _client(handler) as client:
        err = await mineru_client.upload_bytes(client, url="https://oss/x", data=b"pdf")
    assert err is None
    assert calls["n"] == 3


@pytest.mark.asyncio
async def test_upload_gives_up_after_budget_with_retryable_error() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        raise httpx.ConnectError("down", request=request)

    async with _client(handler) as client:
        err = await mineru_client.upload_bytes(client, url="https://oss/x", data=b"pdf")
    assert err is not None
    assert err.code == "network"
    assert err.retryable is True
    assert calls["n"] == mineru_client._TRANSIENT_ATTEMPTS


@pytest.mark.asyncio
async def test_upload_403_is_not_retried() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(403)

    async with _client(handler) as client:
        err = await mineru_client.upload_bytes(client, url="https://oss/x", data=b"pdf")
    assert err is not None
    assert calls["n"] == 1  # credential-ish: retrying is pointless


@pytest.mark.asyncio
async def test_non_httpx_exception_classifies_as_network_not_crash() -> None:
    """An invalid redirect Location etc. must not escape as internal_error."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("odd transport failure")

    async with _client(handler) as client:
        err = await mineru_client.upload_bytes(client, url="https://oss/x", data=b"pdf")
    assert err is not None
    assert err.code == "network"
    assert err.retryable is True


@pytest.mark.asyncio
async def test_request_upload_urls_retries_transient() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadError("blip", request=request)
        return httpx.Response(
            200,
            json={"code": 0, "data": {"batch_id": "b1", "file_urls": ["https://oss/u"]}},
        )

    async with _client(handler) as client:
        batch, urls, err = await mineru_client.request_upload_urls(
            client, token="t", parts=[("part-1.pdf", "d1")]
        )
    assert err is None
    assert batch == "b1"
    assert urls == ["https://oss/u"]
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_request_upload_urls_token_error_not_retried() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(401, json={"code": 401, "msg": "token expired"})

    async with _client(handler) as client:
        _, _, err = await mineru_client.request_upload_urls(
            client, token="t", parts=[("part-1.pdf", "d1")]
        )
    assert err is not None
    assert err.code == "token_expired"
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_download_zip_retries_transient() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("reset", request=request)
        return httpx.Response(200, content=b"zipbytes")

    async with _client(handler) as client:
        blob, err = await mineru_client.download_zip(client, url="https://oss/z")
    assert err is None
    assert blob == b"zipbytes"
    assert calls["n"] == 2


def test_task_http_client_ignores_host_proxy_env() -> None:
    """A host HTTP(S)_PROXY must not route MinerU traffic (live-site blips)."""
    import inspect

    from app.tasks import self_build_tasks

    src = inspect.getsource(self_build_tasks)
    assert "trust_env=False" in src
