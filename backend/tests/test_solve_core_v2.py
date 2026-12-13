"""V2.0.0 solve core gates (V-A1 / V-C1 / V-C2 / V-D2 / V-D4 / V-F3 / V-H1).

What each case pins down:

* **Isolation (H1/H2)** -- a foreign attempt / error item answers 404 (no
  existence leak); a body-borne ``space_id`` is refused 400; the space is
  resolved only from the path slug.
* **Zero-AI (V-D4)** -- ``/check``, ``step1`` and ``step3`` never touch the
  gateway. A recording fake gateway asserts ``calls == []`` on those paths.
* **Whitelist mutation (V-H1)** -- breaking the closed-grammar conversion is
  caught by the equivalence tests; malicious ``\\input`` / ``eval`` strings are
  rejected to ``uncertain`` and never executed.
* **uncertain never punishes (V-D2)** -- an out-of-grammar step yields
  ``uncertain`` and creates NO error item on complete.
* **V-C2** -- step events land in ``solve_events``; one complete writes exactly
  ONE ``learning_entries`` row of type ``solve``.
* **V-C1** -- trial purge soft-deletes solve user rows; restore un-deletes them;
  export carries them; one-click purge removes them (double-keyed).
* **V-F3** -- student projections never carry ``first_error_idx`` /
  ``standard_reason`` / reference answers.

Runs against a REAL migrated database (alembic head) so the solve tables and
widened CHECKs are the ones that actually ship.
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
from sqlalchemy import delete, func, select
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
    EntryType,
    SolveErrorStage,
    SolveProblemStatus,
    SolveVerdict,
    UserRole,
)
from app.models.learning import LearningEntry
from app.models.log import AuditLog
from app.models.solve import (
    SolveAttempt,
    SolveErrorItem,
    SolveEvent,
    SolveProblem,
    SolveRefStep,
    SolveStep,
)
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.ai_gateway.routing import RoutingMode
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_stage_p1_4_rag import (
    _auth_context,
    _grant_licence,
    _make_node,
    _make_space,
    _make_user,
    _sse_events,
)

_PREFIX = "kbsite_solve_v2"

_WIPED_TABLES = (
    "solve_events",
    "solve_steps",
    "solve_error_items",
    "solve_attempts",
    "solve_ref_steps",
    "solve_problems",
    "learning_entries",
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
    """step2 流阶段的独立会话工厂必须绑到本测试的迁移库。"""
    import app.db.session as db_session

    monkeypatch.setattr(db_session, "_session_factory", session_factory)


class _RecordingGateway:
    """Records every stream call; used to PROVE zero-AI paths never call it."""

    def __init__(self, *, available: bool = True) -> None:
        self.available = available
        self.calls: list[tuple[RoutingMode, list[dict[str, str]]]] = []

    async def ensure_available(self, mode: RoutingMode) -> None:
        if not self.available:
            from app.services.ai_gateway.routing import NoChannelAvailable

            raise NoChannelAvailable

    async def stream(
        self, *, mode: RoutingMode, messages: Any, request_id: str | None = None
    ) -> AsyncIterator[GatewayEvent]:
        self.calls.append((mode, [dict(m) for m in messages]))
        yield GatewayEvent(GatewayEventKind.DELTA, text="这一步把符号弄反了。")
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


async def _seed_problem(
    db: AsyncSession,
    *,
    space: Any,
    status: SolveProblemStatus = SolveProblemStatus.PUBLISHED,
    first_error_idx: int | None = None,
) -> SolveProblem:
    """One published problem with two reference steps (step 2 is the key)."""
    node = await _make_node(
        db, space=space, path="练习/第一章练习.md", title="第一章练习", body="# 练习\n"
    )
    problem = SolveProblem(
        space_id=space.id,
        node_id=node.id,
        ordinal=1,
        title="求导大题",
        statement_md="求 $f(x)=x^2$ 的导数。",
        answer_md="第一步 $2x$，第二步结论。",
        status=status,
        first_error_idx=first_error_idx,
    )
    db.add(problem)
    await db.flush()
    db.add(SolveRefStep(problem_id=problem.id, ordinal=1, step_md="得 $2x$", kind="key"))
    db.add(SolveRefStep(problem_id=problem.id, ordinal=2, step_md="结论 $2x$", kind="routine"))
    await db.commit()
    return problem


# ---------------------------------------------------------------------------
# Isolation (H1 / H2)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_body_space_id_is_rejected(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _make_user(db, email="solve-h1@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="solve-h1", name="书")
    await db.commit()
    gateway = _RecordingGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        resp = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/attempts",
            json={"problem_id": str(uuid.uuid4()), "space_id": str(space.id)},
        )
    assert resp.status_code == 400
    assert gateway.calls == []


@pytest.mark.asyncio
async def test_foreign_attempt_is_404(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    owner = await _make_user(db, email="solve-owner@example.com")
    intruder = await _make_user(db, email="solve-intruder@example.com")
    await _grant_licence(db, intruder)
    space = await _make_space(db, slug="solve-own", name="书")
    problem = await _seed_problem(db, space=space)
    attempt = SolveAttempt(
        user_id=owner.id, space_id=space.id, problem_id=problem.id
    )
    db.add(attempt)
    await db.commit()
    gateway = _RecordingGateway()
    app = _app(gateway, session_factory, _auth_context(intruder))
    async with _client(app) as client:
        resp = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/steps",
            json={"ordinal": 1, "latex": "2x"},
        )
    assert resp.status_code == 404
    assert gateway.calls == []


@pytest.mark.asyncio
async def test_foreign_error_item_is_404(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    owner = await _make_user(db, email="solve-eo@example.com")
    intruder = await _make_user(db, email="solve-ei@example.com")
    await _grant_licence(db, intruder)
    space = await _make_space(db, slug="solve-eo", name="书")
    problem = await _seed_problem(db, space=space, first_error_idx=0)
    item = SolveErrorItem(
        user_id=owner.id,
        space_id=space.id,
        problem_id=problem.id,
        wrong_steps=[{"ordinal": 1, "latex": "x", "verdict": "incorrect"}],
        first_error_idx=0,
        stage=SolveErrorStage.NONE,
    )
    db.add(item)
    await db.commit()
    gateway = _RecordingGateway()
    app = _app(gateway, session_factory, _auth_context(intruder))
    async with _client(app) as client:
        resp = await client.post(
            f"/api/v1/solve/error-items/{item.id}/step1", json={"first_error_idx": 0}
        )
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Zero-AI deterministic paths (V-D4)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_check_never_calls_the_gateway(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _make_user(db, email="solve-check@example.com")
    await _grant_licence(db, user)
    await db.commit()
    gateway = _RecordingGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        resp = await client.post(
            "/api/v1/solve/check", json={"latex_a": "(x+1)^2", "latex_b": "x^2+2x+1"}
        )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["verdict"] == "correct"
    assert gateway.calls == [], "符号判定绝不调模型（V-D4）"


@pytest.mark.asyncio
async def test_step1_and_step3_never_call_the_gateway(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _make_user(db, email="solve-s13@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="solve-s13", name="书")
    problem = await _seed_problem(db, space=space, first_error_idx=0)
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
    gateway = _RecordingGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        r1 = await client.post(
            f"/api/v1/solve/error-items/{item.id}/step1", json={"first_error_idx": 0}
        )
        assert r1.status_code == 200, r1.text
        assert r1.json()["data"]["accepted"] is True
        # step1 响应绝不回传标准下标 / 错因（V-F3）。
        assert "first_error_idx" not in r1.json()["data"]
        assert "standard_reason" not in r1.json()["data"]
        # 推进到 explained 才能走 step3。
        await db.execute(
            SolveErrorItem.__table__.update()
            .where(SolveErrorItem.id == item.id)
            .values(stage=SolveErrorStage.EXPLAINED.value)
        )
        await db.commit()
        r3 = await client.post(
            f"/api/v1/solve/error-items/{item.id}/step3", json={"corrected_latex": "2x"}
        )
        assert r3.status_code == 200, r3.text
        assert r3.json()["data"]["verdict"] == "correct"
    assert gateway.calls == [], "step1/step3 是确定性判定，绝不调模型（V-D4）"


@pytest.mark.asyncio
async def test_step2_is_the_only_ai_entry_and_streams(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _make_user(db, email="solve-s2@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="solve-s2", name="书")
    problem = await _seed_problem(db, space=space, first_error_idx=0)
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
    gateway = _RecordingGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        resp = await client.post(f"/api/v1/solve/error-items/{item.id}/step2")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    events = _sse_events(resp.text)
    assert any(e.get("type") == "delta" for e in events)
    assert any(e.get("type") == "done" for e in events)
    assert len(gateway.calls) == 1
    assert gateway.calls[0][0] == RoutingMode.CHAT


@pytest.mark.asyncio
async def test_step2_requires_step1_first(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _make_user(db, email="solve-s2gate@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="solve-s2gate", name="书")
    problem = await _seed_problem(db, space=space, first_error_idx=0)
    item = SolveErrorItem(
        user_id=user.id,
        space_id=space.id,
        problem_id=problem.id,
        wrong_steps=[],
        first_error_idx=0,
        stage=SolveErrorStage.NONE,
    )
    db.add(item)
    await db.commit()
    gateway = _RecordingGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        resp = await client.post(f"/api/v1/solve/error-items/{item.id}/step2")
    assert resp.status_code == 400
    assert gateway.calls == []


@pytest.mark.asyncio
async def test_step2_degrades_when_no_channel(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _make_user(db, email="solve-s2down@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="solve-s2down", name="书")
    problem = await _seed_problem(db, space=space, first_error_idx=0)
    item = SolveErrorItem(
        user_id=user.id,
        space_id=space.id,
        problem_id=problem.id,
        wrong_steps=[],
        first_error_idx=0,
        stage=SolveErrorStage.LOCATED,
    )
    db.add(item)
    await db.commit()
    gateway = _RecordingGateway(available=False)
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        resp = await client.post(f"/api/v1/solve/error-items/{item.id}/step2")
    assert resp.status_code == 200
    events = _sse_events(resp.text)
    text = "".join(e.get("text", "") for e in events if e.get("type") == "delta")
    assert "已记录" in text
    assert gateway.calls == []


# ---------------------------------------------------------------------------
# Whitelist mutation + malicious input (V-H1 / V-D2)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_equivalence_and_non_equivalence(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _make_user(db, email="solve-eq@example.com")
    await _grant_licence(db, user)
    await db.commit()
    gateway = _RecordingGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        same = await client.post(
            "/api/v1/solve/check", json={"latex_a": "(x+1)^2", "latex_b": "x^2+2x+1"}
        )
        diff = await client.post(
            "/api/v1/solve/check", json={"latex_a": "x^2", "latex_b": "x^3"}
        )
    assert same.json()["data"]["verdict"] == "correct"
    assert diff.json()["data"]["verdict"] == "incorrect"


@pytest.mark.asyncio
async def test_malicious_input_is_uncertain_and_never_executed(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _make_user(db, email="solve-evil@example.com")
    await _grant_licence(db, user)
    await db.commit()
    gateway = _RecordingGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    payloads = [
        r'__import__("os").system("echo pwned")',
        r"\input{evil}",
        r"\write18{touch /tmp/pwned}",
        "eval('1+1')",
        "sympify('1')",
    ]
    async with _client(app) as client:
        for evil in payloads:
            resp = await client.post(
                "/api/v1/solve/check", json={"latex_a": evil, "latex_b": "1"}
            )
            assert resp.status_code == 200, resp.text
            assert resp.json()["data"]["verdict"] == "uncertain", evil
    assert gateway.calls == []


def _drive_worker(left_latex: str, right_latex: str, capsys: Any) -> str:
    """Run the worker's judgement in-process and return its verdict.

    The real endpoint spawns a fresh interpreter (which cannot inherit a
    monkeypatch), so the mutation test drives ``symbolic_worker.main`` here
    with redirected stdin/stdout -- the SAME code the subprocess runs.
    """
    import io
    import sys

    from app.services.solve import symbolic_worker

    request = json.dumps({"left": left_latex, "right": right_latex, "samples": 12, "seed": 0})
    old_stdin, old_stdout = sys.stdin, sys.stdout
    sys.stdin = io.StringIO(request)
    sys.stdout = io.StringIO()
    try:
        symbolic_worker.main()
        output = sys.stdout.getvalue()
    finally:
        sys.stdin, sys.stdout = old_stdin, old_stdout
    return str(json.loads(output)["verdict"])


def test_whitelist_mutation_is_caught(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    """变异测试：破坏白名单转换必须被等价判定抓住（V-I1）。

    把 ``\\frac{1}{2}`` 的转换故意改成返回 1（而非 1/2），判定必须从
    correct 翻成 incorrect —— 证明判定真的依赖白名单转换而不是恒真。
    """
    import sympy as sp

    from app.services.solve import latex_whitelist as wl

    original = wl.latex_to_sympy

    def mutated(latex: str) -> Any:
        if latex.strip() == r"\frac{1}{2}":
            return sp.Integer(1)  # 故意错：1/2 -> 1
        return original(latex)

    assert _drive_worker(r"\frac{1}{2}", "0.5", capsys) == "correct"

    monkeypatch.setattr(wl, "latex_to_sympy", mutated)
    assert _drive_worker(r"\frac{1}{2}", "0.5", capsys) == "incorrect", "变异未被抓住：判定恒真"

    monkeypatch.undo()
    assert _drive_worker(r"\frac{1}{2}", "0.5", capsys) == "correct"


@pytest.mark.asyncio
async def test_uncertain_step_creates_no_error_item(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """V-D2：判不了（uncertain）不扣分、不进改错队列。"""
    user = await _make_user(db, email="solve-unc@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="solve-unc", name="书")
    problem = await _seed_problem(db, space=space)
    await db.commit()
    gateway = _RecordingGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        created = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/attempts",
            json={"problem_id": str(problem.id)},
        )
        attempt_id = created.json()["data"]["attempt_id"]
        # 白名单外的步骤 -> uncertain。
        step = await client.post(
            f"/api/v1/solve/attempts/{attempt_id}/steps",
            json={"ordinal": 1, "latex": r"\input{evil}"},
        )
        assert step.json()["data"]["verdict"] == "uncertain"
        done = await client.post(f"/api/v1/solve/attempts/{attempt_id}/complete")
        assert done.status_code == 200, done.text
        assert done.json()["data"]["uncertain"] == 1
        assert done.json()["data"]["incorrect"] == 0
    items = await db.scalar(
        select(func.count()).select_from(SolveErrorItem).where(SolveErrorItem.user_id == user.id)
    )
    assert items == 0, "uncertain 不得生成改错题（V-D2 严禁冤枉）"


# ---------------------------------------------------------------------------
# V-C2: events vs learning_entries
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_complete_writes_one_summary_and_events(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _make_user(db, email="solve-c2@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="solve-c2", name="书")
    problem = await _seed_problem(db, space=space)
    await db.commit()
    gateway = _RecordingGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        created = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/attempts",
            json={"problem_id": str(problem.id)},
        )
        attempt_id = created.json()["data"]["attempt_id"]
        await client.post(
            f"/api/v1/solve/attempts/{attempt_id}/steps",
            json={"ordinal": 1, "latex": "2x"},
        )
        await client.post(
            f"/api/v1/solve/attempts/{attempt_id}/steps",
            json={"ordinal": 2, "latex": "2x"},
        )
        first = await client.post(f"/api/v1/solve/attempts/{attempt_id}/complete")
        second = await client.post(f"/api/v1/solve/attempts/{attempt_id}/complete")
    assert first.status_code == 200
    assert second.json()["data"]["already_completed"] is True
    entries = (
        await db.execute(
            select(LearningEntry).where(
                LearningEntry.user_id == user.id, LearningEntry.entry_type == EntryType.SOLVE
            )
        )
    ).scalars().all()
    assert len(entries) == 1, "一次完整作答只落一条 solve 汇总（V-C2）"
    events = (
        await db.execute(
            select(SolveEvent).where(SolveEvent.attempt_id == uuid.UUID(attempt_id))
        )
    ).scalars().all()
    kinds = {e.kind for e in events}
    assert "step_submitted" in kinds
    assert "attempt_completed" in kinds
    assert len(events) >= 3


# ---------------------------------------------------------------------------
# V-F3: student projection never leaks the answer / error index
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_problem_projection_hides_answer_and_index(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _make_user(db, email="solve-f3@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="solve-f3", name="书")
    await _seed_problem(db, space=space, first_error_idx=1)
    await db.commit()
    gateway = _RecordingGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        resp = await client.get(f"/api/v1/solve/spaces/{space.slug}/problems")
    assert resp.status_code == 200, resp.text
    body = resp.text
    assert "first_error_idx" not in body
    assert "standard_reason" not in body
    assert "answer_md" not in body
    problems = resp.json()["data"]["problems"]
    assert len(problems) == 1
    assert problems[0]["ref_steps"]


@pytest.mark.asyncio
async def test_error_item_projection_hides_index_and_reason(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _make_user(db, email="solve-f3e@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="solve-f3e", name="书")
    problem = await _seed_problem(db, space=space, first_error_idx=0)
    item = SolveErrorItem(
        user_id=user.id,
        space_id=space.id,
        problem_id=problem.id,
        wrong_steps=[{"ordinal": 1, "latex": "x", "verdict": "incorrect"}],
        first_error_idx=0,
        standard_reason="标准错因：符号弄反",
        stage=SolveErrorStage.NONE,
    )
    db.add(item)
    await db.commit()
    gateway = _RecordingGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        resp = await client.get(f"/api/v1/solve/spaces/{space.slug}/error-items")
    assert resp.status_code == 200, resp.text
    body = resp.text
    assert "first_error_idx" not in body
    assert "standard_reason" not in body
    assert "符号弄反" not in body
    items = resp.json()["data"]["items"]
    assert len(items) == 1
    assert items[0]["steps"]


# ---------------------------------------------------------------------------
# Switch gate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_disabled_switch_hides_endpoints(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    from app.services import config_service

    user = await _make_user(db, email="solve-off@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="solve-off", name="书")
    await _seed_problem(db, space=space)
    await config_service.set_config(db, "solve_enabled", False)
    await db.commit()
    gateway = _RecordingGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        resp = await client.get(f"/api/v1/solve/spaces/{space.slug}/problems")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# V-C1: trial purge / restore / export / one-click purge
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_trial_purge_and_restore_cover_solve_rows(db: AsyncSession) -> None:
    from app.core.cache import get_cache
    from app.services.access_service import restore_trial_data
    from app.tasks.trial_tasks import _purge_expired_trial_data_async

    # 任务级分布式锁可能残留自上次运行（共享 Redis）：先清掉再跑。
    store = get_cache()
    await store.delete(store.key("nonce", "trial:purge:lock"))

    user = await _make_user(db, email="solve-trial@example.com")
    now = datetime.now(UTC)
    user.trial_started_at = now - timedelta(days=60)
    user.trial_end = now - timedelta(days=40)  # 到期超 30 天保留窗
    space = await _make_space(db, slug="solve-trial", name="书")
    problem = await _seed_problem(db, space=space)
    attempt = SolveAttempt(user_id=user.id, space_id=space.id, problem_id=problem.id)
    db.add(attempt)
    await db.flush()
    item = SolveErrorItem(
        user_id=user.id,
        space_id=space.id,
        problem_id=problem.id,
        wrong_steps=[],
        stage=SolveErrorStage.NONE,
    )
    db.add(item)
    await db.commit()

    result = await _purge_expired_trial_data_async(session=db)
    assert result["purged_accounts"] >= 1
    assert result["solve_attempts"] >= 1
    assert result["solve_error_items"] >= 1
    await db.refresh(attempt)
    await db.refresh(item)
    assert attempt.deleted_at is not None
    assert item.deleted_at is not None

    restored = await restore_trial_data(db, user.id)
    assert restored >= 2
    await db.refresh(attempt)
    await db.refresh(item)
    assert attempt.deleted_at is None
    assert item.deleted_at is None


@pytest.mark.asyncio
async def test_export_and_purge_cover_solve_rows(db: AsyncSession) -> None:
    from app.services.mastery_service import export_learning_data, purge_learning_data

    user = await _make_user(db, email="solve-export@example.com")
    other = await _make_user(db, email="solve-export-other@example.com")
    space = await _make_space(db, slug="solve-export", name="书")
    problem = await _seed_problem(db, space=space)
    attempt = SolveAttempt(user_id=user.id, space_id=space.id, problem_id=problem.id)
    db.add(attempt)
    await db.flush()
    db.add(SolveStep(attempt_id=attempt.id, ordinal=1, latex="2x", verdict=SolveVerdict.CORRECT))
    item = SolveErrorItem(
        user_id=user.id,
        space_id=space.id,
        problem_id=problem.id,
        wrong_steps=[{"ordinal": 1, "latex": "x"}],
        stage=SolveErrorStage.NONE,
    )
    db.add(item)
    # 别人的 attempt，双键清空不得误删。
    other_attempt = SolveAttempt(user_id=other.id, space_id=space.id, problem_id=problem.id)
    db.add(other_attempt)
    await db.commit()

    text = "".join(
        [c async for c in export_learning_data(db, user_id=user.id, space_id=space.id)]
    )
    payload = json.loads(text)
    assert len(payload["solve_attempts"]) == 1
    assert len(payload["solve_error_items"]) == 1
    assert "first_error_idx" not in text
    assert "standard_reason" not in text

    removed = await purge_learning_data(db, user_id=user.id, space_id=space.id)
    await db.flush()
    assert removed["solve_attempts"] == 1
    assert removed["solve_error_items"] == 1
    assert removed["solve_steps"] == 1
    # 别人的 attempt 仍在。
    surviving = await db.scalar(
        select(func.count()).select_from(SolveAttempt).where(SolveAttempt.user_id == other.id)
    )
    assert surviving == 1


# ---------------------------------------------------------------------------
# Admin review audit (solve_review)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_admin_review_publishes_and_audits(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    from app.api.v1.admin import solve as admin_solve
    from app.core.errors import register_exception_handlers
    from app.services.auth import create_session_pair

    admin = await _make_user(db, email="solve-admin@example.com")
    admin.role = UserRole.ADMIN
    await db.flush()
    await db.refresh(admin, ["entitlement"])
    space = await _make_space(db, slug="solve-admin", name="书")
    problem = await _seed_problem(db, space=space, status=SolveProblemStatus.NEEDS_REVIEW)
    await db.commit()
    pair = await create_session_pair(
        db, user=admin, audience="kb-site-admin", request_ip="203.0.113.9"
    )
    await db.commit()

    application = FastAPI()
    register_exception_handlers(application)

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    application.dependency_overrides[get_db] = _override_db
    application.include_router(admin_solve.router, prefix="/api/v1/admin")
    async with _client(application) as client:
        resp = await client.post(
            f"/api/v1/admin/solve/problems/{problem.id}/review?action=publish",
            headers={"Authorization": f"Bearer {pair.access_token}"},
        )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["status"] == "published"
    audits = (
        await db.execute(select(AuditLog).where(AuditLog.action == "solve_review"))
    ).scalars().all()
    assert len(audits) >= 1
