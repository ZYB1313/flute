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

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import CurrentUser
from app.core.deps import DbSession, parse_uuid_param, request_ip
from app.core.errors import BadRequest, ErrorCode, NotFound, Unauthorized
from app.core.ratelimit import check_rate
from app.models.enums import NodeKind
from app.models.node import Node
from app.models.space import Space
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
from app.services.isolation import scoped_graph
from app.services.notes_service import is_notes_space
from app.services.scope import apply_node_scope, node_visible_to_user, scope_from_context
from app.services.space_delete import purge_space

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
    return ok([s.model_dump() for s in await spaces_to_out(session, scope, rows)])


class SpaceManageDeleteIn(BaseModel):
    """Request body for the home page's manage-mode batch delete (T3).

    Attributes:
        space_ids: libraries to delete; 1..20 per call. Every id must belong
            to a library the CALLER owns -- the whole batch is refused before
            anything is deleted when even one id fails that check.
    """

    space_ids: list[str] = Field(min_length=1, max_length=20)


@router.post("/spaces/manage/delete", summary="管理知识库：批量删除我的自建库")
async def spaces_manage_delete(
    payload: SpaceManageDeleteIn,
    request: Request,
    session: DbSession,
    current: CurrentUser,
) -> dict[str, Any]:
    """Delete the caller's OWN self-built libraries (V2.0.0 T3).

    Ownership is the only gate: a library owned by someone else -- or no one
    -- answers 404 with the same wording as a missing id, so existence is not
    leaked (F2). The whole batch is validated BEFORE the first delete, so a
    mixed batch never half-applies. Each wipe follows the admin delete's
    dependency order and appends a ``space_delete`` audit row.

    Args:
        payload: the batch of space ids.
        request: incoming request, for the audit IP.
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with the deleted ids and count.

    Raises:
        BadRequest: a malformed id, or more than 20 ids.
        NotFound: any id is unknown or not owned by the caller.
    """
    uid = current.user.id
    spaces: list[Space] = []
    seen: set[str] = set()
    for raw in payload.space_ids:
        sid = parse_uuid_param(raw, what="space_id")
        key = str(sid)
        if key in seen:
            continue
        seen.add(key)
        space = await session.get(Space, sid)
        if space is None or space.owner_id is None or space.owner_id != uid:
            raise NotFound("知识库不存在或已被删除", code=ErrorCode.NOT_FOUND)
        if is_notes_space(space):
            # 误删一次就是全部手写笔记，而整库删除没有恢复入口。
            raise BadRequest("「我的笔记」不能整本删除，请在笔记里逐篇删除")
        spaces.append(space)
    deleted: list[dict[str, str]] = []
    for space in spaces:
        slug, name, sid_str = space.slug, space.name, str(space.id)
        await purge_space(session, space, actor_user_id=uid, ip=request_ip(request))
        deleted.append({"id": sid_str, "slug": slug, "name": name})
    await session.commit()
    return ok({"deleted": deleted, "count": len(deleted)})


class SpaceRenameIn(BaseModel):
    """Body of the owner-side rename (v4.7.0).

    Attributes:
        name: the new display name; validated by
            :func:`app.services.space_rename.validate_space_name`.
    """

    name: str = Field(max_length=400)


@router.patch("/spaces/{space_id}", summary="管理知识库：给我的自建库改名")
async def spaces_manage_rename(
    space_id: str,
    payload: SpaceRenameIn,
    request: Request,
    session: DbSession,
    current: CurrentUser,
) -> dict[str, Any]:
    """Rename one of the caller's OWN self-built libraries (v4.7.0).

    Same gate as the manage-mode delete: only a private library the caller
    owns; anything else answers 404 with the missing-id wording (F2).

    Args:
        space_id: the library id.
        payload: the new name.
        request: incoming request, for the audit IP.
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with ``id``, ``slug``, ``name``, ``changed``.

    Raises:
        NotFound: unknown or not owned by the caller.
        BadRequest: invalid name, a clash, or the notes library.
    """
    from app.models.enums import SpaceVisibility
    from app.services.space_rename import rename_space

    sid = parse_uuid_param(space_id, what="space_id")
    space = await session.get(Space, sid)
    if (
        space is None
        or space.owner_id is None
        or space.owner_id != current.user.id
        or space.visibility is not SpaceVisibility.PRIVATE
    ):
        raise NotFound("知识库不存在或已被删除", code=ErrorCode.NOT_FOUND)
    out = await rename_space(
        session,
        space,
        payload.name,
        actor_user_id=current.user.id,
        ip=request_ip(request),
        via="owner",
    )
    await session.commit()
    return ok(out)


