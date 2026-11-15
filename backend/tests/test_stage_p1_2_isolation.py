"""P1-2 acceptance: H-group isolation (H1 / H2 / H3 / H5).

Runs on a REAL Alembic-migrated database, not the ``create_all`` one from
``conftest.py``. That is not a preference: case 1 asserts on full-text search
results, and the ``kb_bigram_tokenize`` / ``kb_search_vector`` functions plus
the generated ``search_vector`` column exist only in migration 0002's SQL. On a
``create_all`` database they are absent (probed: ``pg_proc LIKE 'kb_%'`` → 0,
``is_generated`` → ``NEVER``), so a search assertion there would prove nothing
about the schema that ships.

The five H5 cases are kept verbatim from the master prompt:

1. two books A and B; asking inside A returns only node ids belonging to A;
2. highlighting inside A leaves B's highlight list empty;
3. userA's token asking for userB's highlight or learning entry → 403;
4. concurrent writes from userA and userB in the SAME book land separately;
5. deleting a document from A leaves B's graph vertices and tag counts unchanged.

Case 3 is asserted through a real ASGI app carrying the project's own exception
handlers, so "403" means the HTTP status a browser would see -- not merely a
Python exception class. The routes it calls are declared in the TEST, not in
production code: this stage delivers the isolation control (H1/H2), while the
reader-facing highlight endpoints belong to the I-group stage. Mounting a
throwaway route here proves the control produces 403 over HTTP without shipping
an endpoint the master prompt has not asked for yet.

Every "returns nothing" assertion is paired with a positive control, because an
isolation test that passes on an empty database is indistinguishable from one
that passes because the query is broken.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

import pytest
from fastapi import APIRouter, Depends, FastAPI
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
from app.api.isolation import space_isolation
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking

# NOTE: ``space_isolation`` is imported at MODULE level even though the probe
# routes that use it are declared inside test functions. That is load-bearing, not
# tidiness: this module has ``from __future__ import annotations``, so
# ``Annotated[Any, Depends(space_isolation(...))]`` is a STRING that FastAPI
# resolves with ``typing.get_type_hints`` against the function's module globals.
# A function-local import never lands in module globals, resolution silently
# fails, and FastAPI degrades the dependency into a required QUERY parameter --
# which surfaces as a confusing 400 "resolved: Field required" instead of a name
# error. (Found by mutation-testing the import position.)

# ---------------------------------------------------------------------------
# A real migrated database, shared by this module
# ---------------------------------------------------------------------------

_PREFIX = "kbsite_p12_iso"

#: Tables these tests write, child-first so foreign keys never block a wipe.
_WIPED_TABLES = (
    "highlights",
    "learning_entries",
    "user_activations",
    "audit_logs",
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

    Distinct from ``conftest``'s session-scoped engine on purpose: these tests
    need the migration SQL (search functions, generated column), which the
    ``create_all`` database does not have.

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

    Rollback is not enough here: case 4 commits deliberately, because a rival
    session cannot see uncommitted rows -- the same reason
    ``test_code_pool_concurrency.py`` commits. So the teardown deletes the rows
    these tests create instead, keeping the cases order-independent.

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
# Fixture data: two books, two readers, documents with searchable bodies
# ---------------------------------------------------------------------------


async def _make_user(session: AsyncSession, *, email: str, role: str = "user") -> Any:
    """Create an account and return it.

    Args:
        session: database session.
        email: unique address.
        role: ``user`` or ``admin``.

    Returns:
        Any: the created :class:`User`.
    """
    from app.models.enums import UserRole, UserStatus
    from app.models.user import User

    user = User(email=email, role=UserRole(role), status=UserStatus.ACTIVE)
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
    session: AsyncSession,
    *,
    space: Any,
    path: str,
    title: str,
    body: str,
    tags: list[str] | None = None,
) -> Any:
    """Create a published document with a searchable body and optional tags.

    ``published_status`` is ``published`` because a non-admin scope only ever
    sees published rows; leaving it ``draft`` would make every isolation case
    vacuously true.

    Args:
        session: database session.
        space: owning library.
        path: space-relative path.
        title: display title.
        body: markdown source; the generated column indexes it on commit.
        tags: tag names to attach.

    Returns:
        Any: the created :class:`Node`.
    """
    import hashlib

    from app.models.enums import NodeKind, PublishStatus, VisibleScope
    from app.models.node import Node, NodeContent
    from app.models.tag import NodeTag, Tag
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
    # Runs the real parser, so wikilinks and tags are built exactly as an import
    # would build them -- which is what H3 asserts against.
    await persist_parse_result(session, node=node, raw_text=body)
    if tags:
        for tag_name in tags:
            if await session.get(Tag, tag_name) is None:
                session.add(Tag(name=tag_name, slug=tag_name.replace("/", "--")))
            session.add(NodeTag(node_id=node.id, tag_name=tag_name, source="inline"))
    await session.commit()
    return node


async def _two_books(session: AsyncSession) -> tuple[Any, Any, Any, Any]:
    """Build books A and B, each with a distinctive searchable document.

    Both bodies contain ``epsilon`` so one query can prove which book a hit came
    from; each book also has a unique term for the positive controls.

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
        body="# 极限\n\n数列极限的定义与 epsilon 论证。参见 [[导数]]。\n",
        tags=["数学"],
    )
    node_b = await _make_node(
        session,
        space=space_b,
        path="物理/动量.md",
        title="动量",
        body="# 动量\n\n动量守恒定律与碰撞。epsilon 在数值方法中也出现。\n",
        tags=["物理"],
    )
    return (space_a, space_b, node_a, node_b)


