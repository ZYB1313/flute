"""Admin node management endpoints (E4 / E-admin).

Operations that administrators need but regular users must not have:

* **List all nodes** -- bypasses publication status filters so admins can
  see drafts and hidden content. Still passes through scope for space
  visibility (admins have an ``is_admin`` branch in scope).
* **Update publication state** -- change ``published_status``,
  ``visible_scope``, or schedule publication via ``publish_at``.
* **Delete a node** -- cascade-deletes children, content, versions, links.
* **Move a node** -- change ``parent_id`` to relocate within the tree.

All routes require ``CurrentAdmin``. Node visibility queries use
:func:`app.services.scope.apply_node_scope` even for admins, because the
admin's ``is_admin`` flag in the scope already handles the bypass correctly.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from sqlalchemy import select, update

from app.api.deps import CurrentAdmin
from app.core.deps import (
    DbSession,
    request_ip,
)
from app.core.deps import (
    enum_value as _enum_value,
)
from app.core.deps import (
    parse_datetime_param as _parse_datetime,
)
from app.core.deps import (
    parse_enum_param as _parse_enum,
)
from app.core.deps import (
    parse_uuid_param as _parse_uuid,
)
from app.core.errors import NotFound
from app.models.enums import AuditAction, PublishStatus, VisibleScope
from app.models.node import Node
from app.schemas.common import ok
from app.services.audit import write_audit
from app.services.node_lifecycle import (
    recount_space,
    restore_subtree,
    soft_delete_subtree,
)

__all__ = ["router"]

router = APIRouter(tags=["admin-nodes"])

# The parsing and serialisation helpers are imported from app.core.deps above,
# under local aliases so the call sites read the same as they did when these
# functions lived in this file. They are shared rather than duplicated per router
# for a concrete reason: each admin router used to parse its raw parameters by
# hand, and the ones that did not got a ValueError escaping to the last-resort
# handler -- a 500 for what is a malformed URL. One implementation is one place
# for that class of bug to be fixed.


@router.get("/nodes")
async def list_nodes(
    session: DbSession,
    current: CurrentAdmin,
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
    space_id: str | None = Query(default=None),
) -> dict[str, Any]:
    """List all nodes visible to the admin.

    Admins see all publication states but still respect space scope.

    Args:
        session: request-scoped database session.
        current: authenticated admin principal.
        page: 1-based page number.
        size: rows per page.
        space_id: optional space filter.

    Returns:
        dict[str, Any]: paginated node list.

    Raises:
        BadRequest: ``space_id`` was given but is not a UUID. Parsed once here
        rather than at each use, so the filter and the count cannot disagree and
        a malformed id cannot reach the database layer.
    """
    space_uuid = _parse_uuid(space_id, what="space_id") if space_id is not None else None

    # I13: the admin file tree DOES show soft-deleted rows (greyed out, with a
    # restore button), so this query must not inherit the reader-side
    # ``deleted_at IS NULL`` filter. ``apply_node_scope`` now adds that term for
    # every principal, so the tree builds its own predicates instead: the space
    # filter plus the publication-agnostic admin view, minus the deletion gate.
    #
    # This is the ONE place that intentionally bypasses the deletion filter.
    # Search, graph, tag counts and AI retrieval all keep it.
    def _tree_scope(statement: Any) -> Any:
        if space_uuid is not None:
            return statement.where(Node.space_id == space_uuid)
        return statement

    stmt = _tree_scope(select(Node).order_by(Node.updated_at.desc()))

    # Count total.
    from sqlalchemy import func

    count_stmt = _tree_scope(select(func.count()).select_from(Node))
    count_result = await session.execute(count_stmt)
    total = count_result.scalar() or 0

    # Paginate.
    offset = (page - 1) * size
    data_stmt = stmt.offset(offset).limit(size)
    result = await session.execute(data_stmt)
    nodes = result.scalars().all()

    items = [
        {
            "id": str(n.id),
            "title": n.title,
            "path": n.path,
            "kind": n.kind.value if hasattr(n.kind, "value") else str(n.kind),
            "published_status": (
                n.published_status.value
                if hasattr(n.published_status, "value")
                else str(n.published_status)
            ),
            "visible_scope": (
                n.visible_scope.value
                if hasattr(n.visible_scope, "value")
                else str(n.visible_scope)
            ),
            "updated_at": n.updated_at.isoformat() if n.updated_at else None,
            # I13: the tree greys these out and offers "restore".
            "deleted_at": n.deleted_at.isoformat() if n.deleted_at else None,
            "space_id": str(n.space_id) if n.space_id else None,
            "parent_id": str(n.parent_id) if n.parent_id else None,
        }
        for n in nodes
    ]

    pages = max(1, -(-total // size)) if size > 0 else 1
    return ok({
        "items": items,
        "meta": {"page": page, "size": size, "total": total, "pages": pages},
    })


@router.patch("/nodes/{node_id}")
async def update_node(
    node_id: str,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
    published_status: str | None = None,
    visible_scope: str | None = None,
    visible_batch: str | None = None,
    publish_at: str | None = None,
) -> dict[str, Any]:
    """Update a node's publication state or visibility.

    Args:
        node_id: UUID of the node to update.
        request: the incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin principal.
        published_status: new publication state.
        visible_scope: new visibility scope.
        visible_batch: batch restriction (when scope is ``batch``).
        publish_at: scheduled publication time (ISO-8601).

    Returns:
        dict[str, Any]: updated node summary.

    Raises:
        BadRequest: the id, an enum value or the timestamp is malformed.
        NotFound: when the node does not exist.
    """
    nid = _parse_uuid(node_id, what="node_id")

    # Parse BEFORE touching the database. Resolving the enums first means a
    # malformed value is a clean 400 rather than a 500, and it also avoids doing
    # a lookup and building an update for a request that cannot possibly succeed.
    new_status = (
        _parse_enum(published_status, PublishStatus, what="published_status")
        if published_status is not None
        else None
    )
    new_scope = (
        _parse_enum(visible_scope, VisibleScope, what="visible_scope")
        if visible_scope is not None
        else None
    )
    new_publish_at = (
        _parse_datetime(publish_at, what="publish_at") if publish_at is not None else None
    )

    stmt = select(Node).where(Node.id == nid)
    result = await session.execute(stmt)
    node = result.scalar_one_or_none()
    if node is None:
        raise NotFound("节点不存在")

    # Capture the OLD values before the update. `update()` is a Core statement:
    # it does not refresh the ORM instance in the identity map, so `node.*`
    # keeps the pre-update values either way -- but reading them here, before
    # the write, makes the audit's old/new pair unambiguous rather than
    # dependent on SQLAlchemy's refresh semantics.
    old_status = node.published_status
    old_scope = node.visible_scope
    old_batch = node.visible_batch

    values: dict[str, Any] = {}
    if new_status is not None:
        values["published_status"] = new_status
    if new_scope is not None:
        values["visible_scope"] = new_scope
    if visible_batch is not None:
        values["visible_batch"] = visible_batch
    if new_publish_at is not None:
        values["publish_at"] = new_publish_at

    if values:
        upd = update(Node).where(Node.id == nid).values(**values)
        await session.execute(upd)
        await session.flush()

        # NODE_PUBLISH when the change is about publication state, NODE_UPDATE
        # otherwise. An operator asking "what got published today" needs one
        # filter that answers it; folding visibility-only edits into the same
        # verb would bury that question in unrelated rows.
        action = (
            AuditAction.NODE_PUBLISH if new_status is not None else AuditAction.NODE_UPDATE
        )
        await write_audit(
            session,
            action=action,
            actor_user_id=current.user.id,
            target_type="node",
            target_id=str(nid),
            ip=request_ip(request),
            # Only the fields that changed, as old/new pairs. Publishing a
            # document and widening its visibility are the two ways an admin can
            # expose content to readers who could not see it before, so both
            # transitions are the substance of the record. The title is included
            # because a bare UUID in an audit list is unreadable, and titles are
            # not secret to an admin.
            detail={
                "title": node.title,
                "changed": {
                    field: {"old": _enum_value(old), "new": _enum_value(new)}
                    for field, old, new in (
                        ("published_status", old_status, new_status),
                        ("visible_scope", old_scope, new_scope),
                        ("visible_batch", old_batch, visible_batch),
                        ("publish_at", None, new_publish_at),
                    )
                    if new is not None
                },
            },
        )

    return ok({
        "id": str(node.id),
        "title": node.title,
        "published_status": _enum_value(
            new_status if new_status is not None else node.published_status
        ),
        "visible_scope": _enum_value(
            new_scope if new_scope is not None else node.visible_scope
        ),
    })


@router.delete("/nodes/{node_id}")
async def delete_node(
    node_id: str,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Soft-delete a node and its subtree (I13).

    Sets ``deleted_at`` instead of removing rows. Three reasons, all load-bearing:

    * readers' highlights reference this node with ``ON DELETE CASCADE`` -- a
      physical delete would silently destroy every annotation on the document;
    * I13 requires the file tree to keep showing it greyed out with a "restore"
      button, which needs the row to exist;
    * I2's anchor recovery needs the body to still be there when the document
      comes back.

    The node disappears from search, graph, tag counts and AI retrieval because
    ``scope._visibility_clauses`` now filters ``deleted_at IS NULL`` for every
    principal, admins included.

    Args:
        node_id: UUID of the node to delete.
        request: the incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin principal.

    Returns:
        dict[str, Any]: confirmation plus the recomputed counts for that book.

    Raises:
        BadRequest: the id is not a UUID.
        NotFound: when the node does not exist.
    """
    nid = _parse_uuid(node_id, what="node_id")
    stmt = select(Node).where(Node.id == nid)
    result = await session.execute(stmt)
    node = result.scalar_one_or_none()
    if node is None:
        raise NotFound("节点不存在")

    deleted_detail = {
        "title": node.title,
        "path": node.path,
        "kind": _enum_value(node.kind),
        "published_status": _enum_value(node.published_status),
        "space_id": str(node.space_id) if node.space_id else None,
    }
    space_id = node.space_id

    await soft_delete_subtree(session, node_id=nid)
    counts = await recount_space(session, space_id=space_id)

    await write_audit(
        session,
        action=AuditAction.NODE_SOFT_DELETE,
        actor_user_id=current.user.id,
        target_type="node",
        target_id=str(nid),
        ip=request_ip(request),
        detail=deleted_detail,
    )
    await session.commit()

    return ok({"deleted": node_id, "soft": True, **counts})


