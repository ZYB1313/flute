"""Soft delete, restore and per-book recount (I13 / I14).

Why a separate module
---------------------
``parse_pipeline`` is forbidden from touching user-state tables (C2's source
guard), and ``content.py`` is the reader-side query surface. Neither is the
right home for an operator action that mutates node lifecycle and then
recomputes derived counters. Keeping it here means the admin routes stay thin
and the recount has exactly one implementation.

What "recount" means here
-------------------------
Tag counts and graph size are **computed live** from the visible-node set
(``content.list_tags`` / ``build_graph``), not read from a cached column --
that was already true before this stage, and it is what makes soft delete
"just work" for the reader side. So the recount does two things:

1. refreshes the two genuinely cached columns, ``Tag.node_count`` and
   ``Node.backlink_count``, which the console displays and which otherwise
   drift after a delete;
2. returns the live numbers so the UI can show the effect immediately.

Both are scoped to ONE space. I9's forced test asserts that adding to book A
leaves book B's document count, tag count and graph size untouched, and a
recount that walked every space would fail it.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.link import Link
from app.models.node import Node
from app.models.tag import NodeTag, Tag

__all__ = [
    "collect_subtree_ids",
    "recount_space",
    "restore_subtree",
    "soft_delete_subtree",
]


async def collect_subtree_ids(session: AsyncSession, *, node_id: uuid.UUID) -> list[uuid.UUID]:
    """Collect a node and all its descendants, breadth-first.

    Deleting a folder must take its children with it, otherwise the tree keeps
    orphan rows whose parent is gone. Done as an iterative walk rather than a
    recursive CTE: the tree is shallow (a handful of levels) and the loop is
    easier to bound -- a malformed cycle in ``parent_id`` would make a recursive
    CTE hang, while the visited set here terminates.

    Args:
        session: database session.
        node_id: root of the subtree.

    Returns:
        list[uuid.UUID]: the root first, then descendants. Empty if the root
        does not exist.
    """
    if await session.scalar(select(Node.id).where(Node.id == node_id)) is None:
        return []
    collected: list[uuid.UUID] = [node_id]
    seen: set[uuid.UUID] = {node_id}
    frontier = [node_id]
    while frontier:
        children = (
            await session.scalars(select(Node.id).where(Node.parent_id.in_(frontier)))
        ).all()
        frontier = []
        for child in children:
            if child not in seen:
                seen.add(child)
                collected.append(child)
                frontier.append(child)
    return collected


async def soft_delete_subtree(session: AsyncSession, *, node_id: uuid.UUID) -> int:
    """Mark a node and its descendants as deleted (I13).

    Idempotent: rows already carrying ``deleted_at`` keep their ORIGINAL
    timestamp. Overwriting it would move the deletion time forward on every
    repeated click, and the audit trail would no longer say when the document
    actually went away.

    Args:
        session: database session; caller owns the commit.
        node_id: root of the subtree.

    Returns:
        int: number of rows newly marked.
    """
    ids = await collect_subtree_ids(session, node_id=node_id)
    if not ids:
        return 0
    now = datetime.now(UTC)
    result = await session.execute(
        update(Node)
        .where(Node.id.in_(ids))
        .where(Node.deleted_at.is_(None))
        .values(deleted_at=now)
    )
    await session.flush()
    return int(getattr(result, "rowcount", 0) or 0)


async def restore_subtree(session: AsyncSession, *, node_id: uuid.UUID) -> int:
    """Clear ``deleted_at`` on a node and its descendants (I13).

    A descendant deleted on its own BEFORE its parent was deleted gets restored
    too. That is the honest reading of "restore this folder": the operator sees
    one greyed folder and one button, and a partial restore would leave the
    folder half-empty with no way to tell which children were skipped.

    Args:
        session: database session; caller owns the commit.
        node_id: root of the subtree.

    Returns:
        int: number of rows restored.
    """
    ids = await collect_subtree_ids(session, node_id=node_id)
    if not ids:
        return 0
    result = await session.execute(
        update(Node)
        .where(Node.id.in_(ids))
        .where(Node.deleted_at.is_not(None))
        .values(deleted_at=None)
    )
    await session.flush()
    return int(getattr(result, "rowcount", 0) or 0)


async def recount_space(session: AsyncSession, *, space_id: uuid.UUID) -> dict[str, Any]:
    """Recompute one book's cached counters and return its live numbers.

    Scoped to ``space_id`` throughout -- I9's forced test requires that an
    operation on book A leaves book B's counts untouched, so nothing here may
    walk the whole vault.

    ``Tag.node_count`` is a GLOBAL cached column (a tag can be used by several
    books), so it is refreshed only for tags this book actually uses, and the
    value written counts live nodes across all books. Skipping the refresh
    entirely would leave the console's tag page showing pre-delete numbers.

    Args:
        session: database session; caller owns the commit.
        space_id: the book to recount.

    Returns:
        dict[str, Any]: ``{"documents": N, "tags": M, "graph_nodes": K}`` where
        documents counts live non-folder nodes and graph_nodes counts live
        non-folder nodes (the graph's vertex set before its display limit).
    """
    live = select(Node.id).where(Node.space_id == space_id).where(Node.deleted_at.is_(None))

    # 1. Backlink counts for live nodes in this book.
    inbound = (
        select(Link.dst_id, func.count().label("cnt"))
        .where(Link.dst_id.in_(live))
        .group_by(Link.dst_id)
        .subquery()
    )
    await session.execute(
        update(Node)
        .where(Node.id.in_(live))
        .values(
            backlink_count=func.coalesce(
                select(inbound.c.cnt).where(inbound.c.dst_id == Node.id).scalar_subquery(), 0
            )
        )
    )

    # 2. Tag counts, refreshed only for tags this book uses.
    used_tags = select(NodeTag.tag_name).where(NodeTag.node_id.in_(live)).distinct()
    tag_totals = (
        select(NodeTag.tag_name, func.count(func.distinct(NodeTag.node_id)).label("cnt"))
        .join(Node, Node.id == NodeTag.node_id)
        .where(Node.deleted_at.is_(None))
        .where(NodeTag.tag_name.in_(used_tags))
        .group_by(NodeTag.tag_name)
        .subquery()
    )
    await session.execute(
        update(Tag)
        .where(Tag.name.in_(used_tags))
        .values(
            node_count=func.coalesce(
                select(tag_totals.c.cnt).where(tag_totals.c.tag_name == Tag.name).scalar_subquery(),
                0,
            )
        )
    )
    await session.flush()

    from app.models.enums import NodeKind

    # 1.2: pictures are ASSET nodes now; they are part of a note, not entries of
    # their own, so the badge counts documents only (md/base), same口径 as the
    # reader-side live count in spaces_to_out.
    documents = int(
        (
            await session.execute(
                select(func.count())
                .select_from(Node)
                .where(Node.space_id == space_id)
                .where(Node.deleted_at.is_(None))
                .where(Node.kind.in_((NodeKind.MD, NodeKind.BASE)))
            )
        ).scalar_one()
    )
    # 1.1: keep the denormalised badge in step with the live count. The import
    # pipeline calls this after every run, and the console's delete/restore paths
    # already did -- so the home page's cached column can no longer drift to 0
    # while the book actually has documents.
    from app.models.space import Space

    await session.execute(
        update(Space).where(Space.id == space_id).values(node_count=documents)
    )
    tag_count = int(
        (
            await session.execute(
                select(func.count(func.distinct(NodeTag.tag_name))).where(
                    NodeTag.node_id.in_(live)
                )
            )
        ).scalar_one()
    )
    return {"documents": documents, "tags": tag_count, "graph_nodes": documents}
