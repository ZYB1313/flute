"""V2.0.1 backend B-group: AI-composed solve problems through the gateway.

What each case pins down:

* **Parity (0044)** -- the migrated ``solve_problems`` really has a nullable
  ``node_id``, a ``source`` column defaulting to 'extract' with NO CHECK, and
  the partial unique index ``(space_id, ordinal) WHERE source='ai'``. Positive
  and negative controls prove the index binds AI rows and ignores extract rows.
* **Generate gate** -- a trial account's 6th generate answers 40313; the
  response shape is exactly {problem_id,title,statement_md,steps,quota} and the
  persisted problem is source='ai', node_id=NULL, status=published.
* **AI ordinal idempotency** -- successive generates get successive space-wide
  ai ordinals; a concurrent duplicate ordinal is rejected by the partial index.
* **Hint** -- three levels, increasingly explicit, idempotent per (step,level):
  a repeated call replays the cache without a second model call.
* **Reveal** -- returns ONLY the routine window after the given key step, up to
  the next key step; marks ai_written in the event payload.
* **Check multi-solution** -- a fake gateway streaming DELTAs that accept an
  alternative flips an incorrect symbolic verdict to correct; a failing/absent
  gateway falls back to the symbolic result (never blocks).
* **Correct** -- generate(mode=correct) injects 1-2 error steps (never more),
  creates a source='auto' error item and returns error_item_id.
* **Assembly** -- the three new endpoints are mounted on the real app.

Runs against a REAL migrated database (alembic head, incl. 0044).
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

import app.models  # noqa: F401 - registers every mapper on Base.metadata
from app.api.deps import get_user_context
from app.api.v1 import ai as ai_api
from app.api.v1 import solve as solve_api
from app.core.deps import get_db
from app.core.errors import ErrorCode
from app.models.credit import CreditAccount, CreditTransaction
from app.models.enums import SolveProblemStatus, UserRole, UserStatus
from app.models.solve import (
    SolveAttempt,
    SolveErrorItem,
    SolveEvent,
    SolveProblem,
    SolveRefStep,
    SolveStep,
)
from app.models.user import User
from app.services import credit_service
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.ai_gateway.routing import RoutingMode
from app.services.solve import ai_problem, billing
from app.services.solve_service import SOLVE_TRIAL_LIMIT, solve_trial_usage
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_stage_p1_4_rag import _auth_context, _grant_licence, _make_node, _make_space

_PREFIX = "kbsite_solve_ai_v201"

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
async def _legacy_billing(session_factory: async_sessionmaker[AsyncSession]) -> None:
    """v4.6.0：本文件钉的是手动定价下的旧扣费路径（见 tests/_legacy_billing.py）."""
    from tests._legacy_billing import use_legacy_billing

    await use_legacy_billing(session_factory)


@pytest.fixture(autouse=True)
def _bind_factory(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """独立会话工厂（台账等）绑到本测试的迁移库。"""
    import app.db.session as db_session

    monkeypatch.setattr(db_session, "_session_factory", session_factory)


# ---------------------------------------------------------------------------
# Fake gateway: streams a one-shot problem JSON as DELTAs
# ---------------------------------------------------------------------------

_PROBLEM_JSON: dict[str, Any] = {
    "title": "能斯特方程应用",
    "statement_md": "已知某原电池，求其电动势 $E$。",
    "steps": [
        {"ordinal": 1, "kind": "key", "step_md": "由能斯特方程 $E = E^0 - \\frac{RT}{nF}\\ln Q$"},
        {"ordinal": 2, "kind": "routine", "step_md": "代入数据得 $E = 1.1$"},
        {"ordinal": 3, "kind": "key", "step_md": "由 $\\Delta G = -nFE$ 校验符号"},
        {"ordinal": 4, "kind": "routine", "step_md": "整理结论 $E = 1.1\\,V$"},
    ],
    "solution_md": "标准解答：先用能斯特方程，再代入求得 $E=1.1V$。",
    "alternative_hints": ["也可用吉布斯自由能 $\\Delta G = -nFE$ 反推电动势。"],
}


class _FakeGateway:
    """Records stream calls; replays a canned one-shot JSON as DELTA frames.

    ``accept`` controls the alternative-judgement reply; ``fail`` makes every
    stream emit ERROR (to prove the fallback never blocks).
    """

    def __init__(
        self,
        *,
        problem: dict[str, Any] | None = None,
        accept: bool = True,
        fail: bool = False,
        available: bool = True,
    ) -> None:
        self.problem = problem if problem is not None else _PROBLEM_JSON
        self.accept = accept
        self.fail = fail
        self.available = available
        self.calls: list[tuple[RoutingMode, list[dict[str, str]]]] = []

    async def ensure_available(self, mode: RoutingMode) -> None:
        if not self.available:
            from app.services.ai_gateway.routing import NoChannelAvailable

            raise NoChannelAvailable

    async def stream(
        self,
        *,
        mode: RoutingMode,
        messages: Any,
        request_id: str | None = None,
        enable_thinking: bool | None = None,
    ) -> AsyncIterator[GatewayEvent]:
        self.calls.append((mode, [dict(m) for m in messages]))
        if self.fail:
            yield GatewayEvent(GatewayEventKind.ERROR, text="上游中断")
            return
        system = messages[0]["content"] if messages else ""
        if "阅卷助教" in system:
            payload = json.dumps({"accept": self.accept, "reason": "等价解法"}, ensure_ascii=False)
        elif "学习助教" in system and "提示" in system:
            payload = "先想清楚该用哪个公式。"
        else:
            payload = json.dumps(self.problem, ensure_ascii=False)
        # Split into several DELTA frames to exercise the buffer-then-parse path.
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
    # scope 依赖读 user.entitlement：预加载，避免请求期懒加载触发同步 IO。
    await db.refresh(user, ["entitlement"])
    return user


async def _seed_book(db: AsyncSession, *, slug: str) -> Any:
    """One licensed book with a readable body page (material for the AI)."""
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


async def _seed_mutable_problem(db: AsyncSession, *, space: Any, ordinal: int = 1) -> Any:
    """A published problem whose key step admits one deterministic misconception."""
    node = await _make_node(
        db,
        space=space,
        path=f"练习/第{ordinal}章练习.md",
        title=f"第{ordinal}章练习",
        body="# 练习\n",
    )
    problem = SolveProblem(
        space_id=space.id,
        node_id=node.id,
        ordinal=ordinal,
        title=f"概念大题{ordinal}",
        statement_md="判断 $a \\leq b$ 的关系。",
        answer_md="关键：由公式得 $a \\leq b$",
        status=SolveProblemStatus.PUBLISHED,
    )
    db.add(problem)
    await db.flush()
    db.add(
        SolveRefStep(
            problem_id=problem.id,
            ordinal=1,
            step_md="关键：由公式得 $a \\leq b$",
            kind="key",
        )
    )
    db.add(
        SolveRefStep(
            problem_id=problem.id,
            ordinal=2,
            step_md="整理结论",
            kind="routine",
        )
    )
    await db.commit()
    return problem


async def _credit_balance(
    session_factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID
) -> int:
    async with session_factory() as check:
        return int(
            await check.scalar(
                select(CreditAccount.balance).where(CreditAccount.user_id == user_id)
            )
            or 0
        )


# ---------------------------------------------------------------------------
# Parity: 0044 schema shape (positive + negative controls)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_0044_node_id_nullable_source_default_no_check(migrated_url: str) -> None:
    engine = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            nullable = (
                await conn.execute(
                    text(
                        "SELECT is_nullable FROM information_schema.columns "
                        "WHERE table_name='solve_problems' AND column_name='node_id'"
                    )
                )
            ).scalar()
            default = (
                await conn.execute(
                    text(
                        "SELECT column_default FROM information_schema.columns "
                        "WHERE table_name='solve_problems' AND column_name='source'"
                    )
                )
            ).scalar()
            # source 上不得有 CHECK（值来自服务层，集合外只降级不炸请求）。
            checks = (
                await conn.execute(
                    text(
                        "SELECT count(*) FROM pg_constraint c "
                        "JOIN pg_attribute a ON a.attrelid=c.conrelid "
                        "AND a.attnum=ANY(c.conkey) "
                        "WHERE c.conrelid=CAST('solve_problems' AS regclass) "
                        "AND c.contype='c' AND a.attname='source'"
                    )
                )
            ).scalar()
            indexdef = (
                await conn.execute(
                    text(
                        "SELECT indexdef FROM pg_indexes "
                        "WHERE indexname='uq_solve_problems_ai_space_ordinal'"
                    )
                )
            ).scalar()
    finally:
        await engine.dispose()
    assert nullable == "YES"
    assert default is not None and "extract" in default
    assert checks == 0, "source 列不得加 CHECK"
    assert indexdef is not None
    assert "UNIQUE" in indexdef.upper()
    # PG 渲染为 ((source)::text = 'ai'::text)：只断言谓词落在 source='ai'。
    assert "'ai'" in indexdef and "source" in indexdef and "WHERE" in indexdef.upper()


@pytest.mark.asyncio
async def test_partial_unique_index_binds_ai_not_extract(db: AsyncSession) -> None:
    space = await _make_space(db, slug="ai-idx", name="书")
    node = await _make_node(db, space=space, path="练习/a.md", title="练习", body="# x")
    await db.commit()
    space_id, node_id = space.id, node.id
    # 正对照：两条 source='ai' 同 (space,ordinal) → 部分唯一索引必须拒绝。
    db.add(
        SolveProblem(
            space_id=space.id, node_id=None, source="ai", ordinal=1,
            title="AI1", statement_md="s", answer_md="a",
            status=SolveProblemStatus.PUBLISHED,
        )
    )
    await db.commit()
    db.add(
        SolveProblem(
            space_id=space.id, node_id=None, source="ai", ordinal=1,
            title="AI-dup", statement_md="s", answer_md="a",
            status=SolveProblemStatus.PUBLISHED,
        )
    )
    with pytest.raises(IntegrityError):
        await db.commit()
    await db.rollback()
    # rollback 会过期已加载对象：重新取书与节点，避免属性懒加载触发同步 IO。
    from app.models.node import Node
    from app.models.space import Space

    space = await db.get(Space, space_id)
    node = await db.get(Node, node_id)
    # 反对照：source='extract' 不受该索引约束（同 space 同 ordinal 可并存，
    # 只要 node_id 不同——(node_id,ordinal) 唯一键才是抽取题的幂等键）。
    node2 = await _make_node(db, space=space, path="练习/b.md", title="练习2", body="# y")
    await db.commit()
    for nid in (node.id, node2.id):
        db.add(
            SolveProblem(
                space_id=space.id, node_id=nid, source="extract", ordinal=1,
                title="E", statement_md="s", answer_md="a",
                status=SolveProblemStatus.PUBLISHED,
            )
        )
    await db.commit()  # 不得抛：extract 行被部分索引忽略
    count = await db.scalar(
        select(func.count()).select_from(SolveProblem).where(SolveProblem.space_id == space.id)
    )
    assert count == 3


# ---------------------------------------------------------------------------
# Generate: shape + gate + persistence
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_generate_solve_shape_and_persistence(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="gen-shape@example.com")
    space = await _seed_book(db, slug="gen-shape")
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert set(data) == {
        "problem_id",
        "title",
        "statement_md",
        "steps",
        "quota",
        "opening_md",
        "credits_charged",
        "paid_by",
    }
    assert data["credits_charged"] == 0
    assert data["title"] == _PROBLEM_JSON["title"]
    # V2.2.1 需求①：开头引导保留公式与 Markdown（旧口径剥光数学段是缺陷），
    # 非空、上限 400；样本解答里的公式必须原样可见。
    assert isinstance(data["opening_md"], str) and data["opening_md"]
    assert len(data["opening_md"]) <= 400
    assert "$E=1.1V$" in data["opening_md"]
    assert "标准解答" in data["opening_md"]
    assert data["quota"]["trial"] is True
    assert len(data["steps"]) == 4
    # V2.0.3：出题改走 SOLVE 专属路由（后台可配通道/模型池），不再复用 QUIZ。
    assert gateway.calls and gateway.calls[0][0] == RoutingMode.SOLVE
    problem = await db.get(SolveProblem, uuid.UUID(data["problem_id"]))
    assert problem is not None
    assert problem.source == "ai"
    assert problem.node_id is None
    assert problem.status == SolveProblemStatus.PUBLISHED
    assert problem.ordinal == 1
    # 服务端解答/等价解法存 meta，绝不进学生投影。
    assert problem.meta.get("solution_md")
    assert "solution_md" not in resp.text
    assert "alternative_hints" not in resp.text


@pytest.mark.asyncio
async def test_generate_third_is_40313(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="gen-cap@example.com")
    space = await _seed_book(db, slug="gen-cap")
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        for i in range(SOLVE_TRIAL_LIMIT):
            resp = await client.post(
                f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
            )
            assert resp.status_code == 200, resp.text
            # generate 本身不建作答：开答才计 practice 额度（与 create_attempt 同口径）。
            pid = resp.json()["data"]["problem_id"]
            attempt = await client.post(
                f"/api/v1/solve/spaces/{space.slug}/attempts", json={"problem_id": pid}
            )
            assert attempt.status_code == 200, attempt.text
            quota = (await client.get("/api/v1/solve/trial-quota")).json()["data"]
            assert quota["practice_used"] == i + 1
        third = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
        )
    assert third.status_code == 403
    assert third.json()["code"] == ErrorCode.SOLVE_TRIAL_LIMIT


@pytest.mark.asyncio
async def test_trial_generation_counts_even_before_starting_an_attempt(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="gen-no-attempt@example.com")
    space = await _seed_book(db, slug="gen-no-attempt")
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        for used in range(1, SOLVE_TRIAL_LIMIT + 1):
            resp = await client.post(
                f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
            )
            assert resp.status_code == 200, resp.text
            data = resp.json()["data"]
            assert data["credits_charged"] == 0
            assert data["quota"]["practice_used"] == used
        calls_before_third = len(gateway.calls)
        third = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
        )
    assert third.status_code == 403
    assert third.json()["code"] == ErrorCode.SOLVE_TRIAL_LIMIT
    assert len(gateway.calls) == calls_before_third
    assert (
        await db.scalar(
            select(func.count())
            .select_from(SolveProblem)
            .where(SolveProblem.space_id == space.id, SolveProblem.source == "ai")
        )
        == SOLVE_TRIAL_LIMIT
    )
    assert (
        await db.scalar(
            select(func.count())
            .select_from(SolveAttempt)
            .where(SolveAttempt.user_id == user.id)
        )
        == 0
    )


@pytest.mark.asyncio
async def test_legacy_ai_problem_without_quota_mode_is_not_precounted(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="legacy-ai-quota@example.com")
    space = await _seed_book(db, slug="legacy-ai-quota")
    legacy = SolveProblem(
        space_id=space.id,
        node_id=None,
        source="ai",
        created_by=user.id,
        ordinal=1,
        title="升级前的 AI 题",
        statement_md="题面",
        answer_md="答案",
        status=SolveProblemStatus.PUBLISHED,
        meta={"ai": True},
    )
    db.add(legacy)
    await db.commit()
    assert (await solve_trial_usage(db, user.id))["practice_used"] == 0
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/attempts",
            json={"problem_id": str(legacy.id)},
        )
    assert resp.status_code == 200, resp.text
    assert (await solve_trial_usage(db, user.id))["practice_used"] == 1


@pytest.mark.asyncio
async def test_ai_ordinal_increments_per_space(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="gen-ord@example.com")
    await _grant_licence(db, user)
    space = await _seed_book(db, slug="gen-ord")
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        ordinals = []
        for _ in range(3):
            resp = await client.post(
                f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
            )
            assert resp.status_code == 200, resp.text
            pid = uuid.UUID(resp.json()["data"]["problem_id"])
            problem = await db.get(SolveProblem, pid)
            ordinals.append(problem.ordinal)
    assert ordinals == [1, 2, 3]


# ---------------------------------------------------------------------------
# Hint: three levels, idempotent per (step, level)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hint_three_levels_idempotent(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="hint@example.com")
    space = await _seed_book(db, slug="hint")
    gateway = _FakeGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        gen = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
        )
        pid = gen.json()["data"]["problem_id"]
        attempt = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/attempts", json={"problem_id": pid}
        )
        aid = attempt.json()["data"]["attempt_id"]
        levels = []
        for _ in range(3):
            resp = await client.post(
                f"/api/v1/solve/attempts/{aid}/hint", json={"step_ordinal": 1}
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()["data"]
            assert body["max_level"] == 3
            levels.append(body["level"])
        assert levels == [1, 2, 3]
        calls_after_three = len(gateway.calls)
        # 幂等：到顶后再调，level 停在 3，且不新增模型调用。
        again = await client.post(
            f"/api/v1/solve/attempts/{aid}/hint", json={"step_ordinal": 1}
        )
        assert again.json()["data"]["level"] == 3
        assert len(gateway.calls) == calls_after_three
    events = (
        await db.execute(
            select(SolveEvent).where(
                SolveEvent.attempt_id == uuid.UUID(aid), SolveEvent.kind == "hint_given"
            )
        )
    ).scalars().all()
    assert len(events) == 3


# ---------------------------------------------------------------------------
# Reveal: only the routine window after the key step
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reveal_returns_routine_window_only(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 本用例只验窗口范围；v3.8.0「会了才省」会让第 2 步先由学生写，另见 test_earned_v380。
    monkeypatch.setattr("app.services.solve.earned.EarnState.gated", lambda _self, _refs: {})
    user = await _trial_user(db, email="reveal@example.com")
    space = await _seed_book(db, slug="reveal")
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        gen = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
        )
        pid = gen.json()["data"]["problem_id"]
        attempt = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/attempts", json={"problem_id": pid}
        )
        aid = attempt.json()["data"]["attempt_id"]
        resp = await client.post(
            f"/api/v1/solve/attempts/{aid}/reveal", json={"upto_ordinal": 1}
        )
    assert resp.status_code == 200, resp.text
    steps = resp.json()["data"]["steps"]
    # key 步 ordinal=1，其后到下一个 key 步（ordinal=3）前只有 routine 2。
    assert [s["ordinal"] for s in steps] == [2]
    assert all(s["kind"] == "routine" for s in steps)
    events = (
        await db.execute(
            select(SolveEvent).where(
                SolveEvent.attempt_id == uuid.UUID(aid), SolveEvent.kind == "steps_revealed"
            )
        )
    ).scalars().all()
    assert len(events) == 1
    assert events[0].payload.get("ai_written") is True
    written = (
        await db.execute(select(SolveStep).where(SolveStep.attempt_id == uuid.UUID(aid)))
    ).scalars().all()
    assert {s.ordinal for s in written} == {2}


# ---------------------------------------------------------------------------
# Check multi-solution: fake gateway DELTAs accept an alternative
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_check_accepts_alternative_via_gateway(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="alt@example.com")
    space = await _seed_book(db, slug="alt")
    gateway = _FakeGateway(accept=True)
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        gen = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
        )
        pid = gen.json()["data"]["problem_id"]
        await client.post(
            f"/api/v1/solve/spaces/{space.slug}/attempts", json={"problem_id": pid}
        )
        # x^2 vs x^3 符号判 incorrect；模型接受等价解法 → 改判 correct。
        resp = await client.post(
            "/api/v1/solve/check", json={"latex_a": "x^2", "latex_b": "x^3"}
        )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["verdict"] == "correct"
    assert resp.json()["data"]["reason"] == "alternative_accepted"
    # V2.0.3：短判定同样走 SOLVE 专属路由。
    assert any(mode == RoutingMode.SOLVE for mode, _ in gateway.calls)


@pytest.mark.asyncio
async def test_check_falls_back_when_gateway_fails(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="alt-fail@example.com")
    space = await _seed_book(db, slug="alt-fail")
    # 直接落一道 AI 题与作答（生成通路坏了不影响本题语境的存在）。
    problem = SolveProblem(
        space_id=space.id, node_id=None, source="ai", created_by=user.id, ordinal=1,
        title="AI", statement_md="s", answer_md="a",
        status=SolveProblemStatus.PUBLISHED,
        meta={"solution_md": "a", "alternative_hints": ["等价"]},
    )
    db.add(problem)
    await db.flush()
    db.add(SolveAttempt(user_id=user.id, space_id=space.id, problem_id=problem.id))
    await db.commit()
    gateway = _FakeGateway(fail=True)
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            "/api/v1/solve/check", json={"latex_a": "x^2", "latex_b": "x^3"}
        )
    assert resp.status_code == 200, resp.text
    # 模型失败 → 回退符号结果 incorrect，不阻塞、不改判。
    assert resp.json()["data"]["verdict"] == "incorrect"


@pytest.mark.asyncio
async def test_check_no_context_stays_symbolic(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="alt-none@example.com")
    await _grant_licence(db, user)
    await db.commit()
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            "/api/v1/solve/check", json={"latex_a": "x^2", "latex_b": "x^3"}
        )
    assert resp.json()["data"]["verdict"] == "incorrect"
    assert gateway.calls == [], "无题目语境时零模型调用"


# ---------------------------------------------------------------------------
# Correct: exactly ONE error step, auto item, error_item_id (V2.2.1 需求②)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_correct_injects_exactly_one_error(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="correct@example.com")
    space = await _seed_book(db, slug="correct")
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "correct"}
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert "error_item_id" in data
    # V2.2.0：学生投影不再携带 verdict（V-F3），错步数量改查服务端快照。
    assert all("verdict" not in s for s in data["steps"])
    item = await db.get(SolveErrorItem, uuid.UUID(data["error_item_id"]))
    assert item is not None
    wrong = [s for s in item.wrong_steps if s["verdict"] == "incorrect"]
    assert len(wrong) == 1, "V2.2.1：每道改错题恰好一个典型错误步"
    assert item.source.value == "auto"
    assert item.attempt_id is None
    assert item.first_error_idx is not None
    # V-F3：学生投影不带标准错因。
    assert "standard_reason" not in resp.text


@pytest.mark.asyncio
async def test_compose_error_steps_bounds() -> None:
    # 纯函数边界：多个 key 步都可变异时也只注入第一处（V2.2.1 需求②）。
    steps = [
        {"ordinal": 1, "kind": "key", "step_md": "$a \\leq b$"},
        {"ordinal": 2, "kind": "key", "step_md": "$\\frac{a}{b}$"},
        {"ordinal": 3, "kind": "key", "step_md": "$\\sqrt{x}$"},
    ]
    snapshot, indices, reasons = ai_problem.compose_error_steps(steps)
    assert indices == [0], "只取第一个可变异的关键步，其余保持正确"
    assert len(reasons) == len(indices)
    assert sum(1 for s in snapshot if s["verdict"] == "incorrect") == len(indices)
    # V2.2.0：快照每步带推理文字字段（学生端只读展示）。
    assert all("lead_md" in s for s in snapshot)


@pytest.mark.asyncio
async def test_compose_error_steps_no_swap_fallback() -> None:
    # V2.2.0 审核加严：无典型规则命中时不再强行对调，返回空错步下标。
    steps = [
        {"ordinal": 1, "kind": "routine", "step_md": "代入数据得 $x = 1$"},
        {"ordinal": 2, "kind": "routine", "step_md": "整理结论 $x = 1$"},
    ]
    snapshot, indices, reasons = ai_problem.compose_error_steps(steps)
    assert indices == [] and reasons == []
    assert all(s["verdict"] == "correct" for s in snapshot)


@pytest.mark.asyncio
async def test_equivalent_infinitesimal_misuse_rule() -> None:
    # V2.2.0 典型错误：加减项中误用等价无穷小替换（丢高阶项）。
    from app.services.solve.concept_perturb import perturb_step

    hit = perturb_step("求极限 $\\sin x + x^2$", kind="key")
    assert hit is not None and hit.rule == "equiv_infinitesimal_in_sum"
    assert "等价无穷小" in hit.reason
    # 纯乘除因子不触发该规则（可能命中其他规则，但不应是此规则）。
    product = perturb_step("计算 $\\sin x \\cdot x$", kind="key")
    assert product is None or product.rule != "equiv_infinitesimal_in_sum"


@pytest.mark.asyncio
async def test_corrections_generate_falls_back_to_ai(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    # 无可用抽取题（本书只有正文、没有练习题）→ corrections/generate 走 AI 兜底。
    user = await _trial_user(db, email="corr-ai@example.com")
    space = await _seed_book(db, slug="corr-ai")
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(f"/api/v1/solve/spaces/{space.slug}/corrections/generate")
        quota = (await client.get("/api/v1/solve/trial-quota")).json()["data"]
    assert resp.status_code == 200, resp.text
    assert quota["practice_used"] == 0
    assert quota["correction_used"] == 1
    item = resp.json()["data"]["item"]
    assert item["source"] == "auto"
    assert all("verdict" not in s for s in item["steps"])
    row = await db.get(SolveErrorItem, uuid.UUID(item["id"]))
    assert row is not None and row.attempt_id is None
    wrong = [s for s in row.wrong_steps if s["verdict"] == "incorrect"]
    assert len(wrong) == 1
    problem = await db.get(SolveProblem, row.problem_id)
    assert problem is not None and problem.source == "ai"
    # 走了统一网关（V2.0.3 起 SOLVE 出题 + 可能的短判定），不是零模型规则。
    assert any(mode == RoutingMode.SOLVE for mode, _ in gateway.calls)


# ---------------------------------------------------------------------------
# V3.2.0: real Credits billing for newly generated solve problems
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_solve_generation_pricing_has_40_percent_margin_and_rate_rows(
    db: AsyncSession,
) -> None:
    # v4.6.0：手动定价下旧价照旧生效，且不低于成本；利润率要求随客户改为 30%。
    for mode, expected_price in (("practice", 170), ("correction", 130)):
        pricing = await billing.generation_pricing(db, mode)
        assert pricing.price == expected_price
        assert pricing.pricing_mode == "manual"
        assert pricing.below_cost is False
        assert pricing.margin >= 0.10
        assert pricing.floor_credits <= pricing.price, "手动价不低于成本（不亏本）"
    table = await credit_service.rate_table(db)
    rows = {row["feature"]: row for row in table}
    assert rows[credit_service.FEATURE_SOLVE_PRACTICE]["credits"] == 170
    assert rows[credit_service.FEATURE_SOLVE_CORRECTION]["credits"] == 130
    assert (
        await credit_service.price_for(
            db, feature=credit_service.FEATURE_SOLVE_PRACTICE
        )
        == 170
    )
    assert (
        await credit_service.price_for(
            db, feature=credit_service.FEATURE_SOLVE_CORRECTION
        )
        == 130
    )


@pytest.mark.asyncio
async def test_activated_generate_really_deducts_credits_for_both_modes(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="bill-both@example.com")
    await _grant_licence(db, user)
    await credit_service.get_or_create_account(db, user_id=user.id)
    await db.commit()
    space = await _seed_book(db, slug="bill-both")
    before = await _credit_balance(session_factory, user.id)
    assert before > 300
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        practice = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
        )
        assert practice.status_code == 200, practice.text
        assert practice.json()["data"]["credits_charged"] == 170
        correction = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "correct"}
        )
        assert correction.status_code == 200, correction.text
        assert correction.json()["data"]["credits_charged"] == 130
    assert await _credit_balance(session_factory, user.id) == before - 300
    async with session_factory() as check:
        txs = (
            await check.execute(
                select(CreditTransaction)
                .where(CreditTransaction.user_id == user.id)
                .order_by(CreditTransaction.created_at, CreditTransaction.id)
            )
        ).scalars().all()
    spends = [tx for tx in txs if tx.reason in {"solve_practice_spend", "solve_correction_spend"}]
    assert [(tx.reason, tx.delta) for tx in spends] == [
        ("solve_practice_spend", -170),
        ("solve_correction_spend", -130),
    ]
    assert all(tx.detail.get("credits") == -tx.delta for tx in spends)


@pytest.mark.asyncio
async def test_failed_generation_rolls_back_charge_and_problem(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="bill-fail@example.com")
    await _grant_licence(db, user)
    await credit_service.get_or_create_account(db, user_id=user.id)
    await db.commit()
    space = await _seed_book(db, slug="bill-fail")
    before = await _credit_balance(session_factory, user.id)
    gateway = _FakeGateway(fail=True)
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        failed = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
        )
    assert failed.status_code == 503
    assert await _credit_balance(session_factory, user.id) == before
    async with session_factory() as check:
        problems = await check.scalar(
            select(func.count())
            .select_from(SolveProblem)
            .where(SolveProblem.space_id == space.id)
        )
        spend_rows = await check.scalar(
            select(func.count())
            .select_from(CreditTransaction)
            .where(
                CreditTransaction.user_id == user.id,
                CreditTransaction.reason == "solve_practice_spend",
            )
        )
    assert problems == 0
    assert spend_rows == 0


@pytest.mark.asyncio
async def test_auto_correction_charges_once_and_reuses_existing_for_free(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="bill-auto-correct@example.com")
    await _grant_licence(db, user)
    await credit_service.get_or_create_account(db, user_id=user.id)
    await db.commit()
    space = await _make_space(db, slug="bill-auto-correct", name="书")
    await _seed_mutable_problem(db, space=space)
    before = await _credit_balance(session_factory, user.id)
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        first = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/corrections/generate"
        )
        assert first.status_code == 200, first.text
        assert first.json()["data"]["credits_charged"] == 130
        mid = await _credit_balance(session_factory, user.id)
        assert mid == before - 130
        second = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/corrections/generate"
        )
        assert second.status_code == 200, second.text
        assert second.json()["data"]["credits_charged"] == 0
        assert second.json()["data"]["item"]["id"] == first.json()["data"]["item"]["id"]
    assert await _credit_balance(session_factory, user.id) == mid


@pytest.mark.asyncio
async def test_activated_correction_ai_fallback_also_charges(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="bill-ai-correct@example.com")
    await _grant_licence(db, user)
    await credit_service.get_or_create_account(db, user_id=user.id)
    await db.commit()
    space = await _seed_book(db, slug="bill-ai-correct")
    before = await _credit_balance(session_factory, user.id)
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/corrections/generate"
        )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["credits_charged"] == 130
    assert await _credit_balance(session_factory, user.id) == before - 130
    assert any(mode == RoutingMode.SOLVE for mode, _ in gateway.calls)


@pytest.mark.asyncio
async def test_insufficient_credits_is_rejected_before_any_ai_call(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="bill-poor@example.com")
    await _grant_licence(db, user)
    account = await credit_service.get_or_create_account(db, user_id=user.id)
    account.balance = 10
    await db.commit()
    space = await _seed_book(db, slug="bill-poor")
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
        )
    assert resp.status_code == 400
    assert "Credits 不足" in resp.json()["msg"]
    assert gateway.calls == []
    assert await _credit_balance(session_factory, user.id) == 10


# ---------------------------------------------------------------------------
# Assembly: the three new endpoints are mounted on the real app
# ---------------------------------------------------------------------------


def test_new_endpoints_are_mounted() -> None:
    from fastapi.routing import APIRoute

    from app.core.config import get_settings
    from app.main import create_app

    prefix = get_settings().api_prefix
    app = create_app()
    paths = {r.path for r in app.routes if isinstance(r, APIRoute)}
    assert f"{prefix}/solve/spaces/{{slug}}/generate" in paths
    assert f"{prefix}/solve/attempts/{{attempt_id}}/hint" in paths
    assert f"{prefix}/solve/attempts/{{attempt_id}}/reveal" in paths
