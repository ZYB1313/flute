"""V2.2.0 backend regression: 大题陪写「从头重做」attempt restart (需求④).

What each case pins down:

* **Restart wipes the working state** -- POST /solve/attempts/{id}/restart
  deletes every SolveStep and every process event (step_submitted /
  step_skipped / hint_given / steps_revealed / idea_guided), flips status
  back to ``in_progress`` and appends ONE ``attempt_restarted`` event.
* **Audit trail preserved** -- ``attempt_started`` / ``attempt_completed``
  events survive the restart (history is never refunded).
* **Completed attempts can restart** -- no stage precondition; a COMPLETED
  attempt resets to IN_PROGRESS just like an in-flight one.
* **Ledger stays ONE row (V-C2)** -- completing again after a restart writes
  no second learning_entries row (dedup by payload.attempt_id); a second
  ``attempt_completed`` event is appended but the summary is not duplicated.
* **Quota never refunded / never re-charged** -- practice counts DISTINCT
  problems; restarting the same problem keeps practice_used unchanged.
* **Ownership (H2)** -- a foreign user's restart is 404 and touches nothing.
* **Zero AI** -- restart is a deterministic user-state reset; the gateway is
  never called.

Runs against a REAL migrated database (alembic head, incl. 0049).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

import app.models  # noqa: F401 - registers every mapper on Base.metadata
from app.models.enums import EntryType, SolveAttemptStatus, SolveVerdict
from app.models.learning import LearningEntry
from app.models.solve import SolveAttempt, SolveEvent, SolveStep
from app.services.solve_service import solve_trial_usage
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_solve_v211 import (
    _WIPED_TABLES,
    _app,
    _client,
    _FakeGateway,
    _seed_problem,
    _trial_user,
)
from tests.test_stage_p1_4_rag import _auth_context, _grant_licence, _make_space

_PREFIX = "kbsite_attempt_restart_v220"

_PROCESS_KINDS = (
    "step_submitted",
    "step_skipped",
    "hint_given",
    "steps_revealed",
    "idea_guided",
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
    import app.db.session as db_session

    monkeypatch.setattr(db_session, "_session_factory", session_factory)


async def _seed_attempt(
    db: AsyncSession,
    *,
    slug: str,
    email: str,
    status: SolveAttemptStatus = SolveAttemptStatus.IN_PROGRESS,
    with_process: bool = True,
) -> tuple[Any, SolveAttempt]:
    """One owned attempt; optionally pre-populated with steps + process events."""
    user = await _trial_user(db, email=email)
    await _grant_licence(db, user)
    space = await _make_space(db, slug=slug, name="书")
    problem = await _seed_problem(db, space=space, title="从头重做题", created_by=user.id)
    attempt = SolveAttempt(
        user_id=user.id, space_id=space.id, problem_id=problem.id, status=status
    )
    db.add(attempt)
    await db.flush()
    db.add(SolveEvent(attempt_id=attempt.id, kind="attempt_started", payload={}))
    if with_process:
        db.add_all(
            [
                SolveStep(
                    attempt_id=attempt.id, ordinal=1, latex="x=1", verdict=SolveVerdict.CORRECT
                ),
                SolveStep(
                    attempt_id=attempt.id, ordinal=2, latex="x+1", verdict=SolveVerdict.INCORRECT
                ),
            ]
        )
        for kind in _PROCESS_KINDS:
            db.add(SolveEvent(attempt_id=attempt.id, kind=kind, payload={"step_ordinal": 1}))
        if status == SolveAttemptStatus.COMPLETED:
            db.add(
                SolveEvent(
                    attempt_id=attempt.id,
                    kind="attempt_completed",
                    payload={"correct": 1, "incorrect": 1, "uncertain": 0, "skipped": 0},
                )
            )
    await db.commit()
    return user, attempt


@pytest.mark.asyncio
async def test_restart_wipes_steps_and_process_events(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user, attempt = await _seed_attempt(db, slug="ar-wipe", email="ar-wipe@example.com")
    gateway = _FakeGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        resp = await client.post(f"/api/v1/solve/attempts/{attempt.id}/restart")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data == {"attempt_id": str(attempt.id), "reset": True}
    # 确定性重置：零 AI。
    assert gateway.calls == []
    # 步骤全清。
    steps = (
        await db.execute(select(SolveStep).where(SolveStep.attempt_id == attempt.id))
    ).scalars().all()
    assert steps == []
    # 过程事件全删，attempt_started 留痕，新增一条 attempt_restarted。
    events = (
        await db.execute(select(SolveEvent).where(SolveEvent.attempt_id == attempt.id))
    ).scalars().all()
    kinds = sorted(e.kind for e in events)
    assert kinds == ["attempt_restarted", "attempt_started"]
    await db.refresh(attempt)
    assert attempt.status == SolveAttemptStatus.IN_PROGRESS


@pytest.mark.asyncio
async def test_restart_completed_attempt_resets_status(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user, attempt = await _seed_attempt(
        db, slug="ar-done", email="ar-done@example.com", status=SolveAttemptStatus.COMPLETED
    )
    gateway = _FakeGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        resp = await client.post(f"/api/v1/solve/attempts/{attempt.id}/restart")
    assert resp.status_code == 200, resp.text
    await db.refresh(attempt)
    assert attempt.status == SolveAttemptStatus.IN_PROGRESS
    # attempt_completed 留痕不删（历史不退还），attempt_started 同在。
    events = (
        await db.execute(select(SolveEvent).where(SolveEvent.attempt_id == attempt.id))
    ).scalars().all()
    kinds = {e.kind for e in events}
    assert "attempt_started" in kinds
    assert "attempt_completed" in kinds
    assert "attempt_restarted" in kinds
    assert not (kinds & set(_PROCESS_KINDS))


@pytest.mark.asyncio
async def test_recomplete_after_restart_keeps_one_ledger_row(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user, attempt = await _seed_attempt(db, slug="ar-ledger", email="ar-ledger@example.com")
    gateway = _FakeGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        # 先完成一次 → 一条台账。
        c1 = await client.post(f"/api/v1/solve/attempts/{attempt.id}/complete")
        assert c1.status_code == 200, c1.text
        # 从头重做 → 再完成 → 台账仍只有一条（V-C2 按 attempt_id 查重）。
        r = await client.post(f"/api/v1/solve/attempts/{attempt.id}/restart")
        assert r.status_code == 200, r.text
        c2 = await client.post(f"/api/v1/solve/attempts/{attempt.id}/complete")
        assert c2.status_code == 200, c2.text
    entries = (
        await db.execute(
            select(LearningEntry).where(
                LearningEntry.user_id == user.id, LearningEntry.entry_type == EntryType.SOLVE
            )
        )
    ).scalars().all()
    assert len(entries) == 1
    assert entries[0].payload["attempt_id"] == str(attempt.id)
    # 两次完成各留一条 attempt_completed 事件（事件可重复，台账不可）。
    completed = (
        await db.execute(
            select(SolveEvent).where(
                SolveEvent.attempt_id == attempt.id, SolveEvent.kind == "attempt_completed"
            )
        )
    ).scalars().all()
    assert len(completed) == 2


@pytest.mark.asyncio
async def test_restart_does_not_change_quota(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user, attempt = await _seed_attempt(db, slug="ar-quota", email="ar-quota@example.com")
    before = await solve_trial_usage(db, user.id)
    gateway = _FakeGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        resp = await client.post(f"/api/v1/solve/attempts/{attempt.id}/restart")
        assert resp.status_code == 200, resp.text
    after = await solve_trial_usage(db, user.id)
    # 同一道题重做：DISTINCT 题数不变，额度不退还也不重复扣。
    assert after == before
    assert after["practice_used"] == 1


@pytest.mark.asyncio
async def test_restart_foreign_attempt_is_404(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    _owner, attempt = await _seed_attempt(db, slug="ar-own", email="ar-own@example.com")
    intruder = await _trial_user(db, email="ar-int@example.com")
    await _grant_licence(db, intruder)
    await db.commit()
    gateway = _FakeGateway()
    app = _app(gateway, session_factory, _auth_context(intruder))
    async with _client(app) as client:
        resp = await client.post(f"/api/v1/solve/attempts/{attempt.id}/restart")
    assert resp.status_code == 404
    # 他人不得重置我的作答：步骤与状态原样。
    steps = (
        await db.execute(select(SolveStep).where(SolveStep.attempt_id == attempt.id))
    ).scalars().all()
    assert len(steps) == 2
    await db.refresh(attempt)
    assert attempt.status == SolveAttemptStatus.IN_PROGRESS


@pytest.mark.asyncio
async def test_restart_clears_skeleton_lines_but_keeps_cost_counters(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """v4.9.0：骨架作答的行、判定、AI 补的过程与交卷状态清空；次数上限照旧累计。"""
    user, attempt = await _seed_attempt(
        db, slug="ar-skel", email="ar-skel@example.com", with_process=False
    )
    db.add_all(
        [
            SolveEvent(
                attempt_id=attempt.id,
                kind="skeleton_state",
                payload={
                    "lines": [{"latex": "x=1", "verdict": "ok"}, {"latex": "AI 补的", "ai": True}],
                    "checks": 7,
                    "assists": 3,
                    "appeals": 1,
                    "refunded": False,
                    "finished": True,
                },
            ),
            SolveEvent(
                attempt_id=attempt.id,
                kind="move_written",
                payload={"key": {"step_ordinal": 1, "text": "求导", "base_latex": ""}, "result": {}},
            ),
        ]
    )
    await db.commit()
    app = _app(_FakeGateway(), session_factory, _auth_context(user))
    async with _client(app) as client:
        resp = await client.post(f"/api/v1/solve/attempts/{attempt.id}/restart")
        assert resp.status_code == 200, resp.text
    from app.services.solve import skeleton as skeleton_core

    attempt_id = attempt.id
    db.expire_all()
    state = await skeleton_core.load_state(db, attempt_id)
    assert state is not None
    assert state.lines == []
    assert state.finished is False
    assert (state.checks, state.assists, state.appeals) == (7, 3, 1)
    kinds = [
        e.kind
        for e in (
            await db.execute(select(SolveEvent).where(SolveEvent.attempt_id == attempt_id))
        ).scalars().all()
    ]
    assert "move_written" not in kinds
    assert kinds.count("skeleton_state") == 1
