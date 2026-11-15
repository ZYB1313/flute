"""Content read routes (B1-B6, B9).

Every handler here is three lines of intent: resolve the caller's
:class:`~app.services.scope.ContentScope`, call one service function, wrap the
result in the shared ``ok`` envelope. No handler builds a visibility ``WHERE``
clause and none re-checks a role by hand -- that is what the scope exists for
(F2), and duplicating it here is exactly how per-handler permission checks rot.

Two shape decisions worth stating:

* **The tree is one flat list, not a recursion of requests.**
  ``GET /spaces/{slug}/tree`` returns every visible node in the space with its
  ``parent_id``; the browser assembles the tree. A 5 000-node vault then costs
  one round trip instead of one per folder expansion (G3), and bodies are never
  included.
* **Search is rate-limited but reads are not.** ``ts_rank`` over a GIN index is
  cheap, yet a client can still loop it, so search gets the ``rate_limit_search``
  bucket. Plain document reads are left unthrottled: throttling them would make
  normal browsing fail for the heaviest legitimate user.
"""

from __future__ import annotations

import logging
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request

from app.api.deps import CurrentUser
from app.core.deps import DbSession
from app.core.errors import ErrorCode, NotFound
from app.core.ratelimit import check_rate
from app.schemas.common import ok
from app.schemas.content import StarIn
from app.services.content import (
    build_graph,
    get_node_detail,
    list_backlinks,
    list_node_tags,
    list_nodes,
    list_nodes_by_tag,
    list_starred_nodes,
    list_tags,
    list_visible_spaces,
    search_nodes,
    set_star,
    spaces_to_out,
)
from app.services.scope import scope_from_context

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.content")

router = APIRouter(tags=["content"])

#: Hard caps for client-supplied paging. ``size`` is bounded because an
#: unbounded page size turns a search into a full-corpus body load (G3).
_MAX_PAGE_SIZE = 100
_MAX_GRAPH_NODES = 500


async def _rate_search(request: Request) -> None:
    """Throttle full-text search (F5).

    Args:
        request: the incoming request.

    Raises:
        TooManyRequests: when the per-IP search limit is exceeded.
    """
    await check_rate("search", request, "rate_limit_search")


@router.get("/spaces", summary="可见知识库列表")
async def spaces(session: DbSession, current: CurrentUser) -> dict[str, Any]:
    """Libraries the caller may browse (F2 gate 2).

    Args:
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with a list of :class:`SpaceOut`.

    Raises:
        LicenseExpired: when the licence gate failed (A6). The caller still
            authenticates successfully; only content is refused, so the client
            can render the expiry notice rather than a login prompt.
    """
    scope = scope_from_context(current)
    rows = await list_visible_spaces(session, scope)
    return ok([s.model_dump() for s in spaces_to_out(rows)])


@router.get("/spaces/{slug}/tree", summary="知识库文档树")
async def space_tree(
    slug: str,
    session: DbSession,
    current: CurrentUser,
) -> dict[str, Any]:
    """Flat list of every visible node in one library (B1).

    Args:
        slug: the space identifier from the URL.
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with ``space`` plus a flat ``nodes``
        list carrying ``parent_id`` for client-side tree assembly.

    Raises:
        NotFound: when the slug is unknown OR not visible to this caller. Both
        cases return the same error so existence is not leaked (F2).
        LicenseExpired: when the licence gate failed (A6).
    """
    scope = scope_from_context(current)
    visible = await list_visible_spaces(session, scope)
    space = next((s for s in visible if s.slug == slug), None)
    if space is None:
        raise NotFound("知识库不存在或无权访问", code=ErrorCode.SPACE_FORBIDDEN)
    nodes = await list_nodes(session, scope, space_id=space.id)
    return ok(
        {
            "space": spaces_to_out([space])[0].model_dump(),
            "nodes": [n.model_dump() for n in nodes],
        }
    )


