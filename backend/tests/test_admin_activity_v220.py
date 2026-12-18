"""V2.2.0 backend regression: 后台用户活度统计 (需求⑫).

What each case pins down:

* **Behavior-based, not login-based** -- DAU/WAU/MAU count DISTINCT users with
  at least one action in the rolling 1/7/30-day window; the action streams are
  solve_events (via attempt ownership), learning_entries and ai_user_messages.
  A registered account with zero actions never counts.
* **Soft-deleted learning rows excluded** -- ``deleted_at IS NOT NULL`` entries
  do not make their owner active.
* **Deleted accounts excluded** -- a soft-deleted (DELETED status) user's fresh
  actions never count toward any window.
* **Formulas** -- stickiness = DAU/MAU (0 when MAU=0, no division by zero);
  per-capita = 7-day action count / WAU (0 when WAU=0).
* **Empty site** -- all counters zero, no crash.

Runs against a REAL migrated database (alembic head, incl. 0049).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

import app.models  # noqa: F401 - registers every mapper on Base.metadata
from app.api.deps import get_admin_context
from app.api.v1.admin import users as admin_users_api
from app.core.deps import get_db
from app.models.ai_message import AiUserMessage
from app.models.enums import EntryType, SolveAttemptStatus, UserRole, UserStatus
from app.models.learning import LearningEntry
from app.models.solve import SolveAttempt, SolveEvent
from app.models.user import User
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_solve_v211 import _WIPED_TABLES, _client, _seed_problem
from tests.test_stage_p1_4_rag import _auth_context, _make_space

_PREFIX = "kbsite_admin_activity_v220"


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


def _admin_app(session_factory: async_sessionmaker[AsyncSession], admin: Any) -> FastAPI:
    from app.core.errors import register_exception_handlers

    application = FastAPI()
    register_exception_handlers(application)

    async def _override_admin() -> Any:
        return _auth_context(admin)

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    application.dependency_overrides[get_admin_context] = _override_admin
    application.dependency_overrides[get_db] = _override_db
    application.include_router(admin_users_api.router, prefix="/api/v1/admin")
    return application


async def _user(
    db: AsyncSession, *, email: str, status: UserStatus = UserStatus.ACTIVE
) -> User:
    user = User(email=email, role=UserRole.USER, status=status)
    db.add(user)
    await db.flush()
    return user


async def _solve_action(
    db: AsyncSession, user: User, space: Any, *, at: datetime, ordinal: int = 1
) -> None:
    problem = await _seed_problem(
        db, space=space, title="活度题", with_refs=False, ordinal=ordinal
    )
    attempt = SolveAttempt(
        user_id=user.id,
        space_id=space.id,
        problem_id=problem.id,
        status=SolveAttemptStatus.IN_PROGRESS,
    )
    db.add(attempt)
    await db.flush()
    db.add(
        SolveEvent(attempt_id=attempt.id, kind="step_submitted", payload={}, created_at=at)
    )


@pytest.mark.asyncio
async def test_activity_counts_behavior_not_registration(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    now = datetime.now(UTC)
    admin = await _user(db, email="act-admin@example.com")
    admin.role = UserRole.ADMIN
    space = await _make_space(db, slug="act-book", name="书")
    alice = await _user(db, email="act-alice@example.com")
    bob = await _user(db, email="act-bob@example.com")
    carol = await _user(db, email="act-carol@example.com")
    dave = await _user(db, email="act-dave@example.com")
    erin = await _user(db, email="act-erin@example.com", status=UserStatus.DELETED)
    # 只有注册、没有任何学习行为 → 不计活度。
    await _user(db, email="act-idle@example.com")

    # alice：今天的陪写提交 + 今天的问答 → DAU/WAU/MAU 各计 1 人、2 条行为。
    await _solve_action(db, alice, space, at=now - timedelta(hours=2))
    db.add(
        AiUserMessage(
            user_id=alice.id, space_id=space.id, mode="chat", content="问", created_at=now
        )
    )
    # bob：3 天前的学习记录 → 仅 WAU/MAU。
    db.add(
        LearningEntry(
            user_id=bob.id,
            space_id=space.id,
            entry_type=EntryType.SOLVE,
            payload={},
            created_at=now - timedelta(days=3),
        )
    )
    # carol：10 天前的问答 → 仅 MAU。
    db.add(
        AiUserMessage(
            user_id=carol.id,
            space_id=space.id,
            mode="chat",
            content="旧问",
            created_at=now - timedelta(days=10),
        )
    )
    # dave：唯一记录已软删 → 任何窗口都不计。
    db.add(
        LearningEntry(
            user_id=dave.id,
            space_id=space.id,
            entry_type=EntryType.SOLVE,
            payload={},
            created_at=now - timedelta(days=1),
            deleted_at=now,
        )
    )
    # erin：账号已删但行为是今天 → 不计。
    await _solve_action(db, erin, space, at=now, ordinal=2)
    await db.commit()

    app = _admin_app(session_factory, admin)
    async with _client(app) as client:
        resp = await client.get("/api/v1/admin/users/activity")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["dau"] == 1
    assert data["wau"] == 2
    assert data["mau"] == 3
    # 粘性 = DAU/MAU = 1/3；人均 = 近7天行为总数(2+1)/WAU(2) = 1.5。
    assert data["stickiness"] == 0.3333
    assert data["actions_7d"] == 3
    assert data["actions_per_active_user_7d"] == 1.5
    assert "solve_events" in data["basis"]


@pytest.mark.asyncio
async def test_activity_empty_site_is_zero(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    admin = await _user(db, email="act-empty@example.com")
    admin.role = UserRole.ADMIN
    await db.commit()
    app = _admin_app(session_factory, admin)
    async with _client(app) as client:
        resp = await client.get("/api/v1/admin/users/activity")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["dau"] == 0
    assert data["wau"] == 0
    assert data["mau"] == 0
    assert data["stickiness"] == 0.0
    assert data["actions_7d"] == 0
    assert data["actions_per_active_user_7d"] == 0.0
