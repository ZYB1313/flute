"""Content read service: spaces, tree, document body, backlinks, stars (B).

Every query here goes through :func:`app.services.scope.apply_node_scope`.
There is no "fetch then check" anywhere in this module -- the scope is part
of the SQL, so an id-traversal attempt returns 404 rather than another user's
document (F2).

Two deliberate choices worth stating:

* **Listing never loads bodies.** ``list_tree`` / ``list_nodes`` return
  ``NodeOut`` (no ``body``); only ``get_node_detail`` eager-loads
  ``NodeContent``. A 5 000-node vault then lists cheaply (G3).
* **Stars are resolved in one query**, not per node. A user's starred set is
  fetched once and joined in Python, so a tree of N nodes costs one extra
  query, not N.
"""

from __future__ import annotations

import html
import uuid
from datetime import datetime

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ErrorCode, LicenseExpired, NotFound
from app.models.enums import NodeKind, SpaceVisibility
from app.models.link import Link
from app.models.node import Node, NodeContent
from app.models.space import Space
from app.models.tag import NodeTag, Tag
from app.models.user import UserStar
from app.schemas.content import (
    BacklinkOut,
    GraphEdge,
    GraphNode,
    GraphOut,
    NodeDetail,
    NodeOut,
    SearchHit,
    SearchOut,
    SpaceOut,
    TagOut,
)
from app.services.scope import (
    ContentScope,
    apply_node_scope,
    node_detail_options,
    node_list_options,
    node_visible_to_user,
)

__all__ = [
    "build_graph",
    "get_node_detail",
    "list_backlinks",
    "list_node_tags",
    "list_nodes",
    "list_nodes_by_tag",
    "list_starred_nodes",
    "list_tags",
    "list_visible_spaces",
    "search_nodes",
    "set_star",
    "spaces_to_out",
]


def _iso(dt: datetime | None) -> str | None:
    """Format a datetime as ISO-8601, tolerating None.

    Args:
        dt: a datetime or None.

    Returns:
        str | None: ISO string, or None when the input is None.
    """
    return dt.isoformat() if dt is not None else None


async def _starred_ids(session: AsyncSession, scope: ContentScope) -> set[uuid.UUID]:
    """Fetch the set of node ids this user has starred (B1).

    Args:
        session: database session.
        scope: the resolved scope; only its ``user_id`` matters here.

    Returns:
        set[uuid.UUID]: starred node ids, empty for anonymous/admin-without-stars.
    """
    if scope.user_id is None:
        return set()
    stmt = select(UserStar.node_id).where(UserStar.user_id == scope.user_id)
    rows = (await session.execute(stmt)).scalars().all()
    return {uuid.UUID(str(r)) for r in rows}


def _node_out(node: Node, *, starred: bool, asset_url: str | None = None) -> NodeOut:
    """Project a Node into the body-free listing shape.

    Args:
        node: the row, with ``frontmatter`` eager-loaded.
        starred: whether the requesting user pinned it.
        asset_url: 1.2 — a reusable signed URL for an ``asset`` node, so the
            browser can load the picture in an ``<img>`` without an Authorization
            header. Only meaningful for assets; ignored for other kinds.

    Returns:
        NodeOut: the listing projection.
    """
    props: dict[str, object] = {}
    fm = node.frontmatter
    if fm is not None and isinstance(fm.data, dict):
        props = dict(fm.data)
    return NodeOut(
        id=str(node.id),
        space_id=str(node.space_id),
        parent_id=str(node.parent_id) if node.parent_id else None,
        path=node.path,
        title=node.title,
        kind=node.kind.value,
        published_status=node.published_status.value,
        visible_scope=node.visible_scope.value,
        sort_order=node.sort_order,
        is_starred=starred,
        backlink_count=node.backlink_count,
        updated_at=_iso(node.updated_at),
        properties=props,
        asset_url=asset_url if node.kind == NodeKind.ASSET else None,
    )


