"""V3.5.0 安装包同步：接口地址换算、多源续传、截断包不上线、慢下载转后台."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.services import apk_mirror
from tests.test_solve_channel_v203 import _APK_BYTES

_REPO = apk_mirror.DEFAULT_REPO
_API = f"https://api.github.com/repos/{_REPO}/contents/Flard-2.1.1.apk"


@pytest.mark.parametrize(
    "url",
    [
        "Flard-2.1.1.apk",
        _API,
        _API + "?ref=main",
        f"https://raw.githubusercontent.com/{_REPO}/main/Flard-2.1.1.apk",
        f"https://github.com/{_REPO}/raw/main/Flard-2.1.1.apk",
        f"https://cdn.jsdelivr.net/gh/{_REPO}@main/Flard-2.1.1.apk",
    ],
)
def test_every_spelling_resolves_to_real_file_addresses(url: str) -> None:
    sources = apk_mirror._sources(url)
    assert sources[0][0] == f"https://raw.githubusercontent.com/{_REPO}/main/Flard-2.1.1.apk"
    assert (_API, {"Accept": "application/vnd.github.raw"}) in sources


def test_other_hosts_are_left_alone() -> None:
    other = "https://example.com/a.apk"
    assert apk_mirror._sources(other) == [(other, {})]


async def _get(handler: Any, part: Path) -> tuple[bool, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(record)) as client:
        return await apk_mirror._download(client, _API, part), seen


async def test_json_description_is_not_mistaken_for_the_package(tmp_path: Path) -> None:
    """线上故障原样：第一个源给 JSON 说明，换源后拿到真包."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "raw.githubusercontent.com":
            return httpx.Response(200, json={"name": "Flard-2.1.1.apk", "content": ""})
        return httpx.Response(200, content=_APK_BYTES)

    part = tmp_path / "a.part"
    ok, seen = await _get(handler, part)
    assert ok and part.read_bytes() == _APK_BYTES
    assert seen[1].headers["accept"] == "application/vnd.github.raw"


async def test_broken_download_resumes_on_the_next_source(tmp_path: Path) -> None:
    half = len(_APK_BYTES) // 2

    class _Cut(httpx.AsyncByteStream):
        async def __aiter__(self) -> Any:
            yield _APK_BYTES[:half]
            raise httpx.ReadError("cut")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "raw.githubusercontent.com":
            return httpx.Response(200, stream=_Cut())
        assert request.headers["range"] == f"bytes={half}-"
        return httpx.Response(206, content=_APK_BYTES[half:])

    part = tmp_path / "a.part"
    ok, seen = await _get(handler, part)
    assert ok and part.read_bytes() == _APK_BYTES and len(seen) == 2


async def test_truncated_package_never_passes(tmp_path: Path) -> None:
    ok, _ = await _get(lambda _: httpx.Response(200, content=_APK_BYTES[:-30]), tmp_path / "a.part")
    assert not ok


def test_lock_blocks_a_second_download_until_stale(tmp_path: Path) -> None:
    import os
    import time

    lock = tmp_path / "sync.lock"
    assert apk_mirror._acquire(lock)
    assert not apk_mirror._acquire(lock)
    old = time.time() - 3600
    os.utime(lock, (old, old))
    assert apk_mirror._acquire(lock)


async def test_slow_download_keeps_running_after_the_page_gives_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = asyncio.Event()
    starts = 0

    async def slow() -> dict[str, Any]:
        nonlocal starts
        starts += 1
        await release.wait()
        return {"update_available": True, "message": "ok"}

    monkeypatch.setattr(apk_mirror, "_sync_alone", slow)
    monkeypatch.setattr(apk_mirror, "_running", None)
    assert (await apk_mirror.sync_with_patience(0.01))["pending"] is True
    release.set()
    assert (await apk_mirror.sync_with_patience(1))["update_available"] is True
    assert starts == 1, "再点一次应加入同一次下载，而不是重新开始"
