"""Does a ``private`` library leak to a reader holding a site-wide licence?

``Space.visibility`` has three values: private / licensed / public. The book
LIST hides private ones (``content.py`` filters them out in Python), but the
question this file asks is whether the row-level scope does the same. If it does
not, hiding a book from the list is cosmetic: a reader who learns a node id --
from search, from a backlink, from a shared URL -- can still read the body.

The reader here holds ``space_ids=None`` ("every licensed space"), which is what
a site-wide activation code produces. That is the dangerous case: the whitelist
gate is skipped entirely, so whatever else is missing shows up unmasked.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.node import Node
from app.services.scope import apply_node_scope
from tests.test_stage_p1_2_isolation import (
    _make_node,
    _make_space,
    _make_user,
    _reader_scope,
    db,  # noqa: F401 - pytest fixture, re-exported so this module can use it
    engine,  # noqa: F401 - ditto, depends on migrated_url
    migrated_url,  # noqa: F401 - ditto, builds the scratch migrated database
)


@pytest.mark.asyncio
async def test_private_space_nodes_are_invisible_to_a_site_wide_reader(
    db: AsyncSession,  # noqa: F811 - injected by the re-exported fixture above
) -> None:
    """A private book's published node must not be reachable via the scope layer."""
    from app.models.enums import SpaceVisibility

    private = await _make_space(db, slug="vault-private", name="内部资料")
    private.visibility = SpaceVisibility.PRIVATE
    await db.flush()

    secret = await _make_node(
        db,
        space=private,
        path="内部资料/机密.md",
        title="机密",
        body="这是私有库正文 epsilon",
    )

    licensed = await _make_space(db, slug="vault-open", name="公开售卖")
    normal = await _make_node(
        db,
        space=licensed,
        path="公开售卖/正常.md",
        title="正常",
        body="这是正常库正文 epsilon",
    )

    user = await _make_user(db, email="site-wide@example.com")
    scope = await _reader_scope(db, user)
    assert scope.space_ids is None, "本用例要的就是全站码：白名单关卡不生效"

    rows = (
        (await db.execute(apply_node_scope(select(Node), scope))).scalars().all()
    )
    ids = {row.id for row in rows}

    # Positive control first: if the licensed node were also missing, the
    # assertion below would pass for the wrong reason.
    assert normal.id in ids, "正对照失败：正常库节点本应可见"
    assert secret.id not in ids, "私有库正文对全站码读者可见 —— 越权"