async def list_visible_spaces(session: AsyncSession, scope: ContentScope) -> list[Space]:
    """Spaces the principal may browse (F2 gate 2).

    Args:
        session: database session.
        scope: the resolved scope.

    Returns:
        list[Space]: visible, non-archived spaces. v2.1.1（契约8）：本人 private
        书稳定置最前，其余保持 ``sort_order``, ``name`` 序。

    Raises:
        LicenseExpired: when the licence gate failed (A6). Checked here too,
        not only on node reads: a space listing leaks library names and sizes,
        which is content metadata an expired account must not enumerate.
    """
    if not scope.can_read_content:
        raise LicenseExpired()
    stmt = select(Space).where(Space.is_archived.is_(False)).order_by(Space.sort_order, Space.name)
    if not scope.is_admin and scope.space_ids is not None:
        # v1.3: a self-built library belongs to its uploader, not to an activation
        # code's book list. Applying the whitelist alone would hide the book the
        # user just built (their code names the operator's books, not this one).
        # So the whitelist is widened by "or I own it" — and only for private
        # books, which are invisible to everyone else anyway.
        owned = Space.owner_id == scope.user_id
        if not scope.space_ids:
            stmt = stmt.where(owned & (Space.visibility == SpaceVisibility.PRIVATE))
        else:
            stmt = stmt.where(
                Space.id.in_(list(scope.space_ids))
                | (owned & (Space.visibility == SpaceVisibility.PRIVATE))
            )
    rows = (await session.execute(stmt)).scalars().all()
    if scope.is_admin:
        visible = list(rows)
    else:
        # Non-admins see public/licensed books, plus private books they own (v1.3).
        visible = [
            s
            for s in rows
            if s.visibility != SpaceVisibility.PRIVATE or s.owner_id == scope.user_id
        ]
    # v2.1.1（契约8）：本人 private 书稳定置最前——刚建好的自建库立刻可见，
    # 不必在站长的书堆里找。其余保持 SQL 的 sort_order,name 序（sort 稳定，
    # 两组内部相对顺序不变）。
    if scope.user_id is not None:
        visible.sort(
            key=lambda s: not (
                s.visibility == SpaceVisibility.PRIVATE and s.owner_id == scope.user_id
            )
        )
    return visible


async def list_nodes(
    session: AsyncSession,
    scope: ContentScope,
    *,
    space_id: uuid.UUID | None = None,
    parent_id: uuid.UUID | None = None,
    parent_is_root: bool = False,
) -> list[NodeOut]:
    """List visible nodes, optionally narrowed to one space/parent (B1).

    Folders come first, then documents, each ordered by ``sort_order`` -- the
    shape a file tree expects. Bodies are never loaded.

    Args:
        session: database session.
        scope: the resolved scope (drives the F2 filter).
        space_id: restrict to one space when given.
        parent_id: restrict to one folder's children when given.
        parent_is_root: when True, restrict to space roots (``parent_id IS
            NULL``); ignored if ``parent_id`` is set.

    Returns:
        list[NodeOut]: visible nodes, folders first.

    Raises:
        LicenseExpired: propagated from ``apply_node_scope`` when the licence
            gate failed (A6).
    """
    stmt: Select[tuple[Node]] = select(Node).options(*node_list_options())
    if space_id is not None:
        stmt = stmt.where(Node.space_id == space_id)
    if parent_id is not None:
        stmt = stmt.where(Node.parent_id == parent_id)
    elif parent_is_root:
        stmt = stmt.where(Node.parent_id.is_(None))
    stmt = apply_node_scope(stmt, scope)
    # Folders first, then by manual order, then path for stability.
    stmt = stmt.order_by(
        (Node.kind == NodeKind.FOLDER).desc(),
        Node.sort_order,
        Node.path,
    )

    rows = (await session.execute(stmt)).scalars().all()
    # Final Python-side gate for the ``users`` allow-list scope.
    rows = [n for n in rows if node_visible_to_user(n, scope)]
    starred = await _starred_ids(session, scope)
    return [_node_out(n, starred=(n.id in starred)) for n in rows]