@router.get("/nodes/{node_id}", summary="读取文档正文")
async def node_detail(
    node_id: uuid.UUID,
    session: DbSession,
    current: CurrentUser,
) -> dict[str, Any]:
    """One document WITH its body (B2).

    The body is markdown source, never rendered HTML: the client runs
    markdown-it plus DOMPurify, so sanitisation happens on exactly the bytes
    the admin stored (B9).

    Args:
        node_id: the document to read.
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with a :class:`NodeDetail`.

    Raises:
        NotFound: when the node does not exist or is invisible to this scope.
        LicenseExpired: when the licence gate failed (A6).
    """
    scope = scope_from_context(current)
    detail = await get_node_detail(session, scope, node_id)
    return ok(detail.model_dump())


@router.get("/nodes/{node_id}/backlinks", summary="文档反链")
async def node_backlinks(
    node_id: uuid.UUID,
    session: DbSession,
    current: CurrentUser,
) -> dict[str, Any]:
    """Documents that reference this one (B4).

    The list is itself scoped, so a reference from a hidden document cannot
    leak that document's title or path.

    Args:
        node_id: the document being read.
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with a list of :class:`BacklinkOut`.

    Raises:
        LicenseExpired: when the licence gate failed (A6).
    """
    scope = scope_from_context(current)
    rows = await list_backlinks(session, scope, node_id)
    return ok([r.model_dump() for r in rows])


@router.get("/nodes/{node_id}/tags", summary="文档标签")
async def node_tags(
    node_id: uuid.UUID,
    session: DbSession,
    current: CurrentUser,
) -> dict[str, Any]:
    """Tags on one document, for the properties panel (B5).

    Args:
        node_id: the document.
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with a list of tag names. The caller
        must be able to read the node, so this route is authenticated even
        though tags themselves are not secret.

    Raises:
        NotFound: when the node is invisible to this scope.
        LicenseExpired: when the licence gate failed (A6).
    """
    scope = scope_from_context(current)
    # Reuse the detail read as the visibility gate: without it, tags would
    # confirm the existence of a hidden document by id.
    await get_node_detail(session, scope, node_id)
    return ok(await list_node_tags(session, node_id))


@router.post("/nodes/{node_id}/star", summary="收藏或取消收藏")
async def node_star(
    node_id: uuid.UUID,
    payload: StarIn,
    session: DbSession,
    current: CurrentUser,
) -> dict[str, Any]:
    """Pin or unpin a document for THIS user (B1).

    Per-viewer state: starring never mutates the shared Node row.

    Args:
        node_id: the document.
        payload: the desired starred state.
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with the resulting starred state.

    Raises:
        NotFound: when the node is invisible to this scope.
        LicenseExpired: when the licence gate failed (A6).
    """
    scope = scope_from_context(current)
    result = await set_star(session, scope, node_id, starred=payload.starred)
    return ok({"node_id": str(node_id), "starred": result})


@router.get(
    "/search",
    summary="全文搜索",
    dependencies=[Depends(_rate_search)],
)
async def search(
    session: DbSession,
    current: CurrentUser,
    q: Annotated[str, Query(min_length=1, max_length=200, description="搜索关键词")],
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    size: Annotated[int, Query(ge=1, le=_MAX_PAGE_SIZE)] = 20,
) -> dict[str, Any]:
    """Chinese-aware full-text search over the visible corpus (B9).

    Args:
        session: request-scoped database session.
        current: the authenticated principal.
        q: the raw query. It is bigram-tokenised server-side with the same
        function that built the stored vector, which is what makes continuous
        Chinese text match at all.
        page: 1-based page.
        size: page size, clamped to ``_MAX_PAGE_SIZE``.

    Returns:
        dict[str, Any]: ``ok`` envelope with a :class:`SearchOut`. Snippets
        are HTML-escaped server-side and marked with ``<mark>``; the client
        still sanitises before rendering.

    Raises:
        LicenseExpired: when the licence gate failed (A6).
    """
    scope = scope_from_context(current)
    result = await search_nodes(session, scope, q, page=page, size=size)
    return ok(result.model_dump())


@router.get("/tags", summary="标签云")
async def tags(session: DbSession, current: CurrentUser) -> dict[str, Any]:
    """Tags in use across the visible corpus (B5).

    Counts are derived from the visible set rather than the cached
    ``Tag.node_count`` column, which counts the whole vault and would leak the
    size of hidden collections.

    Args:
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with a list of :class:`TagOut`,
        most-used first.

    Raises:
        LicenseExpired: when the licence gate failed (A6).
    """
    scope = scope_from_context(current)
    rows = await list_tags(session, scope)
    return ok([t.model_dump() for t in rows])


