"""V2.0.3: dedicated SOLVE routing, verdict feedback and the APK mirror.

What each group pins down:

* **Routing (pure)** -- ``RoutingMode.SOLVE`` has its own written preference
  table, and ``preference_override`` replaces the prefix while keeping the
  A11 fallback semantics (an open breaker on the override winner degrades to
  the default preference instead of refusing).
* **Prefs plumbing** -- ``solve_routing_prefs`` reads the admin channel id and
  the weighted model pool; generate / hint / check / submit all call the
  gateway in SOLVE mode and pass the prefs through **only when configured**
  (the strict-signature fakes of older tests must keep working).
* **Feedback bubble** -- ``submit_step`` returns ``feedback_md``: static
  encouragement on correct (zero model calls), one short SOLVE generation on
  incorrect/uncertain, static fallback when that generation fails, and an
  empty string when the admin switch is off. Never blocks the submission.
* **APK mirror** -- a newer GitHub release is streamed into ``<storage>/apk``,
  old ``.apk``/``.part`` siblings are pruned, config keys are written; the
  same version is skipped; network failures return a human message instead
  of raising; a disabled mirror is a no-op.
* **Endpoints** -- admin ``POST /admin/solve/apk-check`` (audited) and public
  ``GET /site/apk-download`` (404 until mirrored) are mounted and behave.

Runs against a REAL migrated database (same paradigm as test_solve_ai_v201).
"""

from __future__ import annotations

import asyncio
import io
import json
import uuid
import zipfile
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

import app.models  # noqa: F401 - registers every mapper on Base.metadata
from app.api.deps import get_admin_context, get_user_context
from app.api.v1 import ai as ai_api
from app.api.v1 import public as public_api
from app.api.v1 import solve as solve_api
from app.api.v1.admin import solve as admin_solve_api
from app.core.deps import get_db
from app.models.ai_channel import ModelChannel
from app.models.enums import AuditAction, UserRole, UserStatus
from app.models.log import AuditLog
from app.models.solve import SolveEvent
from app.models.user import User
from app.services import apk_mirror, config_service
from app.services.ai_gateway.breaker import BreakerState, CircuitBreaker, FailureKind
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.ai_gateway.routing import (
    MODEL_DEEPSEEK_FLASH,
    MODEL_FLASH_47,
    MODEL_FLASH_250414,
    RoutingMode,
    preferred_models_for,
    rank_candidates,
)
from app.services.solve import ai_problem
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_stage_p1_4_rag import _auth_context, _make_node, _make_space

_PREFIX = "kbsite_solve_ch_v203"

_WIPED_TABLES = (
    "solve_events",
    "solve_steps",
    "solve_error_items",
    "solve_attempts",
    "solve_ref_steps",
    "solve_problems",
    "learning_entries",
    "ai_user_messages",
    "ai_daily_usage",
    "highlights",
    "node_tags",
    "links",
    "node_contents",
    "node_versions",
    "nodes",
    "licenses",
    "tags",
    "audit_logs",
    "site_config",
    "spaces",
    "users",
)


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
    """独立会话工厂（台账等）绑到本测试的迁移库。"""
    import app.db.session as db_session

    monkeypatch.setattr(db_session, "_session_factory", session_factory)


# ---------------------------------------------------------------------------
# Recording fake gateway (SOLVE prefs kwargs + feedback branch)
# ---------------------------------------------------------------------------

_PROBLEM_JSON: dict[str, Any] = {
    "title": "能斯特方程应用",
    "statement_md": "已知某原电池，求其电动势 $E$。",
    "steps": [
        # 参考式必须落在符号判定白名单内（无等号/上标撇号），否则只会 uncertain。
        {"ordinal": 1, "kind": "key", "step_md": "列出能斯特方程 $\\frac{a}{b}$"},
        {"ordinal": 2, "kind": "routine", "step_md": "代入数据得 $x^2$"},
        {"ordinal": 3, "kind": "key", "step_md": "由 $\\sqrt{y}$ 校验符号"},
        {"ordinal": 4, "kind": "routine", "step_md": "整理结论 $2z$"},
    ],
    "solution_md": "标准解答：先用能斯特方程，再代入求得 $E=1.1V$。",
    "alternative_hints": ["也可用吉布斯自由能 $\\Delta G = -nFE$ 反推电动势。"],
}

