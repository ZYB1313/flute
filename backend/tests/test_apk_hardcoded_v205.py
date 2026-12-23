"""V2.0.5: the APK upstream repo is hardcoded; this site is the ONLY download.

What each test pins down:

* ``check_and_sync`` ignores the legacy ``apk_github_repo`` config value --
  the fetch always goes to the hardcoded DEFAULT_REPO raw root (the site
  owner asked for the repo to be written into the code, not editable).
* ``GET /site/apk-download`` with no local mirror triggers ONE on-demand
  force fetch (even when the scheduled-mirror switch is off: the user
  explicitly clicked download) and then serves the bytes.
* When that fetch fails the endpoint answers 404 with a "稍后重试" message
  that never points the user back to GitHub.

Runs against a REAL migrated database; fixtures/helpers reused verbatim from
test_solve_channel_v203 (same paradigm).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

import app.models  # noqa: F401 - registers every mapper on Base.metadata
from app.services import apk_mirror, config_service
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_solve_channel_v203 import (
    _APK_BYTES,
    _WIPED_TABLES,
    _client,
    _public_app,
    _stub_httpx,
    _stub_storage,
)

_PREFIX = "kbsite_apk_hard_v205"


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    admin, name, url = build_migrated_url(_PREFIX)
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def session_factory(migrated_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine: AsyncEngine = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        yield async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture
async def db(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    from app.db.base import Base

    async with session_factory() as session:
        yield session
    async with session_factory() as cleanup:
        for name in _WIPED_TABLES:
            await cleanup.execute(delete(Base.metadata.tables[name]))
        await cleanup.commit()


@pytest.fixture(autouse=True)
def _bind_factory(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.db.session as db_session

    monkeypatch.setattr(db_session, "_session_factory", session_factory)


@pytest.mark.asyncio
async def test_sync_ignores_legacy_repo_config(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """后台旧配置写了别的仓库也不生效：抓取恒走写死的 DEFAULT_REPO。"""
    _stub_storage(monkeypatch, tmp_path)
    await config_service.set_many(db, {"apk_github_repo": "evil/other-repo"})
    await db.commit()
    urls: list[str] = []

    class _RecordingClient:
        async def __aenter__(self) -> _RecordingClient:
            return self

        async def __aexit__(self, *exc: Any) -> None:
            return None

        async def get(self, url: str, **_: Any) -> Any:
            urls.append(url)
            raise RuntimeError("stop after recording the version URL")

    monkeypatch.setattr(
        apk_mirror, "httpx", SimpleNamespace(AsyncClient=lambda **kw: _RecordingClient())
    )
    result = await apk_mirror.check_and_sync(db)
    assert result["update_available"] is False  # 网络桩故意失败，只看 URL
    assert urls, "必须发起过版本探测"
    assert urls[0].startswith(f"https://raw.githubusercontent.com/{apk_mirror.DEFAULT_REPO}/main/")
    assert all(apk_mirror.DEFAULT_REPO in url for url in urls)
    assert all("evil/other-repo" not in url for url in urls)


@pytest.mark.asyncio
async def test_download_triggers_on_demand_mirror_even_when_switch_off(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """本地无镜像＋巡检开关关：用户点下载仍强制抓一次并立即服务。"""
    directory = _stub_storage(monkeypatch, tmp_path)
    await config_service.set_many(db, {"apk_mirror_enabled": False})
    await db.commit()
    _stub_httpx(
        monkeypatch,
        version_payload={"versionName": "2.0.5", "apkUrl": "bubei-wenke-2.0.5.apk"},
    )
    async with _client(_public_app(session_factory)) as client:
        resp = await client.get("/api/v1/site/apk-download")
    assert resp.status_code == 200, resp.text
    assert resp.content == _APK_BYTES
    assert (directory / "bubei-wenke-2.0.5.apk").is_file()
    assert await config_service.get_config(db, "apk_current_version") == "2.0.5"


@pytest.mark.asyncio
async def test_download_failure_message_never_points_to_github(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _stub_storage(monkeypatch, tmp_path)
    _stub_httpx(
        monkeypatch,
        version_payload={"versionName": "2.0.5", "apkUrl": "x.apk"},
        network_error=True,
    )
    async with _client(_public_app(session_factory)) as client:
        resp = await client.get("/api/v1/site/apk-download")
    assert resp.status_code == 404
    body = resp.text
    assert "GitHub" not in body and "github" not in body
    assert "稍后重试" in body
