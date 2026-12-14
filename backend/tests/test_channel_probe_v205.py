"""V2.0.5 connectivity probes: classification, leak gate, endpoints, sweep.

站主诉求：网站自动检测模型通道连通性＋后台手动检测。钉住的不变量：

1. **分类正确**：200→ok；401/403→auth；429→rate_limited（仍算可达）；
   5xx/错误体/空 choices→upstream_error；超时→timeout；连不上→unreachable；
   没 Key→no_key；没地址/模型→not_configured。探测绝不抛异常。
2. **泄漏门禁**：任何探测结果/端点响应不含 base_url、Key、上游原始报错文本。
3. **端点**：POST /admin/channels/{id}/probe 实时探测并写缓存；GET /probes 只读
   缓存；自建库 POST/GET /selfbuild/probe(s) 覆盖主通道＋池（池条目缺省地址/Key
   回退主通道，与 call_pooled_model 同规则）。
4. **自动巡检**：probe_channels 任务探两侧、只写缓存不改通道状态；beat 有条目；
   celery imports 含任务模块（含修复的 resource_tasks）。

Runs against a REAL migrated database (same paradigm as test_channel_tier).
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.cache import Cache, get_cache
from app.core.security import derive_fernet_key, encrypt_secret
from app.models.ai_channel import ModelChannel
from app.services import channel_probe, config_service
from app.services.channel_probe import probe_endpoint
from tests._migrated_db import (
    build_migrated_url,
    create_database,
    drop_database,
    migrate_blocking,
)

pytestmark = pytest.mark.asyncio

_PREFIX = "kbsite_probe_v205_"

_WIPED = (
    "audit_logs",
    "channel_usage",
    "model_channels",
    "site_config",
    "login_sessions",
    "licenses",
    "users",
)

_KEY = "sk-probe-test-0123456789abcdef"
_BASE = "https://probe.example.com/v1"


def _ok_payload() -> dict[str, Any]:
    return {"choices": [{"message": {"content": "pong"}, "finish_reason": "stop"}]}


def _transport(handler: Any) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


# ---------------------------------------------------------------------------
# 纯分类（不打真实网络）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "payload", "kind", "reachable"),
    [
        (200, _ok_payload(), "ok", True),
        (401, {"error": {"message": "bad key"}}, "auth", True),
        (403, {"error": {"message": "forbidden"}}, "auth", True),
        (429, {"error": {"message": "slow down"}}, "rate_limited", True),
        (500, {"error": {"message": "boom"}}, "upstream_error", True),
        (200, {"error": {"message": "quota exhausted"}}, "upstream_error", True),
        (200, {"choices": []}, "upstream_error", True),
    ],
)
async def test_probe_classification(
    status: int, payload: dict[str, Any], kind: str, reachable: bool
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        assert request.headers["Authorization"] == f"Bearer {_KEY}"
        return httpx.Response(status, json=payload)

    async with httpx.AsyncClient(transport=_transport(handler)) as client:
        result = await probe_endpoint(
            base_url=_BASE, api_key=_KEY, model="m", client=client
        )
    assert result["error_kind"] == kind
    assert result["ok"] is (kind == "ok")
    assert result["reachable"] is reachable
    assert isinstance(result["latency_ms"], int)
    # 泄漏门禁：上游报错原文绝不进结果。
    assert "boom" not in str(result)
    assert _KEY not in str(result)
    assert _BASE not in str(result)


async def test_probe_timeout_and_unreachable() -> None:
    async def slow_handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.2)
        return httpx.Response(200, json=_ok_payload())

    async with httpx.AsyncClient(transport=_transport(slow_handler)) as client:
        result = await probe_endpoint(
            base_url=_BASE, api_key=_KEY, model="m", timeout=0.05, client=client
        )
    assert result["error_kind"] == "timeout"
    assert result["reachable"] is False

    def broken_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns failure", request=request)

    async with httpx.AsyncClient(transport=_transport(broken_handler)) as client:
        result = await probe_endpoint(
            base_url=_BASE, api_key=_KEY, model="m", client=client
        )
    assert result["error_kind"] == "unreachable"
    assert result["reachable"] is False


async def test_probe_missing_config_never_calls_upstream() -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json=_ok_payload())

    async with httpx.AsyncClient(transport=_transport(handler)) as client:
        no_key = await probe_endpoint(base_url=_BASE, api_key="", model="m", client=client)
        no_url = await probe_endpoint(base_url="", api_key=_KEY, model="m", client=client)
        no_model = await probe_endpoint(base_url=_BASE, api_key=_KEY, model=" ", client=client)
    assert called is False
    assert no_key["error_kind"] == "no_key"
    assert no_url["error_kind"] == "not_configured"
    assert no_model["error_kind"] == "not_configured"


# ---------------------------------------------------------------------------
# 迁移库夹具（照 test_channel_tier 范式）
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated_url() -> Any:
    admin, name, url = build_migrated_url(_PREFIX)
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def engine(migrated_url: str) -> Any:
    eng = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest.fixture
async def session(engine: AsyncEngine, monkeypatch: Any) -> Any:
    import app.db.session as db_session
    from app.api.v1.ai import reset_gateway
    from app.db.base import Base

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(db_session, "get_session_factory", lambda: factory)
    reset_gateway()
    async with factory() as test_session:
        yield test_session
    reset_gateway()
    async with factory() as cleanup:
        for table in _WIPED:
            await cleanup.execute(delete(Base.metadata.tables[table]))
        await cleanup.commit()


@pytest.fixture
async def admin_client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    from app.core.deps import get_db
    from app.main import create_app
    from app.models.enums import UserRole, UserStatus
    from app.models.user import User
    from app.services.auth import create_session_pair, get_user_by_email

    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db] = _override_db
    session.add(
        User(email="probe-admin@example.com", role=UserRole.ADMIN, status=UserStatus.ACTIVE)
    )
    await session.flush()
    admin = await get_user_by_email(session, "probe-admin@example.com")
    await session.commit()
    pair = await create_session_pair(
        session, user=admin, audience="kb-site-admin", request_ip="127.0.0.1"
    )
    await session.commit()
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"Authorization": f"Bearer {pair.access_token}"},
    ) as client:
        yield client
    app.dependency_overrides.clear()


def _fernet() -> bytes:
    from app.core.config import get_settings

    return derive_fernet_key(get_settings().secret_key)


async def _channel(session: AsyncSession, *, enabled: bool = True, key: str = _KEY) -> ModelChannel:
    row = ModelChannel(
        id=uuid.uuid4(),
        name=f"probe-{uuid.uuid4().hex[:6]}",
        provider="dashscope",
        model="qwen3.8-flash",
        base_url=_BASE,
        key_encrypted=encrypt_secret(key, _fernet()) if key else "",
        upstream_max_concurrency=1,
        upstream_max_rpm=60,
        upstream_max_tpm=100000,
        weight=1,
        enabled=enabled,
    )
    session.add(row)
    await session.flush()
    return row


def _stub_probe(monkeypatch: pytest.MonkeyPatch, kind: str = "ok") -> None:
    """Replace the network call inside the service with a fixed verdict."""

    async def fake(**kwargs: Any) -> dict[str, Any]:
        return channel_probe._result(kind, 12)

    monkeypatch.setattr(channel_probe, "probe_endpoint", fake)


# ---------------------------------------------------------------------------
# 端点
# ---------------------------------------------------------------------------


async def test_manual_probe_endpoint_and_cache(
    session: AsyncSession, admin_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = await _channel(session)
    _stub_probe(monkeypatch, "ok")

    resp = await admin_client.post(f"/api/v1/admin/channels/{row.id}/probe")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["id"] == str(row.id)
    assert data["ok"] is True
    assert _BASE not in resp.text
    assert _KEY not in resp.text

    # 缓存已写：列表读缓存不再打上游。
    cached = await get_cache().get_json(Cache.key("channel_probe", str(row.id)))
    assert cached is not None and cached["ok"] is True

    resp = await admin_client.get("/api/v1/admin/channels/probes")
    assert resp.status_code == 200
    items = resp.json()["data"]["items"]
    assert any(item["channel_id"] == str(row.id) and item["ok"] for item in items)
    assert _BASE not in resp.text


async def test_manual_probe_missing_channel_404(
    session: AsyncSession, admin_client: AsyncClient
) -> None:
    resp = await admin_client.post(f"/api/v1/admin/channels/{uuid.uuid4()}/probe")
    assert resp.status_code == 404


async def test_probe_auth_failure_is_reported_not_raised(
    session: AsyncSession, admin_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = await _channel(session)
    _stub_probe(monkeypatch, "auth")
    resp = await admin_client.post(f"/api/v1/admin/channels/{row.id}/probe")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["ok"] is False
    assert data["error_kind"] == "auth"
    # 探测不改通道状态。
    await session.refresh(row)
    assert row.enabled is True


async def test_selfbuild_probe_covers_main_and_pool_with_fallback(
    session: AsyncSession, admin_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await config_service.set_config(session, "selfbuild_model", "qwen3.8-flash")
    await config_service.set_config(session, "selfbuild_base_url", _BASE)
    await config_service.set_config(session, "selfbuild_api_key", _KEY)
    await config_service.set_config(
        session,
        "selfbuild_model_pool",
        [
            {"model": "qwen3.8-flash", "weight": 2, "label": "千问A"},
            {"model": "glm-4-flash", "weight": 1, "base_url": "https://other.example.com/v1"},
        ],
    )
    await session.commit()

    seen: list[tuple[str, str, str]] = []

    async def fake(*, base_url: str, api_key: str, model: str, **kw: Any) -> dict[str, Any]:
        seen.append((base_url, api_key, model))
        return channel_probe._result("ok", 5)

    monkeypatch.setattr(channel_probe, "probe_endpoint", fake)

    resp = await admin_client.post("/api/v1/admin/channels/selfbuild/probe")
    assert resp.status_code == 200
    items = resp.json()["data"]["items"]
    assert [item["target"] for item in items] == ["main", "pool:0", "pool:1"]
    assert items[1]["label"] == "千问A"
    # 回退规则与 call_pooled_model 一致：池条目缺省地址/Key 用主通道的。
    assert seen[1] == (_BASE, _KEY, "qwen3.8-flash")
    assert seen[2][0] == "https://other.example.com/v1"
    assert seen[2][1] == _KEY
    assert _KEY not in resp.text

    resp = await admin_client.get("/api/v1/admin/channels/selfbuild/probes")
    assert resp.status_code == 200
    cached_items = resp.json()["data"]["items"]
    assert len(cached_items) == 3
    assert _BASE not in resp.text


# ---------------------------------------------------------------------------
# 自动巡检任务
# ---------------------------------------------------------------------------


async def test_sweep_probes_both_sides_and_changes_nothing(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.tasks.ai_gateway_tasks import _probe_channels_async

    row = await _channel(session)
    disabled = await _channel(session, enabled=False)
    await config_service.set_config(session, "selfbuild_base_url", _BASE)
    await config_service.set_config(session, "selfbuild_api_key", _KEY)
    await session.commit()
    _stub_probe(monkeypatch, "rate_limited")

    result = await _probe_channels_async(session)
    assert result["channels_checked"] == 1  # 停用行不探
    assert result["channels_ok"] == 0
    assert result["selfbuild_checked"] == 1  # 只有主通道，池为空
    assert result["selfbuild_ok"] == 0

    await session.refresh(row)
    await session.refresh(disabled)
    assert row.enabled is True and disabled.enabled is False
    assert row.health_score == 100  # 探测不动健康分

    cached = await get_cache().get_json(Cache.key("channel_probe", str(row.id)))
    assert cached is not None and cached["error_kind"] == "rate_limited"


async def test_sweep_survives_one_side_failure(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.tasks import ai_gateway_tasks

    async def boom(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("db hiccup")

    monkeypatch.setattr(channel_probe, "probe_model_channels", boom)
    _stub_probe(monkeypatch, "ok")
    result = await ai_gateway_tasks._probe_channels_async(session)
    assert result["channels_checked"] == 0
    assert result["selfbuild_checked"] == 1  # 另一侧照常完成


def test_registration_gate() -> None:
    """任务注册三件套：imports、beat 条目、（顺带修复的）resource_tasks。"""
    from app.tasks import beat
    from app.tasks.celery_app import app

    assert "app.tasks.ai_gateway_tasks" in app.conf.imports
    assert "app.tasks.resource_tasks" in app.conf.imports, "资源水位任务漏注册（线上每分钟报错）"
    entry = beat.beat_schedule["channel-connectivity-probe"]
    assert entry["task"] == "app.tasks.ai_gateway_tasks.probe_channels"
    assert entry["options"]["queue"] == "maintenance"
    assert "app.tasks.ai_gateway_tasks.probe_channels" in app.tasks
