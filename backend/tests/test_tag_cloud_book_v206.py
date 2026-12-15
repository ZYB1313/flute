"""v2.0.6 需求9：标签词云分书籍选择。

通过真实 ``GET /tags`` 端点在真实迁移库上钉住三条契约：

* 不带 ``space`` 时保持旧行为：全站可见语料的计数（正对照）；
* ``?space=`` 把计数收窄到该书可见笔记，且对管理员同样生效；
* 不可见/不存在的 slug 一律 404，参数不能用来探测私有库。

每条「他书不出现」断言都配正对照，防止查询坏掉伪装成隔离。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

import app.models  # noqa: F401  - registers every mapper on Base.metadata
from app.db.session import get_db
from app.main import create_app
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking

_PREFIX = "kbsite_v206_tagcloud"

_WIPED_TABLES = (
    "node_tags",
    "links",
    "node_contents",
    "node_versions",
    "nodes",
    "login_sessions",
    "licenses",
    "tags",
    "spaces",
    "users",
)


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """Create a scratch database, run ``alembic upgrade head``, drop it after."""
    admin, name, url = build_migrated_url(_PREFIX)
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def engine(migrated_url: str) -> AsyncIterator[AsyncEngine]:
    """An engine bound to the migrated scratch database."""
    eng = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest.fixture
async def db(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """A session that wipes its rows afterwards."""
    from app.db.base import Base

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    async with factory() as cleanup:
        for name in _WIPED_TABLES:
            await cleanup.execute(delete(Base.metadata.tables[name]))
        await cleanup.commit()


async def _seed(session: AsyncSession) -> None:
    """两本可见书各带标签文档，另有一本私有书带标签（探测防护的正对照）。"""
    from app.models.enums import (
        NodeKind,
        PublishStatus,
        SpaceVisibility,
        UserRole,
        UserStatus,
        VisibleScope,
    )
    from app.models.node import Node
    from app.models.space import Space
    from app.models.tag import NodeTag, Tag
    from app.models.user import User

    reader = User(email="cloud@example.com", role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(reader)
    await session.flush()

    for name in ("数学", "物理", "私有词"):
        session.add(Tag(name=name, slug=name))

    plan = (
        ("calc", "微积分", SpaceVisibility.LICENSED, "数学", 2),
        ("mech", "力学", SpaceVisibility.LICENSED, "物理", 1),
        ("vault", "私密库", SpaceVisibility.PRIVATE, "私有词", 1),
    )
    for slug, title, vis, tag_name, doc_count in plan:
        space = Space(name=title, slug=slug, visibility=vis)
        session.add(space)
        await session.flush()
        for i in range(doc_count):
            node = Node(
                id=uuid.uuid4(),
                space_id=space.id,
                path=f"{title}/{title}{i}.md",
                title=f"{title}{i}",
                kind=NodeKind.MD,
                published_status=PublishStatus.PUBLISHED,
                visible_scope=VisibleScope.ALL,
            )
            session.add(node)
            await session.flush()
            session.add(NodeTag(node_id=node.id, tag_name=tag_name, source="inline"))
    await session.commit()


async def _login(client: AsyncClient, session: AsyncSession, email: str) -> dict[str, str]:
    """Sign in over the real dev-code flow and return an auth header."""
    from app.models.enums import UserRole, UserStatus
    from app.models.user import User

    existing = await session.scalar(select(User.id).where(User.email == email))
    if existing is None:
        session.add(User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE))
        await session.flush()
    sent = await client.post("/api/v1/auth/send-code", json={"email": email, "purpose": "login"})
    assert sent.status_code == 200, sent.text
    code = sent.json()["data"]["dev_code"]
    login = await client.post("/api/v1/auth/login", json={"email": email, "code": code})
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['data']['access_token']}"}


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[AsyncClient]:
    """An ASGI client bound to the test session."""
    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[get_db] = _override_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _counts(payload: Any) -> dict[str, int]:
    return {t["name"]: t["node_count"] for t in payload}


@pytest.mark.asyncio
async def test_tags_without_space_keeps_whole_corpus(client: AsyncClient, db: AsyncSession) -> None:
    """正对照：不带 space 仍是全站可见计数，私有库的词不出现。"""
    await _seed(db)
    auth = await _login(client, db, "cloud@example.com")

    resp = await client.get("/api/v1/tags", headers=auth)
    assert resp.status_code == 200, resp.text
    counts = _counts(resp.json()["data"])
    assert counts.get("数学") == 2, f"全站计数应含两篇数学笔记：{counts}"
    assert counts.get("物理") == 1, f"全站计数应含一篇物理笔记：{counts}"
    assert "私有词" not in counts, "私有库标签不得泄漏进全站词云"


@pytest.mark.asyncio
async def test_tags_space_param_confines_counts(client: AsyncClient, db: AsyncSession) -> None:
    """?space=calc 只数该书：数学=2，物理不出现。"""
    await _seed(db)
    auth = await _login(client, db, "cloud@example.com")

    resp = await client.get("/api/v1/tags", params={"space": "calc"}, headers=auth)
    assert resp.status_code == 200, resp.text
    counts = _counts(resp.json()["data"])
    assert counts == {"数学": 2}, f"单书词云混入他书标签：{counts}"


@pytest.mark.asyncio
async def test_tags_unknown_or_private_space_is_404(
    client: AsyncClient, db: AsyncSession
) -> None:
    """不存在与不可见的 slug 都是 404，不能探测私有库。"""
    await _seed(db)
    auth = await _login(client, db, "cloud@example.com")

    for slug in ("no-such-book", "vault"):
        resp = await client.get("/api/v1/tags", params={"space": slug}, headers=auth)
        assert resp.status_code == 404, f"{slug}: {resp.status_code} {resp.text}"


@pytest.mark.asyncio
async def test_tags_space_param_also_binds_admin(client: AsyncClient, db: AsyncSession) -> None:
    """收窄对管理员同样生效（与图谱分书同款双闸）。"""
    from app.core.security import hash_password
    from app.models.enums import UserRole, UserStatus
    from app.models.user import User

    await _seed(db)
    admin_email = "cloud-admin@example.com"
    db.add(
        User(
            email=admin_email,
            role=UserRole.ADMIN,
            status=UserStatus.ACTIVE,
            password_hash=hash_password("correct-horse-battery"),
        )
    )
    await db.flush()
    auth = await _login(client, db, admin_email)

    resp = await client.get("/api/v1/tags", params={"space": "mech"}, headers=auth)
    assert resp.status_code == 200, resp.text
    counts = _counts(resp.json()["data"])
    assert counts == {"物理": 1}, f"管理员单书词云混入他书：{counts}"