async def _reader_scope(session: AsyncSession, user: Any) -> Any:
    """Build a ContentScope for a reader holding an unlimited licence.

    ``space_ids=None`` means "every licensed space", so the scope itself does not
    narrow by book. That is deliberate: if isolation depended on the licence
    whitelist, the server-injected ``space_id`` would go untested.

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


async def _admin_scope(session: AsyncSession, user: Any) -> Any:
    """Build a ContentScope for an administrator, who holds no licence.

    Mirrors production: an admin is seeded by ``create_admin.py`` without a
    licence row, and ``scope_from_context`` reports ``license_status="none"``,
    which is in ``_CONTENT_OK_STATUSES`` so the A6 gate passes.

    Args:
        session: database session.
        user: the admin account.

    Returns:
        Any: a :class:`ContentScope` with ``is_admin=True`` and no whitelist.
    """
    from app.services.auth import AuthContext
    from app.services.scope import scope_from_context

    await session.commit()
    await session.refresh(user, ["entitlement"])
    ctx = AuthContext(user=user, session=None, audience="kb-site-admin")  # type: ignore[arg-type]
    return scope_from_context(ctx)


# ---------------------------------------------------------------------------
# H1 — space_id may only be injected server-side, never from the request body
# ---------------------------------------------------------------------------


async def test_space_isolation_resolves_from_the_route_parameter(db: AsyncSession) -> None:
    """A slug in the PATH resolves to the space the caller may read (H1)."""
    space_a, _space_b, _na, _nb = await _two_books(db)
    user = await _make_user(db, email="iso-reader@example.com")
    scope = await _reader_scope(db, user)

    application, router = _build_app_with_scope(scope, session=db)

    @router.get("/probe/spaces/{slug}/tree")
    async def probe(
        resolved: Annotated[Any, Depends(space_isolation(param="slug"))]
    ) -> dict[str, Any]:
        return {"space_id": str(resolved.space_id), "name": resolved.name}

    async with _client(application, router) as client:
        response = await client.get("/probe/spaces/book-a/tree")
        assert response.status_code == 200, response.text
        assert response.json()["space_id"] == str(space_a.id)


async def test_space_isolation_rejects_a_body_supplied_space_id(db: AsyncSession) -> None:
    """A ``space_id`` in the request BODY is refused, not honoured (H1).

    H1's prohibition is only real if the server actively rejects the value. A
    dependency that merely "does not read the body" would pass while a future
    handler adds ``payload.space_id`` -- so the control inspects the body and
    fails the request. Rejected even when it matches the path, because the point
    is that the body is never a trusted source for it.
    """
    from app.core.errors import ErrorCode

    space_a, _space_b, _na, _nb = await _two_books(db)
    user = await _make_user(db, email="iso-body@example.com")
    scope = await _reader_scope(db, user)

    application, router = _build_app_with_scope(scope, session=db)

    @router.post("/probe/spaces/{slug}/query")
    async def probe(
        resolved: Annotated[Any, Depends(space_isolation(param="slug"))]
    ) -> dict[str, Any]:
        return {"space_id": str(resolved.space_id)}

    async with _client(application, router) as client:
        response = await client.post(
            "/probe/spaces/book-a/query", json={"space_id": str(space_a.id), "q": "epsilon"}
        )
        assert response.status_code == 400, response.text
        assert response.json()["code"] == ErrorCode.BAD_REQUEST

        # Positive control: the same route without the offending key succeeds,
        # so the 400 above is caused by the body field and not by the route.
        response = await client.post("/probe/spaces/book-a/query", json={"q": "epsilon"})
        assert response.status_code == 200, response.text


async def test_space_isolation_refuses_a_space_the_caller_cannot_see(db: AsyncSession) -> None:
    """A space outside the caller's licence is refused (H1).

    404 rather than 403, matching the existing reader convention in
    ``api/v1/content.py``: a private library must not be distinguishable from a
    nonexistent one, or the route becomes an enumeration oracle. H2's "403, not
    an empty list" governs user-owned rows and is asserted separately below.
    """
    from dataclasses import replace

    from app.core.errors import ErrorCode

    space_a, _space_b, _na, _nb = await _two_books(db)
    user = await _make_user(db, email="iso-narrow@example.com")
    scope = await _reader_scope(db, user)
    # Narrow the licence to book A only, then ask for book B. ``replace`` rather
    # than mutating: ContentScope is frozen on purpose, and a test that quietly
    # unfroze it would not be testing the real object.
    scope = replace(scope, space_ids=(space_a.id,))

    application, router = _build_app_with_scope(scope, session=db)

    @router.get("/probe/spaces/{slug}/x")
    async def probe(
        resolved: Annotated[Any, Depends(space_isolation(param="slug"))]
    ) -> dict[str, Any]:
        return {"space_id": str(resolved.space_id)}

    async with _client(application, router) as client:
        response = await client.get("/probe/spaces/book-b/x")
        assert response.status_code == 404, response.text
        assert response.json()["code"] == ErrorCode.SPACE_FORBIDDEN


# ---------------------------------------------------------------------------
# Shared HTTP plumbing for the probe routes
# ---------------------------------------------------------------------------


def _build_app_with_scope(
    scope: Any, session: AsyncSession | None = None
) -> tuple[FastAPI, APIRouter]:
    """Assemble an app carrying the project's exception handlers and one scope.

    ``register_exception_handlers`` is applied so an ``AppError`` becomes its real
    HTTP status; without it a raised ``Forbidden`` would surface as a 500 and the
    test would still "see an error" while proving nothing about 403.

    ``get_db`` is overridden only when a session is passed, which the H1 cases
    need because ``SpaceIsolation`` resolves its session through FastAPI's
    dependency graph -- pointing at the real ``get_db`` would connect to the
    maintenance database, which has no tables. The H5 case-3 handlers instead
    close over the fixture session directly, so they pass ``None``.

    Args:
        scope: the ContentScope the probe routes resolve against.
        session: when given, the session ``get_db`` yields inside this app.

    Returns:
        tuple: the app and the router the test adds its own routes to.
    """
    from app.api.deps import get_user_context
    from app.api.isolation import get_request_scope
    from app.core.errors import register_exception_handlers
    from app.db.session import get_db
    from app.services.auth import AuthContext

    class _StubUser:
        """Minimal stand-in so the real dependency can be overridden."""

        id = uuid.uuid4()
        role = "user"

    application = FastAPI()
    register_exception_handlers(application)
    router = APIRouter()

    async def _override_current() -> AuthContext:
        return AuthContext(user=_StubUser(), session=None, audience="kb-site-user")  # type: ignore[arg-type]

    async def _override_scope() -> Any:
        return scope

    application.dependency_overrides[get_user_context] = _override_current
    application.dependency_overrides[get_request_scope] = _override_scope
    if session is not None:

        async def _override_db() -> AsyncIterator[AsyncSession]:
            yield session

        application.dependency_overrides[get_db] = _override_db
    # NOTE: the router is deliberately NOT included here. ``include_router``
    # snapshots the router's route table at call time, so including it before the
    # test decorates its own probe routes onto it would register an EMPTY router
    # and every probe would 404. ``_client`` includes it after the routes exist.
    return (application, router)


def _client(application: FastAPI, router: APIRouter) -> Any:
    """Include the probe routes and return an ASGI client bound to the app.

    Args:
        application: app to drive.
        router: router the test added its probe routes to; included here so the
            snapshot happens after those routes exist.

    Returns:
        Any: async context manager yielding an :class:`AsyncClient`.
    """
    application.include_router(router)
    return AsyncClient(transport=ASGITransport(app=application), base_url="http://test")


# ---------------------------------------------------------------------------
# H5 case 1 — asking inside A returns only node ids belonging to A
# ---------------------------------------------------------------------------


async def test_search_inside_book_a_returns_only_book_a_nodes(db: AsyncSession) -> None:
    """A space-scoped search must not return hits from another book (H5 case 1).

    Both bodies contain ``epsilon``, so an unscoped search matches both. The
    assertion is on node identity and on owning space, not on hit count: a count
    could drop to zero for an unrelated reason and still pass.
    """
    from app.models.node import Node
    from app.services.content import search_nodes
    from app.services.isolation import scoped_search

    space_a, space_b, node_a, node_b = await _two_books(db)
    user = await _make_user(db, email="reader-a@example.com")
    scope = await _reader_scope(db, user)

    result = await scoped_search(db, scope, "epsilon", space_id=space_a.id)

    returned_ids = {uuid.UUID(item.id) for item in result.items}
    assert node_a.id in returned_ids, "书 A 自己的文档应当被检索到（正对照）"
    assert node_b.id not in returned_ids, "H5 case 1 违反：检索返回了书 B 的节点"
    for node_id in returned_ids:
        owning = await db.scalar(select(Node.space_id).where(Node.id == node_id))
        assert owning is not None
        assert uuid.UUID(str(owning)) == space_a.id, "返回了不属于书 A 的节点"

    # Positive control against a vacuous pass: the SAME query without the space
    # filter does reach book B, proving the space term is what excludes it.
    unscoped = await search_nodes(db, scope, "epsilon")
    assert {uuid.UUID(i.id) for i in unscoped.items} >= {node_a.id, node_b.id}


async def test_space_narrowing_also_constrains_an_administrator(db: AsyncSession) -> None:
    """A space-narrowed query returns one book even for an admin (H1 / C4 / I8).

    This is the gap the reader-only case above cannot see. ``_visibility_clauses``
    returns an EMPTY list for an admin -- admins bypass the space whitelist by
    design, because they manage every book. So a narrowing implemented as
    "intersect with the licence whitelist" silently does nothing for an admin:
    the whitelist is already None, and the admin branch ignores it anyway.

    That matters for two reasons, not one:

    * **I8** lets an admin read as an ordinary user ("管理员可以普通用户身份读书").
      While reading, their queries must stay inside the book they opened.
    * **C4** requires RAG retrieval to always carry ``space_id``. The AI gateway is
      the next stage and will call ``scoped_search``; if an admin asks a question
      inside book A and retrieval reaches into book B, that is exactly the
      cross-book contamination H3 exists to prevent, arriving through a different
      door.

    So the narrowing has to be an explicit ``space_id`` equality term that survives
    the admin bypass, not a whitelist intersection. This test fails while the
    narrowing is implemented as a whitelist, which is what makes it worth having.
    """
    from app.models.node import Node
    from app.services.isolation import scoped_search

    space_a, space_b, node_a, node_b = await _two_books(db)
    admin = await _make_user(db, email="admin-reading@example.com", role="admin")
    scope = await _admin_scope(db, admin)

    # Sanity: the scope really is an admin one, otherwise this test would pass by
    # exercising the reader path twice and prove nothing about the bypass.
    assert scope.is_admin is True, "正对照：该 scope 应当是管理员 scope"

    result = await scoped_search(db, scope, "epsilon", space_id=space_a.id)
    returned_ids = {uuid.UUID(item.id) for item in result.items}

    assert node_a.id in returned_ids, "书 A 的文档应当被检索到（正对照）"
    assert node_b.id not in returned_ids, "管理员在书 A 内检索却命中了书 B —— 空间收窄对管理员失效"
    for node_id in returned_ids:
        owning = await db.scalar(select(Node.space_id).where(Node.id == node_id))
        assert uuid.UUID(str(owning)) == space_a.id, "管理员检索返回了不属于书 A 的节点"


# ---------------------------------------------------------------------------
# H5 case 2 — highlighting inside A leaves B's highlight list empty
# ---------------------------------------------------------------------------


async def test_highlight_in_book_a_is_invisible_in_book_b(db: AsyncSession) -> None:
    """The (user_id, space_id) double key must separate two books (H5 case 2).

    Written through the query base class rather than by hand-rolled SQL, so the
    test exercises the control under test instead of restating it.
    """
    from app.models.highlight import Highlight
    from app.services.isolation import UserScopedRepository

    space_a, space_b, node_a, _node_b = await _two_books(db)
    user = await _make_user(db, email="highlighter@example.com")

    repo = UserScopedRepository(db, Highlight, user_id=user.id)
    await repo.insert(
        space_id=space_a.id,
        node_id=node_a.id,
        chapter_path="数学",
        anchor_text="数列极限的定义",
        highlighted_text="数列极限的定义",
        context_before="",
        context_after="",
    )
    await db.commit()

    in_a = await repo.list(space_id=space_a.id)
    in_b = await repo.list(space_id=space_b.id)
    assert len(in_a) == 1, "书 A 的画线栏应当有这一条（正对照）"
    assert in_b == [], "H5 case 2 违反：书 B 的画线栏查到了书 A 的画线"


# ---------------------------------------------------------------------------
# H5 case 3 — userA's token reaching userB's data is 403, not an empty list
# ---------------------------------------------------------------------------


async def test_user_a_cannot_read_user_b_highlights_or_entries(db: AsyncSession) -> None:
    """Asking for another user's private data is 403 (H5 case 3 / H2 / I6).

    H2 forbids the lazy failure mode: returning ``[]`` instead of 403 would let
    a traversal look like "no data yet". Both tables are asserted, and each
    against a row that provably EXISTS for the other user -- otherwise a 403
    could not be distinguished from a 404.
    """
    from app.api.isolation import require_owned_resource
    from app.core.errors import ErrorCode
    from app.models.highlight import Highlight
    from app.models.learning import LearningEntry
    from app.services.isolation import UserScopedRepository

    space_a, _space_b, node_a, _node_b = await _two_books(db)
    owner = await _make_user(db, email="owner@example.com")
    intruder = await _make_user(db, email="intruder@example.com")

    highlight_id = await UserScopedRepository(db, Highlight, user_id=owner.id).insert(
        space_id=space_a.id,
        node_id=node_a.id,
        chapter_path="数学",
        anchor_text="数列极限的定义",
        highlighted_text="数列极限的定义",
        context_before="",
        context_after="",
    )
    entry_id = await UserScopedRepository(db, LearningEntry, user_id=owner.id).insert(
        space_id=space_a.id,
        entry_type="weakness",
        concept_name="极限",
        severity="错误",
    )
    await db.commit()

    application, router = _build_app_with_scope(None)

    @router.get("/probe/highlights/{row_id}")
    async def probe_highlight(row_id: str) -> dict[str, Any]:
        row = await require_owned_resource(db, Highlight, intruder.id, uuid.UUID(row_id))
        return {"id": str(row.id)}

    @router.get("/probe/learning/{row_id}")
    async def probe_entry(row_id: str) -> dict[str, Any]:
        row = await require_owned_resource(db, LearningEntry, intruder.id, uuid.UUID(row_id))
        return {"id": str(row.id)}

    @router.get("/probe/own/{row_id}")
    async def probe_own(row_id: str) -> dict[str, Any]:
        row = await require_owned_resource(db, Highlight, owner.id, uuid.UUID(row_id))
        return {"id": str(row.id)}

    async with _client(application, router) as client:
        response = await client.get(f"/probe/highlights/{highlight_id}")
        assert response.status_code == 403, response.text
        assert response.json()["code"] == ErrorCode.FORBIDDEN

        response = await client.get(f"/probe/learning/{entry_id}")
        assert response.status_code == 403, response.text
        assert response.json()["code"] == ErrorCode.FORBIDDEN

        # Positive control: the OWNER reading the same row is admitted. A control
        # that always 403s would pass both assertions above by accident.
        response = await client.get(f"/probe/own/{highlight_id}")
        assert response.status_code == 200, response.text
        assert response.json()["id"] == str(highlight_id)


# ---------------------------------------------------------------------------
# H5 case 4 — concurrent writes from two users in ONE book land separately
# ---------------------------------------------------------------------------


async def test_concurrent_writes_from_two_users_do_not_overwrite(engine: AsyncEngine) -> None:
    """Two users writing the same book at once each keep their own row (case 4).

    Commits, deliberately: a rival session cannot see uncommitted rows, so a
    rollback-only fixture would serialise what is supposed to race. Each write
    goes through its own session, exactly as two uvicorn requests would.
    """
    from app.models.highlight import Highlight
    from app.services.isolation import UserScopedRepository

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as setup:
        space = await _make_space(setup, slug="shared-book", name="共用书")
        node = await _make_node(
            setup,
            space=space,
            path="共用/章节.md",
            title="章节",
            body="# 章节\n\n并发写入测试正文。\n",
        )
        user_a = await _make_user(setup, email="conc-a@example.com")
        user_b = await _make_user(setup, email="conc-b@example.com")
        space_id, node_id, a_id, b_id = space.id, node.id, user_a.id, user_b.id
        await setup.commit()

    async def writer(user_id: uuid.UUID, label: str) -> uuid.UUID:
        async with factory() as own:
            repo = UserScopedRepository(own, Highlight, user_id=user_id)
            row_id = await repo.insert(
                space_id=space_id,
                node_id=node_id,
                chapter_path="共用",
                anchor_text=label,
                highlighted_text=label,
                context_before="",
                context_after="",
            )
            await own.commit()
            return row_id

    id_a, id_b = await asyncio.gather(writer(a_id, "甲的画线"), writer(b_id, "乙的画线"))
    assert id_a != id_b

    async with factory() as check:
        rows_a = await UserScopedRepository(check, Highlight, user_id=a_id).list(space_id=space_id)
        rows_b = await UserScopedRepository(check, Highlight, user_id=b_id).list(space_id=space_id)

    assert [str(r.id) for r in rows_a] == [str(id_a)], "甲的记录被覆盖或丢失"
    assert [str(r.id) for r in rows_b] == [str(id_b)], "乙的记录被覆盖或丢失"
    assert rows_a[0].anchor_text == "甲的画线"
    assert rows_b[0].anchor_text == "乙的画线"


# ---------------------------------------------------------------------------
# H5 case 5 — deleting a document from A leaves B untouched
# ---------------------------------------------------------------------------


async def test_deleting_a_document_in_book_a_leaves_book_b_unchanged(db: AsyncSession) -> None:
    """Book B's graph vertices and tag counts survive a delete in A (case 5).

    B is measured BEFORE and AFTER rather than against a hard-coded number: the
    claim is that nothing changed, not what the count happens to be. Both
    measurements go through the space filter, because without it the reader can
    see both books and deleting a document in A would legitimately move B's
    numbers -- making the case untestable.
    """
    from app.models.node import Node, NodeContent
    from app.services.isolation import scoped_graph, scoped_tags

    space_a, space_b, node_a, _node_b = await _two_books(db)
    # Give A an intra-book edge so its graph is non-trivial, and B a second
    # document so B's vertex set has something to lose if isolation broke.
    await _make_node(
        db,
        space=space_a,
        path="数学/导数.md",
        title="导数",
        body="# 导数\n\n导数是极限的应用。epsilon 论证再次出现。\n",
        tags=["数学"],
    )
    node_b2 = await _make_node(
        db,
        space=space_b,
        path="物理/能量.md",
        title="能量",
        body="# 能量\n\n能量守恒。参见 [[动量]]。\n",
        tags=["物理"],
    )
    user = await _make_user(db, email="graph-reader@example.com")
    scope = await _reader_scope(db, user)

    async def measure_b() -> tuple[int, int, dict[str, int]]:
        graph = await scoped_graph(db, scope, space_id=space_b.id, limit=300)
        counts = {t.name: t.node_count for t in await scoped_tags(db, scope, space_id=space_b.id)}
        return (len(graph.nodes), len(graph.edges), counts)

    before = await measure_b()
    assert before[0] >= 1, "书 B 的图谱应当非空（正对照）"
    assert before[2].get("物理", 0) >= 1, "书 B 的物理标签应当有计数（正对照）"

    await db.execute(delete(NodeContent).where(NodeContent.node_id == node_a.id))
    await db.execute(delete(Node).where(Node.id == node_a.id))
    await db.commit()

    after = await measure_b()
    assert after == before, f"H5 case 5 违反：删除书 A 文档后书 B 变了 {before} → {after}"
    # And book B really still holds its second document, so the comparison is
    # not between two empty measurements.
    assert await db.scalar(select(func.count()).select_from(Node).where(Node.id == node_b2.id)) == 1


# ---------------------------------------------------------------------------
# H3 — a wikilink pointing into another space is refused, kept as plain text
# ---------------------------------------------------------------------------


async def test_cross_space_wikilink_is_refused_and_kept_as_plain_text(db: AsyncSession) -> None:
    """A link whose target lives in ANOTHER book builds no edge (H3).

    Four claims, each with a control:

    * the cross-space target produces NO ``links`` row at all -- not even a
      dangling one, so the broken-link report cannot tell an operator to create
      a duplicate of a document that already exists elsewhere;
    * the refused title is recorded so the renderer can show it as plain text
      instead of as a dead link;
    * a genuinely missing title (matching nothing anywhere) STILL yields a
      dangling row, so the bad-link report keeps working;
    * an intra-book link still resolves, so refusal is not blanket.
    """
    from app.models.link import Link
    from app.models.node import NodeContent

    space_a, space_b, _node_a, node_b = await _two_books(db)
    assert node_b.title == "动量"

    doc = await _make_node(
        db,
        space=space_a,
        path="数学/跨书.md",
        title="跨书",
        body="# 跨书\n\n指向 [[动量]]（在书 B）、[[不存在的文档]]、[[极限]]（同书）。\n",
    )

    rows = (await db.execute(select(Link).where(Link.src_id == doc.id))).scalars().all()
    by_title = {r.dst_title: r for r in rows}

    assert "动量" not in by_title, "H3 违反：跨 space 链接建立了 links 行"
    assert "不存在的文档" in by_title, "真正缺失的标题仍应记为悬空链接（坏链报告依赖它）"
    assert by_title["不存在的文档"].dst_id is None
    assert "极限" in by_title, "同书链接应当照常解析（正对照）"
    assert by_title["极限"].dst_id is not None

    refused = await db.scalar(
        select(NodeContent.cross_space_links).where(NodeContent.node_id == doc.id)
    )
    assert refused == ["动量"], f"跨书标题应被记录以便渲染为纯文本，实际 {refused!r}"

    # No edge may reach into book B from book A, whichever way it is queried.
    crossing = await db.scalar(
        select(func.count())
        .select_from(Link)
        .where(Link.dst_id.is_not(None))
        .where(Link.src_id == doc.id)
        .where(Link.dst_id == node_b.id)
    )
    assert crossing == 0, "H3 违反：书 A 的文档在图谱上连到了书 B 的节点"
    assert space_b.id != space_a.id


async def test_document_detail_exposes_the_refused_titles(db: AsyncSession) -> None:
    """The refused titles reach the API response, not just the column (H3).

    Recording them in ``node_contents`` is only half of 「存为纯文本」: the renderer
    is in the browser and can only act on what the document-detail response
    carries. Without this assertion the whole chain could be silently broken at
    the schema boundary -- the column populated, the frontend component correct,
    and the field never sent -- and every other test here would still pass.

    The negative control matters as much as the positive one: a document with no
    cross-space links must report an EMPTY list, not the previous document's, and
    a genuinely missing title must not appear in it (that one stays a dead link).
    """
    from app.services.content import get_node_detail

    space_a, space_b, node_a, node_b = await _two_books(db)
    assert node_b.title == "动量"
    user = await _make_user(db, email="h3-api@example.com")
    scope = await _reader_scope(db, user)

    doc = await _make_node(
        db,
        space=space_a,
        path="数学/跨书API.md",
        title="跨书API",
        body="# 跨书API\n\n指向 [[动量]]（书 B）与 [[不存在的文档]]。\n",
    )
    detail = await get_node_detail(db, scope, doc.id)
    assert detail.cross_space_links == ["动量"], (
        f"H3 违反：文档详情未带出被拒标题，实际 {detail.cross_space_links!r}"
    )
    assert "不存在的文档" not in detail.cross_space_links, (
        "真正缺失的标题不属于跨书拒绝，应继续走死链渲染"
    )

    # Negative control: a document that links only within its own book reports an
    # empty list, so the field is per-document rather than sticky.
    clean = await get_node_detail(db, scope, node_a.id)
    assert clean.cross_space_links == [], "无跨书链接的文档应当返回空列表"
    assert space_a.id != space_b.id