async def get_node_detail(
    session: AsyncSession,
    scope: ContentScope,
    node_id: uuid.UUID,
) -> NodeDetail:
    """Load one document WITH its body (B2), scoped (F2).

    Args:
        session: database session.
        scope: the resolved scope.
        node_id: the document to read.

    Returns:
        NodeDetail: the full projection including ``body``.

    Raises:
        NotFound: when the node does not exist OR is invisible to this scope.
            Both cases return the same error so existence is not leaked.
        LicenseExpired: when the licence gate failed (A6).
    """
    stmt = (
        select(Node)
        .where(Node.id == node_id)
        .options(*node_detail_options())
    )
    stmt = apply_node_scope(stmt, scope)
    node = (await session.execute(stmt)).scalar_one_or_none()
    if node is None or not node_visible_to_user(node, scope):
        raise NotFound("文档不存在或无权访问", code=ErrorCode.NODE_NOT_FOUND)

    content = node.content
    starred = await _starred_ids(session, scope)
    base = _node_out(node, starred=(node.id in starred))
    # H3: the refused cross-space titles travel with the body so the renderer can
    # show them as plain text. Filtered to strings because the column is JSON and a
    # malformed entry must not break the document read -- the narrower
    # interpretation is always the safe one, matching how scope_from_context
    # handles a malformed space whitelist.
    refused: list[str] = []
    if content is not None and isinstance(content.cross_space_links, list):
        refused = [str(t) for t in content.cross_space_links if isinstance(t, str)]
    return NodeDetail(
        **base.model_dump(),
        body=content.body if content else "",
        body_sha256=content.body_sha256 if content else "",
        truncated=bool(content.truncated) if content else False,
        word_count=int(content.word_count) if content else 0,
        cross_space_links=refused,
    )


async def list_backlinks(
    session: AsyncSession,
    scope: ContentScope,
    node_id: uuid.UUID,
) -> list[BacklinkOut]:
    """Which visible documents reference ``node_id`` (B4).

    The backlink list is itself scoped: a reference from a document the user
    cannot see must not leak that document's title or path.

    Args:
        session: database session.
        scope: the resolved scope.
        node_id: the document being read.

    Returns:
        list[BacklinkOut]: referencing documents, newest first.

    Raises:
        LicenseExpired: when the licence gate failed (A6).
    """
    stmt = (
        select(Link, Node)
        .join(Node, Node.id == Link.src_id)
        .where(Link.dst_id == node_id)
        .options(*node_list_options())
    )
    # Scope applies to the SOURCE node (the referencing document): a link from
    # a document the user cannot see must not leak its title/path. Express it
    # as a scoped subquery of visible source ids.
    visible_src = apply_node_scope(select(Node.id), scope)
    stmt = stmt.where(Link.src_id.in_(visible_src)).order_by(Link.created_at.desc())

    rows = (await session.execute(stmt)).all()
    out: list[BacklinkOut] = []
    for link, node in rows:
        if not node_visible_to_user(node, scope):
            continue
        out.append(
            BacklinkOut(
                src_id=str(node.id),
                src_title=node.title,
                src_path=node.path,
                kind=link.kind.value,
            )
        )
    return out


async def list_node_tags(session: AsyncSession, node_id: uuid.UUID) -> list[str]:
    """Tags attached to one node (B5), for the properties panel.

    Args:
        session: database session.
        node_id: the document.

    Returns:
        list[str]: tag names, ordered.
    """
    stmt = select(NodeTag.tag_name).where(NodeTag.node_id == node_id).order_by(NodeTag.tag_name)
    return list((await session.execute(stmt)).scalars().all())


async def set_star(
    session: AsyncSession,
    scope: ContentScope,
    node_id: uuid.UUID,
    *,
    starred: bool,
) -> bool:
    """Pin or unpin a document for THIS user (B1).

    Per-viewer state: starring never mutates the shared Node row. The node
    must be visible to the user, so starring cannot be used to probe for the
    existence of hidden documents.

    Args:
        session: database session.
        scope: the resolved scope.
        node_id: the document.
        starred: True to pin, False to unpin.

    Returns:
        bool: the resulting starred state.

    Raises:
        NotFound: when the node is invisible to this scope.
    """
    if scope.user_id is None:
        raise NotFound("文档不存在或无权访问", code=ErrorCode.NODE_NOT_FOUND)
    # Visibility check via a scoped existence query.
    stmt = apply_node_scope(select(Node.id).where(Node.id == node_id), scope)
    visible = (await session.execute(stmt)).scalar_one_or_none()
    if visible is None:
        raise NotFound("文档不存在或无权访问", code=ErrorCode.NODE_NOT_FOUND)

    existing = await session.get(UserStar, {"user_id": scope.user_id, "node_id": node_id})
    if starred and existing is None:
        session.add(UserStar(user_id=scope.user_id, node_id=node_id))
    elif not starred and existing is not None:
        await session.delete(existing)
    await session.commit()
    return starred