_FEEDBACK_TEXT = "先核对公式选用是否正确，再检查代入的数值。"


class _RecordingGateway:
    """Records mode + prefs kwargs per stream/ensure call; canned replies.

    ``fail`` makes every stream emit ERROR (proves feedback falls back to the
    static text and never blocks the submission).
    """

    def __init__(
        self, *, fail: bool = False, fail_feedback_only: bool = False, accept: bool = True
    ) -> None:
        self.fail = fail
        self.fail_feedback_only = fail_feedback_only
        self.accept = accept
        self.calls: list[tuple[RoutingMode, list[dict[str, str]]]] = []
        self.stream_prefs: list[dict[str, Any]] = []
        self.ensure_prefs: list[dict[str, Any]] = []

    async def ensure_available(self, mode: RoutingMode, **kwargs: Any) -> None:
        self.ensure_prefs.append({"mode": mode, **kwargs})

    async def stream(
        self,
        *,
        mode: RoutingMode,
        messages: Any,
        request_id: str | None = None,
        enable_thinking: bool | None = None,
        preferred_channel_id: str | None = None,
        preferred_models: tuple[str, ...] | None = None,
    ) -> AsyncIterator[GatewayEvent]:
        self.calls.append((mode, [dict(m) for m in messages]))
        self.stream_prefs.append(
            {
                "preferred_channel_id": preferred_channel_id,
                "preferred_models": preferred_models,
            }
        )
        system = messages[0]["content"] if messages else ""
        if self.fail or (self.fail_feedback_only and "系统已给出判定" in system):
            yield GatewayEvent(GatewayEventKind.ERROR, text="上游中断")
            return
        if "阅卷助教" in system:
            payload = json.dumps({"accept": self.accept, "reason": "等价解法"}, ensure_ascii=False)
        elif "系统已给出判定" in system:
            payload = _FEEDBACK_TEXT
        elif "学习助教" in system and "提示" in system:
            payload = "先想清楚该用哪个公式。"
        else:
            payload = json.dumps(_PROBLEM_JSON, ensure_ascii=False)
        for i in range(0, len(payload), 40):
            yield GatewayEvent(GatewayEventKind.DELTA, text=payload[i : i + 40])
        yield GatewayEvent(GatewayEventKind.DONE)


def _app(
    gateway: object, session_factory: async_sessionmaker[AsyncSession], auth: Any
) -> FastAPI:
    from app.core.errors import register_exception_handlers

    application = FastAPI()
    register_exception_handlers(application)

    async def _override_user() -> Any:
        return auth

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    application.dependency_overrides[get_user_context] = _override_user
    application.dependency_overrides[get_db] = _override_db
    application.dependency_overrides[ai_api.get_gateway] = lambda: gateway
    application.include_router(solve_api.router, prefix="/api/v1")
    return application


def _client(application: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=application), base_url="http://test")


async def _trial_user(db: AsyncSession, *, email: str) -> User:
    now = datetime.now(UTC)
    user = User(
        email=email,
        role=UserRole.USER,
        status=UserStatus.ACTIVE,
        trial_started_at=now,
        trial_end=now + timedelta(days=7),
    )
    db.add(user)
    await db.flush()
    await db.refresh(user, ["entitlement"])
    return user


async def _seed_book(db: AsyncSession, *, slug: str) -> Any:
    space = await _make_space(db, slug=slug, name="书")
    await _make_node(
        db,
        space=space,
        path="concepts/01-电化学.md",
        title="电化学",
        body="能斯特方程描述了电动势与浓度的关系。\n\n吉布斯自由能与电动势相关。",
    )
    await db.commit()
    return space


async def _gen_attempt(client: AsyncClient, slug: str) -> tuple[str, str]:
    """Generate one AI problem and open an attempt; return (problem_id, attempt_id)."""
    gen = await client.post(f"/api/v1/solve/spaces/{slug}/generate", json={"mode": "solve"})
    assert gen.status_code == 200, gen.text
    pid = gen.json()["data"]["problem_id"]
    attempt = await client.post(
        f"/api/v1/solve/spaces/{slug}/attempts", json={"problem_id": pid}
    )
    assert attempt.status_code == 200, attempt.text
    return pid, attempt.json()["data"]["attempt_id"]


# ---------------------------------------------------------------------------
# Routing: SOLVE preference + override semantics (pure functions)
# ---------------------------------------------------------------------------