@router.post("/nodes/{node_id}/restore")
async def restore_node(
    node_id: str,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Restore a soft-deleted node and its subtree (I13).

    Clears ``deleted_at`` and recomputes the book's tag counts and backlink
    counts, so the document reappears in search, graph and tag lists without a
    separate manual reindex step.

    Args:
        node_id: UUID of the node to restore.
        request: the incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin principal.

    Returns:
        dict[str, Any]: confirmation plus the recomputed counts.

    Raises:
        BadRequest: the id is not a UUID.
        NotFound: when the node does not exist.
    """
    nid = _parse_uuid(node_id, what="node_id")
    node = (await session.execute(select(Node).where(Node.id == nid))).scalar_one_or_none()
    if node is None:
        raise NotFound("节点不存在")

    space_id = node.space_id
    restored = await restore_subtree(session, node_id=nid)
    counts = await recount_space(session, space_id=space_id)

    await write_audit(
        session,
        action=AuditAction.NODE_RESTORE,
        actor_user_id=current.user.id,
        target_type="node",
        target_id=str(nid),
        ip=request_ip(request),
        detail={"path": node.path, "restored": restored},
    )
    await session.commit()

    return ok({"restored": node_id, "nodes": restored, **counts})


@router.post("/nodes/{node_id}/move")
async def move_node(
    node_id: str,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
    parent_id: str | None = None,
) -> dict[str, Any]:
    """Move a node to a different parent folder.

    Args:
        node_id: UUID of the node to move.
        request: the incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin principal.
        parent_id: UUID of the new parent folder, or ``None`` for root.

    Returns:
        dict[str, Any]: updated node summary.

    Raises:
        BadRequest: either id is not a UUID.
        NotFound: when the node does not exist.
    """
    nid = _parse_uuid(node_id, what="node_id")
    new_parent = _parse_uuid(parent_id, what="parent_id") if parent_id else None

    stmt = select(Node).where(Node.id == nid)
    result = await session.execute(stmt)
    node = result.scalar_one_or_none()
    if node is None:
        raise NotFound("节点不存在")

    old_parent = node.parent_id
    upd = update(Node).where(Node.id == nid).values(parent_id=new_parent)
    await session.execute(upd)
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.NODE_UPDATE,
        actor_user_id=current.user.id,
        target_type="node",
        target_id=str(nid),
        ip=request_ip(request),
        # Recorded under NODE_UPDATE with an explicit "move" marker rather than
        # its own verb: a move is an update to one column, and the audit
        # vocabulary is a CHECK constraint that costs a migration to widen (see
        # 0007). The detail field carries what an operator needs to tell a move
        # apart from a visibility edit.
        detail={
            "title": node.title,
            "change": "move",
            "old_parent_id": str(old_parent) if old_parent else None,
            "new_parent_id": str(new_parent) if new_parent else None,
        },
    )

    return ok({"id": node_id, "parent_id": parent_id})
