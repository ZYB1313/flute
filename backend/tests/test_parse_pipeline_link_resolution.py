"""Regression for P0-3 defect 2: path-qualified wikilinks never resolved.

``[[90-考前急救/01-预备知识-急救卡]]`` is how Obsidian writes a link when the
author types a folder prefix. Resolution matched on ``Node.title`` alone, so
every one of these missed: **179 of 539 links (33%)** in the test corpus became
dangling edges, the 28-note 临考急救 book resolved **zero** links, and its graph
fell apart. ``get_broken_links`` then advised the operator to create notes that
already existed.

The fix adds path-suffix and last-segment fallbacks. Two properties matter as
much as the fix itself, and are pinned here:

* **H3 isolation survives** -- every fallback filters on ``space_id``. A path
  that happens to match a note in another book must NOT resolve.
* **Ambiguity is refused, not guessed** -- two notes with the same leaf name
  make the link genuinely ambiguous. Picking the first row would draw a wrong
  edge, which is worse than a dangling one because it looks like it worked.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.models.node import Node
from app.models.space import Space
from app.services.markdown_service import LinkExtract
from app.services.parse_pipeline import _replace_links, _resolve_link_target
from tests._migrated_db import (
    build_migrated_url,
    create_database,
    drop_database,
    migrate_blocking,
)

_PREFIX = "kbsite_linkfix"


@pytest.fixture(scope="module")
def migrated_url() -> Any:
    """Scratch database built by ``alembic upgrade head`` (not create_all)."""
    import asyncio

    admin, name, url = build_migrated_url(_PREFIX)
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def engine(migrated_url: str) -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest.fixture
async def session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Rolls back after each test, so nothing leaks between cases."""
    async with AsyncSession(engine, expire_on_commit=False) as sess:
        try:
            yield sess
        finally:
            await sess.rollback()


async def _mk_space(session: AsyncSession, name: str) -> uuid.UUID:
    sid = uuid.uuid4()
    session.add(Space(id=sid, name=name, slug=name.lower(), visibility="private"))
    await session.flush()
    return sid


async def _mk_node(
    session: AsyncSession, space_id: uuid.UUID, *, path: str, title: str
) -> uuid.UUID:
    nid = uuid.uuid4()
    session.add(
        Node(id=nid, space_id=space_id, path=path, title=title, kind="md")
    )
    await session.flush()
    return nid


@pytest.mark.asyncio
async def test_exact_title_still_resolves(session: AsyncSession) -> None:
    """Positive control: the ordinary form must not regress."""
    space = await _mk_space(session, "BookA")
    node = await _mk_node(session, space, path="BookA/极限.md", title="极限")
    got = await _resolve_link_target(session, target="极限", space_id=space)
    assert got is not None
    assert got[0] == node


@pytest.mark.asyncio
async def test_path_qualified_link_resolves(session: AsyncSession) -> None:
    """The defect: ``[[folder/note]]`` against a book-prefixed stored path."""
    space = await _mk_space(session, "BookB")
    node = await _mk_node(
        session,
        space,
        path="BookB/90-考前急救/01-预备知识-急救卡.md",
        title="01-预备知识-急救卡",
    )
    got = await _resolve_link_target(
        session, target="90-考前急救/01-预备知识-急救卡", space_id=space
    )
    assert got is not None, "path-qualified link must resolve (was 33% dangling)"
    assert got[0] == node


@pytest.mark.asyncio
async def test_path_qualified_with_md_extension(session: AsyncSession) -> None:
    space = await _mk_space(session, "BookC")
    node = await _mk_node(session, space, path="BookC/concepts/极限.md", title="极限")
    got = await _resolve_link_target(
        session, target="concepts/极限.md", space_id=space
    )
    assert got is not None
    assert got[0] == node


@pytest.mark.asyncio
async def test_leaf_fallback_when_prefix_differs(session: AsyncSession) -> None:
    """Folder prefix absent from the stored layout: fall back to the leaf."""
    space = await _mk_space(session, "BookD")
    node = await _mk_node(session, space, path="BookD/索引.md", title="索引")
    got = await _resolve_link_target(session, target="别的目录/索引", space_id=space)
    assert got is not None
    assert got[0] == node


@pytest.mark.asyncio
async def test_cross_space_path_never_resolves(session: AsyncSession) -> None:
    """H3: an identical path in another book must not be reachable."""
    space_a = await _mk_space(session, "BookE")
    space_b = await _mk_space(session, "BookF")
    await _mk_node(session, space_b, path="BookF/sub/同名.md", title="同名")
    got = await _resolve_link_target(session, target="sub/同名", space_id=space_a)
    assert got is None, "must not reach into another space"


@pytest.mark.asyncio
async def test_ambiguous_leaf_is_refused(session: AsyncSession) -> None:
    """Two candidates: refuse rather than draw a possibly-wrong edge."""
    space = await _mk_space(session, "BookG")
    await _mk_node(session, space, path="BookG/one/索引.md", title="索引")
    await _mk_node(session, space, path="BookG/two/索引.md", title="索引")
    got = await _resolve_link_target(session, target="索引", space_id=space)
    assert got is None


@pytest.mark.asyncio
async def test_truly_missing_target_stays_dangling(session: AsyncSession) -> None:
    """A target that exists nowhere must still be reported as broken."""
    space = await _mk_space(session, "BookH")
    got = await _resolve_link_target(session, target="不存在的笔记", space_id=space)
    assert got is None


@pytest.mark.asyncio
async def test_replace_links_records_resolved_edge(session: AsyncSession) -> None:
    """End-to-end through the writer, not just the resolver."""
    from sqlalchemy import select

    from app.models.link import Link

    space = await _mk_space(session, "BookI")
    src = await _mk_node(session, space, path="BookI/源.md", title="源")
    dst = await _mk_node(
        session, space, path="BookI/90-考前急救/目标.md", title="目标"
    )
    await _replace_links(
        session,
        src,
        [LinkExtract(target="90-考前急救/目标", kind="wikilink")],
        space_id=space,
    )
    rows = (await session.execute(select(Link).where(Link.src_id == src))).scalars().all()
    assert len(rows) == 1
    assert rows[0].dst_id == dst, "edge must point at the real node, not dangle"