async def spaces_to_out(
    session: AsyncSession, scope: ContentScope, spaces: list[Space]
) -> list[SpaceOut]:
    """Project Space rows to the wire shape, with a LIVE per-viewer entry count.

    ``node_count`` used to be read from the denormalised ``Space.node_count``
    column -- but nothing in the import pipeline ever wrote it (only the demo
    seed did), so every freshly imported book showed "0 个条目" on the home page.
    Rather than add a backfill job that can drift again, the count is computed
    here from the same visibility scope every other read uses: one grouped query
    for all listed spaces, folders excluded (they are structure, not entries),
    soft-deleted and unpublished rows excluded by ``apply_node_scope``. A reader
    therefore sees the number of entries THEY can read, and a draft-only book
    honestly shows 0 instead of leaking its size.

    Args:
        session: database session.
        scope: the resolved scope (drives the F2 filter on the count).
        spaces: spaces already filtered by :func:`list_visible_spaces`.

    Returns:
        list[SpaceOut]: the sidebar projection.
    """
    counts: dict[str, int] = {}
    if spaces:
        ids = [s.id for s in spaces]
        # Same two-step shape as _visible_ids: SQL does the scope heavy lifting,
        # the ``users`` allow-list gets the Python membership test. Reusing
        # apply_node_scope + _id_visible is what keeps this count from drifting
        # away from what the reader can actually open.
        # 1.2: documents only — pictures (ASSET) are part of a note, not entries
        # of their own; folders are structure. Same口径 as recount_space.
        stmt = select(Node.space_id, Node.visible_scope, Node.visible_user_ids).where(
            Node.space_id.in_(ids), Node.kind.in_((NodeKind.MD, NodeKind.BASE))
        )
        stmt = apply_node_scope(stmt, scope)
        for space_id, vis_scope, allow in (await session.execute(stmt)).all():
            if not _id_visible(vis_scope, allow, scope):
                continue
            key = str(uuid.UUID(str(space_id)))
            counts[key] = counts.get(key, 0) + 1
    return [
        SpaceOut(
            id=str(s.id),
            slug=s.slug,
            name=s.name,
            description=s.description,
            visibility=s.visibility.value,
            node_count=counts.get(str(s.id), 0),
            # V2.0.0 T3: per-viewer ownership, so the home page's manage mode
            # can offer deletion ONLY for the caller's own self-built books.
            is_owner=(
                scope.user_id is not None
                and s.owner_id is not None
                and s.owner_id == scope.user_id
            ),
        )
        for s in spaces
    ]


async def _visible_ids(
    session: AsyncSession,
    scope: ContentScope,
    *,
    space_id: uuid.UUID | None = None,
) -> list[uuid.UUID]:
    """Ids of every node the principal may read (B5/B6 shared step).

    SQL does the heavy lifting via :func:`apply_node_scope`; the ``users``
    allow-list still needs the Python membership test, so the candidate rows
    carry ``visible_scope`` / ``visible_user_ids`` only -- never bodies.

    Args:
        session: database session.
        scope: the resolved scope.
        space_id: restrict to one library when given (v2.0.6 book-scoped tag
            cloud). The F2 gate still applies inside that library.

    Returns:
        list[uuid.UUID]: visible node ids.

    Raises:
        LicenseExpired: when the licence gate failed (A6).
    """
    stmt = select(Node.id, Node.visible_scope, Node.visible_user_ids)
    if space_id is not None:
        stmt = stmt.where(Node.space_id == space_id)
    stmt = apply_node_scope(stmt, scope)
    rows = (await session.execute(stmt)).all()
    out: list[uuid.UUID] = []
    for node_id, vis_scope, allow in rows:
        if not _id_visible(vis_scope, allow, scope):
            continue
        out.append(uuid.UUID(str(node_id)))
    return out