def _channel(
    *,
    model: str,
    name: str | None = None,
    enabled: bool = True,
    key: str = "encrypted-blob",
    upstream: int = 30,
    weight: int = 10,
    health: int = 100,
) -> ModelChannel:
    """造一个不落库的通道（与 test_ai_gateway_routing 同范式）。"""
    channel = ModelChannel(
        name=name or f"{model}-{uuid.uuid4().hex[:6]}",
        provider="zhipu",
        model=model,
        base_url="https://open.bigmodel.cn/api/paas/v4",
        key_encrypted=key,
        upstream_max_concurrency=upstream,
        weight=weight,
        enabled=enabled,
        health_score=health,
    )
    channel.id = uuid.uuid4()
    return channel


def _open_breaker() -> CircuitBreaker:
    breaker = CircuitBreaker(rng=lambda: 0.0)
    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT, now=0.0)
    assert breaker.state is BreakerState.OPEN
    return breaker


def _rank(
    channels: list[ModelChannel],
    *,
    preference_override: tuple[str, ...] | None = None,
    breakers: dict[uuid.UUID, CircuitBreaker] | None = None,
) -> list[ModelChannel]:
    return rank_candidates(
        channels,
        mode=RoutingMode.SOLVE,
        inflight={},
        slots={channel.id: 24 for channel in channels},
        breakers=breakers or {},
        now=0.0,
        preference_override=preference_override,
    )


def test_solve_has_its_own_preference_table() -> None:
    """SOLVE 首选与命题同档（长上下文），且与 CHAT 区分开。"""
    assert preferred_models_for(RoutingMode.SOLVE) == (
        MODEL_FLASH_47,
        MODEL_FLASH_250414,
        MODEL_DEEPSEEK_FLASH,
    )
    flash47 = _channel(model=MODEL_FLASH_47, upstream=1)
    flash250414 = _channel(model=MODEL_FLASH_250414, upstream=30)
    ranked = _rank([flash250414, flash47])
    assert ranked[0] is flash47


def test_preference_override_puts_custom_model_first() -> None:
    """后台模型池覆盖偏好前缀：自定义模型排第一，默认偏好仍可降级。"""
    custom = _channel(model="my-paid-solver")
    flash47 = _channel(model=MODEL_FLASH_47)
    ranked = _rank([flash47, custom], preference_override=("my-paid-solver",))
    assert ranked[0] is custom
    assert flash47 in ranked  # 覆盖不是排他：默认通道仍在候选里


def test_override_winner_open_breaker_degrades_to_default() -> None:
    """覆盖首选熔断时降级到默认偏好首位，而不是直接拒答（A11 语义）。"""
    custom = _channel(model="my-paid-solver")
    flash47 = _channel(model=MODEL_FLASH_47)
    ranked = _rank(
        [flash47, custom],
        preference_override=("my-paid-solver", MODEL_FLASH_47),
        breakers={custom.id: _open_breaker()},
    )
    assert ranked[0] is flash47
    assert custom not in ranked


# ---------------------------------------------------------------------------
# solve_routing_prefs: config → (channel_id, weighted model tuple)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_routing_prefs_defaults_to_none(db: AsyncSession) -> None:
    channel_id, models = await ai_problem.solve_routing_prefs(db)
    assert channel_id is None
    assert models is None


@pytest.mark.asyncio
async def test_routing_prefs_sorts_pool_by_weight_desc(db: AsyncSession) -> None:
    await config_service.set_many(
        db,
        {
            "solve_ai_channel_id": "  chan-42  ",
            "solve_model_pool": [
                {"model": "low", "weight": 1},
                {"model": "high", "weight": 9},
                {"model": "high", "weight": 5},  # 重复项去重
                {"model": "mid", "weight": "bad"},  # 非法权重记 0，不炸
            ],
        },
    )
    await db.commit()
    channel_id, models = await ai_problem.solve_routing_prefs(db)
    assert channel_id == "chan-42"
    assert models == ("high", "low", "mid")


