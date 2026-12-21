"""V2.1.1 backend regression: recent list, idea guidance, hint L3, explain tiers.

What each case pins down:

* **Recent (契约1)** -- GET /solve/recent returns problems/attempts/error_items
  across readable books, newest first, with space_slug/space_name/created_at;
  soft-deleted source nodes hide their problems; foreign private books and
  other users' rows never leak.
* **Newest first (需求4)** -- the book problem list puts freshly generated AI
  problems on top (created_at desc), extracted problems after them.
* **Idea (契约2)** -- POST /attempts/{id}/idea evaluates a partial idea with one
  guidance (never a verdict), idempotent per step, static fallback on failure.
* **Hint L3 (需求7/8)** -- hints work on ANY step; the third level writes the
  routine window up to the next key step (revealed/steps), cached replay carries
  the same payload; reveal accepts a routine anchor.
* **Explain tiers (契约5/需求13)** -- step2 accepts an optional level body (empty
  body stays compatible), appends explain_history per generation (cap 3), the
  projection exposes explanation_level, and the prompt says 「这道题的错因是」.
* **Symbolic hardening (需求9)** -- zero root degree and huge exponents degrade
  to uncertain instead of crashing the submit path; normal expressions still
  judge deterministically.

Runs against a REAL migrated database (alembic head, incl. 0048).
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
from sqlalchemy import delete, select, text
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
from app.models.enums import (
    SolveAttemptStatus,
    SolveErrorStage,
    SolveProblemStatus,
    SpaceVisibility,
    UserRole,
    UserStatus,
)
from app.models.solve import (
    SolveAttempt,
    SolveErrorItem,
    SolveEvent,
    SolveProblem,
    SolveRefStep,
)
from app.models.user import User
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.ai_gateway.routing import RoutingMode
from app.services.solve.latex_whitelist import WhitelistError, latex_to_sympy
from app.services.solve.symbolic import check_expressions
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_stage_p1_4_rag import _auth_context, _grant_licence, _make_node, _make_space

_PREFIX = "kbsite_solve_v211"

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
def _bind_factory(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """独立会话工厂（step2 持久化等）绑到本测试的迁移库。"""
    import app.db.session as db_session

    monkeypatch.setattr(db_session, "_session_factory", session_factory)


# ---------------------------------------------------------------------------
# Fake gateway: canned replies keyed by the system prompt
# ---------------------------------------------------------------------------

_FILL_TEXT = "1. 代入已知条件整理。\n2. 化简得到中间结果。"
_HINT_TEXT = "先想清楚该用哪个公式。"
_IDEA_TEXT = "思路方向是对的：先写出定义域需要满足的条件，再解不等式。"
_EXPLAIN_TEXT = "这道题的错因是把定义域条件写反了。"


class _FakeGateway:
    """Records stream calls; replies by system-prompt keyword.

    ``fill_text``/``idea_text`` override the canned short generations;
    ``fail_short`` makes every non-explain stream emit ERROR (fallback proof).
    """

    def __init__(
        self,
        *,
        fill_text: str = _FILL_TEXT,
        idea_text: str = _IDEA_TEXT,
        fail_short: bool = False,
    ) -> None:
        self.fill_text = fill_text
        self.idea_text = idea_text
        self.fail_short = fail_short
        self.calls: list[tuple[RoutingMode, list[dict[str, str]]]] = []

    async def ensure_available(self, mode: RoutingMode) -> None:
        return None

    async def stream(
        self,
        *,
        mode: RoutingMode,
        messages: Any,
        request_id: str | None = None,
        enable_thinking: bool | None = None,
    ) -> AsyncIterator[GatewayEvent]:
        self.calls.append((mode, [dict(m) for m in messages]))
        system = messages[0]["content"] if messages else ""
        is_explain = "这道题的错因是" in system
        if self.fail_short and not is_explain:
            yield GatewayEvent(GatewayEventKind.ERROR, text="上游中断")
            return
        if is_explain:
            payload = _EXPLAIN_TEXT
        elif "演算助教" in system:
            payload = self.fill_text
        elif "思路" in system:
            payload = self.idea_text
        elif "提示" in system:
            payload = _HINT_TEXT
        else:
            payload = json.dumps({"accept": True, "reason": "等价"}, ensure_ascii=False)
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


async def _seed_problem(
    db: AsyncSession,
    *,
    space: Any,
    title: str,
    source: str = "ai",
    node: Any = None,
    created_at: datetime | None = None,
    created_by: Any = None,
    with_refs: bool = True,
    ordinal: int = 1,
) -> SolveProblem:
    problem = SolveProblem(
        space_id=space.id,
        node_id=node.id if node is not None else None,
        source=source,
        created_by=created_by,
        ordinal=ordinal,
        title=title,
        statement_md=f"题面：{title}",
        answer_md="参考答案",
        status=SolveProblemStatus.PUBLISHED,
    )
    if created_at is not None:
        problem.created_at = created_at
    db.add(problem)
    await db.flush()
    if with_refs:
        db.add_all(
            [
                SolveRefStep(problem_id=problem.id, ordinal=1, step_md="关键一 $x=1$", kind="key"),
                SolveRefStep(
                    problem_id=problem.id, ordinal=2, step_md="常规二 $x+1$", kind="routine"
                ),
                SolveRefStep(
                    problem_id=problem.id, ordinal=3, step_md="常规三 $2x$", kind="routine"
                ),
                SolveRefStep(problem_id=problem.id, ordinal=4, step_md="关键四 $x=2$", kind="key"),
            ]
        )
    await db.commit()
    return problem


# ---------------------------------------------------------------------------
# Migration parity: 0048 explain_history
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_0048_explain_history_column(migrated_url: str) -> None:
    engine = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            nullable = (
                await conn.execute(
                    text(
                        "SELECT is_nullable FROM information_schema.columns "
                        "WHERE table_name='solve_error_items' AND column_name='explain_history'"
                    )
                )
            ).scalar()
            default = (
                await conn.execute(
                    text(
                        "SELECT column_default FROM information_schema.columns "
                        "WHERE table_name='solve_error_items' AND column_name='explain_history'"
                    )
                )
            ).scalar()
    finally:
        await engine.dispose()
    assert nullable == "NO"
    assert default is not None and "[]" in default


# ---------------------------------------------------------------------------
# Symbolic hardening (需求9): never a 500 from the whitelist pre-parse
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_symbolic_zero_root_and_huge_power_degrade() -> None:
    with pytest.raises(WhitelistError):
        latex_to_sympy(r"\sqrt[0]{x}")
    with pytest.raises(WhitelistError):
        latex_to_sympy("2^{999999}")
    result = await check_expressions(r"\sqrt[0]{x}", "x")
    assert result["verdict"] == "uncertain"
    result = await check_expressions("2^{999999}", "1")
    assert result["verdict"] == "uncertain"
    # 正常表达式不受守卫影响（确定性层原样）。
    result = await check_expressions(r"\sqrt{4}", "2")
    assert result["verdict"] == "correct"


# ---------------------------------------------------------------------------
# Newest first (需求4)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_problems_ai_newest_first(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="v211-order@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="v211-order", name="书")
    node = await _make_node(db, space=space, path="练习/a.md", title="练习", body="# x")
    now = datetime.now(UTC)
    await _seed_problem(
        db,
        space=space,
        title="旧AI题",
        created_by=user.id,
        created_at=now - timedelta(hours=2),
        with_refs=False,
    )
    await _seed_problem(
        db,
        space=space,
        title="新AI题",
        created_by=user.id,
        created_at=now,
        with_refs=False,
        ordinal=2,
    )
    await _seed_problem(
        db, space=space, title="抽取题", source="extract", node=node, with_refs=False
    )
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.get(f"/api/v1/solve/spaces/{space.slug}/problems")
    assert resp.status_code == 200, resp.text
    titles = [row["title"] for row in resp.json()["data"]["problems"]]
    assert titles == ["新AI题", "旧AI题", "抽取题"]


# ---------------------------------------------------------------------------
# Recent (契约1)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_recent_shapes_visibility_and_order(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="v211-recent@example.com")
    await _grant_licence(db, user)
    other = await _trial_user(db, email="v211-recent-other@example.com")
    space_a = await _make_space(db, slug="v211-ra", name="书A")
    space_b = await _make_space(db, slug="v211-rb", name="书B")
    private_foreign = await _make_space(db, slug="v211-rp", name="他人私有书")
    private_foreign.visibility = SpaceVisibility.PRIVATE
    private_foreign.owner_id = other.id
    node = await _make_node(db, space=space_a, path="练习/a.md", title="练习", body="# x")
    now = datetime.now(UTC)
    p_old = await _seed_problem(
        db,
        space=space_a,
        title="旧题",
        created_by=user.id,
        created_at=now - timedelta(hours=3),
        with_refs=False,
    )
    p_new = await _seed_problem(
        db, space=space_b, title="新题", created_by=user.id, created_at=now, with_refs=False
    )
    p_hidden = await _seed_problem(
        db,
        space=space_a,
        title="软删节点题",
        source="extract",
        node=node,
        created_at=now + timedelta(hours=1),
        with_refs=False,
    )
    p_foreign = await _seed_problem(
        db,
        space=private_foreign,
        title="他人私有题",
        created_by=other.id,
        created_at=now,
        with_refs=False,
    )
    node.deleted_at = now
    attempt_old = SolveAttempt(
        user_id=user.id,
        space_id=space_a.id,
        problem_id=p_old.id,
        status=SolveAttemptStatus.IN_PROGRESS,
        created_at=now - timedelta(hours=2),
    )
    attempt_new = SolveAttempt(
        user_id=user.id,
        space_id=space_b.id,
        problem_id=p_new.id,
        status=SolveAttemptStatus.IN_PROGRESS,
        created_at=now,
    )
    attempt_foreign = SolveAttempt(
        user_id=other.id,
        space_id=space_a.id,
        problem_id=p_old.id,
        status=SolveAttemptStatus.IN_PROGRESS,
        created_at=now + timedelta(hours=1),
    )
    db.add_all([attempt_old, attempt_new, attempt_foreign])
    item = SolveErrorItem(
        user_id=user.id,
        space_id=space_a.id,
        problem_id=p_old.id,
        wrong_steps=[{"ordinal": 1, "latex": "x", "verdict": "incorrect"}],
        first_error_idx=0,
        stage=SolveErrorStage.NONE,
        created_at=now,
    )
    item_hidden = SolveErrorItem(
        user_id=user.id,
        space_id=space_a.id,
        problem_id=p_hidden.id,
        wrong_steps=[{"ordinal": 1, "latex": "x", "verdict": "incorrect"}],
        first_error_idx=0,
        stage=SolveErrorStage.NONE,
        created_at=now + timedelta(hours=1),
    )
    db.add_all([item, item_hidden])
    await db.commit()
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.get("/api/v1/solve/recent")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert set(data) == {"problems", "attempts", "error_items"}
    # 新题在前；软删节点题与他人私有书不可见。
    titles = [row["title"] for row in data["problems"]]
    assert titles == ["新题", "旧题"]
    assert data["problems"][0]["space_slug"] == "v211-rb"
    assert data["problems"][0]["space_name"] == "书B"
    assert data["problems"][0]["created_at"]
    assert p_hidden.id not in {uuid.UUID(row["id"]) for row in data["problems"]}
    assert p_foreign.id not in {uuid.UUID(row["id"]) for row in data["problems"]}
    # 最近做过：本人两条，新在前，附 steps_done 与书目归属。
    assert [row["title"] for row in data["attempts"]] == ["新题", "旧题"]
    assert data["attempts"][0]["space_slug"] == "v211-rb"
    assert data["attempts"][0]["steps_done"] == 0
    assert data["attempts"][0]["status"] == "in_progress"
    assert str(attempt_foreign.id) not in {row["attempt_id"] for row in data["attempts"]}
    # 最近错题：软删节点题的错题不回显（V-F3 投影仍不含敏感列）。
    assert [row["problem_title"] for row in data["error_items"]] == ["旧题"]
    assert data["error_items"][0]["space_slug"] == "v211-ra"
    assert data["error_items"][0]["explanation_level"] == 0
    assert "first_error_idx" not in resp.text
    assert "standard_reason" not in resp.text


@pytest.mark.asyncio
async def test_recent_problems_limited_to_last_48_hours(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """Issue 3：最近新出只收 48h 内的题；书内列表/开题与 attempts/error_items 不受影响。"""
    user = await _trial_user(db, email="v211-recent-window@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="v211-recent-window", name="书")
    now = datetime.now(UTC)
    await _seed_problem(
        db,
        space=space,
        title="47小时新题",
        created_by=user.id,
        created_at=now - timedelta(hours=47),
        with_refs=False,
        ordinal=1,
    )
    stale = await _seed_problem(
        db,
        space=space,
        title="49小时旧题",
        created_by=user.id,
        created_at=now - timedelta(hours=49),
        with_refs=False,
        ordinal=2,
    )
    # 窗口外旧题的用户态数据：attempt 与 error_item 都不该被 48h 窗口误伤。
    db.add_all(
        [
            SolveAttempt(
                user_id=user.id,
                space_id=space.id,
                problem_id=stale.id,
                status=SolveAttemptStatus.IN_PROGRESS,
                created_at=now,
            ),
            SolveErrorItem(
                user_id=user.id,
                space_id=space.id,
                problem_id=stale.id,
                wrong_steps=[{"ordinal": 1, "latex": "x", "verdict": "incorrect"}],
                first_error_idx=0,
                stage=SolveErrorStage.NONE,
                created_at=now,
            ),
        ]
    )
    await db.commit()
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.get("/api/v1/solve/recent")
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        # 47h 保留、49h 被挡在「最近新出」之外。
        assert [row["title"] for row in data["problems"]] == ["47小时新题"]
        # 最近做过 / 最近错题不过 48h 窗口：旧题照常出现。
        assert [row["title"] for row in data["attempts"]] == ["49小时旧题"]
        assert [row["problem_title"] for row in data["error_items"]] == ["49小时旧题"]

        # 书内列表不设时间窗：新旧题都还能看到。
        listed = await client.get(f"/api/v1/solve/spaces/{space.slug}/problems")
        assert listed.status_code == 200, listed.text
        book_titles = [row["title"] for row in listed.json()["data"]["problems"]]
        assert set(book_titles) == {"47小时新题", "49小时旧题"}

        # 窗口外旧题仍可开答（开题接口只校验已发布，不校验 48h）。
        started = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/attempts",
            json={"problem_id": str(stale.id)},
        )
        assert started.status_code == 200, started.text
        assert started.json()["data"]["attempt_id"]


@pytest.mark.asyncio
async def test_recent_problems_cap_12_after_window_filter(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """Issue 3：先过 48h 窗口再 ORDER/LIMIT，12 道上限只数窗内新题。"""
    user = await _trial_user(db, email="v211-recent-cap@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="v211-recent-cap", name="书")
    now = datetime.now(UTC)
    for i in range(1, 14):
        await _seed_problem(
            db,
            space=space,
            title=f"窗内{i}",
            created_by=user.id,
            created_at=now - timedelta(minutes=i),
            with_refs=False,
            ordinal=i,
        )
    await _seed_problem(
        db,
        space=space,
        title="窗外旧题",
        created_by=user.id,
        created_at=now - timedelta(hours=49),
        with_refs=False,
        ordinal=14,
    )
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.get("/api/v1/solve/recent")
    assert resp.status_code == 200, resp.text
    titles = [row["title"] for row in resp.json()["data"]["problems"]]
    # 窗内最新 12 道按 created_at 倒序；第 13 道与窗外旧题都不能占掉名额。
    assert titles == [f"窗内{i}" for i in range(1, 13)]


@pytest.mark.asyncio
async def test_ai_solve_problems_are_strictly_account_scoped(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """v3.1.3：AI 题只在命制者账号的题单/最近列表出现，无主遗留题也不公开。"""
    owner = await _trial_user(db, email="v313-ai-owner@example.com")
    other = await _trial_user(db, email="v313-ai-other@example.com")
    await _grant_licence(db, owner)
    await _grant_licence(db, other)
    space = await _make_space(db, slug="v313-ai-scope", name="共享书")
    node = await _make_node(db, space=space, path="练习/v313.md", title="练习", body="# x")
    now = datetime.now(UTC)
    own = await _seed_problem(
        db, space=space, title="我的AI题", created_by=owner.id, created_at=now, with_refs=False
    )
    unowned = await _seed_problem(
        db,
        space=space,
        title="无主历史AI题",
        created_by=None,
        created_at=now,
        with_refs=False,
        ordinal=3,
    )
    extracted = await _seed_problem(
        db,
        space=space,
        title="抽取题",
        source="extract",
        node=node,
        with_refs=False,
        ordinal=1,
    )
    gateway = _FakeGateway()

    async with _client(_app(gateway, session_factory, _auth_context(owner))) as client:
        listed = (await client.get(f"/api/v1/solve/spaces/{space.slug}/problems")).json()["data"]
        recent = (await client.get("/api/v1/solve/recent")).json()["data"]
    own_titles = [row["title"] for row in listed["problems"]]
    assert set(own_titles) == {"我的AI题", "抽取题"}
    assert str(own.id) in {row["id"] for row in listed["problems"]}
    assert str(unowned.id) not in {row["id"] for row in listed["problems"]}
    assert {row["title"] for row in recent["problems"]} == {"我的AI题", "抽取题"}
    assert str(extracted.id) in {row["id"] for row in recent["problems"]}

    async with _client(_app(gateway, session_factory, _auth_context(other))) as client:
        listed = (await client.get(f"/api/v1/solve/spaces/{space.slug}/problems")).json()["data"]
        recent = (await client.get("/api/v1/solve/recent")).json()["data"]
    assert [row["title"] for row in listed["problems"]] == ["抽取题"]
    assert [row["title"] for row in recent["problems"]] == ["抽取题"]
    assert str(own.id) not in {row["id"] for row in listed["problems"]}
    assert str(unowned.id) not in {row["id"] for row in listed["problems"]}

    # 无主题被隐藏是严格隔离，不代表任何人都不能继续使用自己名下的题。
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(owner))) as client:
        started = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/attempts", json={"problem_id": str(own.id)}
        )
    assert started.status_code == 200, started.text


@pytest.mark.asyncio
async def test_foreign_or_unowned_ai_problem_is_404_on_every_student_entry(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """v3.1.3：他人/无主 AI 题不可开题，挂在名下的旧 attempt/error-item 也被隐藏。"""
    owner = await _trial_user(db, email="v313-ai-owner2@example.com")
    other = await _trial_user(db, email="v313-ai-other2@example.com")
    await _grant_licence(db, owner)
    await _grant_licence(db, other)
    space = await _make_space(db, slug="v313-ai-entries", name="共享书")
    now = datetime.now(UTC)
    foreign = await _seed_problem(
        db, space=space, title="别人的AI题", created_by=owner.id, created_at=now
    )
    unowned = await _seed_problem(
        db,
        space=space,
        title="无主AI题",
        created_by=None,
        created_at=now,
        ordinal=2,
    )
    bad_attempt = SolveAttempt(
        user_id=other.id,
        space_id=space.id,
        problem_id=foreign.id,
        status=SolveAttemptStatus.IN_PROGRESS,
    )
    bad_unowned_attempt = SolveAttempt(
        user_id=other.id,
        space_id=space.id,
        problem_id=unowned.id,
        status=SolveAttemptStatus.IN_PROGRESS,
    )
    bad_item = SolveErrorItem(
        user_id=other.id,
        space_id=space.id,
        problem_id=foreign.id,
        wrong_steps=[{"ordinal": 1, "latex": "wrong", "verdict": "incorrect"}],
        first_error_idx=0,
        stage=SolveErrorStage.LOCATED,
    )
    db.add_all([bad_attempt, bad_unowned_attempt, bad_item])
    await db.commit()

    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(other))) as client:
        for pid in (foreign.id, unowned.id):
            resp = await client.post(
                f"/api/v1/solve/spaces/{space.slug}/attempts", json={"problem_id": str(pid)}
            )
            assert resp.status_code == 404
        for suffix, body in [
            (f"attempts/{bad_attempt.id}/hint", {"step_ordinal": 1}),
            (f"attempts/{bad_unowned_attempt.id}/hint", {"step_ordinal": 1}),
            (f"attempts/{bad_attempt.id}/reveal", {"upto_ordinal": 1}),
            (f"error-items/{bad_item.id}/hint", {}),
            (f"error-items/{bad_item.id}/step1", {"first_error_idx": 0}),
            (f"error-items/{bad_item.id}/step2", {}),
        ]:
            resp = await client.post(f"/api/v1/solve/{suffix}", json=body)
            assert resp.status_code == 404, f"{suffix}: {resp.status_code} {resp.text}"

        # /check 的最近作答语境也只能取到本人可见题；越权 attempt 不能触发模型判定。
        checked = await client.post(
            "/api/v1/solve/check", json={"latex_a": "x^2+2*x+1", "latex_b": "(x+1)^2"}
        )
        assert checked.status_code == 200, checked.text
        queue = (await client.get(f"/api/v1/solve/spaces/{space.slug}/error-items")).json()["data"]
        recent = (await client.get("/api/v1/solve/recent")).json()["data"]
    assert queue["items"] == []
    assert all(row["title"] != "别人的AI题" for row in recent["attempts"])
    assert all(row["title"] != "无主AI题" for row in recent["attempts"])
    assert recent["error_items"] == []
    assert gateway.calls == []

    # 越权尝试没有新建 attempt；数据库仍是测试预置的两条无效归属行。
    attempt_ids = {
        row.id
        for row in (
            await db.execute(select(SolveAttempt).where(SolveAttempt.user_id == other.id))
        )
        .scalars()
        .all()
    }
    assert attempt_ids == {bad_attempt.id, bad_unowned_attempt.id}


# ---------------------------------------------------------------------------
# Idea guidance (契约2)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_idea_guidance_idempotent_and_no_verdict(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="v211-idea@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="v211-idea", name="书")
    problem = await _seed_problem(db, space=space, title="思路题", created_by=user.id)
    attempt = SolveAttempt(
        user_id=user.id, space_id=space.id, problem_id=problem.id,
        status=SolveAttemptStatus.IN_PROGRESS,
    )
    db.add(attempt)
    await db.commit()
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/idea",
            json={"step_ordinal": 2, "idea_text": "要求定义域，但后面不会求了"},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["step_ordinal"] == 2
        assert data["guidance_md"] == _IDEA_TEXT
        calls_after_first = len(gateway.calls)
        # 幂等：同 step 再提交（哪怕思路文本不同）回放缓存，不再调模型。
        again = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/idea",
            json={"step_ordinal": 2, "idea_text": "换个说法再试一次"},
        )
        assert again.status_code == 200, again.text
        assert again.json()["data"]["guidance_md"] == _IDEA_TEXT
        assert len(gateway.calls) == calls_after_first
        # 不存在的步骤 404。
        missing = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/idea",
            json={"step_ordinal": 9, "idea_text": "x"},
        )
        assert missing.status_code == 404
    events = (
        await db.execute(
            select(SolveEvent).where(
                SolveEvent.attempt_id == attempt.id, SolveEvent.kind == "idea_guided"
            )
        )
    ).scalars().all()
    assert len(events) == 1
    assert events[0].payload["idea_text"] == "要求定义域，但后面不会求了"


@pytest.mark.asyncio
async def test_idea_fallback_on_model_failure(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="v211-idea-fb@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="v211-idea-fb", name="书")
    problem = await _seed_problem(db, space=space, title="兜底题", created_by=user.id)
    attempt = SolveAttempt(
        user_id=user.id, space_id=space.id, problem_id=problem.id,
        status=SolveAttemptStatus.IN_PROGRESS,
    )
    db.add(attempt)
    await db.commit()
    gateway = _FakeGateway(fail_short=True)
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/idea",
            json={"step_ordinal": 1, "idea_text": "只会写已知条件"},
        )
    assert resp.status_code == 200, resp.text
    guidance = resp.json()["data"]["guidance_md"]
    assert guidance == solve_api._IDEA_FALLBACK
    assert "判错" not in guidance


# ---------------------------------------------------------------------------
# Hint L3 = write-for-you (需求7/8)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hint_three_levels_third_writes_window(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="v211-hint@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="v211-hint", name="书")
    problem = await _seed_problem(db, space=space, title="提示题", created_by=user.id)
    attempt = SolveAttempt(
        user_id=user.id, space_id=space.id, problem_id=problem.id,
        status=SolveAttemptStatus.IN_PROGRESS,
    )
    db.add(attempt)
    await db.commit()
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        r1 = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/hint", json={"step_ordinal": 1}
        )
        assert r1.status_code == 200, r1.text
        assert r1.json()["data"]["level"] == 1
        assert r1.json()["data"]["hint_md"] == _HINT_TEXT
        r2 = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/hint", json={"step_ordinal": 1}
        )
        assert r2.json()["data"]["level"] == 2
        r3 = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/hint", json={"step_ordinal": 1}
        )
        assert r3.status_code == 200, r3.text
        data = r3.json()["data"]
        assert data["level"] == 3
        assert data["revealed"] is True
        assert [row["ordinal"] for row in data["steps"]] == [2, 3]
        assert data["steps"][0]["step_md"] == "代入已知条件整理。"
        # 幂等：第四次回放第三级缓存，带同样的代写结果，不再调模型。
        calls_before = len(gateway.calls)
        r4 = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/hint", json={"step_ordinal": 1}
        )
        assert r4.json()["data"]["level"] == 3
        assert r4.json()["data"]["revealed"] is True
        assert len(r4.json()["data"]["steps"]) == 2
        assert len(gateway.calls) == calls_before
        # routine 步也可求提示（不再限定关键步）。
        rr = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/hint", json={"step_ordinal": 2}
        )
        assert rr.status_code == 200, rr.text
        assert rr.json()["data"]["level"] == 1
        # 不存在的步骤 404。
        missing = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/hint", json={"step_ordinal": 9}
        )
        assert missing.status_code == 404


@pytest.mark.asyncio
async def test_hint_l3_falls_back_to_reference_on_bad_fill(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="v211-hint-fb@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="v211-hint-fb", name="书")
    problem = await _seed_problem(db, space=space, title="回退题", created_by=user.id)
    attempt = SolveAttempt(
        user_id=user.id, space_id=space.id, problem_id=problem.id,
        status=SolveAttemptStatus.IN_PROGRESS,
    )
    db.add(attempt)
    await db.commit()
    gateway = _FakeGateway(fill_text="段数不对的输出")
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        for _ in range(2):
            await client.post(
                f"/api/v1/solve/attempts/{attempt.id}/hint", json={"step_ordinal": 1}
            )
        r3 = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/hint", json={"step_ordinal": 1}
        )
    assert r3.status_code == 200, r3.text
    steps = r3.json()["data"]["steps"]
    assert [row["ordinal"] for row in steps] == [2, 3]
    # 段数不符 → 参考 routine 回放，绝不落半成品。
    assert steps[0]["step_md"] == "常规二 $x+1$"


@pytest.mark.asyncio
async def test_reveal_accepts_routine_anchor(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="v211-reveal@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="v211-reveal", name="书")
    problem = await _seed_problem(db, space=space, title="填充题", created_by=user.id)
    attempt = SolveAttempt(
        user_id=user.id, space_id=space.id, problem_id=problem.id,
        status=SolveAttemptStatus.IN_PROGRESS,
    )
    db.add(attempt)
    await db.commit()
    gateway = _FakeGateway(fill_text="1. 接着化简。")
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/reveal", json={"upto_ordinal": 2}
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert [row["ordinal"] for row in data["steps"]] == [3]
    assert data["generated"] is True


# ---------------------------------------------------------------------------
# Explain tiers (契约5 / 需求13)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_step2_tiers_append_and_prompt_wording(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="v211-explain@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="v211-explain", name="书")
    problem = await _seed_problem(db, space=space, title="解释题", created_by=user.id)
    item = SolveErrorItem(
        user_id=user.id,
        space_id=space.id,
        problem_id=problem.id,
        wrong_steps=[{"ordinal": 1, "latex": "x", "verdict": "incorrect"}],
        first_error_idx=0,
        stage=SolveErrorStage.LOCATED,
    )
    db.add(item)
    await db.commit()
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        # 旧客户端空体兼容。
        r1 = await client.post(f"/api/v1/solve/error-items/{item.id}/step2", json={})
        assert r1.status_code == 200, r1.text
        assert _EXPLAIN_TEXT in r1.text
        # 带 level 的新客户端。
        r2 = await client.post(
            f"/api/v1/solve/error-items/{item.id}/step2", json={"level": 2}
        )
        assert r2.status_code == 200, r2.text
        r3 = await client.post(
            f"/api/v1/solve/error-items/{item.id}/step2", json={"level": 3}
        )
        assert r3.status_code == 200, r3.text
        # 第四次封顶第三级（服务端按历史推进，客户端不能跳级）。
        r4 = await client.post(f"/api/v1/solve/error-items/{item.id}/step2", json={})
        assert r4.status_code == 200, r4.text
        listed = await client.get(f"/api/v1/solve/spaces/{space.slug}/error-items")
    assert listed.status_code == 200, listed.text
    row = listed.json()["data"]["items"][0]
    assert row["explanation_level"] == 3
    await db.refresh(item)
    history = list(item.explain_history or [])
    # 第四次到达封顶后仍按第三级深度再生成一次（历史如实追加，层数投影封顶 3）。
    assert [entry["level"] for entry in history] == [1, 2, 3, 3]
    assert len(history) == 4
    assert all(entry["explanation_md"] == _EXPLAIN_TEXT for entry in history)
    assert item.stage == SolveErrorStage.EXPLAINED
    # 提示词措辞：对题不对人；分级指令随请求注入。
    explain_calls = [
        messages
        for _mode, messages in gateway.calls
        if "这道题的错因是" in messages[0]["content"]
    ]
    assert len(explain_calls) == 4
    system = explain_calls[0][0]["content"]
    assert "你的错误原因是" not in system
    assert "第1级" in system and "第3级" in system
    assert "第1级解释" in explain_calls[0][1]["content"]
    assert "第3级解释" in explain_calls[2][1]["content"]
    assert "第3级解释" in explain_calls[3][1]["content"]


@pytest.mark.asyncio
async def test_step2_requires_located_stage(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="v211-explain-gate@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="v211-explain-gate", name="书")
    problem = await _seed_problem(db, space=space, title="未定位题", created_by=user.id)
    item = SolveErrorItem(
        user_id=user.id,
        space_id=space.id,
        problem_id=problem.id,
        wrong_steps=[{"ordinal": 1, "latex": "x", "verdict": "incorrect"}],
        first_error_idx=0,
        stage=SolveErrorStage.NONE,
    )
    db.add(item)
    await db.commit()
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(f"/api/v1/solve/error-items/{item.id}/step2", json={})
    assert resp.status_code == 400