@router.get("/spaces/detached", summary="我的未归属学习数据（库已删除）")
async def detached_list(session: DbSession, current: CurrentUser) -> dict[str, Any]:
    """The caller's data left behind by deleted libraries (v4.7.0).

    Only the caller's own rows are counted or listed; snapshots with nothing
    pending for this user are omitted.

    Args:
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with a list of deleted libraries.
    """
    from app.services.space_rebind import list_detached_for_user

    return ok(await list_detached_for_user(session, user_id=current.user.id))


class DetachedAssignIn(BaseModel):
    """Body of the manual assignment.

    Attributes:
        space_id: a library the caller may open.
    """

    space_id: str = Field(min_length=1, max_length=64)


@router.post("/spaces/detached/{detached_id}/assign", summary="把未归属数据指定到某本库")
async def detached_assign(
    detached_id: str,
    payload: DetachedAssignIn,
    session: DbSession,
    current: CurrentUser,
) -> dict[str, Any]:
    """Move the caller's pending rows of one deleted library into a library (v4.7.0).

    Learning entries and feynman sessions always move; highlights and solve
    rows move where their document / problem is found in the target (the
    rest stay listed as pending). Only the caller's rows are touched.

    Args:
        detached_id: the snapshot id from :func:`detached_list`.
        payload: target library.
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with the moved counts.

    Raises:
        NotFound: unknown snapshot, nothing pending for the caller, or a
            target the caller may not open (same wording, F2).
        BadRequest: the target is the caller's notes library.
    """
    from app.models.detached_space import DetachedSpace
    from app.services.space_rebind import assign_detached, has_pending

    did = parse_uuid_param(detached_id, what="detached_id")
    target_id = parse_uuid_param(payload.space_id, what="space_id")
    detached = await session.get(DetachedSpace, did)
    if detached is None or not await has_pending(
        session, detached.origin_space_id, current.user.id
    ):
        raise NotFound("没有找到这批未归属数据", code=ErrorCode.NOT_FOUND)
    scope = scope_from_context(current)
    visible = await list_visible_spaces(session, scope)
    space = next((s for s in visible if s.id == target_id), None)
    if space is None:
        raise NotFound("知识库不存在或无权访问", code=ErrorCode.SPACE_FORBIDDEN)
    if is_notes_space(space):
        raise BadRequest("不能指定到「我的笔记」", code=ErrorCode.BAD_REQUEST)
    result = await assign_detached(session, detached, space, user_id=current.user.id)
    await session.commit()
    return ok(result.as_dict())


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
    # v4.7.0：删掉的旧库里留下的学生数据，如果这本库内容对得上就挂过来。
    # 有可认领的快照、且这本库自上次比对后有变化时才真正比对；失败只记日志。
    from app.services.space_rebind import safe_rebind_for_space

    if await safe_rebind_for_space(session, space.id):
        await session.commit()
    nodes = await list_nodes(session, scope, space_id=space.id)
    # 1.2: give every asset a reusable signed URL so the renderer can put it
    # straight into an <img src> (no Authorization header). Bound to this user.
    from app.services.asset_url import build_asset_url

    uid = str(current.user_id)
    for n in nodes:
        if n.kind == NodeKind.ASSET.value:
            n.asset_url = build_asset_url(
                slug=slug,
                path=n.path,
                resource_key=f"{space.id}/{n.path}",
                user_id=uid,
            )
    return ok(
        {
            "space": (await spaces_to_out(session, scope, [space]))[0].model_dump(),
            "nodes": [n.model_dump() for n in nodes],
        }
    )


