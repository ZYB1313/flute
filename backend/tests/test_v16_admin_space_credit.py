"""v1.6 需求9/11 门禁：管理员删书（级联+审计）与自定义任意用户 Credits。

跑在真迁移库上：删书要验证外键级联真实发生，余额调整要验证「余额==流水之和」
不变量与审计动词落库（0028 扩 CHECK 后才能真正写入）。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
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

import app.models  # noqa: F401  - registers every mapper on Base.metadata
from app.api.deps import get_admin_context
from app.api.v1.admin import self_build as admin_self_build
from app.api.v1.admin import spaces as admin_spaces
from app.core.deps import get_db
from app.models.credit import CreditAccount, CreditTransaction
from app.models.enums import AuditAction, EntryType
from app.models.highlight import Highlight
from app.models.learning import LearningEntry
from app.models.log import AuditLog
from app.models.node import Node
from app.models.space import Space
from app.models.user import User
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking

_PREFIX = "kbsite_v16_admin"

_WIPED = (
    "credit_transactions",
    "credit_accounts",
    "audit_logs",
    "learning_entries",
    "highlights",
    "node_contents",
    "nodes",
    "spaces",
    "users",
)


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """Create a scratch database, run alembic upgrade head, drop after."""
    admin, name, url = build_migrated_url(_PREFIX)
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def session_factory(migrated_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A session factory bound to the migrated scratch database."""
    engine: AsyncEngine = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        yield async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture
async def db(session_factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    """A session that wipes created rows afterwards."""
    from app.db.base import Base

    async with session_factory() as session:
        yield session
    async with session_factory() as cleanup:
        for name in _WIPED:
            await cleanup.execute(delete(Base.metadata.tables[name]))
        await cleanup.commit()


def _app(session_factory: async_sessionmaker[AsyncSession], auth: Any) -> FastAPI:
    """Build an app with the two admin routers and an injected admin context."""
    from app.core.errors import register_exception_handlers

    application = FastAPI()
    register_exception_handlers(application)

    async def _override_user() -> Any:
        return auth

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    application.dependency_overrides[get_admin_context] = _override_user
    application.dependency_overrides[get_db] = _override_db
    application.include_router(admin_spaces.router, prefix="/api/v1/admin")
    application.include_router(admin_self_build.router, prefix="/api/v1/admin")
    return application


async def _seed(db: AsyncSession) -> tuple[User, Space, Node]:
    """One admin, one book with a node + highlight + learning entry."""
    admin = User(
        id=uuid.uuid4(), email=f"v16-admin-{uuid.uuid4().hex[:6]}@example.com", role="admin"
    )
    db.add(admin)
    space = Space(id=uuid.uuid4(), name="待删书", slug=f"del-{uuid.uuid4().hex[:6]}")
    db.add(space)
    await db.flush()
    node = Node(id=uuid.uuid4(), space_id=space.id, title="章", path="a.md", kind="md")
    db.add(node)
    await db.flush()
    db.add(
        Highlight(
            id=uuid.uuid4(),
            user_id=admin.id,
            space_id=space.id,
            node_id=node.id,
            chapter_path="a",
            anchor_text="画线",
            highlighted_text="画线",
        )
    )
    db.add(
        LearningEntry(
            id=uuid.uuid4(),
            user_id=admin.id,
            space_id=space.id,
            entry_type=EntryType.QUIZ,
            concept_name="概念",
            payload={},
        )
    )
    await db.commit()
    return admin, space, node


def _auth(admin: User) -> Any:
    """Build the AuthContext shape the admin dependency returns."""
    from app.services.auth import AuthContext

    session = type("S", (), {"id": uuid.uuid4()})()
    return AuthContext(user=admin, session=session, audience="kb-site-admin")  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_delete_space_cascades_and_audits(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """DELETE /admin/spaces/{id} → 书/节点/画线/学习记录级联删除 + space_delete 审计。"""
    admin, space, node = await _seed(db)
    application = _app(session_factory, _auth(admin))
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://t") as client:
        response = await client.delete(f"/api/v1/admin/spaces/{space.id}")
    assert response.status_code == 200
    assert response.json()["data"]["deleted"] is True

    assert (
        await db.scalar(select(func.count()).select_from(Space).where(Space.id == space.id))
    ) == 0
    assert (
        await db.scalar(select(func.count()).select_from(Node).where(Node.id == node.id))
    ) == 0
    assert (
        await db.scalar(
            select(func.count()).select_from(Highlight).where(Highlight.space_id == space.id)
        )
    ) == 0
    assert (
        await db.scalar(
            select(func.count())
            .select_from(LearningEntry)
            .where(LearningEntry.space_id == space.id)
        )
    ) == 0
    verbs = (
        await db.execute(select(AuditLog.action).where(AuditLog.target_id == str(space.id)))
    ).scalars().all()
    assert AuditAction.SPACE_DELETE in verbs


@pytest.mark.asyncio
async def test_delete_missing_space_404_with_reason(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """不存在的书 → 404 且带人话原因（需求10）。"""
    admin, _space, _node = await _seed(db)
    application = _app(session_factory, _auth(admin))
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://t") as client:
        response = await client.delete(f"/api/v1/admin/spaces/{uuid.uuid4()}")
    assert response.status_code == 404
    assert response.json()["msg"]


@pytest.mark.asyncio
async def test_adjust_credits_up_and_down_keeps_ledger_invariant(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """adjust 可加可减；余额==流水之和；credit_adjust 审计落库。"""
    admin, _space, _node = await _seed(db)
    from app.services.credit_service import grant

    await grant(
        session=db, user_id=admin.id, amount=100, reason="seed", ref_key=f"seed:{uuid.uuid4()}"
    )
    await db.commit()
    application = _app(session_factory, _auth(admin))
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://t") as client:
        up = await client.post(
            f"/api/v1/admin/self-build/credits/{admin.id}/adjust", json={"balance": 500}
        )
        assert up.status_code == 200
        assert up.json()["data"]["balance"] == 500
        down = await client.post(
            f"/api/v1/admin/self-build/credits/{admin.id}/adjust", json={"balance": 30}
        )
        assert down.status_code == 200
        assert down.json()["data"]["balance"] == 30

    account = await db.scalar(
        select(CreditAccount).where(CreditAccount.user_id == admin.id)
    )
    assert account is not None and account.balance == 30
    ledger_sum = await db.scalar(
        select(func.coalesce(func.sum(CreditTransaction.delta), 0)).where(
            CreditTransaction.user_id == admin.id
        )
    )
    assert ledger_sum == 30  # 不变量：余额 == 流水之和
    verbs = (
        await db.execute(select(AuditLog.action).where(AuditLog.target_id == str(admin.id)))
    ).scalars().all()
    assert verbs.count(AuditAction.CREDIT_ADJUST) == 2