# ---------------------------------------------------------------------------
# Prefs plumbing: generate / hint / check all SOLVE + kwargs when configured
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_generate_passes_configured_prefs_in_solve_mode(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="prefs-gen@example.com")
    space = await _seed_book(db, slug="prefs-gen")
    await config_service.set_many(
        db,
        {
            "solve_ai_channel_id": "chan-7",
            "solve_model_pool": [{"model": "my-paid-solver", "weight": 10}],
        },
    )
    await db.commit()
    gateway = _RecordingGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
        )
    assert resp.status_code == 200, resp.text
    assert gateway.calls[0][0] == RoutingMode.SOLVE
    assert gateway.stream_prefs[0] == {
        "preferred_channel_id": "chan-7",
        "preferred_models": ("my-paid-solver",),
    }
    assert gateway.ensure_prefs[0]["mode"] == RoutingMode.SOLVE
    assert gateway.ensure_prefs[0]["preferred_channel_id"] == "chan-7"


@pytest.mark.asyncio
async def test_generate_without_config_keeps_default_shape(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """未配置时偏好 kwarg 不传（None），默认路由行为不变。"""
    user = await _trial_user(db, email="prefs-none@example.com")
    space = await _seed_book(db, slug="prefs-none")
    gateway = _RecordingGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
        )
    assert resp.status_code == 200, resp.text
    assert gateway.calls[0][0] == RoutingMode.SOLVE
    assert gateway.stream_prefs[0] == {
        "preferred_channel_id": None,
        "preferred_models": None,
    }


@pytest.mark.asyncio
async def test_hint_and_check_use_solve_with_prefs(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="prefs-hint@example.com")
    space = await _seed_book(db, slug="prefs-hint")
    await config_service.set_many(
        db, {"solve_model_pool": [{"model": "my-paid-solver", "weight": 3}]}
    )
    await db.commit()
    gateway = _RecordingGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, aid = await _gen_attempt(client, space.slug)
        hint = await client.post(f"/api/v1/solve/attempts/{aid}/hint", json={"step_ordinal": 1})
        assert hint.status_code == 200, hint.text
        check = await client.post(
            "/api/v1/solve/check", json={"latex_a": "x^2", "latex_b": "x^3"}
        )
        assert check.status_code == 200, check.text
    # hint 与多解法短判定都走 SOLVE，且模型池透传到每一次 stream。
    assert all(mode == RoutingMode.SOLVE for mode, _ in gateway.calls)
    assert all(
        prefs["preferred_models"] == ("my-paid-solver",) for prefs in gateway.stream_prefs
    )


