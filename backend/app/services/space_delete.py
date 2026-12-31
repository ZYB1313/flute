"""Owner-side whole-library purge (V2.0.0 T3).

The admin console already deletes books (``app.api.v1.admin.spaces``); this
module gives the SAME dependency-ordered hard delete to a reader who owns a
self-built library. The order is copied deliberately rather than relying on
``session.delete`` cascades: the ORM would null out loaded children's foreign
keys (``nodes.space_id`` is NOT NULL and would violate), and an explicit
sequence is auditable and matches the database CASCADE semantics.

``parse_jobs.space_id`` is SET NULL, not deleted: the parse job is the user's
billing/audit record and must survive the book it produced.

v4.7.0: students' data is NOT deleted any more. Before the wipe,
:func:`app.services.space_rebind.snapshot_and_detach` unbinds highlights,
learning entries, feynman sessions, solve attempts / error items (and the
problems they point at) and keeps a fingerprint of the book, so a later library
with similar content can take them over. Links FROM other libraries (e.g. a
reader's notes) INTO this book are left to the FK's ``SET NULL`` and become
dangling links instead of being deleted.

The caller owns the transaction boundary and the ownership check; this module
only performs the wipe and appends the audit row on the same session.
"""

from __future__ import annotations

import uuid

from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy import update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.activation import ActivationCode
from app.models.enums import AuditAction
from app.models.highlight import Highlight
from app.models.learning import LearningEntry
from app.models.link import Link
from app.models.node import Frontmatter, Node, NodeContent, NodeVersion
from app.models.property_index import PropertyIndex, PropertyValue
from app.models.self_build import ParseJob
from app.models.share import ShareLink
from app.models.space import Space
from app.models.tag import NodeTag
from app.models.upload import UploadBatch
from app.models.user import UserStar
from app.models.user_activation import UserActivation
from app.models.view import View
from app.services.audit import write_audit
from app.services.space_rebind import snapshot_and_detach

__all__ = ["purge_space"]


async def purge_space(
    session: AsyncSession,
    space: Space,
    *,
    actor_user_id: uuid.UUID,
    ip: str | None = None,
    via: str = "owner-manage",
) -> dict[str, int]:
    """Hard-delete one library and every row that hangs off it.

    Args:
        session: the caller's session; the wipe joins its transaction.
        space: the loaded Space row to remove.
        actor_user_id: who is deleting (audit actor).
        ip: client address for the audit row, when known.
        via: audit hint for which entry deleted it.

    Returns:
        dict[str, int]: ``{"kept_rows": 1 or 0}`` -- whether students' data
        was kept as a snapshot. The space row is deleted and flushed; the
        caller commits.
    """
    sid = space.id
    slug, name = space.slug, space.name
    snapshot = await snapshot_and_detach(session, space, actor_user_id=actor_user_id)

    # Node children first, then nodes, then book-level tables -- the same
    # order the admin delete uses, so both paths leave identical remnants.
    node_ids = select(Node.id).where(Node.space_id == sid)
    space_models: tuple[type[PropertyValue] | type[PropertyIndex], ...] = (
        PropertyValue,
        PropertyIndex,
    )
    for space_model in space_models:
        await session.execute(sa_delete(space_model).where(space_model.space_id == sid))
    node_models: tuple[
        type[NodeTag]
        | type[Frontmatter]
        | type[NodeVersion]
        | type[NodeContent]
        | type[Highlight]
        | type[UserStar],
        ...,
    ] = (NodeTag, Frontmatter, NodeVersion, NodeContent, Highlight, UserStar)
    for node_model in node_models:
        await session.execute(sa_delete(node_model).where(node_model.node_id.in_(node_ids)))
    # Only this book's own outbound links; inbound ones from other books dangle.
    await session.execute(sa_delete(Link).where(Link.src_id.in_(node_ids)))
    await session.execute(sa_delete(ShareLink).where(ShareLink.node_id.in_(node_ids)))
    await session.execute(sa_delete(Node).where(Node.space_id == sid))
    book_models: tuple[
        type[LearningEntry]
        | type[UploadBatch]
        | type[View]
        | type[UserActivation]
        | type[ActivationCode],
        ...,
    ] = (LearningEntry, UploadBatch, View, UserActivation, ActivationCode)
    for book_model in book_models:
        await session.execute(sa_delete(book_model).where(book_model.space_id == sid))
    # Parse jobs keep their audit/billing trail: space_id goes NULL.
    await session.execute(sa_update(ParseJob).where(ParseJob.space_id == sid).values(space_id=None))
    await session.delete(space)
    await session.flush()
    await write_audit(
        session,
        action=AuditAction.SPACE_DELETE,
        actor_user_id=actor_user_id,
        target_type="space",
        target_id=str(sid),
        ip=ip,
        detail={
            "slug": slug,
            "name": name,
            "via": via,
            "kept_student_data": snapshot is not None,
        },
    )
    return {"kept_rows": 1 if snapshot is not None else 0}