def _id_visible(vis_scope: object, allow: object, scope: ContentScope) -> bool:
    """Membership test for the ``users`` allow-list without a Node instance.

    Args:
        vis_scope: the row's visible_scope value.
        allow: the row's visible_user_ids JSON value.
        scope: the resolved scope.

    Returns:
        bool: True when the principal may read the row.
    """
    if scope.is_admin:
        return True
    if str(getattr(vis_scope, "value", vis_scope)) != "users":
        return True
    if not isinstance(allow, list) or scope.user_id is None:
        return False
    return str(scope.user_id) in {str(x) for x in allow}


async def list_tags(
    session: AsyncSession,
    scope: ContentScope,
    *,
    space_id: uuid.UUID | None = None,
) -> list[TagOut]:
    """Tag cloud over the visible corpus only (B5).

    Counts are computed from the visible-id set, not from ``Tag.node_count``:
    the cached column counts every node in the vault, which would leak the
    size of hidden collections (F2).

    Args:
        session: database session.
        scope: the resolved scope.
        space_id: restrict the cloud to one library when given (v2.0.6 需求9
            book picker). Counts then agree with ``list_nodes_by_tag`` opened
            inside the same library.

    Returns:
        list[TagOut]: tags used by visible nodes, most-used first.

    Raises:
        LicenseExpired: when the licence gate failed (A6).
    """
    ids = await _visible_ids(session, scope, space_id=space_id)
    if not ids:
        return []
    stmt = (
        select(NodeTag.tag_name, func.count(NodeTag.node_id).label("cnt"))
        .where(NodeTag.node_id.in_(ids))
        .group_by(NodeTag.tag_name)
        .order_by(func.count(NodeTag.node_id).desc(), NodeTag.tag_name)
    )
    rows = (await session.execute(stmt)).all()
    meta_stmt = select(Tag).where(Tag.name.in_([r[0] for r in rows]))
    meta = {t.name: t for t in (await session.execute(meta_stmt)).scalars().all()}
    out: list[TagOut] = []
    for name, cnt in rows:
        tag = meta.get(name)
        out.append(
            TagOut(
                name=name,
                slug=tag.slug if tag else "",
                parent_name=tag.parent_name if tag else None,
                depth=tag.depth if tag else name.count("/"),
                node_count=int(cnt),
            )
        )
    return out


async def list_nodes_by_tag(
    session: AsyncSession,
    scope: ContentScope,
    *,
    tag_name: str,
    space_id: uuid.UUID | None = None,
) -> list[NodeOut]:
    """Documents carrying one tag, over the visible corpus only (B5).

    The visibility filter is the same one every other read goes through:
    ``apply_node_scope`` puts the F2 gate in the SQL, ``node_visible_to_user``
    applies the per-node allow-list afterwards, and ``_starred_ids`` is resolved
    once rather than per row. A tag therefore cannot be used to enumerate a
    hidden collection -- an id-traversal attempt returns nothing, exactly as a
    direct node read would.

    Tags are matched by EXACT name. ``数学`` does not also return notes tagged
    ``数学/分析``: the tag cloud lists both separately, so silently merging them
    would make the counts on the cloud disagree with the list behind it. That
    disagreement would be a correctness bug, not a nicety -- ``list_tags`` counts
    each distinct ``tag_name``.

    Folders are excluded. A tag on a folder is bookkeeping, and a folder is not
    something a reader can open as a document; returning one would produce a row
    that navigates nowhere.

    Args:
        session: database session.
        scope: the resolved scope (drives the F2 filter).
        tag_name: the exact tag to look up.
        space_id: restrict to one library when given, so a tag page opened inside
            a library lists only that library's notes.

    Returns:
        list[NodeOut]: visible, non-folder nodes carrying the tag, in reading
        order (folders-first ordering is irrelevant here since folders are
        excluded).

    Raises:
        LicenseExpired: when the licence gate failed (A6). Raised rather than
            returning an empty list, because an expired account must be told it
            is out of time instead of being shown "no notes under this tag".
    """
    if not scope.can_read_content:
        raise LicenseExpired()

    tag = tag_name.strip()
    if not tag:
        return []

    # Resolve the tagged node ids first, then intersect with the visible set in
    # SQL. Doing it in this order keeps the ``IN`` list bounded by how many nodes
    # actually carry the tag (tens) rather than by the size of the vault.
    tagged_stmt = select(NodeTag.node_id).where(NodeTag.tag_name == tag)
    tagged = {uuid.UUID(str(r)) for r in (await session.execute(tagged_stmt)).scalars().all()}
    if not tagged:
        return []

    stmt: Select[tuple[Node]] = (
        select(Node)
        .options(*node_list_options())
        .where(Node.id.in_(tagged), Node.kind != NodeKind.FOLDER)
    )
    if space_id is not None:
        stmt = stmt.where(Node.space_id == space_id)
    stmt = apply_node_scope(stmt, scope).order_by(Node.sort_order, Node.path)

    rows = (await session.execute(stmt)).scalars().all()
    rows = [n for n in rows if node_visible_to_user(n, scope)]
    starred = await _starred_ids(session, scope)
    return [_node_out(n, starred=(n.id in starred)) for n in rows]


