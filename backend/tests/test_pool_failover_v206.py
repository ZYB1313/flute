"""V2.0.6 需求⑧⑩⑪：池内即时故障转移、MinerU 令牌健康探测与恢复。

钉住的不变量：

1. **自建库池**：瞬态失败立即换下一个健康条目（≤3 个不同条目），故障条目
   冷却；非瞬态（截断/契约）不重试；试尽回退主通道一次。exclude 与权重
   交互正确；探测证明恢复 → clear_pool_cooldown 立即解除冷却。
2. **陪写池**：_pooled_call 调用内换条目（preferred_models 依次切换），
   全败才走默认网关回退（-fb）；pick 的 exclude/冷却清除正确。
3. **MinerU 分片**：瞬态失败立即换令牌重跑整片（≤3 次尝试），不再干等
   3 秒；exclude 保证不撞回同一把钥匙；计费口径不变（成功才 commit）。
   非瞬态/无令牌不重试。
4. **MinerU 探测**：零配额 GET 不存在 batch；分类正确（200/404→ok、
   401/403→auth、429→rate_limited、5xx→upstream_error、超时/连不上）；
   探测证明恢复 → 清冷却与最近错误，但不动成功/失败计数。
5. **泄漏门禁**：探测结果与管理端响应绝不含令牌明文/密文、base_url、Key、
   上游原始报错文本。
6. **管理端点**：POST /self-build/probe-tokens、GET /self-build/token-probes、
   POST /solve/pool-probe、GET /solve/pool-probes 形状与守卫。
7. **自动巡检**：四侧汇总字段齐全，单侧失败不连累其余。

迁移库夹具照 test_channel_probe_v205 范式；纯函数用例不打真实网络。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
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

import app.models  # noqa: F401 - registers every mapper on Base.metadata
from app.core.security import derive_fernet_key, encrypt_secret
from app.models.enums import UserRole, UserStatus
from app.models.self_build import MinerUToken
from app.models.user import User
from app.services import channel_probe, config_service, mineru_client, self_build_service
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.parse_quota_service import pick_token, record_token_result
from app.services.solve import ai_problem, pool
from app.tasks import ai_gateway_tasks, self_build_tasks
from tests._migrated_db import (
    build_migrated_url,
    create_database,
    drop_database,
    migrate_blocking,
)

pytestmark = pytest.mark.asyncio

_PREFIX = "kbsite_failover_v206_"

_WIPED = (
    "audit_logs",
    "site_config",
    "mineru_tokens",
    "login_sessions",
    "licenses",
    "users",
)

_TOKEN = "mineru-probe-token-0123456789abcdef"
_POOL_KEY = "sk-pool-a-0123456789abcdef"
_POOL_BASE = "https://pool-a.example.com/v1"


def _fernet() -> bytes:
    from app.core.config import get_settings

    return derive_fernet_key(get_settings().secret_key)


def _config(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "model": "qwen3.8-flash",
        "base_url": "https://dashscope.example/compatible-mode/v1",
        "api_key": "sk-test",
    }
    base.update(overrides)
    return base


class _NoRedis:
    """client=None → 闸门 fail-open，纯函数用例不依赖真实 Redis。"""

    client = None


class _MemCache:
    """内存版探测缓存：set_json/get_json，供管理端读缓存用例。"""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    async def set_json(self, key: str, value: Any, ttl: int | None = None) -> None:
        self.data[key] = value

    async def get_json(self, key: str) -> Any:
        return self.data.get(key)


@pytest.fixture(autouse=True)
def _isolated_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """两套池的进程内状态逐用例隔离；闸门默认 fail-open。"""
    monkeypatch.setattr(self_build_service, "_POOL_STATE", {}, raising=False)
    monkeypatch.setattr(
        self_build_service, "get_cache", lambda: _NoRedis(), raising=False
    )
    pool._POOL_STATE.clear()
    monkeypatch.setattr(pool, "get_cache", lambda: _NoRedis(), raising=False)


# ---------------------------------------------------------------------------
# 迁移库夹具（照 test_channel_probe_v205 范式）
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
    from app.services.auth import create_session_pair, get_user_by_email

    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db] = _override_db
    session.add(
        User(email="failover-admin@example.com", role=UserRole.ADMIN, status=UserStatus.ACTIVE)
    )
    await session.flush()
    admin = await get_user_by_email(session, "failover-admin@example.com")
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


async def _token_row(
    session: AsyncSession,
    name: str,
    *,
    plaintext: str = _TOKEN,
    cooldown: datetime | None = None,
    enabled: bool = True,
    success: int = 0,
    fail: int = 0,
) -> MinerUToken:
    row = MinerUToken(
        name=f"{name}-{uuid.uuid4().hex[:6]}",
        token_encrypted=encrypt_secret(plaintext, _fernet()) if plaintext else "",
        cooldown_until=cooldown,
        enabled=enabled,
        success_count=success,
        fail_count=fail,
        last_error="network" if cooldown is not None else "",
    )
    session.add(row)
    await session.flush()
    return row


# ---------------------------------------------------------------------------
# 1. 自建库池：调用内有界故障转移（需求⑧）
# ---------------------------------------------------------------------------


async def test_selfbuild_failover_hands_to_next_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    async def fake_call(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        model = str(kwargs["model"])
        seen.append(model)
        if model == "m1":
            return "", 0, mineru_client.PARSE_ERRORS["network"]
        return "健康回复", 5, None

    monkeypatch.setattr(self_build_service, "call_build_model", fake_call)
    cfg = _config(pool=[{"model": "m1"}, {"model": "m2"}], max_concurrency=2)
    async with httpx.AsyncClient() as client:
        text, tokens, err = await self_build_service.call_pooled_model(
            client, config=cfg, messages=[]
        )
    assert err is None and text == "健康回复" and tokens == 5
    assert seen == ["m1", "m2"], "瞬态失败应立即换下一个条目，而不是整片失败"
    state = self_build_service._POOL_STATE["m1"]
    assert state["cooldown_until"] > time.monotonic(), "故障条目应进入冷却"
    assert state["inflight"] == 0
    assert self_build_service._POOL_STATE["m2"]["cooldown_until"] == 0.0
    assert self_build_service._POOL_STATE["m2"]["inflight"] == 0


async def test_selfbuild_non_transient_does_not_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    async def fake_call(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        seen.append(str(kwargs["model"]))
        return "", 0, mineru_client.PARSE_ERRORS["output_truncated"]

    monkeypatch.setattr(self_build_service, "call_build_model", fake_call)
    cfg = _config(pool=[{"model": "m1"}, {"model": "m2"}])
    async with httpx.AsyncClient() as client:
        _text, _tokens, err = await self_build_service.call_pooled_model(
            client, config=cfg, messages=[]
        )
    assert err is not None and err.code == "output_truncated"
    assert seen == ["m1"], "截断/契约类确定性失败换条目重试只会白烧配额"
    assert self_build_service._POOL_STATE["m1"]["cooldown_until"] == 0.0


async def test_selfbuild_failover_bounded_then_main(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    async def fake_call(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        seen.append(str(kwargs["model"]))
        return "", 0, mineru_client.PARSE_ERRORS["rate_limited"]

    monkeypatch.setattr(self_build_service, "call_build_model", fake_call)
    cfg = _config(pool=[{"model": "m1"}, {"model": "m2"}, {"model": "m3"}])
    async with httpx.AsyncClient() as client:
        _text, _tokens, err = await self_build_service.call_pooled_model(
            client, config=cfg, messages=[]
        )
    assert err is not None and err.code == "rate_limited"
    assert seen == ["m1", "m2", "m3", "qwen3.8-flash"], "最多试 3 个条目，再回退主通道一次"
    for label in ("m1", "m2", "m3"):
        state = self_build_service._POOL_STATE[label]
        assert state["cooldown_until"] > time.monotonic()
        assert state["inflight"] == 0


async def test_selfbuild_exclude_interacts_with_weight(monkeypatch: pytest.MonkeyPatch) -> None:
    # 需求⑪：权重已存在（inflight/weight 排序）；exclude 必须压过权重偏好。
    monkeypatch.setattr(
        self_build_service,
        "_POOL_STATE",
        {"m1": {"inflight": 2, "cooldown_until": 0.0}},
        raising=False,
    )
    entries = [{"model": "m1", "weight": 4}, {"model": "m2", "weight": 1}]
    picked = self_build_service.pick_pool_model(entries)
    assert picked is not None and picked["model"] == "m2", "0/1 比 2/4 更空闲"
    picked = self_build_service.pick_pool_model(entries, exclude={"m2"})
    assert picked is not None and picked["model"] == "m1", "已试条目即使更闲也要跳过"
    assert self_build_service.pick_pool_model(entries, exclude={"m1", "m2"}) is None


async def test_selfbuild_clear_pool_cooldown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        self_build_service,
        "_POOL_STATE",
        {"m1": {"inflight": 2, "cooldown_until": time.monotonic() + 30.0}},
        raising=False,
    )
    entries = [{"model": "m1"}]
    assert self_build_service.pick_pool_model(entries) is None
    self_build_service.clear_pool_cooldown("m1")
    picked = self_build_service.pick_pool_model(entries)
    assert picked is not None and picked["model"] == "m1"
    assert self_build_service._POOL_STATE["m1"]["inflight"] == 2, "清冷却不动在途计数"
    self_build_service.clear_pool_cooldown("不存在的条目")  # 不抛


# ---------------------------------------------------------------------------
# 2. 陪写池：调用内换条目（需求⑧）
# ---------------------------------------------------------------------------


class _FailoverGateway:
    """按 preferred_models 分支：指定模型失败，其余回健康文本。"""

    def __init__(self, fail_models: set[str]) -> None:
        self.fail_models = fail_models
        self.prefs: list[tuple[str, ...] | None] = []
        self.request_ids: list[str | None] = []

    async def stream(
        self,
        *,
        mode: Any,
        messages: Any,
        request_id: str | None = None,
        enable_thinking: bool | None = None,
        preferred_channel_id: str | None = None,
        preferred_models: tuple[str, ...] | None = None,
    ) -> AsyncIterator[GatewayEvent]:
        self.prefs.append(preferred_models)
        self.request_ids.append(request_id)
        model = preferred_models[0] if preferred_models else None
        if model is not None and model in self.fail_models:
            yield GatewayEvent(GatewayEventKind.ERROR, text="上游中断")
            return
        payload = "健康回复"
        for i in range(0, len(payload), 2):
            yield GatewayEvent(GatewayEventKind.DELTA, text=payload[i : i + 2])
        yield GatewayEvent(GatewayEventKind.DONE)


async def _seed_solve_pool(session: AsyncSession, models: list[str]) -> None:
    await config_service.set_config(
        session, "solve_model_pool", [{"model": m, "weight": 1} for m in models]
    )
    await session.commit()


async def test_solve_pooled_call_fails_over_to_next_entry(session: AsyncSession) -> None:
    await _seed_solve_pool(session, ["m-a", "m-b"])
    gateway = _FailoverGateway({"m-a"})
    raw, failed = await ai_problem._pooled_call(
        session,
        gateway,
        messages=[
            {"role": "system", "content": "出题助教"},
            {"role": "user", "content": "命制一道题"},
        ],
        request_id="t-failover",
    )
    assert failed is False and raw == "健康回复"
    assert gateway.prefs == [("m-a",), ("m-b",)], "失败条目应立即换下一个，而不是直接回退"
    assert gateway.request_ids == ["t-failover-p0", "t-failover-p1"]
    assert pool._POOL_STATE["m-a"]["cooldown_until"] > time.monotonic()
    assert pool._POOL_STATE["m-a"]["inflight"] == 0
    assert pool._POOL_STATE["m-b"]["inflight"] == 0


async def test_solve_pooled_call_all_fail_falls_back_to_gateway(session: AsyncSession) -> None:
    await _seed_solve_pool(session, ["m-a", "m-b"])
    gateway = _FailoverGateway({"m-a", "m-b"})
    raw, failed = await ai_problem._pooled_call(
        session,
        gateway,
        messages=[{"role": "system", "content": "出题助教"}],
        request_id="t-allfail",
    )
    assert failed is False and raw == "健康回复", "池全败仍要走默认网关回退，学生请求不中断"
    assert gateway.prefs == [("m-a",), ("m-b",), None]
    assert gateway.request_ids[-1] == "t-allfail-fb"
    for label in ("m-a", "m-b"):
        assert pool._POOL_STATE[label]["cooldown_until"] > time.monotonic()


async def test_solve_pick_exclude_and_clear_cooldown() -> None:
    entries = [{"model": "a", "weight": 1}, {"model": "b", "weight": 4}]
    pool.bump_inflight("b", 2)  # b: 2/4=0.5，a: 0/1=0 → a 更闲
    picked = pool.pick_solve_entry(entries)
    assert picked is not None and picked["model"] == "a"
    picked = pool.pick_solve_entry(entries, exclude={"a"})
    assert picked is not None and picked["model"] == "b"
    pool.mark_cooldown("b")
    assert pool.pick_solve_entry(entries, exclude={"a"}) is None
    pool.clear_cooldown("b")
    picked = pool.pick_solve_entry(entries, exclude={"a"})
    assert picked is not None and picked["model"] == "b"
    assert pool._POOL_STATE["b"]["inflight"] == 2, "清冷却不动在途计数"
    pool.bump_inflight("b", -2)


# ---------------------------------------------------------------------------
# 3. MinerU 分片：即时换令牌（需求⑩），计费口径不变
# ---------------------------------------------------------------------------


class _FakeDb:
    async def commit(self) -> None:
        return None

    async def flush(self) -> None:
        return None


def _part_env(monkeypatch: pytest.MonkeyPatch, tokens: list[uuid.UUID]) -> dict[str, Any]:
    """把分片链路的上游/计费全部换成记录型替身；返回记录容器。"""
    rec: dict[str, Any] = {
        "picks": [],
        "results": [],
        "reserves": [],
        "commits": [],
        "sleeps": [],
        "uploads": [],
    }
    plaintexts = {tid: f"tok-{i + 1}" for i, tid in enumerate(tokens)}

    async def fake_pick(session_: Any, *, exclude: set[uuid.UUID] | None = None) -> Any:
        rec["picks"].append(set(exclude) if exclude else None)
        for tid in tokens:
            if exclude and tid in exclude:
                continue
            return SimpleNamespace(token_id=tid, name=f"t-{tid.hex[:4]}")
        return None

    async def fake_plaintext(session_: Any, token_id: uuid.UUID) -> str:
        return plaintexts.get(token_id, "")

    async def fake_record(session_: Any, *, token_id: uuid.UUID, ok: bool, error: str = "") -> None:
        rec["results"].append((token_id, ok, error))

    async def fake_reserve(session_: Any, *, token_id: uuid.UUID, pages: int) -> None:
        rec["reserves"].append((token_id, pages))

    async def fake_commit(
        session_: Any, *, user_id: Any, pages: int, ref_key: str | None = None
    ) -> None:
        rec["commits"].append((pages, ref_key))

    async def fake_upload(client: Any, *, url: str, data: bytes) -> Any:
        rec["uploads"].append(url)
        return None

    async def fake_poll(client: Any, **kwargs: Any) -> list[mineru_client.PartResult]:
        return [mineru_client.PartResult(0, True, zip_url="https://zip.example/z")]

    async def fake_download(client: Any, *, url: str) -> tuple[bytes, Any]:
        return b"zip-bytes", None

    async def fake_stage(*args: Any, **kwargs: Any) -> None:
        return None

    async def fake_cancelled(*args: Any, **kwargs: Any) -> bool:
        return False

    async def fake_sleep(delay: float) -> None:
        rec["sleeps"].append(delay)

    monkeypatch.setattr(self_build_tasks, "pick_token", fake_pick)
    monkeypatch.setattr(self_build_tasks, "record_token_result", fake_record)
    monkeypatch.setattr(self_build_tasks, "reserve_token_pages", fake_reserve)
    monkeypatch.setattr(self_build_tasks, "commit_pages", fake_commit)
    monkeypatch.setattr(self_build_tasks, "_set_stage", fake_stage)
    monkeypatch.setattr(self_build_tasks, "_is_cancelled", fake_cancelled)
    monkeypatch.setattr(self_build_tasks.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(self_build_service, "token_plaintext", fake_plaintext)
    monkeypatch.setattr(mineru_client, "upload_bytes", fake_upload)
    monkeypatch.setattr(mineru_client, "poll_batch", fake_poll)
    monkeypatch.setattr(mineru_client, "download_zip", fake_download)
    return rec


def _part_fixtures() -> tuple[Any, list[Any], list[dict[str, Any]]]:
    job = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        charged_pages=0,
        stage="parsing",
        progress=0,
        report_json={},
        page_count=2,
    )
    parts = [self_build_service.PdfPart(index=0, data=b"%PDF-fake", first_page=1, last_page=2)]
    state = [{"index": 0, "first_page": 1, "last_page": 2, "pages": 2, "done": False, "zip": ""}]
    return job, parts, state


async def test_mineru_part_switches_token_immediately(monkeypatch: pytest.MonkeyPatch) -> None:
    t1, t2 = uuid.uuid4(), uuid.uuid4()
    rec = _part_env(monkeypatch, [t1, t2])

    async def fake_urls(
        client: Any, *, token: str, parts: Any, **kwargs: Any
    ) -> tuple[str, list[str], Any]:
        if token == "tok-1":
            return "", [], mineru_client.PARSE_ERRORS["network"]
        return "b1", ["https://up.example/u"], None

    monkeypatch.setattr(mineru_client, "request_upload_urls", fake_urls)
    job, parts, state = _part_fixtures()
    zips, err = await self_build_tasks._parse_parts_for_file(
        _FakeDb(), job, parts, None, state=state, ref_prefix="job:test"
    )
    assert err is None and zips == [b"zip-bytes"]
    assert rec["picks"] == [None, {t1}], "重试必须排除刚失败的令牌，立即换钥匙"
    assert rec["results"] == [(t1, False, "network"), (t2, True, "")]
    assert rec["commits"] == [(2, "job:test:r0:part:0")], "计费口径不变：成功才计一次"
    assert rec["reserves"] == [(t2, 2)], "失败在提交前，不占令牌日额度"
    assert 3.0 not in rec["sleeps"], "不再干等 3 秒"
    assert state[0]["done"] is True and state[0]["token_id"] == str(t2)
    assert job.charged_pages == 2


async def test_mineru_part_retry_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    t1, t2, t3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    rec = _part_env(monkeypatch, [t1, t2, t3])

    async def fake_urls(client: Any, **kwargs: Any) -> tuple[str, list[str], Any]:
        return "", [], mineru_client.PARSE_ERRORS["network"]

    monkeypatch.setattr(mineru_client, "request_upload_urls", fake_urls)
    job, parts, state = _part_fixtures()
    zips, err = await self_build_tasks._parse_parts_for_file(
        _FakeDb(), job, parts, None, state=state, ref_prefix="job:test"
    )
    assert err is not None and err.code == "network"
    assert zips == [b""]
    assert rec["picks"] == [None, {t1}, {t1, t2}], "最多试 3 把钥匙，有界不无限烧"
    assert len(rec["results"]) == 3 and all(not ok for _tid, ok, _e in rec["results"])
    assert rec["commits"] == [], "失败不计费"
    assert 3.0 not in rec["sleeps"]


async def test_mineru_part_non_transient_no_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    t1, t2 = uuid.uuid4(), uuid.uuid4()
    rec = _part_env(monkeypatch, [t1, t2])

    async def fake_urls(client: Any, **kwargs: Any) -> tuple[str, list[str], Any]:
        return "", [], mineru_client.PARSE_ERRORS["bad_file"]

    monkeypatch.setattr(mineru_client, "request_upload_urls", fake_urls)
    job, parts, state = _part_fixtures()
    _zips, err = await self_build_tasks._parse_parts_for_file(
        _FakeDb(), job, parts, None, state=state, ref_prefix="job:test"
    )
    assert err is not None and err.code == "bad_file"
    assert len(rec["picks"]) == 1, "坏文件换令牌也无意义，不重试"


async def test_mineru_part_no_token_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = _part_env(monkeypatch, [])
    job, parts, state = _part_fixtures()
    _zips, err = await self_build_tasks._parse_parts_for_file(
        _FakeDb(), job, parts, None, state=state, ref_prefix="job:test"
    )
    assert err is not None and err.code == "no_token"
    assert rec["picks"] == [None]
    assert rec["commits"] == []


# ---------------------------------------------------------------------------
# 4. pick_token 排除（需求⑩）
# ---------------------------------------------------------------------------


async def test_pick_token_exclude_and_cooldown(session: AsyncSession) -> None:
    a = await _token_row(session, "a-token")
    b = await _token_row(session, "b-token")
    first = await pick_token(session)
    assert first is not None and first.token_id == a.id, "同组 LRU＋名字序，先选 a"
    second = await pick_token(session, exclude={a.id})
    assert second is not None and second.token_id == b.id
    assert await pick_token(session, exclude={a.id, b.id}) is None
    # 失败冷却后，即使不带 exclude 也天然避开坏钥匙。
    await record_token_result(session, token_id=a.id, ok=False, error="network")
    third = await pick_token(session)
    assert third is not None and third.token_id == b.id
    assert a.cooldown_until is not None and a.cooldown_until > datetime.now(UTC)


# ---------------------------------------------------------------------------
# 5. MinerU 探测：分类、零配额、泄漏门禁（需求⑩）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (200, "ok"),
        (404, "ok"),  # batch 不存在是预期内的：服务器活着且认得钥匙
        (401, "auth"),
        (403, "auth"),
        (429, "rate_limited"),
        (500, "upstream_error"),
        (503, "upstream_error"),
    ],
)
async def test_mineru_probe_classification(status: int, kind: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v4/extract-results/batch/kbsite-health-probe"
        assert request.headers["Authorization"] == f"Bearer {_TOKEN}"
        return httpx.Response(status, json={"msg": "secret-upstream-text"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await channel_probe.probe_mineru_token(_TOKEN, client=client)
    assert result["error_kind"] == kind
    assert result["ok"] is (kind == "ok")
    assert isinstance(result["latency_ms"], int)
    # 泄漏门禁：令牌与上游原文绝不进结果。
    assert _TOKEN not in str(result)
    assert "secret-upstream-text" not in str(result)


async def test_mineru_probe_timeout_unreachable_and_empty() -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.2)
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(slow)) as client:
        result = await channel_probe.probe_mineru_token(_TOKEN, timeout=0.05, client=client)
    assert result["error_kind"] == "timeout" and result["reachable"] is False

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns failure", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(broken)) as client:
        result = await channel_probe.probe_mineru_token(_TOKEN, client=client)
    assert result["error_kind"] == "unreachable" and result["reachable"] is False

    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await channel_probe.probe_mineru_token("  ", client=client)
    assert called is False and result["error_kind"] == "no_key"


async def test_mineru_probe_heals_cooldown_without_touching_counts(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    cooling = await _token_row(
        session,
        "cooling",
        cooldown=datetime.now(UTC) + timedelta(minutes=10),
        success=3,
        fail=2,
    )
    await _token_row(session, "plain")
    await _token_row(session, "empty", plaintext="")
    await _token_row(session, "off", enabled=False)
    bad = MinerUToken(
        name=f"bad-cipher-{uuid.uuid4().hex[:6]}", token_encrypted="not-a-fernet-token"
    )
    session.add(bad)
    await session.flush()

    async def fake_probe(token: str, **kwargs: Any) -> dict[str, Any]:
        return channel_probe._result("ok", 4)

    monkeypatch.setattr(channel_probe, "probe_mineru_token", fake_probe)
    result = await channel_probe.probe_mineru_tokens(session)
    items = {item["name"]: item for item in result["items"]}
    assert len(items) == 4, "停用令牌不探；未配置/解密失败各有分类"
    assert items[cooling.name]["ok"] is True
    assert cooling.cooldown_until is None, "探测证明恢复 → 立即解除冷却"
    assert cooling.last_error == ""
    assert cooling.success_count == 3 and cooling.fail_count == 2, "探测不算业务成功/失败"
    empty_item = next(i for i in result["items"] if i["error_kind"] == "no_key")
    assert empty_item["ok"] is False
    assert any(i["error_kind"] == "key_unreadable" for i in result["items"])
    assert _TOKEN not in str(result)


# ---------------------------------------------------------------------------
# 6. 管理端点：实时探测＋读缓存＋泄漏门禁（需求⑧⑩）
# ---------------------------------------------------------------------------


async def test_admin_probe_tokens_endpoint(
    admin_client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = await _token_row(
        session, "endpoint", cooldown=datetime.now(UTC) + timedelta(minutes=5)
    )
    await session.commit()
    mem = _MemCache()
    monkeypatch.setattr(channel_probe, "get_cache", lambda: mem)

    async def fake_probe(token: str, **kwargs: Any) -> dict[str, Any]:
        return channel_probe._result("ok", 6)

    monkeypatch.setattr(channel_probe, "probe_mineru_token", fake_probe)
    resp = await admin_client.post("/api/v1/admin/self-build/probe-tokens")
    assert resp.status_code == 200, resp.text
    items = resp.json()["data"]["items"]
    assert len(items) == 1 and items[0]["ok"] is True
    assert items[0]["token_id"] == str(row.id)
    # 泄漏门禁：明文与密文都不进响应。
    assert _TOKEN not in resp.text
    assert row.token_encrypted not in resp.text
    await session.refresh(row)
    assert row.cooldown_until is None, "端点提交后冷却应已解除"

    cached = await admin_client.get("/api/v1/admin/self-build/token-probes")
    assert cached.status_code == 200
    rows = cached.json()["data"]["items"]
    assert len(rows) == 1 and rows[0]["error_kind"] == "ok"


async def test_admin_solve_pool_probe_endpoint(
    admin_client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await config_service.set_config(
        session,
        "solve_model_pool",
        [
            {"model": "m-a", "base_url": _POOL_BASE, "api_key": _POOL_KEY},
            {"model": "m-b"},
        ],
    )
    await session.commit()
    pool.mark_cooldown("m-a")
    mem = _MemCache()
    monkeypatch.setattr(channel_probe, "get_cache", lambda: mem)

    async def fake_endpoint(**kwargs: Any) -> dict[str, Any]:
        return channel_probe._result("ok", 3)

    monkeypatch.setattr(channel_probe, "probe_endpoint", fake_endpoint)
    resp = await admin_client.post("/api/v1/admin/solve/pool-probe")
    assert resp.status_code == 200, resp.text
    items = resp.json()["data"]["items"]
    assert len(items) == 2
    assert items[0]["label"] == "m-a" and items[0]["ok"] is True
    assert items[1]["error_kind"] == "not_configured", "走默认网关的条目只标注不重复探"
    assert pool._POOL_STATE["m-a"]["cooldown_until"] == 0.0, "探测证明恢复 → 立即解除冷却"
    assert _POOL_KEY not in resp.text and _POOL_BASE not in resp.text

    cached = await admin_client.get("/api/v1/admin/solve/pool-probes")
    assert cached.status_code == 200
    assert len(cached.json()["data"]["items"]) == 2


async def test_probe_selfbuild_heals_pool_cooldown(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await config_service.set_config(
        session, "selfbuild_model_pool", [{"model": "m1", "label": "池一"}]
    )
    await session.commit()
    self_build_service._POOL_STATE["池一"] = {
        "inflight": 1,
        "cooldown_until": time.monotonic() + 30.0,
    }

    async def fake_endpoint(**kwargs: Any) -> dict[str, Any]:
        return channel_probe._result("ok", 2)

    monkeypatch.setattr(channel_probe, "probe_endpoint", fake_endpoint)
    monkeypatch.setattr(channel_probe, "get_cache", lambda: _MemCache())
    result = await channel_probe.probe_selfbuild(session)
    assert len(result["items"]) == 2, "主通道＋池条目都探"
    assert self_build_service._POOL_STATE["池一"]["cooldown_until"] == 0.0
    assert self_build_service._POOL_STATE["池一"]["inflight"] == 1, "清冷却不动在途计数"


# ---------------------------------------------------------------------------
# 7. 自动巡检：四侧汇总、单侧失败隔离（需求⑧⑩）
# ---------------------------------------------------------------------------


async def test_sweep_covers_four_sides(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_channels(session_: Any, fernet: bytes, **kwargs: Any) -> dict[str, Any]:
        return {"checked": 2, "ok": 1}

    async def fake_selfbuild(session_: Any) -> dict[str, Any]:
        return {"items": [{"ok": True}, {"ok": False}]}

    async def fake_solve(session_: Any) -> dict[str, Any]:
        return {"items": [{"ok": True}]}

    async def fake_mineru(session_: Any) -> dict[str, Any]:
        return {"items": [{"ok": True}, {"ok": True}]}

    monkeypatch.setattr(channel_probe, "probe_model_channels", fake_channels)
    monkeypatch.setattr(channel_probe, "probe_selfbuild", fake_selfbuild)
    monkeypatch.setattr(channel_probe, "probe_solve_pool", fake_solve)
    monkeypatch.setattr(channel_probe, "probe_mineru_tokens", fake_mineru)
    summary = await ai_gateway_tasks._probe_channels_async(session)
    assert summary == {
        "channels_checked": 2,
        "channels_ok": 1,
        "selfbuild_checked": 2,
        "selfbuild_ok": 1,
        "solve_checked": 1,
        "solve_ok": 1,
        "mineru_checked": 2,
        "mineru_ok": 2,
    }


async def test_sweep_one_side_failure_isolated(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_channels(session_: Any, fernet: bytes, **kwargs: Any) -> dict[str, Any]:
        return {"checked": 1, "ok": 1}

    async def boom(session_: Any) -> dict[str, Any]:
        raise RuntimeError("一侧巡检炸了")

    async def fake_mineru(session_: Any) -> dict[str, Any]:
        return {"items": [{"ok": True}]}

    monkeypatch.setattr(channel_probe, "probe_model_channels", fake_channels)
    monkeypatch.setattr(channel_probe, "probe_selfbuild", boom)
    monkeypatch.setattr(channel_probe, "probe_solve_pool", boom)
    monkeypatch.setattr(channel_probe, "probe_mineru_tokens", fake_mineru)
    summary = await ai_gateway_tasks._probe_channels_async(session)
    assert summary["channels_checked"] == 1
    assert summary["selfbuild_checked"] == 0 and summary["solve_checked"] == 0
    assert summary["mineru_checked"] == 1 and summary["mineru_ok"] == 1
