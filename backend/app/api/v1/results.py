"""Filtered result queries with projection modes (D2 / D3).

The frontend posts a filter DSL tree and receives paginated results in one
of four presentation modes (``list``, ``cards``, ``table``, ``graph``). The
projection mode is a hint to the frontend about how to render; the backend
always returns the same node data, but the ``result_view`` field tells the
client which layout to activate.

Why the backend does not shape the response per projection:

* The node data is identical regardless of layout. Cards show the same
  fields as list rows, just arranged differently. Table adds column
  headers derived from property dimensions, but those are already in the
  response. Graph needs edge data, which comes from the graph endpoint.
* Keeping the response uniform means one cache key serves all views, and
  the frontend can switch projections without re-fetching.

This endpoint requires authentication because it returns content subject
to row-level scope (F2).
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Query

from app.api.deps import CurrentUser
from app.core.deps import MAX_PAGE_SIZE, DbSession
from app.schemas.common import page_of
from app.schemas.filter_dsl import FilterQuery
from app.services.filter_service import query_filtered_nodes
from app.services.scope import scope_from_context

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.results")

router = APIRouter(prefix="/results", tags=["results"])


@router.post("", summary="按筛选条件查询结果")
async def filtered_results(
    query: FilterQuery,
    session: DbSession,
    current: CurrentUser,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 20,
) -> dict[str, Any]:
    """Execute a filtered query and return paginated results.

    Args:
        query: the parsed filter DSL.
        session: request-scoped database session.
        current: the authenticated principal.
        page: 1-based page number.
        size: rows per page.

    Returns:
        dict[str, Any]: ``ok`` envelope with paginated node list.
    """
    scope = scope_from_context(current)
    offset = (max(1, page) - 1) * max(1, min(size, MAX_PAGE_SIZE))
    clamped_size = max(1, min(size, MAX_PAGE_SIZE))

    nodes, total = await query_filtered_nodes(
        session, query, scope, offset=offset, limit=clamped_size
    )

    items = [
        {
            "id": str(n.id),
            "title": n.title,
            "kind": n.kind.value,
            "space_id": str(n.space_id),
            "path": n.path,
            "updated_at": n.updated_at.isoformat() if n.updated_at else None,
            "backlink_count": n.backlink_count,
        }
        for n in nodes
    ]

    return page_of(items, page=page, size=clamped_size, total=total)