@router.get("/spaces/{slug}/asset", summary="读取书内图片")
async def space_asset(
    slug: str,
    session: DbSession,
    request: Request,
    path: Annotated[str, Query(min_length=1, max_length=1000)],
    authorization: Annotated[str | None, Header()] = None,
    key: Annotated[str | None, Query(max_length=1200)] = None,
    e: Annotated[int | None, Query()] = None,
    u: Annotated[str | None, Query(max_length=64)] = None,
    s: Annotated[str | None, Query(max_length=128)] = None,
) -> Response:
    """Serve one in-book picture at its vault path (1.2).

    Two ways to authorise, because an ``<img>`` cannot send a header:

    * **Bearer header** — the ordinary session path (API clients, tests).
    * **Reusable signed URL** — ``key/e/u/s`` query parameters issued by the tree
      endpoint (see :mod:`app.services.asset_url`). The signature IS the
      authorisation for the transport, but the endpoint STILL re-checks the
      issuing user's live visibility scope on every request, so a revoked licence
      or a hidden node stops serving immediately even within the URL's TTL. The
      URL is bound to its issuing user, so it cannot be replayed by another
      account against a book that account cannot see.

    Either way the SAME scope filters apply (licence, publication, soft-delete,
    space whitelist, users allow-list). The picture streams from disk and the
    browser caches privately, so scrolling back over it costs nothing. Unlike the
    attachment download mechanism there is NO single-use nonce: a picture is
    re-fetched on scroll-back and re-render, which a consumed nonce would 403.

    The path is the asset's vault-relative ``Node.path`` — exactly what the
    importer stored and what the renderer resolves relative image references
    against. Traversal is impossible by construction: the lookup is an equality
    match on a stored row, never a filesystem join.

    Args:
        slug: the space identifier from the URL.
        session: request-scoped database session.
        request: the incoming request (access-state whitelist matching).
        path: the asset's vault-relative path.
        authorization: optional ``Authorization: Bearer`` header.
        key: signed storage key (``{space_id}/{path}``) for the URL path.
        e: signature expiry timestamp.
        u: id of the user the URL was issued to.
        s: HMAC signature.

    Returns:
        Response: the picture bytes with its stored content type.

    Raises:
        Unauthorized: neither a valid Bearer token nor a valid signature.
        NotFound: unknown slug, or no visible asset at that path. Both cases
        return the same error so existence is not leaked (F2).
        LicenseExpired: when the licence gate failed (A6).
    """
    from app.models.user import User
    from app.services.asset_url import verify_asset_url
    from app.services.auth import _ENTITLEMENT_LOAD
    from app.services.scope import ContentScope

    scope: ContentScope
    if authorization:
        # Ordinary session path: resolve the user-audience token exactly as every
        # other content route does.
        from app.api.deps import get_user_context

        ctx = await get_user_context(session, request, authorization)
        scope = scope_from_context(ctx)
    elif key and e is not None and u and s:
        ok_sig, _reason = verify_asset_url(resource_key=key, expires=e, user_id=u, signature=s)
        if not ok_sig:
            raise Unauthorized("图片链接无效或已过期", code=ErrorCode.UNAUTHENTICATED)
        try:
            uid = uuid.UUID(u)
        except (ValueError, TypeError):
            raise Unauthorized("图片链接无效", code=ErrorCode.UNAUTHENTICATED) from None
        user = await session.get(User, uid, options=[_ENTITLEMENT_LOAD])
        if user is None or user.status.value != "active":
            raise Unauthorized("图片链接无效", code=ErrorCode.UNAUTHENTICATED)

        # scope_from_context only reads ``ctx.user`` (role + entitlement), so a
        # minimal stand-in carrying the loaded user is sufficient here; the full
        # AuthContext (with a live LoginSession) is only needed for the Bearer path.
        class _Ctx:
            pass

        ctx = _Ctx()
        ctx.user = user  # type: ignore[attr-defined]
        scope = scope_from_context(ctx)  # type: ignore[arg-type]
    else:
        raise Unauthorized("请先登录", code=ErrorCode.UNAUTHENTICATED)

    visible = await list_visible_spaces(session, scope)
    space = next((sp for sp in visible if sp.slug == slug), None)
    if space is None:
        raise NotFound("知识库不存在或无权访问", code=ErrorCode.SPACE_FORBIDDEN)

    # The signed key, when present, must match this space + path: a URL signed for
    # one book cannot be pointed at another by swapping the slug/path.
    if key is not None and key != f"{space.id}/{path}":
        raise NotFound("图片不存在或无权访问", code=ErrorCode.ASSET_NOT_FOUND)

    stmt = select(Node).where(
        Node.space_id == space.id,
        Node.path == path,
        Node.kind == NodeKind.ASSET,
    )
    stmt = apply_node_scope(stmt, scope)
    node = (await session.execute(stmt)).scalar_one_or_none()
    if node is None or not node_visible_to_user(node, scope):
        raise NotFound("图片不存在或无权访问", code=ErrorCode.ASSET_NOT_FOUND)

    from app.services.storage import get_storage

    storage = get_storage()
    storage_key = f"{space.id}/{node.path}"
    mime = node.mime or "application/octet-stream"
    headers = {"Cache-Control": "private, max-age=3600"}

    local = await storage.local_path(storage_key)
    if local is not None:
        try:
            return FileResponse(local, media_type=mime, headers=headers)
        except RuntimeError:
            raise NotFound("图片不存在", code=ErrorCode.ASSET_NOT_FOUND) from None
    try:
        data = await storage.get(storage_key)
    except FileNotFoundError:
        raise NotFound("图片不存在", code=ErrorCode.ASSET_NOT_FOUND) from None
    return Response(content=data, media_type=mime, headers=headers)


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
async def tags(
    session: DbSession,
    current: CurrentUser,
    space: Annotated[str | None, Query(max_length=120)] = None,
) -> dict[str, Any]:
    """Tags in use across the visible corpus (B5).

    Counts are derived from the visible set rather than the cached
    ``Tag.node_count`` column, which counts the whole vault and would leak the
    size of hidden collections.

    v2.0.6 需求9: ``space`` narrows the cloud to one library (the tag page's
    book picker), mirroring ``/graph`` and ``/tags/nodes``. A slug the caller
    cannot see is indistinguishable from one that does not exist: both are
    404, so the parameter cannot probe private libraries.

    Args:
        session: request-scoped database session.
        current: the authenticated principal.
        space: optional library slug to narrow the cloud.

    Returns:
        dict[str, Any]: ``ok`` envelope with a list of :class:`TagOut`,
        most-used first.

    Raises:
        LicenseExpired: when the licence gate failed (A6).
        NotFound: when the optional ``space`` slug names no visible library.
    """
    scope = scope_from_context(current)
    space_id: uuid.UUID | None = None
    if space:
        spaces = await list_visible_spaces(session, scope)
        match = next((s for s in spaces if s.slug == space), None)
        if match is None:
            raise NotFound("知识库不存在", code=ErrorCode.NOT_FOUND)
        space_id = match.id
    rows = await list_tags(session, scope, space_id=space_id)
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
    space: Annotated[str | None, Query(max_length=120)] = None,
) -> dict[str, Any]:
    """Link graph over visible nodes (B6), optionally confined to one book.

    An edge is emitted only when BOTH endpoints are visible, so the graph can
    neither balloon nor leak a hidden title through a dangling edge.

    1.1: ``space`` narrows the graph to one library (the graph page's book
    picker). It goes through :func:`scoped_graph`, whose narrowing binds BOTH
    readers and administrators -- the same double gate the AI retrieval uses.
    A slug the caller cannot see is indistinguishable from one that does not
    exist: both are 404, so the parameter cannot probe private libraries.

    Args:
        session: request-scoped database session.
        current: the authenticated principal.
        limit: maximum vertex count, clamped server-side.
        space: optional library slug to confine the graph to.

    Returns:
        dict[str, Any]: ``ok`` envelope with a :class:`GraphOut`.

    Raises:
        LicenseExpired: when the licence gate failed (A6).
        NotFound: when ``space`` names no visible library.
    """
    scope = scope_from_context(current)
    if space:
        spaces = await list_visible_spaces(session, scope)
        match = next((s for s in spaces if s.slug == space), None)
        if match is None:
            raise NotFound("知识库不存在", code=ErrorCode.NOT_FOUND)
        payload = await scoped_graph(session, scope, space_id=match.id, limit=limit)
    else:
        payload = await build_graph(session, scope, limit=limit)
    return ok(payload.model_dump())
