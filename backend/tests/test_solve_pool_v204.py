"""V2.0.4: dedicated solve pool, model adjudication, AI fill, channel delete.

What each group pins down:

* **Pool normalisation** -- bad rows are skipped, weight/concurrency clamped,
  per-entry keys decrypted at read time, plaintext legacy keys stay usable.
* **Least-busy selection** -- in-flight / weight ordering, cooldown skipping,
  in-flight clamped at zero.
* **Verdict adjudication** -- an uncertain symbolic verdict WITH a reference
  goes to the solve pool (same pool as composition); an irrelevant answer is
  judged incorrect, never "unknown"; a model failure keeps uncertain; a
  deterministic incorrect verdict is never re-judged (zero extra calls).
* **AI fill of the routine window** -- numbered fill replaces the reference
  playback, same-window replay is idempotent (zero extra model calls), and a
  malformed fill falls back to the reference steps.
* **Admin pool status** -- busy projection never echoes endpoint url / key.
* **Channel delete** -- hard delete + audit row, 404 for unknown ids.
* **Config encryption** -- solve_model_pool keys are encrypted at rest and
  masked in the admin listing (same treatment as the self-build pool).

Runs against a REAL migrated database (same paradigm as test_solve_channel_v203).
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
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
from app.api.v1 import solve as solve_api
from app.api.v1.admin import channels as admin_channels_api
from app.api.v1.admin import solve as admin_solve_api
from app.core.deps import get_db
from app.models.ai_channel import ModelChannel
from app.models.enums import AuditAction, UserRole, UserStatus
from app.models.log import AuditLog
from app.models.solve import SolveEvent, SolveStep
from app.models.user import User
from app.services import config_service
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.ai_gateway.routing import RoutingMode
from app.services.solve import pool
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_stage_p1_4_rag import _auth_context, _make_node, _make_space

_PREFIX = "kbsite_solve_pool_v204"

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

_PROBLEM_JSON: dict[str, Any] = {
    "title": "能斯特方程应用",
    "statement_md": "已知某原电池，求其电动势 $E$。",
    "steps": [
        # 参考式落在符号白名单内（无等号），保证确定性判定可用。
        {"ordinal": 1, "kind": "key", "step_md": "列出能斯特方程 $\\frac{a}{b}$"},
        {"ordinal": 2, "kind": "routine", "step_md": "代入数据得 $x^2$"},
        {"ordinal": 3, "kind": "key", "step_md": "由 $\\sqrt{y}$ 校验符号"},
        {"ordinal": 4, "kind": "routine", "step_md": "整理结论 $2z$"},
    ],
    "solution_md": "标准解答：先用能斯特方程，再代入求得 $E=1.1V$。",
    "alternative_hints": ["也可用吉布斯自由能反推电动势。"],
}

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


@pytest.fixture(autouse=True)
def _clean_pool_state() -> AsyncIterator[None]:
    """进程内繁忙状态逐测试清空，选择断言互不串扰。"""
    pool._POOL_STATE.clear()
    yield
    pool._POOL_STATE.clear()


class _PoolGateway:
    """Canned SOLVE replies branched by system-prompt marker words.

    ``judge_verdict=None`` makes the judge branch emit garbage (proves the
    endpoint keeps uncertain on a bad model reply). ``fill_text=None`` makes
    the fill branch emit the problem JSON (proves reference fallback).
    """

    def __init__(
        self,
        *,
        judge_verdict: str | None = "incorrect",
        fill_text: str | None = "ok",
        fail_judge_only: bool = False,
    ) -> None:
        self.judge_verdict = judge_verdict
        self.fill_text = fill_text
        self.fail_judge_only = fail_judge_only
        self.calls: list[tuple[RoutingMode, list[dict[str, str]]]] = []
        self.stream_prefs: list[dict[str, Any]] = []

    async def ensure_available(self, mode: RoutingMode, **kwargs: Any) -> None:
        return None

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
                "preferred_models": preferred_models,
                "preferred_channel_id": preferred_channel_id,
                "enable_thinking": enable_thinking,
            }
        )
        system = messages[0]["content"] if messages else ""
        if self.fail_judge_only and "判分助教" in system:
            yield GatewayEvent(GatewayEventKind.ERROR, text="上游中断")
            return
        if "判分助教" in system:
            if self.judge_verdict is None:
                payload = "我无法输出 JSON。"
            else:
                payload = json.dumps(
                    {"verdict": self.judge_verdict, "reason": "与本题无关"},
                    ensure_ascii=False,
                )
        elif "演算助教" in system:
            if self.fill_text is None:
                payload = json.dumps(_PROBLEM_JSON, ensure_ascii=False)
            else:
                user = messages[1]["content"] if len(messages) > 1 else ""
                match = re.search(r"恰好输出\s*(\d+)\s*个", user)
                count = int(match.group(1)) if match else 1
                payload = "\n".join(
                    f"{i}. 先把已知量代入能斯特方程，核对浓度项与单位符号（第{i}段）。"
                    for i in range(1, count + 1)
                )
        elif "阅卷助教" in system:
            payload = json.dumps({"accept": False}, ensure_ascii=False)
        elif "系统已给出判定" in system:
            payload = "先核对公式选用是否正确。"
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
    application.include_router(admin_channels_api.router, prefix="/api/v1/admin")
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


async def _admin_user(db: AsyncSession, *, email: str) -> User:
    user = User(email=email, role=UserRole.ADMIN, status=UserStatus.ACTIVE)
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
        body="能斯特方程描述了电动势与浓度的关系。",
    )
    await db.commit()
    return space


async def _gen_attempt(client: AsyncClient, slug: str) -> tuple[str, str]:
    gen = await client.post(f"/api/v1/solve/spaces/{slug}/generate", json={"mode": "solve"})
    assert gen.status_code == 200, gen.text
    pid = gen.json()["data"]["problem_id"]
    attempt = await client.post(
        f"/api/v1/solve/spaces/{slug}/attempts", json={"problem_id": pid}
    )
    assert attempt.status_code == 200, attempt.text
    return pid, attempt.json()["data"]["attempt_id"]


# ---------------------------------------------------------------------------
# Pool normalisation + least-busy selection (pure / config-backed)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pool_entries_skip_bad_rows_and_clamp(db: AsyncSession) -> None:
    # 真实流程：管理端提交明文 Key，set_config 落库前加密，读取时解密。
    await config_service.set_config(
        db,
        "solve_model_pool",
        [
            "not-a-dict",
            {"model": "  "},  # 空模型名丢弃
            {
                "model": "m1",
                "weight": "bad",
                "max_concurrency": 99,
                "label": " 主池 ",
                "base_url": " https://example.com/v1 ",
                "api_key": "sk-test",
                "enable_thinking": True,
            },
            {"model": "m2", "api_key": "plain-legacy-key"},
        ],
    )
    await db.commit()
    entries = await pool.solve_pool_entries(db)
    assert [e["model"] for e in entries] == ["m1", "m2"]
    first = entries[0]
    assert first["weight"] == 1
    assert first["max_concurrency"] == 8  # 钳到上限
    assert first["label"] == "主池"
    assert first["base_url"] == "https://example.com/v1"
    assert first["api_key"] == "sk-test"  # 读取时解密
    assert first["enable_thinking"] is True
    assert entries[1]["label"] == "m2"  # 缺省 label=model
    assert entries[1]["api_key"] == "plain-legacy-key"  # 明文旧条目仍可用
    assert entries[1]["max_concurrency"] == 1


@pytest.mark.asyncio
async def test_pool_entries_empty_when_unconfigured(db: AsyncSession) -> None:
    assert await pool.solve_pool_entries(db) == []
    status = await pool.pool_status(db)
    assert status == {"configured": False, "entries": []}


def test_pick_prefers_least_busy_and_skips_cooldown() -> None:
    entries = [
        {"model": "a", "label": "a", "weight": 1},
        {"model": "b", "label": "b", "weight": 4},
    ]
    assert pool.pick_solve_entry(entries)["label"] == "a"
    pool.bump_inflight("a", 2)
    # a: 2/1=2.0, b: 0/4=0.0 → 选 b（繁忙度按权重归一）。
    assert pool.pick_solve_entry(entries)["label"] == "b"
    pool.mark_cooldown("b")
    assert pool.pick_solve_entry(entries)["label"] == "a"
    pool.mark_cooldown("a")
    assert pool.pick_solve_entry(entries) is None  # 全冷却 → 回退默认路由
    pool.bump_inflight("a", -5)
    assert pool._POOL_STATE["a"]["inflight"] == 0  # 在途计数不为负


# ---------------------------------------------------------------------------
# Verdict adjudication: uncertain + reference → pool judge
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_submit_uncertain_irrelevant_answer_judged_incorrect(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """站主场景：无关式子不再「不知道对错」，走大题池明确判错。"""
    user = await _trial_user(db, email="judge-wrong@example.com")
    space = await _seed_book(db, slug="judge-wrong")
    await config_service.set_config(
        db,
        "solve_model_pool",
        [{"model": "my-paid-solver", "label": "solver", "enable_thinking": True}],
    )
    await db.commit()
    gateway = _PoolGateway(judge_verdict="incorrect")
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, aid = await _gen_attempt(client, space.slug)
        calls_before = len(gateway.calls)
        resp = await client.post(
            f"/api/v1/solve/attempts/{aid}/steps",
            json={"ordinal": 1, "latex": r"\input{evil}"},  # 白名单外 → uncertain
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["verdict"] == "incorrect", "无关答案必须明确判错"
    assert data["reason"] == "model_judged"
    judge_calls = [
        (mode, msgs)
        for mode, msgs in gateway.calls[calls_before:]
        if "判分助教" in msgs[0]["content"]
    ]
    assert len(judge_calls) == 1
    assert judge_calls[0][0] == RoutingMode.SOLVE
    # 判分与出题同池：条目模型作首选、深度思考开关透传。
    prefs = [
        p
        for p in gateway.stream_prefs
        if p["preferred_models"] == ("my-paid-solver",)
    ]
    assert prefs and prefs[-1]["enable_thinking"] is True
    step = (
        await db.execute(
            select(SolveStep).where(
                SolveStep.attempt_id == uuid.UUID(aid), SolveStep.ordinal == 1
            )
        )
    ).scalar_one()
    assert step.verdict.value == "incorrect"


@pytest.mark.asyncio
async def test_submit_uncertain_equivalent_answer_judged_correct(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="judge-right@example.com")
    space = await _seed_book(db, slug="judge-right")
    gateway = _PoolGateway(judge_verdict="correct")
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, aid = await _gen_attempt(client, space.slug)
        resp = await client.post(
            f"/api/v1/solve/attempts/{aid}/steps",
            json={"ordinal": 1, "latex": r"\input{evil}"},
        )
    assert resp.json()["data"]["verdict"] == "correct"
    assert resp.json()["data"]["reason"] == "model_judged"


@pytest.mark.asyncio
async def test_submit_judge_failure_keeps_uncertain(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """模型坏了不阻塞、不冤枉：保持 uncertain（V-D2）。"""
    user = await _trial_user(db, email="judge-fail@example.com")
    space = await _seed_book(db, slug="judge-fail")
    gateway = _PoolGateway(fail_judge_only=True)
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, aid = await _gen_attempt(client, space.slug)
        resp = await client.post(
            f"/api/v1/solve/attempts/{aid}/steps",
            json={"ordinal": 1, "latex": r"\input{evil}"},
        )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["verdict"] == "uncertain"


@pytest.mark.asyncio
async def test_submit_symbolic_incorrect_never_rejudged(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """符号已确定判错 → 零判分调用（三态纪律：不推翻确定结果）。"""
    user = await _trial_user(db, email="judge-skip@example.com")
    space = await _seed_book(db, slug="judge-skip")
    gateway = _PoolGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, aid = await _gen_attempt(client, space.slug)
        calls_before = len(gateway.calls)
        resp = await client.post(
            f"/api/v1/solve/attempts/{aid}/steps", json={"ordinal": 1, "latex": "x^3"}
        )
    assert resp.json()["data"]["verdict"] == "incorrect"
    after = gateway.calls[calls_before:]
    assert all("判分助教" not in msgs[0]["content"] for _mode, msgs in after)


@pytest.mark.asyncio
async def test_submit_no_reference_stays_uncertain_without_model(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="judge-noref@example.com")
    space = await _seed_book(db, slug="judge-noref")
    gateway = _PoolGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, aid = await _gen_attempt(client, space.slug)
        calls_before = len(gateway.calls)
        resp = await client.post(
            f"/api/v1/solve/attempts/{aid}/steps", json={"ordinal": 9, "latex": "x^3"}
        )
    data = resp.json()["data"]
    assert data["verdict"] == "uncertain"
    assert data["reason"] == "no_reference"
    after = gateway.calls[calls_before:]
    assert all("判分助教" not in msgs[0]["content"] for _mode, msgs in after)


# ---------------------------------------------------------------------------
# AI fill of the routine window
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reveal_fills_routine_window_with_ai_steps(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="fill-ok@example.com")
    space = await _seed_book(db, slug="fill-ok")
    gateway = _PoolGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, aid = await _gen_attempt(client, space.slug)
        resp = await client.post(
            f"/api/v1/solve/attempts/{aid}/reveal", json={"upto_ordinal": 1}
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["generated"] is True
        assert [s["ordinal"] for s in data["steps"]] == [2]
        assert "先把已知量代入" in data["steps"][0]["step_md"]
        calls_after_first = len(gateway.calls)
        # 幂等：同窗口重放不再调模型、不再写事件。
        again = await client.post(
            f"/api/v1/solve/attempts/{aid}/reveal", json={"upto_ordinal": 1}
        )
        assert again.json()["data"] == data
        assert len(gateway.calls) == calls_after_first
    events = (
        await db.execute(
            select(SolveEvent).where(
                SolveEvent.attempt_id == uuid.UUID(aid), SolveEvent.kind == "steps_revealed"
            )
        )
    ).scalars().all()
    assert len(events) == 1
    assert events[0].payload["ai_generated"] is True
    assert events[0].payload["ai_written"] is True
    written = (
        await db.execute(select(SolveStep).where(SolveStep.attempt_id == uuid.UUID(aid)))
    ).scalars().all()
    assert {s.ordinal for s in written} == {2}


@pytest.mark.asyncio
async def test_reveal_malformed_fill_falls_back_to_reference(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """填充段数不符/串味 JSON → 回退参考 routine，绝不落半成品。"""
    user = await _trial_user(db, email="fill-fallback@example.com")
    space = await _seed_book(db, slug="fill-fallback")
    gateway = _PoolGateway(fill_text=None)
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, aid = await _gen_attempt(client, space.slug)
        resp = await client.post(
            f"/api/v1/solve/attempts/{aid}/reveal", json={"upto_ordinal": 1}
        )
    data = resp.json()["data"]
    assert data["generated"] is False
    assert [s["ordinal"] for s in data["steps"]] == [2]
    assert data["steps"][0]["step_md"] == "代入数据得 $x^2$"


# ---------------------------------------------------------------------------
# Admin pool status + channel delete + config encryption
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_admin_pool_status_never_echoes_secrets(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    admin = await _admin_user(db, email="pool-admin@example.com")
    await config_service.set_config(
        db,
        "solve_model_pool",
        [
            {
                "model": "m1",
                "label": "主池",
                "base_url": "https://secret.example.com/v1",
                "api_key": "sk-secret",
                "max_concurrency": 3,
                "enable_thinking": True,
            }
        ],
    )
    await db.commit()
    pool.bump_inflight("主池", 2)
    app = _admin_app(session_factory, _auth_context(admin))
    async with _client(app) as client:
        resp = await client.get("/api/v1/admin/solve/pool-status")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["configured"] is True
    row = data["entries"][0]
    assert row["label"] == "主池"
    assert row["inflight"] == 2
    assert row["max_concurrency"] == 3
    assert row["enable_thinking"] is True
    assert row["has_own_endpoint"] is True
    assert row["has_own_key"] is True
    body = resp.text
    assert "secret.example.com" not in body
    assert "sk-secret" not in body


@pytest.mark.asyncio
async def test_admin_delete_channel_audits_and_removes(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    admin = await _admin_user(db, email="del-admin@example.com")
    channel = ModelChannel(
        name="待删通道",
        provider="zhipu",
        model="glm-4",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        key_encrypted="encrypted-blob",
    )
    db.add(channel)
    await db.commit()
    app = _admin_app(session_factory, _auth_context(admin))
    async with _client(app) as client:
        resp = await client.delete(f"/api/v1/admin/channels/{channel.id}")
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["deleted"] is True
        missing = await client.delete(f"/api/v1/admin/channels/{uuid.uuid4()}")
        assert missing.status_code == 404
    # 端点在独立会话提交删除；用全新会话直查库，避免本会话旧对象懒加载。
    async with session_factory() as verify:
        assert await verify.get(ModelChannel, channel.id) is None
    rows = (
        await db.execute(
            select(AuditLog).where(AuditLog.action == AuditAction.CHANNEL_DELETE)
        )
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].actor_user_id == admin.id
    assert rows[0].target_type == "model_channel"
    detail = rows[0].detail_json or {}
    assert detail.get("name") == "待删通道"
    # 审计不记 Key 与地址。
    assert "encrypted-blob" not in json.dumps(detail, ensure_ascii=False)
    assert "bigmodel" not in json.dumps(detail, ensure_ascii=False)


@pytest.mark.asyncio
async def test_pool_keys_encrypted_at_rest_and_masked_in_admin_list(
    db: AsyncSession,
) -> None:
    await config_service.set_config(
        db, "solve_model_pool", [{"model": "m1", "api_key": "sk-plain"}]
    )
    await db.commit()
    from app.models.site_config import SiteConfig

    row = await db.scalar(select(SiteConfig).where(SiteConfig.key == "solve_model_pool"))
    assert row is not None
    stored = row.value[0]["api_key"]
    assert stored != "sk-plain", "池内 Key 必须加密落库"
    entries = await pool.solve_pool_entries(db)
    assert entries[0]["api_key"] == "sk-plain"  # 读取解密可用
    listed = await config_service.list_admin(db)
    pool_row = next(item for item in listed if item["key"] == "solve_model_pool")
    assert pool_row["value"][0]["api_key"] == config_service.MASK
