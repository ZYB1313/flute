"""C4/C5 检索与学习画像：强制 space_id 过滤、跨书拒绝、双键画像隔离。

跑在**真迁移库**上：``retrieve_passages`` 经 ``scoped_search`` → ``search_nodes``，
依赖迁移 0002 的 ``kb_bigram_tokenize`` 与 generated ``search_vector``。``create_all``
库里这些函数不存在（``pg_proc LIKE 'kb_%'`` → 0），检索断言在那种库上毫无意义。

每条「返回空/被拒」断言都配一个正对照，防止「查询写坏了恒返回空」被误判成「隔离生效」。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

import app.models  # noqa: F401  - registers every mapper on Base.metadata
from app.models.enums import EntryType
from app.models.learning import LearningEntry
from app.services.rag_context import Passage
from app.services.rag_retrieval import build_learning_profile, retrieve_passages
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking

_PREFIX = "kbsite_p14_rag"

_WIPED_TABLES = (
    "learning_entries",
    "highlights",
    "node_tags",
    "links",
    "node_contents",
    "node_versions",
    "nodes",
    "licenses",
    "tags",
    "spaces",
    "users",
)


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """Create a scratch database, run ``alembic upgrade head``, drop it after.

    Yields:
        AsyncIterator[str]: the migrated database's async URL.
    """
    admin, name, url = build_migrated_url(_PREFIX)
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def engine(migrated_url: str) -> AsyncIterator[AsyncEngine]:
    """An engine bound to the migrated scratch database.

    Yields:
        AsyncIterator[AsyncEngine]: engine disposed after each test.
    """
    eng = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest.fixture
async def db(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """A session on the migrated database that wipes its rows afterwards.

    Yields:
        AsyncIterator[AsyncSession]: session for one test.
    """
    from app.db.base import Base

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    async with factory() as cleanup:
        for name in _WIPED_TABLES:
            await cleanup.execute(delete(Base.metadata.tables[name]))
        await cleanup.commit()


# ---------------------------------------------------------------------------
# fixture data
# ---------------------------------------------------------------------------


async def _make_user(session: AsyncSession, *, email: str) -> Any:
    """Create a reader account.

    Args:
        session: database session.
        email: unique address.

    Returns:
        Any: the created :class:`User`.
    """
    from app.models.enums import UserRole, UserStatus
    from app.models.user import User

    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    return user


async def _make_space(session: AsyncSession, *, slug: str, name: str) -> Any:
    """Create a library.

    Args:
        session: database session.
        slug: URL identifier.
        name: display name.

    Returns:
        Any: the created :class:`Space`.
    """
    from app.models.enums import SpaceVisibility
    from app.models.space import Space

    space = Space(name=name, slug=slug, visibility=SpaceVisibility.LICENSED)
    session.add(space)
    await session.flush()
    return space


async def _make_node(
    session: AsyncSession, *, space: Any, path: str, title: str, body: str
) -> Any:
    """Create a published document with a searchable body.

    Args:
        session: database session.
        space: owning library.
        path: space-relative path.
        title: display title.
        body: markdown source; the generated column indexes it on commit.

    Returns:
        Any: the created :class:`Node`.
    """
    import hashlib

    from app.models.enums import NodeKind, PublishStatus, VisibleScope
    from app.models.node import Node, NodeContent
    from app.services.parse_pipeline import persist_parse_result

    node = Node(
        id=uuid.uuid4(),
        space_id=space.id,
        path=path,
        title=title,
        kind=NodeKind.MD,
        published_status=PublishStatus.PUBLISHED,
        visible_scope=VisibleScope.ALL,
    )
    session.add(node)
    await session.flush()
    session.add(
        NodeContent(
            node_id=node.id,
            body=body,
            body_sha256=hashlib.sha256(body.encode()).hexdigest(),
            word_count=len(body),
        )
    )
    await persist_parse_result(session, node=node, raw_text=body)
    await session.commit()
    return node


async def _reader_scope(session: AsyncSession, user: Any) -> Any:
    """Build a ContentScope for a reader holding an unlimited licence.

    ``space_ids=None`` means "every licensed space", so narrowing depends entirely
    on the server-injected ``space_id`` -- which is exactly what C4/H1 test.

    Args:
        session: database session.
        user: the account to build a scope for.

    Returns:
        Any: a :class:`ContentScope` with an active licence.
    """
    from datetime import UTC, datetime, timedelta

    from app.models.activation import License
    from app.models.enums import LicenseStatus
    from app.services.auth import AuthContext
    from app.services.scope import scope_from_context

    session.add(
        License(
            user_id=user.id,
            start_at=datetime.now(UTC),
            expire_at=datetime.now(UTC) + timedelta(days=30),
            status=LicenseStatus.ACTIVE,
            space_ids=None,
        )
    )
    await session.commit()
    await session.refresh(user, ["entitlement"])
    ctx = AuthContext(user=user, session=None, audience="kb-site-user")  # type: ignore[arg-type]
    return scope_from_context(ctx)


async def _two_books(session: AsyncSession) -> tuple[Any, Any, Any, Any]:
    """Build books A and B, each with a distinctive searchable document.

    Args:
        session: database session.

    Returns:
        tuple: ``(space_a, space_b, node_a, node_b)``.
    """
    space_a = await _make_space(session, slug="book-a", name="书 A")
    space_b = await _make_space(session, slug="book-b", name="书 B")
    node_a = await _make_node(
        session,
        space=space_a,
        path="数学/极限.md",
        title="极限",
        body="# 极限\n\n数列极限的 epsilon 定义与证明方法。\n",
    )
    node_b = await _make_node(
        session,
        space=space_b,
        path="物理/力学.md",
        title="力学",
        body="# 力学\n\n牛顿第二定律与 epsilon 无关的力学内容。\n",
    )
    return space_a, space_b, node_a, node_b


async def _add_entry(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID,
    concept: str,
    entry_type: EntryType = EntryType.WEAKNESS,
    severity: str | None = "错误",
) -> None:
    """Insert one learning entry (user-state, double-keyed).

    Args:
        session: database session.
        user_id: owner.
        space_id: book.
        concept: concept name.
        entry_type: source type.
        severity: severity label.
    """
    session.add(
        LearningEntry(
            user_id=user_id,
            space_id=space_id,
            entry_type=entry_type,
            concept_name=concept,
            severity=severity,
            payload={},
        )
    )
    await session.commit()


# ---------------------------------------------------------------------------
# retrieve_passages — C4 space_id confinement
# ---------------------------------------------------------------------------


async def test_retrieve_returns_passages_from_the_same_book(db: AsyncSession) -> None:
    """在书 A 提问「极限」能检索到书 A 的片段（正对照：检索确实工作）。"""
    space_a, _space_b, node_a, _nb = await _two_books(db)
    user = await _make_user(db, email="rag-reader@example.com")
    scope = await _reader_scope(db, user)

    passages = await retrieve_passages(
        db, scope, space_id=space_a.id, query="极限 epsilon"
    )

    assert len(passages) >= 1
    assert all(isinstance(p, Passage) for p in passages)
    # 命中的一定是书 A 的那篇（标题「极限」）。
    assert any("极限" in p.title for p in passages)
    assert node_a is not None


async def test_retrieve_confines_to_one_space_cross_book_refused(db: AsyncSession) -> None:
    """跨书提问被拒：在书 A 检索书 B 独有的内容，返回空（C4 / 门禁一）。

    「epsilon」两本书正文都有，但用 space_id=书A 检索时，绝不能返回书 B 的片段。
    """
    space_a, space_b, _na, node_b = await _two_books(db)
    user = await _make_user(db, email="rag-cross@example.com")
    scope = await _reader_scope(db, user)

    passages_a = await retrieve_passages(db, scope, space_id=space_a.id, query="epsilon")

    # 书 A 的检索结果里不能出现书 B 的节点。
    assert all("力学" not in p.title for p in passages_a)
    # 正对照：同一个 query 在书 B 能检到书 B 的内容（证明不是查询坏了恒空）。
    passages_b = await retrieve_passages(db, scope, space_id=space_b.id, query="epsilon")
    assert any("力学" in p.title for p in passages_b)
    assert node_b is not None
    assert space_b is not None


async def test_retrieve_empty_when_no_match(db: AsyncSession) -> None:
    """检索无命中时返回空序列 —— 这是 C4 拒答模板的触发条件。"""
    space_a, _space_b, _na, _nb = await _two_books(db)
    user = await _make_user(db, email="rag-empty@example.com")
    scope = await _reader_scope(db, user)

    passages = await retrieve_passages(
        db, scope, space_id=space_a.id, query="完全不存在的量子色动力学xyz"
    )

    assert list(passages) == []


async def test_retrieve_strips_markup_from_snippets(db: AsyncSession) -> None:
    """检索片段的 ``<mark>`` 与 HTML 转义已被剥掉（喂给模型的是纯文本）。"""
    space_a, _space_b, _na, _nb = await _two_books(db)
    user = await _make_user(db, email="rag-markup@example.com")
    scope = await _reader_scope(db, user)

    passages = await retrieve_passages(db, scope, space_id=space_a.id, query="epsilon")

    assert len(passages) >= 1
    for p in passages:
        assert "<mark>" not in p.text
        assert "&lt;" not in p.text and "&amp;" not in p.text


# ---------------------------------------------------------------------------
# build_learning_profile — C3 double-key isolation
# ---------------------------------------------------------------------------


async def test_profile_lists_weak_concepts(db: AsyncSession) -> None:
    """画像列出薄弱概念（来自 WEAKNESS 记录）。"""
    space_a, _space_b, _na, _nb = await _two_books(db)
    user = await _make_user(db, email="prof-weak@example.com")
    await _add_entry(db, user_id=user.id, space_id=space_a.id, concept="极限")
    await _add_entry(db, user_id=user.id, space_id=space_a.id, concept="导数")

    profile = await build_learning_profile(db, user_id=user.id, space_id=space_a.id)

    assert "极限" in profile
    assert "导数" in profile


async def test_profile_isolated_by_user(db: AsyncSession) -> None:
    """双键隔离（C3）：user A 的画像不含 user B 的错题。"""
    space_a, _space_b, _na, _nb = await _two_books(db)
    user_a = await _make_user(db, email="prof-a@example.com")
    user_b = await _make_user(db, email="prof-b@example.com")
    await _add_entry(db, user_id=user_a.id, space_id=space_a.id, concept="A的薄弱点")
    await _add_entry(db, user_id=user_b.id, space_id=space_a.id, concept="B的薄弱点")

    profile_a = await build_learning_profile(db, user_id=user_a.id, space_id=space_a.id)

    assert "A的薄弱点" in profile_a
    assert "B的薄弱点" not in profile_a


async def test_profile_isolated_by_space(db: AsyncSession) -> None:
    """双键隔离（C3）：书 A 的画像不混进书 B 的错题。"""
    space_a, space_b, _na, _nb = await _two_books(db)
    user = await _make_user(db, email="prof-space@example.com")
    await _add_entry(db, user_id=user.id, space_id=space_a.id, concept="书A薄弱点")
    await _add_entry(db, user_id=user.id, space_id=space_b.id, concept="书B薄弱点")

    profile_a = await build_learning_profile(db, user_id=user.id, space_id=space_a.id)

    assert "书A薄弱点" in profile_a
    assert "书B薄弱点" not in profile_a


async def test_profile_empty_for_new_user(db: AsyncSession) -> None:
    """没有学习记录时返回空串（新用户合法状态，不是错误）。"""
    space_a, _space_b, _na, _nb = await _two_books(db)
    user = await _make_user(db, email="prof-new@example.com")

    profile = await build_learning_profile(db, user_id=user.id, space_id=space_a.id)

    assert profile == ""


async def test_profile_caps_weak_concepts(db: AsyncSession) -> None:
    """薄弱概念数量受 max_concepts 上限约束（C6 精神：画像不能无限膨胀）。"""
    space_a, _space_b, _na, _nb = await _two_books(db)
    user = await _make_user(db, email="prof-cap@example.com")
    for i in range(10):
        await _add_entry(db, user_id=user.id, space_id=space_a.id, concept=f"概念{i}")

    profile = await build_learning_profile(
        db, user_id=user.id, space_id=space_a.id, max_concepts=3
    )

    # 只有 3 个概念出现在画像里。
    present = sum(1 for i in range(10) if f"概念{i}" in profile)
    assert present == 3
