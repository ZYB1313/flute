"""Health report service for the admin console (E7).

Produces four categories of content health warnings:

* **Broken links** -- ``Link`` rows where ``dst_id IS NULL``, meaning the
  target document was deleted or never existed. These are already indexed
  by ``ix_links_dangling`` so the query is cheap even on large vaults.
* **Duplicate titles** -- nodes within the same space sharing a lowercased
  title. Useful for catching copy-paste imports that created duplicates.
* **Empty documents** -- published documents with ``word_count == 0`` in
  their ``NodeContent``. A published empty page is almost always a mistake.
* **Large attachments** -- asset nodes exceeding a configurable size
  threshold (default 10 MB). Helps operators spot uploads that should have
  been externalised to object storage.

Each function returns a list of dicts suitable for serialisation by the
corresponding schema in :mod:`app.schemas.admin_dashboard`.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import func, select

from app.models.enums import NodeKind
from app.models.link import Link
from app.models.node import Node, NodeContent

__all__ = [
    "get_broken_links",
    "get_duplicate_titles",
    "get_empty_documents",
    "get_health_report",
    "get_large_attachments",
]

logger = logging.getLogger("kbsite.health")

_DEFAULT_LARGE_ATTACHMENT_BYTES = 10 * 1024 * 1024  # 10 MB


async def get_broken_links(session: Any, limit: int = 100) -> list[dict[str, Any]]:
    """Find dangling link references.

    Args:
        session: async database session.
        limit: maximum rows to return.

    Returns:
        list[dict[str, Any]]: broken link entries.
    """
    stmt = (
        select(Link.src_id, Link.dst_title, Link.kind, Node.title.label("src_title"))
        .join(Node, Link.src_id == Node.id)
        .where(Link.dst_id.is_(None))
        .limit(limit)
    )
    result = await session.execute(stmt)
    rows = result.all()
    return [
        {
            "src_node_id": str(row.src_id),
            "src_title": row.src_title,
            "dst_title": row.dst_title,
            "kind": row.kind.value if hasattr(row.kind, "value") else str(row.kind),
        }
        for row in rows
    ]


async def get_duplicate_titles(session: Any, limit: int = 50) -> list[dict[str, Any]]:
    """Find nodes sharing the same title within a space.

    Args:
        session: async database session.
        limit: maximum groups to return.

    Returns:
        list[dict[str, Any]]: duplicate title groups.
    """
    # Subquery: titles appearing more than once in a space.
    dup_subq = (
        select(
            Node.space_id,
            func.lower(Node.title).label("lower_title"),
            func.count().label("cnt"),
        )
        .where(Node.kind != NodeKind.FOLDER)
        .group_by(Node.space_id, func.lower(Node.title))
        .having(func.count() > 1)
        .limit(limit)
        .subquery()
    )
    # Main query: fetch the actual node ids for each duplicate group.
    stmt = (
        select(Node.space_id, Node.title, Node.id)
        .join(
            dup_subq,
            (Node.space_id == dup_subq.c.space_id)
            & (func.lower(Node.title) == dup_subq.c.lower_title),
        )
        .order_by(Node.space_id, Node.title)
    )
    result = await session.execute(stmt)
    rows = result.all()

    # Group by (space_id, title).
    groups: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        key = (str(row.space_id), row.title)
        groups.setdefault(key, []).append(str(row.id))

    return [
        {"title": title, "node_ids": ids, "space_id": space_id}
        for (space_id, title), ids in groups.items()
    ]


async def get_empty_documents(session: Any, limit: int = 100) -> list[dict[str, Any]]:
    """Find published documents with zero word count.

    Args:
        session: async database session.
        limit: maximum rows to return.

    Returns:
        list[dict[str, Any]]: empty document entries.
    """
    stmt = (
        select(Node.id, Node.title, NodeContent.word_count)
        .join(NodeContent, Node.id == NodeContent.node_id)
        .where(
            Node.kind == NodeKind.MD,
            Node.published_status == "published",
            NodeContent.word_count <= 0,
        )
        .limit(limit)
    )
    result = await session.execute(stmt)
    rows = result.all()
    return [
        {
            "node_id": str(row.id),
            "title": row.title,
            "word_count": row.word_count,
        }
        for row in rows
    ]


async def get_large_attachments(
    session: Any,
    threshold_bytes: int = _DEFAULT_LARGE_ATTACHMENT_BYTES,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Find asset nodes exceeding the size threshold.

    Args:
        session: async database session.
        threshold_bytes: size cutoff in bytes.
        limit: maximum rows to return.

    Returns:
        list[dict[str, Any]]: large attachment entries.
    """
    stmt = (
        select(Node.id, Node.title, Node.size, Node.mime)
        .where(
            Node.kind == NodeKind.ASSET,
            Node.size > threshold_bytes,
        )
        .order_by(Node.size.desc())
        .limit(limit)
    )
    result = await session.execute(stmt)
    rows = result.all()
    return [
        {
            "node_id": str(row.id),
            "title": row.title,
            "size": row.size,
            "mime": row.mime,
        }
        for row in rows
    ]


async def get_health_report(session: Any) -> dict[str, Any]:
    """Produce the composite health report.

    Args:
        session: async database session.

    Returns:
        dict[str, Any]: all four health categories.
    """
    return {
        "broken_links": await get_broken_links(session),
        "duplicate_titles": await get_duplicate_titles(session),
        "empty_documents": await get_empty_documents(session),
        "large_attachments": await get_large_attachments(session),
    }
