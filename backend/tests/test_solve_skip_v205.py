"""V2.0.5: student-initiated key-step skip ("跳过本步" + second confirmation).

What each test pins down:

* Only KEY steps are skippable (routine windows are AI-filled, no skip verb).
* The skip writes verdict=skipped + ONE append-only ``step_skipped`` event,
  with ZERO model calls (the gateway is only touched by generation).
* Re-skipping the same step is idempotent (no second event).
* A previously incorrect submission can be skipped (previous verdict kept in
  the event payload); a already-correct step refuses (409, nothing to skip).
* Completion counts ``skipped`` separately; skipped steps never create error
  items (V-D2: the student's deliberate choice is not a punishment).
* A finished attempt refuses further skips (409).

Runs against a REAL migrated database (same paradigm as test_solve_channel_v203,
whose recording gateway / app builders are reused verbatim).
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator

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
from app.models.enums import SolveVerdict
from app.models.solve import SolveErrorItem, SolveEvent, SolveStep
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_solve_channel_v203 import (
    _WIPED_TABLES,
    _app,
    _client,
    _gen_attempt,
    _RecordingGateway,
    _seed_book,
    _trial_user,
)
from tests.test_stage_p1_4_rag import _auth_context

_PREFIX = "kbsite_solve_skip_v205"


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


async def _skip_events(db: AsyncSession, aid: str) -> list[SolveEvent]:
    return list(
        (
            await db.execute(
                select(SolveEvent).where(
                    SolveEvent.attempt_id == uuid.UUID(aid), SolveEvent.kind == "step_skipped"
                )
            )
        )
        .scalars()
        .all()
    )


@pytest.mark.asyncio
async def test_skip_key_step_writes_verdict_and_event_zero_model(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="skip-ok@example.com")
    space = await _seed_book(db, slug="skip-ok")
    gateway = _RecordingGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, aid = await _gen_attempt(client, space.slug)
        calls_before = len(gateway.calls)
        resp = await client.post(f"/api/v1/solve/attempts/{aid}/skip", json={"step_ordinal": 1})
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["verdict"] == "skipped"
        assert data["already_skipped"] is False
        assert len(gateway.calls) == calls_before, "跳步零模型调用"
    step = (
        await db.execute(
            select(SolveStep).where(SolveStep.attempt_id == uuid.UUID(aid), SolveStep.ordinal == 1)
        )
    ).scalar_one()
    assert step.verdict == SolveVerdict.SKIPPED
    events = await _skip_events(db, aid)
    assert len(events) == 1
    assert events[0].payload["step_ordinal"] == 1
    assert events[0].payload["previous_verdict"] is None


@pytest.mark.asyncio
async def test_skip_routine_step_is_404(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="skip-routine@example.com")
    space = await _seed_book(db, slug="skip-routine")
    gateway = _RecordingGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, aid = await _gen_attempt(client, space.slug)
        resp = await client.post(f"/api/v1/solve/attempts/{aid}/skip", json={"step_ordinal": 2})
    assert resp.status_code == 404
    assert not await _skip_events(db, aid)


@pytest.mark.asyncio
async def test_skip_is_idempotent(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="skip-twice@example.com")
    space = await _seed_book(db, slug="skip-twice")
    gateway = _RecordingGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, aid = await _gen_attempt(client, space.slug)
        first = await client.post(f"/api/v1/solve/attempts/{aid}/skip", json={"step_ordinal": 1})
        assert first.status_code == 200, first.text
        second = await client.post(f"/api/v1/solve/attempts/{aid}/skip", json={"step_ordinal": 1})
        assert second.status_code == 200, second.text
        assert second.json()["data"]["already_skipped"] is True
    assert len(await _skip_events(db, aid)) == 1, "重复跳过不得重复写事件"


@pytest.mark.asyncio
async def test_skip_after_incorrect_keeps_previous_verdict(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="skip-wrong@example.com")
    space = await _seed_book(db, slug="skip-wrong")
    gateway = _RecordingGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, aid = await _gen_attempt(client, space.slug)
        # 关键步 3 参考 $\sqrt{y}$：提交 x^3 → 符号判 incorrect（白名单内）。
        wrong = await client.post(
            f"/api/v1/solve/attempts/{aid}/steps", json={"ordinal": 3, "latex": "x^3"}
        )
        assert wrong.status_code == 200, wrong.text
        assert wrong.json()["data"]["verdict"] == "incorrect"
        resp = await client.post(f"/api/v1/solve/attempts/{aid}/skip", json={"step_ordinal": 3})
        assert resp.status_code == 200, resp.text
    step = (
        await db.execute(
            select(SolveStep).where(SolveStep.attempt_id == uuid.UUID(aid), SolveStep.ordinal == 3)
        )
    ).scalar_one()
    assert step.verdict == SolveVerdict.SKIPPED
    events = await _skip_events(db, aid)
    assert events[0].payload["previous_verdict"] == "incorrect"


@pytest.mark.asyncio
async def test_skip_correct_step_is_conflict(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="skip-correct@example.com")
    space = await _seed_book(db, slug="skip-correct")
    gateway = _RecordingGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, aid = await _gen_attempt(client, space.slug)
        ok_step = await client.post(
            f"/api/v1/solve/attempts/{aid}/steps",
            json={"ordinal": 1, "latex": "\\frac{a}{b}"},
        )
        assert ok_step.status_code == 200, ok_step.text
        assert ok_step.json()["data"]["verdict"] == "correct"
        resp = await client.post(f"/api/v1/solve/attempts/{aid}/skip", json={"step_ordinal": 1})
    assert resp.status_code == 409
    assert not await _skip_events(db, aid)


@pytest.mark.asyncio
async def test_complete_counts_skipped_and_no_error_item(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="skip-count@example.com")
    space = await _seed_book(db, slug="skip-count")
    gateway = _RecordingGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, aid = await _gen_attempt(client, space.slug)
        skip = await client.post(f"/api/v1/solve/attempts/{aid}/skip", json={"step_ordinal": 1})
        assert skip.status_code == 200, skip.text
        done = await client.post(f"/api/v1/solve/attempts/{aid}/complete")
        assert done.status_code == 200, done.text
        data = done.json()["data"]
        assert data["skipped"] == 1
        assert data["incorrect"] == 0
        # 跳过之后作答已结束：再跳必须 409。
        late = await client.post(f"/api/v1/solve/attempts/{aid}/skip", json={"step_ordinal": 3})
        assert late.status_code == 409
    items = (
        (
            await db.execute(
                select(SolveErrorItem).where(SolveErrorItem.attempt_id == uuid.UUID(aid))
            )
        )
        .scalars()
        .all()
    )
    assert not items, "skipped 不产错题（V-D2 不惩罚）"