async def list_starred_nodes(
    session: AsyncSession,
    scope: ContentScope,
) -> list[NodeOut]:
    """Every document the caller has starred, across ALL libraries (B1).

    Spans libraries on purpose. The sidebar's starred list is derived from the
    tree of whichever library is open, so a reader who pinned notes in three
    libraries sees only one library's worth there; a "收藏夹" entry point that
    behaved the same way would quietly under-report what they saved.

    Still scope-filtered, and this is the part that matters: a star is per-viewer
    state that outlives the visibility of what it points at. A note pinned while
    it was public, then moved into a collection the reader lost access to, must
    NOT appear here -- otherwise the star list becomes a way to enumerate titles
    the licence no longer covers. So the starred ids are used only as a candidate
    set, and every row still passes through ``apply_node_scope`` and
    ``node_visible_to_user`` exactly as a normal listing does.

    Ordered by when the star was added, newest first, using the
    ``ix_user_stars_user_created`` index rather than by document order: a
    collection is read as "what did I just save", not as a folder.

    Args:
        session: database session.
        scope: the resolved scope (drives the F2 filter).

    Returns:
        list[NodeOut]: visible starred documents, newest star first. Empty for an
        anonymous caller or one who has pinned nothing.

    Raises:
        LicenseExpired: when the licence gate failed (A6). Raised rather than
            returning an empty list, so an expired account is told it is out of
            time instead of being shown an empty collection.
    """
    if not scope.can_read_content:
        raise LicenseExpired()

    if scope.user_id is None:
        return []

    # Newest star first. The join carries ``created_at`` so the ORDER BY can use
    # it without a second query, and the index above covers exactly this shape.
    stmt = (
        select(Node)
        .options(*node_list_options())
        .join(UserStar, UserStar.node_id == Node.id)
        .where(UserStar.user_id == scope.user_id, Node.kind != NodeKind.FOLDER)
        .order_by(UserStar.created_at.desc(), Node.path)
    )
    stmt = apply_node_scope(stmt, scope)

    rows = (await session.execute(stmt)).scalars().all()
    rows = [n for n in rows if node_visible_to_user(n, scope)]
    # Every row here is starred by construction, so the flag is constant; passing
    # the real set keeps this honest if the join is ever loosened.
    starred = await _starred_ids(session, scope)
    return [_node_out(n, starred=(n.id in starred)) for n in rows]


def _snippet(body: str, query: str, *, width: int = 120) -> str:
    """Build an escaped excerpt with the first match wrapped in ``<mark>``.

    Server-side highlighting instead of ``ts_headline``: the stored vector
    holds bigram lexemes, so PostgreSQL cannot map them back onto continuous
    Chinese text (proven by probe). The output is HTML-escaped FIRST and only
    then marked, so body content can never inject markup; the client still
    runs DOMPurify (B9).

    Args:
        body: the document body.
        query: the raw user query.
        width: characters of context on each side of the match.

    Returns:
        str: safe HTML fragment, possibly without a ``<mark>`` when the
        match was bigram-only (e.g. the query hit the title alone).
    """
    needle = query.strip()
    idx = body.find(needle) if needle else -1
    if idx < 0:
        return html.escape(body[: width * 2].strip())
    start = max(0, idx - width)
    end = min(len(body), idx + len(needle) + width)
    return (
        ("…" if start > 0 else "")
        + html.escape(body[start:idx])
        + "<mark>"
        + html.escape(needle)
        + "</mark>"
        + html.escape(body[idx + len(needle) : end])
        + ("…" if end < len(body) else "")
    )


