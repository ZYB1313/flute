"""1.1 regressions: folder hierarchy on import + live home-page entry counts.

Two user-visible bugs, both "wiring" defects that service-level happy paths
missed:

* Imported books had no chapter folders -- every document sat at the space
  root, so the reader saw a flat wall of files instead of 第一章/第二章 levels.
* The home page read ``Space.node_count``, a denormalised column nothing in the
  import pipeline ever wrote, so every freshly imported book showed "0 个条目".

These tests drive the REAL import service and the REAL reader endpoints, and
assert the tree shape and the count a reader actually receives.
"""

from __future__ import annotations

import io
import uuid
import zipfile
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.session import get_db
from app.main import create_app
from app.models.enums import NodeKind, UserRole, UserStatus
from app.models.node import Node
from app.models.space import Space
from app.models.user import User
from app.services.auth import get_user_by_email
from app.services.content import list_visible_spaces, spaces_to_out
from app.services.import_service import import_zip
from app.services.scope import scope_from_context

_PREFIX = "/api/v1"


def _make_zip(files: dict[str, str]) -> io.BytesIO:
    """Build an in-memory zip from a path→content mapping."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    buf.seek(0)
    return buf


async def _create_space(session: AsyncSession, slug: str = "hier-book") -> uuid.UUID:
    """Create a test space and return its id."""
    space = Space(id=uuid.uuid4(), name="层级测试书", slug=slug)
    session.add(space)
    await session.flush()
    return space.id


_BOOK = {
    "微积分上/01-预备知识/集合与实数集.md": "# 集合与实数集\n正文",
    "微积分上/01-预备知识/函数概念.md": "# 函数概念\n正文",
    "微积分上/02-极限与连续/数列极限.md": "# 数列极限\n正文",
    "微积分上/02-极限与连续/子目录/深层笔记.md": "# 深层笔记\n正文",
    "微积分上/阅读入口.md": "# 阅读入口\n正文",
}


@pytest.mark.asyncio
async def test_import_creates_folder_levels_and_parents(session: AsyncSession) -> None:
    """Each archive folder becomes a FOLDER node; files hang under it (1.1)."""
    space_id = await _create_space(session)
    _, report = await import_zip(
        session, space_id=space_id, zip_stream=_make_zip(_BOOK), label="book.zip"
    )
    assert len(report.added) == 5, "文件夹不得计入报告条目"
    assert not report.failed

    nodes = list((await session.execute(select(Node).where(Node.space_id == space_id))).scalars())
    by_path = {n.path: n for n in nodes}

    folders = [n for n in nodes if n.kind == NodeKind.FOLDER]
    assert {f.path for f in folders} == {
        "微积分上",
        "微积分上/01-预备知识",
        "微积分上/02-极限与连续",
        "微积分上/02-极限与连续/子目录",
    }
    # Folder chain is parented level by level.
    root = by_path["微积分上"]
    prep = by_path["微积分上/01-预备知识"]
    limit = by_path["微积分上/02-极限与连续"]
    deep = by_path["微积分上/02-极限与连续/子目录"]
    assert root.parent_id is None
    assert prep.parent_id == root.id
    assert deep.parent_id == limit.id
    # Documents attach to their deepest folder; root-level files stay at root.
    assert by_path["微积分上/01-预备知识/集合与实数集.md"].parent_id == prep.id
    assert by_path["微积分上/02-极限与连续/子目录/深层笔记.md"].parent_id == deep.id
    assert by_path["微积分上/阅读入口.md"].parent_id == root.id
    # Folders carry no content rows.
    from app.models.node import NodeContent

    content_ids = set(
        (await session.execute(select(NodeContent.node_id))).scalars().all()
    )
    assert all(f.id not in content_ids for f in folders)


@pytest.mark.asyncio
async def test_reimport_heals_flat_legacy_nodes(session: AsyncSession) -> None:
    """A book imported before folders existed gets its parents backfilled.

    The per-file sha skip must NOT prevent the hierarchy repair: the unchanged
    file is still skipped for content, but its parent pointer is fixed.
    """
    space_id = await _create_space(session, slug="legacy-book")
    # Simulate the legacy flat import: one file, no folder nodes.
    flat = _make_zip({"章/笔记.md": "# 笔记\n正文"})
    await import_zip(session, space_id=space_id, zip_stream=flat, label="v0.zip")
    node = (
        await session.execute(
            select(Node).where(Node.space_id == space_id, Node.kind == NodeKind.MD)
        )
    ).scalar_one()
    node.parent_id = None  # legacy state: flat
    # Remove the folder the new pipeline created, recreating the pre-1.1 shape.
    for folder in (
        await session.execute(
            select(Node).where(Node.space_id == space_id, Node.kind == NodeKind.FOLDER)
        )
    ).scalars().all():
        await session.delete(folder)
    await session.flush()

    # Re-upload with one EXTRA file so the whole-archive digest differs (I11
    # would otherwise short-circuit). The unchanged file hits the per-file sha
    # skip, but its folder chain must still be created and attached.
    again = _make_zip({"章/笔记.md": "# 笔记\n正文", "章/另一篇.md": "# 另一篇\n正文"})
    _, report = await import_zip(session, space_id=space_id, zip_stream=again, label="v1.zip")
    assert len(report.skipped) == 1 and len(report.added) == 1

    await session.refresh(node)
    folders = list(
        (
            await session.execute(
                select(Node).where(Node.space_id == space_id, Node.kind == NodeKind.FOLDER)
            )
        ).scalars().all()
    )
    assert len(folders) == 1 and folders[0].path == "章"
    assert node.parent_id == folders[0].id
    # The newly added file lands under the same folder.
    other = (
        await session.execute(
            select(Node).where(Node.space_id == space_id, Node.path == "章/另一篇.md")
        )
    ).scalar_one()
    assert other.parent_id == folders[0].id


@pytest.mark.asyncio
async def test_home_count_is_live_not_the_stale_column(session: AsyncSession) -> None:
    """The reader listing counts visible documents, ignoring the stale column."""
    space_id = await _create_space(session, slug="count-book")
    await import_zip(
        session, space_id=space_id, zip_stream=_make_zip(_BOOK), label="book.zip"
    )
    # Sabotage the cached column the way the pre-1.1 pipeline left it.
    space = await session.get(Space, space_id)
    assert space is not None
    space.node_count = 0
    await session.flush()

    reader = User(email="counter@example.com", role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(reader)
    await session.flush()
    loaded = await get_user_by_email(session, "counter@example.com")
    assert loaded is not None

    class _Ctx:
        user = loaded
        session = None

    scope = scope_from_context(_Ctx())  # type: ignore[arg-type]
    rows = await list_visible_spaces(session, scope)
    out = await spaces_to_out(session, scope, rows)
    match = next(s for s in out if s.slug == "count-book")
    assert match.node_count == 5, "首页条目数必须实时计数，不能读陈旧的冗余列"


@pytest.mark.asyncio
async def test_draft_only_book_shows_zero_to_readers(session: AsyncSession) -> None:
    """A staged-as-drafts import must not leak its size through the badge."""
    space_id = await _create_space(session, slug="draft-book")
    await import_zip(
        session,
        space_id=space_id,
        zip_stream=_make_zip(_BOOK),
        label="book.zip",
        publish=False,
    )
    reader = User(email="drafts@example.com", role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(reader)
    await session.flush()
    loaded = await get_user_by_email(session, "drafts@example.com")
    assert loaded is not None

    class _Ctx:
        user = loaded
        session = None

    scope = scope_from_context(_Ctx())  # type: ignore[arg-type]
    rows = await list_visible_spaces(session, scope)
    out = await spaces_to_out(session, scope, rows)
    match = next(s for s in out if s.slug == "draft-book")
    assert match.node_count == 0


@pytest.fixture
async def client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """An ASGI client bound to the test transaction's session."""
    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db] = _override_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_spaces_endpoint_reports_the_imported_count(
    client: AsyncClient, session: AsyncSession
) -> None:
    """End-to-end: import a book, sign a reader in, GET /spaces sees the count."""
    space_id = await _create_space(session, slug="wire-book")
    await import_zip(
        session, space_id=space_id, zip_stream=_make_zip(_BOOK), label="book.zip"
    )
    # The import's own flush left node_count correct; zero it to prove the
    # endpoint no longer depends on the column at all.
    space = await session.get(Space, space_id)
    assert space is not None
    space.node_count = 0
    await session.flush()

    email = "wire@example.com"
    session.add(User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE))
    await session.flush()
    sent = await client.post(f"{_PREFIX}/auth/send-code", json={"email": email, "purpose": "login"})
    assert sent.status_code == 200, sent.text
    code = sent.json()["data"]["dev_code"]
    login = await client.post(f"{_PREFIX}/auth/login", json={"email": email, "code": code})
    assert login.status_code == 200, login.text
    # Carry the access token explicitly: httpx's jar scopes the refresh cookie
    # to the login host, and this test asserts the READER endpoints, not the
    # cookie mechanics (covered by test_hybrid_session_cookies).
    token = login.json()["data"]["access_token"]
    auth = {"Authorization": f"Bearer {token}"}

    resp = await client.get(f"{_PREFIX}/spaces", headers=auth)
    assert resp.status_code == 200, resp.text
    items = resp.json()["data"]
    match = next(s for s in items if s["slug"] == "wire-book")
    assert match["node_count"] == 5

    tree = await client.get(f"{_PREFIX}/spaces/wire-book/tree", headers=auth)
    assert tree.status_code == 200, tree.text
    payload = tree.json()["data"]
    assert payload["space"]["node_count"] == 5
    folders = [n for n in payload["nodes"] if n["kind"] == "folder"]
    assert len(folders) == 4
    docs = [n for n in payload["nodes"] if n["kind"] != "folder"]
    assert all(n["parent_id"] for n in docs), "每篇文档都应挂在某个文件夹下"