# ---------------------------------------------------------------------------
# Feedback bubble: three states + off switch + failure fallback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_submit_correct_feedback_is_static_zero_model(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="fb-ok@example.com")
    space = await _seed_book(db, slug="fb-ok")
    gateway = _RecordingGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, aid = await _gen_attempt(client, space.slug)
        calls_before = len(gateway.calls)
        # 提交与参考第 2 步一致的白名单表达式 → 符号判 correct。
        resp = await client.post(
            f"/api/v1/solve/attempts/{aid}/steps",
            json={"ordinal": 2, "latex": "x^2"},
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["verdict"] == "correct"
    assert data["feedback_md"] == ai_problem.FEEDBACK_CORRECT
    assert len(gateway.calls) == calls_before, "correct 反馈零模型调用"
    events = (
        await db.execute(
            select(SolveEvent).where(
                SolveEvent.attempt_id == uuid.UUID(aid), SolveEvent.kind == "step_submitted"
            )
        )
    ).scalars().all()
    assert events and events[0].payload.get("feedback_md") == ai_problem.FEEDBACK_CORRECT


@pytest.mark.asyncio
async def test_submit_incorrect_feedback_from_ai(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="fb-wrong@example.com")
    space = await _seed_book(db, slug="fb-wrong")
    gateway = _RecordingGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, aid = await _gen_attempt(client, space.slug)
        resp = await client.post(
            f"/api/v1/solve/attempts/{aid}/steps",
            json={"ordinal": 2, "latex": "x^3"},
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["verdict"] == "incorrect"
    assert data["feedback_md"] == _FEEDBACK_TEXT
    # 反馈短生成走 SOLVE。
    assert gateway.calls[-1][0] == RoutingMode.SOLVE


@pytest.mark.asyncio
async def test_submit_incorrect_feedback_falls_back_when_ai_fails(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """做错且 AI 短生成失败 → 回退静态引导文案，提交不被阻塞。"""
    user = await _trial_user(db, email="fb-unc@example.com")
    space = await _seed_book(db, slug="fb-unc")
    gateway = _RecordingGateway(fail_feedback_only=True)
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, aid = await _gen_attempt(client, space.slug)
        resp = await client.post(
            f"/api/v1/solve/attempts/{aid}/steps",
            json={"ordinal": 2, "latex": "x^3"},
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["verdict"] == "incorrect"
    assert data["feedback_md"] == ai_problem.FEEDBACK_WRONG


@pytest.mark.asyncio
async def test_submit_no_reference_is_uncertain_with_static_fallback(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="fb-noref@example.com")
    space = await _seed_book(db, slug="fb-noref")
    gateway = _RecordingGateway(fail_feedback_only=True)
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, aid = await _gen_attempt(client, space.slug)
        resp = await client.post(
            f"/api/v1/solve/attempts/{aid}/steps",
            json={"ordinal": 5, "latex": "x^2"},
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["verdict"] == "uncertain"
    assert data["reason"] == "no_reference"
    assert data["feedback_md"] == ai_problem.FEEDBACK_UNCERTAIN


@pytest.mark.asyncio
async def test_submit_feedback_switch_off_returns_empty(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="fb-off@example.com")
    space = await _seed_book(db, slug="fb-off")
    await config_service.set_many(db, {"solve_feedback_enabled": False})
    await db.commit()
    gateway = _RecordingGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, aid = await _gen_attempt(client, space.slug)
        calls_before = len(gateway.calls)
        resp = await client.post(
            f"/api/v1/solve/attempts/{aid}/steps",
            json={"ordinal": 2, "latex": "x^3"},
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["verdict"] == "incorrect"
    assert data["feedback_md"] == ""
    assert len(gateway.calls) == calls_before, "开关关闭时零反馈模型调用"


# ---------------------------------------------------------------------------
# APK mirror: fake httpx + tmp storage root
# ---------------------------------------------------------------------------

def _make_apk() -> bytes:
    """A real (if boring) ZIP: the mirror refuses anything that is not a package."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("classes.dex", b"x" * (1024 * 1024 + 16))
    return buffer.getvalue()


_APK_BYTES = _make_apk()


class _FakeResponse:
    def __init__(self, payload: dict[str, Any] | None = None, chunks: bytes = b"") -> None:
        self._payload = payload
        self._chunks = chunks

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        assert self._payload is not None
        return self._payload

    async def aiter_bytes(self) -> AsyncIterator[bytes]:
        yield self._chunks


class _FakeStreamCtx:
    def __init__(self, response: _FakeResponse) -> None:
        self._response = response

    async def __aenter__(self) -> _FakeResponse:
        return self._response

    async def __aexit__(self, *exc: Any) -> None:
        return None


class _FakeClient:
    """Stands in for httpx.AsyncClient: version.json + one streamed APK."""

    def __init__(
        self,
        *,
        version_payload: dict[str, Any],
        apk_bytes: bytes = _APK_BYTES,
        network_error: bool = False,
    ) -> None:
        self.version_payload = version_payload
        self.apk_bytes = apk_bytes
        self.network_error = network_error

    async def __aenter__(self) -> _FakeClient:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    async def get(self, url: str, **_: Any) -> _FakeResponse:
        if self.network_error:
            raise RuntimeError("github unreachable")
        return _FakeResponse(payload=self.version_payload)

    def stream(self, method: str, url: str, **_: Any) -> _FakeStreamCtx:
        if self.network_error:
            raise RuntimeError("github unreachable")
        return _FakeStreamCtx(_FakeResponse(chunks=self.apk_bytes))


def _stub_httpx(
    monkeypatch: pytest.MonkeyPatch,
    *,
    version_payload: dict[str, Any],
    apk_bytes: bytes = _APK_BYTES,
    network_error: bool = False,
) -> None:
    def _factory(**kwargs: Any) -> _FakeClient:
        return _FakeClient(
            version_payload=version_payload, apk_bytes=apk_bytes, network_error=network_error
        )

    monkeypatch.setattr(apk_mirror, "httpx", SimpleNamespace(AsyncClient=_factory))


def _stub_storage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    import app.core.config as core_config

    monkeypatch.setattr(
        core_config, "get_settings", lambda: SimpleNamespace(storage_local_root=str(tmp_path))
    )
    return tmp_path / "apk"


@pytest.mark.asyncio
async def test_apk_mirror_new_version_downloads_and_prunes_old(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    directory = _stub_storage(monkeypatch, tmp_path)
    directory.mkdir(parents=True)
    old = directory / "bubei-wenke-1.7.1.apk"
    old.write_bytes(b"old-package")
    leftover = directory / "stale.part"
    leftover.write_bytes(b"half")
    _stub_httpx(
        monkeypatch,
        version_payload={"versionName": "1.8.0", "apkUrl": "bubei-wenke-1.8.0.apk"},
    )
    result = await apk_mirror.check_and_sync(db)
    await db.commit()
    assert result["update_available"] is True
    assert result["current_version"] == "1.8.0"
    assert result["latest_version"] == "1.8.0"
    assert result["filename"] == "bubei-wenke-1.8.0.apk"
    assert (directory / "bubei-wenke-1.8.0.apk").read_bytes() == _APK_BYTES
    assert not old.exists(), "旧版 APK 必须删除"
    assert not leftover.exists(), "残留 .part 必须清理"
    assert await config_service.get_config(db, "apk_current_version") == "1.8.0"
    assert await config_service.get_config(db, "apk_local_filename") == "bubei-wenke-1.8.0.apk"


@pytest.mark.asyncio
async def test_apk_mirror_same_version_skips(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    directory = _stub_storage(monkeypatch, tmp_path)
    directory.mkdir(parents=True)
    (directory / "bubei-wenke-1.8.0.apk").write_bytes(_APK_BYTES)
    await config_service.set_many(
        db, {"apk_current_version": "1.8.0", "apk_local_filename": "bubei-wenke-1.8.0.apk"}
    )
    await db.commit()
    _stub_httpx(
        monkeypatch,
        version_payload={"versionName": "1.8.0", "apkUrl": "bubei-wenke-1.8.0.apk"},
    )
    result = await apk_mirror.check_and_sync(db)
    assert result["update_available"] is False
    assert "已是最新" in result["message"]


@pytest.mark.asyncio
async def test_apk_mirror_network_failure_never_raises(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _stub_storage(monkeypatch, tmp_path)
    await config_service.set_many(db, {"apk_current_version": "1.7.1"})
    await db.commit()
    _stub_httpx(
        monkeypatch,
        version_payload={"versionName": "1.8.0", "apkUrl": "x.apk"},
        network_error=True,
    )
    result = await apk_mirror.check_and_sync(db)
    assert result["update_available"] is False
    assert "失败" in result["message"]
    assert result["current_version"] == "1.7.1", "失败不得改版本号"
    assert await config_service.get_config(db, "apk_current_version") == "1.7.1"


@pytest.mark.asyncio
async def test_apk_mirror_disabled_is_noop(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _stub_storage(monkeypatch, tmp_path)
    await config_service.set_many(db, {"apk_mirror_enabled": False})
    await db.commit()
    _stub_httpx(monkeypatch, version_payload={"versionName": "9.9.9", "apkUrl": "x.apk"})
    result = await apk_mirror.check_and_sync(db)
    assert result["message"] == "APK 镜像已关闭"
    assert not (tmp_path / "apk").exists() or not list((tmp_path / "apk").glob("*.apk"))


@pytest.mark.asyncio
async def test_apk_mirror_tiny_download_is_discarded(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    directory = _stub_storage(monkeypatch, tmp_path)
    await config_service.set_many(db, {"apk_mirror_enabled": True})
    await db.commit()
    _stub_httpx(
        monkeypatch,
        version_payload={"versionName": "1.8.0", "apkUrl": "bubei-wenke-1.8.0.apk"},
        apk_bytes=b"<html>error page</html>",
    )
    result = await apk_mirror.check_and_sync(db)
    assert result["update_available"] is False
    assert "不完整" in result["message"]
    assert not (directory / "bubei-wenke-1.8.0.apk").exists()
    assert not list(directory.glob("*.part")), "坏下载的 .part 必须清掉"


# ---------------------------------------------------------------------------
# Admin apk-check + public apk-download endpoints
# ---------------------------------------------------------------------------


def _admin_app(
    session_factory: async_sessionmaker[AsyncSession], auth: Any
) -> FastAPI:
    from app.core.errors import register_exception_handlers

    application = FastAPI()
    register_exception_handlers(application)

    async def _override_admin() -> Any:
        return auth

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    application.dependency_overrides[get_admin_context] = _override_admin
    application.dependency_overrides[get_db] = _override_db
    application.include_router(admin_solve_api.router, prefix="/api/v1/admin")
    return application


@pytest.mark.asyncio
async def test_admin_apk_check_returns_shape_and_audits(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    admin = User(
        email="apk-admin@example.com",
        role=UserRole.ADMIN,
        status=UserStatus.ACTIVE,
    )
    db.add(admin)
    await db.commit()
    await db.refresh(admin, ["entitlement"])
    _stub_storage(monkeypatch, tmp_path)
    _stub_httpx(
        monkeypatch,
        version_payload={"versionName": "1.9.0", "apkUrl": "bubei-wenke-1.9.0.apk"},
    )
    app = _admin_app(session_factory, _auth_context(admin))
    async with _client(app) as client:
        resp = await client.post("/api/v1/admin/solve/apk-check")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    # 前端 ApkCheckOut 契约形状。
    assert set(data) >= {"latest_version", "current_version", "update_available", "message"}
    assert data["update_available"] is True
    assert data["current_version"] == "1.9.0"
    rows = (
        await db.execute(select(AuditLog).where(AuditLog.target_type == "apk_mirror"))
    ).scalars().all()
    assert rows, "手动检查必须留审计"
    assert rows[0].action == AuditAction.CONFIG_UPDATE
    assert rows[0].actor_user_id == admin.id


def _public_app(session_factory: async_sessionmaker[AsyncSession]) -> FastAPI:
    from app.core.errors import register_exception_handlers

    application = FastAPI()
    register_exception_handlers(application)

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    application.dependency_overrides[get_db] = _override_db
    application.include_router(public_api.router, prefix="/api/v1")
    return application


@pytest.mark.asyncio
async def test_public_apk_download_404_until_mirrored(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _stub_storage(monkeypatch, tmp_path)
    _stub_httpx(monkeypatch, version_payload={}, network_error=True)  # 不许真的联网
    async with _client(_public_app(session_factory)) as client:
        resp = await client.get("/api/v1/site/apk-download")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_public_apk_download_serves_mirrored_file(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    directory = _stub_storage(monkeypatch, tmp_path)
    directory.mkdir(parents=True)
    (directory / "bubei-wenke-1.9.0.apk").write_bytes(_APK_BYTES)
    await config_service.set_many(
        db, {"apk_mirror_enabled": True, "apk_local_filename": "bubei-wenke-1.9.0.apk"}
    )
    await db.commit()
    async with _client(_public_app(session_factory)) as client:
        resp = await client.get("/api/v1/site/apk-download")
    assert resp.status_code == 200, resp.text
    assert resp.content == _APK_BYTES
    assert "bubei-wenke-1.9.0.apk" in resp.headers.get("content-disposition", "")


@pytest.mark.asyncio
async def test_public_apk_download_rejects_path_traversal(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _stub_storage(monkeypatch, tmp_path)
    _stub_httpx(monkeypatch, version_payload={}, network_error=True)  # 不许真的联网
    await config_service.set_many(db, {"apk_local_filename": "../../etc/passwd"})
    await db.commit()
    async with _client(_public_app(session_factory)) as client:
        resp = await client.get("/api/v1/site/apk-download")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Assembly + Celery registration
# ---------------------------------------------------------------------------


def test_v203_endpoints_are_mounted() -> None:
    from fastapi.routing import APIRoute

    from app.core.config import get_settings
    from app.main import create_app

    prefix = get_settings().api_prefix
    app = create_app()
    paths = {r.path for r in app.routes if isinstance(r, APIRoute)}
    assert f"{prefix}/admin/solve/apk-check" in paths
    assert f"{prefix}/site/apk-download" in paths


def test_apk_task_registered_in_celery() -> None:
    """新 Celery 任务三处注册：imports / task_routes / beat_schedule。"""
    import app.tasks.apk_tasks  # noqa: F401 - registers the task on the app
    from app.tasks import beat
    from app.tasks.celery_app import app as celery_app

    assert "app.tasks.apk_tasks.check_apk_update" in celery_app.tasks
    assert "app.tasks.apk_tasks" in celery_app.conf.imports
    assert celery_app.conf.task_routes.get("app.tasks.apk_tasks.*") == {"queue": "maintenance"}
    entry = beat.beat_schedule.get("apk-mirror-sync")
    assert entry is not None
    assert entry["task"] == "app.tasks.apk_tasks.check_apk_update"
    assert entry["options"]["queue"] == "maintenance"
