"""1.1 graph regressions: book picker isolation + tags are never vertices.

Two claims, each driven through the REAL ``GET /graph`` endpoint on a real
migrated database:

* ``?space=`` confines the graph to one book for readers AND administrators,
  and an invisible slug is a 404 (not a silent empty graph, not a leak);
* the payload carries no tag data on vertices -- tags are document metadata
  and belong to the tag cloud, never to the knowledge graph.

Every "nothing from the other book" assertion is paired with a positive
control, so a broken query cannot masquerade as isolation.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete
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

_PREFIX = "kbsite_v11_graph"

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


async def _seed_two_books(session: AsyncSession) -> tuple[Any, Any, Any, Any]:
    """Two books with tagged documents and one intra-book edge each."""
    from app.models.enums import (
        NodeKind,
        PublishStatus,
        SpaceVisibility,
        UserRole,
        UserStatus,
        VisibleScope,
    )
    from app.models.node import Node, NodeContent
    from app.models.space import Space
    from app.models.tag import NodeTag, Tag
    from app.models.user import User
    from app.services.parse_pipeline import persist_parse_result

    reader = User(email="picker@example.com", role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(reader)
    await session.flush()

    books = []
    nodes = []
    for slug, title, tag in (("calc", "微积分", "数学"), ("mech", "力学", "物理")):
        space = Space(name=title, slug=slug, visibility=SpaceVisibility.LICENSED)
        session.add(space)
        await session.flush()

        def _doc(path: str, doc_title: str, owner: Space = space) -> Node:
            node = Node(
                id=uuid.uuid4(),
                space_id=owner.id,
                path=path,
                title=doc_title,
                kind=NodeKind.MD,
                published_status=PublishStatus.PUBLISHED,
                visible_scope=VisibleScope.ALL,
            )
            session.add(node)
            return node

        # Create BOTH documents before parsing either, so the wikilink target
        # already exists when _replace_links resolves it (a dangling link would
        # leave the graph edgeless and the positive control vacuous).
        body = f"# {title}\n\n{title}正文。参见 [[{title}续]]。\n"
        node = _doc(f"{title}.md", title)
        body2 = f"# {title}续\n\n{title}续正文。\n"
        node2 = _doc(f"{title}续.md", f"{title}续")
        await session.flush()
        session.add(NodeContent(node_id=node.id, body=body, body_sha256="x" * 64))
        session.add(NodeContent(node_id=node2.id, body=body2, body_sha256="y" * 64))
        await persist_parse_result(session, node=node2, raw_text=body2)
        await persist_parse_result(session, node=node, raw_text=body)
        if await session.get(Tag, tag) is None:
            session.add(Tag(name=tag, slug=tag))
        session.add(NodeTag(node_id=node.id, tag_name=tag, source="inline"))
        books.append(space)
        nodes.append(node)
    await session.commit()
    return books[0], books[1], nodes[0], nodes[1]


async def _login(client: AsyncClient, session: AsyncSession, email: str) -> dict[str, str]:
    """Sign in over the real dev-code flow and return an auth header."""
    from sqlalchemy import select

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


@pytest.mark.asyncio
async def test_graph_space_param_confines_to_one_book(
    client: AsyncClient, db: AsyncSession
) -> None:
    """?space=calc returns only calc's vertices; the whole-vault call sees both."""
    await _seed_two_books(db)
    auth = await _login(client, db, "picker@example.com")

    whole = await client.get("/api/v1/graph", headers=auth)
    assert whole.status_code == 200, whole.text
    whole_titles = {n["title"] for n in whole.json()["data"]["nodes"]}
    assert {"微积分", "力学"} <= whole_titles, "正对照：全站图应含两本书"

    narrowed = await client.get("/api/v1/graph", params={"space": "calc"}, headers=auth)
    assert narrowed.status_code == 200, narrowed.text
    payload = narrowed.json()["data"]
    titles = {n["title"] for n in payload["nodes"]}
    assert titles and titles <= {"微积分", "微积分续"}, f"单书图混入了他书节点：{titles}"
    assert payload["edges"], "正对照：单书内部应有引用边"


@pytest.mark.asyncio
async def test_graph_vertices_carry_no_tags(client: AsyncClient, db: AsyncSession) -> None:
    """Tags are metadata, never graph vertices or vertex fields (1.1)."""
    await _seed_two_books(db)
    auth = await _login(client, db, "picker@example.com")

    resp = await client.get("/api/v1/graph", headers=auth)
    assert resp.status_code == 200, resp.text
    nodes = resp.json()["data"]["nodes"]
    assert nodes, "正对照：图应非空"
    for node in nodes:
        assert "tags" not in node, f"图谱顶点仍携带标签字段：{node}"
        assert node["kind"] in {"md", "base", "asset"}, f"非法节点类型：{node}"
    titles = {n["title"] for n in nodes}
    assert "数学" not in titles and "物理" not in titles, "标签名不得成为图节点"


@pytest.mark.asyncio
async def test_graph_unknown_space_is_404(client: AsyncClient, db: AsyncSession) -> None:
    """An invisible or nonexistent slug cannot probe libraries through ?space=."""
    await _seed_two_books(db)
    auth = await _login(client, db, "picker@example.com")

    resp = await client.get("/api/v1/graph", params={"space": "no-such-book"}, headers=auth)
    assert resp.status_code == 404, resp.text


@pytest.mark.asyncio
async def test_graph_space_param_also_binds_admin(client: AsyncClient, db: AsyncSession) -> None:
    """The narrowing binds administrators too (the pinned-space double gate)."""
    from app.core.security import hash_password
    from app.models.enums import UserRole, UserStatus
    from app.models.user import User

    await _seed_two_books(db)
    admin_email = "graph-admin@example.com"
    db.add(
        User(
            email=admin_email,
            role=UserRole.ADMIN,
            status=UserStatus.ACTIVE,
            password_hash=hash_password("correct-horse-battery"),
        )
    )
    await db.flush()
    # The reader endpoints decode a USER-audience token; an admin reaches them
    # with a reader-audience session obtained through the normal code flow.
    # The role on the account is what makes the scope is_admin, which is the
    # property under test here.
    auth = await _login(client, db, admin_email)

    resp = await client.get("/api/v1/graph", params={"space": "mech"}, headers=auth)
    assert resp.status_code == 200, resp.text
    titles = {n["title"] for n in resp.json()["data"]["nodes"]}
    assert titles and titles <= {"力学", "力学续"}, f"管理员单书图混入他书：{titles}"