async def search_nodes(
    session: AsyncSession,
    scope: ContentScope,
    query: str,
    *,
    page: int = 1,
    size: int = 20,
    match_any: bool = False,
    tsquery_expr: str | None = None,
) -> SearchOut:
    """Chinese-aware full-text search over visible nodes (B9).

    The query string goes through the SAME ``kb_bigram_tokenize`` function as
    the stored vector; a naive ``websearch_to_tsquery`` produces one long
    lexeme that can never intersect the bigram vector (proven by probe).

    Two queries per page, deliberately: the ranked id pass touches no bodies,
    then only the page's rows fetch ``body`` for snippet building. Searching a
    5 000-node vault therefore never materialises 5 000 bodies (G3).

    Args:
        session: database session.
        scope: the resolved scope (F2).
        query: raw user input, already non-empty.
        page: 1-based page.
        size: page size, clamped by the caller.
        tsquery_expr: v1.6 需求12 二次检索传入的词内 OR 表达式（操作数已按
            同一分词口径生成）。不传时走默认 match_any/AND 路径，B9 不变。
        match_any: OR the bigrams instead of AND-ing them. **Only the RAG path
            sets this**; the reader-facing search keeps AND semantics.

            Why it exists: ``kb_bigram_tokenize`` emits overlapping pairs, so a
            natural-language question produces grams that straddle word
            boundaries and can never appear in prose. Measured on the demo
            vault: 「什么是罗尔定理」 yields 13 grams including ``是罗``, and AND
            returns **0** rows even though the book has a whole chapter on the
            theorem. AND is right for a search box (the user typed those words
            deliberately) and wrong for a question (most grams are grammatical
            filler). OR + a relevance floor in the caller keeps C4 intact: the
            floor can only *remove* hits, so an empty result still refuses.

    Returns:
        SearchOut: hits with snippets, total, and paging echoed back.

    Raises:
        LicenseExpired: when the licence gate failed (A6).
    """
    started = datetime.now(tz=None)
    tokens = func.kb_bigram_tokenize(query)
    if tsquery_expr is not None:
        # v1.6 需求12：RAG 二次检索传入「词内 OR」表达式（操作数已由调用方
        # 按同一分词口径生成并去重）。B9 默认路径不传此参，行为不变。
        tsquery = func.to_tsquery("simple", tsquery_expr)
    elif match_any:
        # to_tsquery with ' | ' between grams. The tokeniser emits runs of
        # spaces (it pads non-CJK segments), so a naive replace(' ', ' | ')
        # produces empty operands -- ``极 | 极限 | 限 |  | epsilon`` -- and
        # PostgreSQL rejects the whole query with a syntax error. Collapse each
        # whitespace RUN into one separator, and trim the ends first so there is
        # no leading/trailing operand either.
        #
        # Done in SQL so tokenisation stays in exactly one place (the same
        # function the stored vector uses) rather than being reimplemented here.
        tsquery = func.to_tsquery(
            "simple",
            func.regexp_replace(func.btrim(tokens), r"\s+", " | ", "g"),
        )
    else:
        tsquery = func.websearch_to_tsquery("simple", tokens)
    rank = func.ts_rank(NodeContent.search_vector, tsquery)

    id_stmt = (
        select(Node.id, rank.label("score"))
        .join(NodeContent, NodeContent.node_id == Node.id)
        .where(NodeContent.search_vector.op("@@")(tsquery))
    )
    id_stmt = apply_node_scope(id_stmt, scope)
    id_stmt = id_stmt.order_by(rank.desc(), Node.path).limit(500)
    ranked = (await session.execute(id_stmt)).all()

    # ``users`` allow-list rows need the Python membership test; reload just
    # those two columns for the candidates that survived SQL scoping.
    if ranked and not scope.is_admin:
        cand = [uuid.UUID(str(r[0])) for r in ranked]
        probe = select(Node.id, Node.visible_scope, Node.visible_user_ids).where(
            Node.id.in_(cand)
        )
        vis = {
            uuid.UUID(str(row[0])): (row[1], row[2])
            for row in (await session.execute(probe)).all()
        }
        ranked = [
            r for r in ranked if _id_visible(*vis.get(uuid.UUID(str(r[0])), (None, None)), scope)
        ]

    total = len(ranked)
    lo = (page - 1) * size
    page_rows = ranked[lo : lo + size]
    if not page_rows:
        return SearchOut(items=[], total=total, page=page, size=size, took_ms=_ms(started))

    ids = [uuid.UUID(str(r[0])) for r in page_rows]
    scores = {str(uuid.UUID(str(r[0]))): float(r[1] or 0.0) for r in page_rows}
    body_stmt = select(Node, NodeContent.body).join(
        NodeContent, NodeContent.node_id == Node.id
    ).where(Node.id.in_(ids))
    bodies = {str(n.id): (n, b) for n, b in (await session.execute(body_stmt)).all()}
    tag_stmt = select(NodeTag.node_id, NodeTag.tag_name).where(NodeTag.node_id.in_(ids))
    tags: dict[str, list[str]] = {}
    for node_id, tag_name in (await session.execute(tag_stmt)).all():
        tags.setdefault(str(uuid.UUID(str(node_id))), []).append(tag_name)

    items: list[SearchHit] = []
    for raw_id, _score in page_rows:
        key = str(uuid.UUID(str(raw_id)))
        pair = bodies.get(key)
        if pair is None:
            continue
        node, body = pair
        items.append(
            SearchHit(
                id=key,
                title=node.title,
                path=node.path,
                kind=node.kind.value,
                snippet=_snippet(body or "", query),
                score=round(scores.get(key, 0.0), 6),
                tags=sorted(tags.get(key, [])),
            )
        )
    return SearchOut(items=items, total=total, page=page, size=size, took_ms=_ms(started))