@router.get("/stars", summary="我的收藏")
async def starred_nodes(session: DbSession, current: CurrentUser) -> dict[str, Any]:
    """Every document the caller has starred, across all libraries (B1).

    Not ``/nodes/starred``: that path would be swallowed by the ``/nodes/{node_id}``
    route declared above it and decoded as a node id, so the handler would never
    run. A separate top-level path keeps the two unambiguous.

    Args:
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with a list of :class:`NodeOut`, newest
        star first. Notes the caller can no longer see are omitted, so a star can
        never be used to enumerate titles the licence stopped covering.

    Raises:
        LicenseExpired: when the licence gate failed (A6).
    """
    scope = scope_from_context(current)
    rows = await list_starred_nodes(session, scope)
    return ok([n.model_dump() for n in rows])


@router.get("/tags/nodes", summary="某标签下的文档")
async def nodes_by_tag(
    session: DbSession,
    current: CurrentUser,
    tag: Annotated[str, Query(min_length=1, max_length=120)],
    space: Annotated[str | None, Query(max_length=120)] = None,
) -> dict[str, Any]:
    """Documents carrying one tag, over the visible corpus only (B5).

    Powers the tag detail page: clicking a tag in the cloud lists its notes, and
    clicking a note opens it. The tag is matched by exact name, so ``数学`` and
    ``数学/分析`` list different sets -- which is what makes the counts shown in
    the cloud agree with the list behind them.

    The tag is a QUERY parameter, not a path segment, and that is load-bearing.
    Tags here are hierarchical and contain slashes (``数学/分析``); the cloud groups
    on them. A path parameter cannot carry one: uvicorn percent-decodes the raw
    path BEFORE routing, so ``%2F`` becomes a real ``/`` and ``/tags/数学%2F分析/
    nodes`` arrives as four segments that match no route -- a 404 for every
    hierarchical tag, which is most of them (verified against the running server).
    In a query string a slash is an ordinary character, so no encoding subtlety
    applies. ``/tags/nodes`` stays unambiguous: it is a static path, distinct from
    the ``/tags`` cloud, and there is no ``/tags/{x}`` route to collide with.

    Args:
        session: request-scoped database session.
        current: the authenticated principal.
        tag: the exact tag name, slash-separated names included.
        space: optional library slug to narrow the listing.

    Returns:
        dict[str, Any]: ``ok`` envelope with a list of :class:`NodeOut` and the
        tag echoed back, so the page can render its heading from the response
        rather than from the URL it built.

    Raises:
        LicenseExpired: when the licence gate failed (A6).
        NotFound: when the optional ``space`` slug names no library.
    """
    scope = scope_from_context(current)
    space_id: uuid.UUID | None = None
    if space:
        spaces = await list_visible_spaces(session, scope)
        match = next((s for s in spaces if s.slug == space), None)
        # A slug the caller cannot see is indistinguishable from one that does
        # not exist: both are 404, so the parameter cannot be used to probe
        # which private libraries exist.
        if match is None:
            raise NotFound("知识库不存在", code=ErrorCode.NOT_FOUND)
        space_id = match.id
    rows = await list_nodes_by_tag(session, scope, tag_name=tag, space_id=space_id)
    return ok(
        {
            "tag": tag,
            "nodes": [n.model_dump() for n in rows],
        }
    )


@router.get("/graph", summary="知识图谱")
async def graph(
    session: DbSession,
    current: CurrentUser,
    limit: Annotated[int, Query(ge=10, le=_MAX_GRAPH_NODES)] = 300,
) -> dict[str, Any]:
    """Link graph over visible nodes (B6).

    An edge is emitted only when BOTH endpoints are visible, so the graph can
    neither balloon nor leak a hidden title through a dangling edge.

    Args:
        session: request-scoped database session.
        current: the authenticated principal.
        limit: maximum vertex count, clamped server-side.

    Returns:
        dict[str, Any]: ``ok`` envelope with a :class:`GraphOut`.

    Raises:
        LicenseExpired: when the licence gate failed (A6).
    """
    scope = scope_from_context(current)
    payload = await build_graph(session, scope, limit=limit)
    return ok(payload.model_dump())
