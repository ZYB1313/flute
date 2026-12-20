"""Where a PBL knowledge point lives in the reader's own books.

规划 §8.3 的「知识点反查 → 回挂学生自己的教材章节」。只查这位读者**有权看见**的
节点（``apply_node_scope``），只按标题匹配：正文匹配会把「提到过一次导数」的章节也
拉进来，反而让链接失去意义。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import NodeKind
from app.models.node import Node
from app.models.space import Space
from app.services.scope import ContentScope, apply_node_scope, node_visible_to_user

__all__ = ["find_chapters"]

_PER_KNOWLEDGE = 3


def _like(text: str) -> str:
    """Escape LIKE wildcards in user- or author-supplied text."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _needles(name: str) -> list[str]:
    """The name itself plus its parts (``条件概率与全概率公式`` -> both halves)."""
    parts = [p.strip() for p in name.replace("、", "与").replace("和", "与").split("与")]
    out = [name, *[p for p in parts if len(p) >= 2 and p != name]]
    return list(dict.fromkeys(out))[:4]


async def find_chapters(
    session: AsyncSession, scope: ContentScope, names: list[str]
) -> dict[str, list[dict[str, Any]]]:
    """Map each knowledge name to up to three visible chapters.

    Args:
        session: database session.
        scope: the reader's resolved content scope.
        names: knowledge point names.

    Returns:
        dict[str, list[dict[str, Any]]]: ``{name: [{space_id, node_id, space, slug,
        path, title}]}``; names without a match are absent.
    """
    out: dict[str, list[dict[str, Any]]] = {}
    if not scope.can_read_content:
        return out
    for name in dict.fromkeys(names):
        needles = _needles(name)
        stmt = (
            select(Node, Space.name, Space.slug)
            .join(Space, Space.id == Node.space_id)
            .where(Node.kind == NodeKind.MD)
            .where(or_(*[Node.title.ilike(_like(n), escape="\\") for n in needles]))
            .order_by(Node.title)
            .limit(30)
        )
        rows = (await session.execute(apply_node_scope(stmt, scope))).all()
        hits = [
            {
                "space_id": node.space_id,
                "node_id": node.id,
                "space": space_name,
                "slug": slug,
                "path": node.path,
                "title": node.title,
                "rank": min(i for i, n in enumerate(needles) if n.lower() in node.title.lower()),
            }
            for node, space_name, slug in rows
            if node_visible_to_user(node, scope)
        ]
        # 精确程度优先，其次标题越短越像「讲它的那一章」。
        hits.sort(key=lambda h: (h["rank"], len(h["title"])))
        if hits:
            out[name] = [
                {k: v for k, v in hit.items() if k != "rank"} for hit in hits[:_PER_KNOWLEDGE]
            ]
    return out


def public_chapters(chapters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Expose the reader route id, but never the internal library id."""
    return [
        {k: (str(v) if isinstance(v, uuid.UUID) else v) for k, v in c.items() if k != "space_id"}
        for c in chapters
    ]