def _ms(started: datetime) -> int:
    """Milliseconds since ``started``.

    Args:
        started: naive local timestamp taken at query start.

    Returns:
        int: elapsed milliseconds, at least 0.
    """
    return max(0, int((datetime.now(tz=None) - started).total_seconds() * 1000))


async def build_graph(
    session: AsyncSession,
    scope: ContentScope,
    *,
    limit: int = 300,
) -> GraphOut:
    """Whole-vault link graph over visible nodes only (B6).

    Bounded on purpose: vertices are the ``limit`` most-linked visible nodes,
    and an edge is emitted only when BOTH endpoints are visible, so the graph
    can neither balloon nor leak a hidden title through a dangling edge.

    Args:
        session: database session.
        scope: the resolved scope.
        limit: maximum vertex count.

    Returns:
        GraphOut: degree-sized vertices and the edges between them.

    Raises:
        LicenseExpired: when the licence gate failed (A6).
    """
    ids = await _visible_ids(session, scope)
    if not ids:
        return GraphOut()
    # 1.2: vertices are documents (md/base). Folders are structure and pictures
    # (ASSET) are parts of a note — neither is a knowledge vertex.
    node_stmt = (
        select(Node)
        .where(Node.id.in_(ids), Node.kind.in_((NodeKind.MD, NodeKind.BASE)))
        .order_by(Node.backlink_count.desc(), Node.path)
        .limit(limit)
        .options(*node_list_options())
    )
    nodes = list((await session.execute(node_stmt)).scalars().all())
    keep = {n.id for n in nodes}

    link_stmt = select(Link.src_id, Link.dst_id).where(
        Link.src_id.in_(keep), Link.dst_id.is_not(None)
    )
    edges: list[GraphEdge] = []
    for src, dst in (await session.execute(link_stmt)).all():
        dst_id = uuid.UUID(str(dst))
        if dst_id not in keep:
            continue
        edges.append(GraphEdge(source=str(src), target=str(dst_id)))

    # 1.1: no tag backfill here. Tags are document metadata, not graph vertices;
    # the previous per-vertex ``tags`` list was unused by the renderer and only
    # invited tag-as-node confusion. The tag cloud (list_tags) owns tag listing.
    return GraphOut(
        nodes=[
            GraphNode(
                id=str(n.id),
                title=n.title,
                kind=n.kind.value,
                degree=n.backlink_count,
            )
            for n in nodes
        ],
        edges=edges,
    )
