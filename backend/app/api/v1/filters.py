"""Filter dimension discovery and hit-count preview (D1 / D2).

Two endpoints live here because both serve the filter sidebar:

* ``GET /filters/dimensions`` returns the list of filterable fields --
  structural ones (kind, tag, keyword, space, dates, author, ref count)
  plus every user-defined property auto-extracted from frontmatter. The
  frontend renders this as the sidebar's control set.

* ``POST /filters/count`` accepts a filter DSL tree and returns only the
  matching row count. The sidebar calls this on every keystroke to show
  live counts next to each dimension value, so the endpoint is optimised
  for speed over completeness.

Both endpoints require authentication because the available dimensions
and hit counts depend on the caller's content scope (F2). An unauthenticated
user would see a different set of spaces and therefore different dimensions;
leaking that difference is an information disclosure.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter

from app.api.deps import CurrentUser
from app.core.deps import DbSession
from app.schemas.common import ok
from app.schemas.filter_dsl import FilterQuery
from app.services.filter_service import count_filtered_nodes, get_available_dimensions
from app.services.scope import scope_from_context

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.filters")

router = APIRouter(prefix="/filters", tags=["filters"])


@router.get("/dimensions", summary="可用筛选维度列表")
async def dimensions(
    session: DbSession,
    current: CurrentUser,
) -> dict[str, Any]:
    """List filterable dimensions visible to the caller.

    Args:
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with a list of dimension descriptors.
    """
    scope = scope_from_context(current)
    dims = await get_available_dimensions(session, scope)
    return ok(dims)


@router.post("/count", summary="筛选命中数预览")
async def filter_count(
    query: FilterQuery,
    session: DbSession,
    current: CurrentUser,
) -> dict[str, Any]:
    """Return the number of nodes matching a filter DSL tree.

    Used by the sidebar to show live counts without fetching full rows.

    Args:
        query: the parsed filter DSL with ``count_only=True`` implied.
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with ``{"count": N}``.
    """
    scope = scope_from_context(current)
    count = await count_filtered_nodes(session, query, scope)
    return ok({"count": count})