@pytest.mark.asyncio
async def test_folder_path_collision_does_not_break_import(session: AsyncSession) -> None:
    """A document already owning a folder's exact path must not fail the import.

    Constructed the only way the collision can really happen: the first archive
    carries a content file at path ``a.md``, then a second archive nests a file
    under a folder whose path is literally ``a.md``. The folder chain meets a
    NON-folder node at that path and must stop instead of duplicating the path
    or crashing.
    """
    space_id = await _create_space(session, slug="collide-book")
    first = _make_zip({"a.md": "# 占用 a.md 路径的文档\n正文"})
    await import_zip(session, space_id=space_id, zip_stream=first, label="a.zip")
    # Second archive: a file nested under a folder whose path equals the
    # existing document's path ("a.md").
    second = _make_zip({"a.md/b.md": "# b\n正文"})
    _, report = await import_zip(session, space_id=space_id, zip_stream=second, label="b.zip")
    assert not report.failed
    nodes = list((await session.execute(select(Node).where(Node.space_id == space_id))).scalars())
    by_path = {n.path: n for n in nodes}
    # "a.md" stays the document it was; b.md cannot be parented to a file, so it
    # lands at the root rather than crashing or duplicating the path.
    assert by_path["a.md"].kind == NodeKind.MD
    assert by_path["a.md/b.md"].parent_id is None
    assert not any(n.kind == NodeKind.FOLDER and n.path == "a.md" for n in nodes)


def test_settings_refresh_ttl_is_thirty_days() -> None:
    """1.1 pins the reader login window to 30 days (config default)."""
    cfg = get_settings()
    assert cfg.refresh_token_ttl_days == 30
