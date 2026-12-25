"""v3.8.0 笔记：历史版本、回收站、全文查找、图片。"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.v1 import content, notes
from tests.test_solve_channel_v203 import _app, _auth_context, _client, _trial_user
from tests.test_solve_pool_v204 import db, migrated_url, session_factory  # noqa: F401

_PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
_URL = "/api/v1/notes"


@pytest.fixture(autouse=True)
def _files(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    from app.services.storage.local import LocalStorage

    store = LocalStorage(root=str(tmp_path))
    monkeypatch.setattr("app.services.note_extra_service.get_storage", lambda: store)
    monkeypatch.setattr("app.services.storage.get_storage", lambda: store)
    return tmp_path


async def _http(db: AsyncSession, factory: Any) -> AsyncClient:  # noqa: F811
    user = await _trial_user(db, email=f"n-{uuid.uuid4().hex[:10]}@example.com")
    await db.commit()
    app = _app(object(), factory, _auth_context(user))
    for module in (notes, content):
        app.include_router(module.router, prefix="/api/v1")
    return _client(app)


async def _new(http: AsyncClient, title: str, body: str = "") -> dict[str, Any]:
    resp = await http.post(_URL, json={"title": title, "body": body})
    assert resp.status_code == 200, resp.text
    return dict(resp.json()["data"])


async def _save(http: AsyncClient, note: dict[str, Any], body: str) -> dict[str, Any]:
    resp = await http.put(
        f"{_URL}/{note['id']}",
        json={"title": note["title"], "body": body, "base_sha256": note["body_sha256"]},
    )
    assert resp.status_code == 200, resp.text
    return dict(resp.json()["data"])


async def _data(http: AsyncClient, path: str) -> Any:
    resp = await http.get(f"{_URL}{path}")
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


async def test_restoring_a_version_keeps_what_it_replaces(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]  # noqa: F811
) -> None:
    async with await _http(db, session_factory) as http, await _http(db, session_factory) as other:
        first = await _new(http, "极限", "第一版")
        now = await _save(http, first, "第二版")
        [old] = await _data(http, f"/{now['id']}/versions")
        url = f"{_URL}/{now['id']}/versions/{old['id']}"
        assert (await http.get(url)).json()["data"]["body"] == "第一版"
        # 看着旧页面点恢复：不能盖掉别处刚保存的内容。
        stale = await http.post(f"{url}/restore", json={"base_sha256": first["body_sha256"]})
        assert stale.status_code == 409
        back = await http.post(f"{url}/restore", json={"base_sha256": now["body_sha256"]})
        assert back.json()["data"]["body"] == "第一版"
        kept = await _data(http, f"/{now['id']}/versions")
        bodies = [(await _data(http, f"/{now['id']}/versions/{v['id']}"))["body"] for v in kept]
        assert "第二版" in bodies
        for method, path in (("get", url), ("get", f"{_URL}/{now['id']}/versions")):
            assert (await getattr(other, method)(path)).status_code == 404


async def test_trash_restores_purges_and_never_touches_live_or_foreign_notes(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]  # noqa: F811
) -> None:
    async with await _http(db, session_factory) as http, await _http(db, session_factory) as other:
        live, gone, again = [await _new(http, t, "正文") for t in ("留着", "删掉", "找回")]
        for note in (gone, again):
            await http.delete(f"{_URL}/{note['id']}")
        assert {n["title"] for n in await _data(http, "/trash")} == {"删掉", "找回"}
        assert (await http.delete(f"{_URL}/trash/{live['id']}")).status_code == 404
        assert (await other.delete(f"{_URL}/trash/{gone['id']}")).status_code == 404
        assert await _data(other, "/trash") == []

        assert (await http.post(f"{_URL}/{again['id']}/restore")).status_code == 200
        assert (await http.delete(f"{_URL}/trash/{gone['id']}")).status_code == 200
        assert (await http.post(f"{_URL}/{gone['id']}/restore")).status_code == 404
        assert (await http.delete(f"{_URL}/trash")).json()["data"]["removed"] == 0
        assert {n["title"] for n in (await _data(http, ""))["notes"]} == {"留着", "找回"}


async def test_search_reads_the_whole_body(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]  # noqa: F811
) -> None:
    async with await _http(db, session_factory) as http, await _http(db, session_factory) as other:
        await _new(http, "导数", "铺垫。" * 200 + "夹逼准则 100% 在这里")
        await _new(http, "积分", "无关")
        [hit] = await _data(http, "/search?q=夹逼准则")
        assert hit["title"] == "导数" and "夹逼准则" in hit["snippet"]
        assert len(await _data(http, "/search?q=100%25")) == 1, "百分号按字面找"
        assert await _data(http, "/search?q=夹逼准则 积分") == []
        assert await _data(http, "/search?q=") == []
        assert await _data(other, "/search?q=夹逼准则") == []


async def test_pictures_are_checked_shared_and_cleaned_up(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession], _files: Any  # noqa: F811
) -> None:
    def stored() -> int:
        return sum(1 for p in _files.rglob("*") if p.is_file())

    async with await _http(db, session_factory) as http:
        async def send(data: bytes) -> Any:
            return await http.post(f"{_URL}/images", files={"file": ("x.png", data)})

        assert (await send(b"<svg onload=alert(1)>")).status_code == 400
        assert (await send(_PNG + b"0" * (5 * 1024 * 1024))).status_code == 400
        assert stored() == 0
        path = (await send(_PNG)).json()["data"]["path"]
        assert (await send(_PNG)).json()["data"]["path"] == path and stored() == 1

        body = f"![图]({path})"
        one, two = await _new(http, "甲", body), await _new(http, "乙", body)
        url = (await _data(http, f"/{one['id']}"))["images"][path]
        assert (await http.get(url)).content == _PNG
        assert (await http.get(url.replace("s=", "s=x"))).status_code == 401

        for note, left in ((one, 1), (two, 0)):
            await http.delete(f"{_URL}/{note['id']}")
            await http.delete(f"{_URL}/trash/{note['id']}")
            assert stored() == left, "还有笔记在用就留着，没人用了才删"
