"""Version history: save, diff and rollback document revisions (E5).

Every time a document body is overwritten the previous version is saved to
``node_versions`` before the new content lands.  The table is capped at
the most recent 10 rows per node; pruning happens here on write rather
than in a background task so the cap is always honoured and the admin
never sees stale versions.

Diff format is **unified diff** via :mod:`difflib`, which is what every
developer expects and what the frontend renders without a library.  The
diff is computed on read, not on write, because storing it would double
the storage cost for a value that is rarely accessed.

Rollback replaces the current body with a historical version and records
the action in the audit log.  The rolled-back-to version is itself saved
as a new version first, so rollback is always reversible.
"""

from __future__ import annotations

import difflib
import uuid
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ErrorCode, NotFound
from app.models.node import NodeContent, NodeVersion

__all__ = [
    "MAX_VERSIONS",
    "compute_diff",
    "get_version",
    "list_versions",
    "rollback_to_version",
    "save_version",
]

#: Maximum number of historical versions retained per node (J5 / I10).
#:
#: Lowered from 10 to 3 by J5's 40GB disk budget. A textbook node body can be
#: 200KB; ten versions of every node in a two-book vault is tens of megabytes of
#: history nobody reads, and J10 reserves only 3GB for the whole PG data dir.
#: Three versions still cover the realistic "undo my last two edits" need.
#:
#: Pruning happens on WRITE (see ``save_version``), so existing nodes converge
#: to three as soon as they are next replaced -- no backfill job required.
MAX_VERSIONS: int = 3


async def save_version(
    session: AsyncSession,
    *,
    node_id: uuid.UUID,
    body: str,
    sha256: str,
    created_by: uuid.UUID | None = None,
    change_note: str | None = None,
    keep: int = MAX_VERSIONS,
) -> NodeVersion:
    """Save the current body as a new version before overwriting.

    Also prunes versions beyond ``keep``.

    Args:
        session: database session.
        node_id: owning node.
        body: the body text to archive.
        sha256: digest of *body*.
        created_by: admin who triggered the save.
        change_note: optional reason.
        keep: how many versions this node retains.

    Returns:
        NodeVersion: the newly created version row.
    """
    # Determine the next version number.
    max_no = (
        await session.execute(
            select(func.coalesce(func.max(NodeVersion.version_no), 0)).where(
                NodeVersion.node_id == node_id
            )
        )
    ).scalar_one()

    version = NodeVersion(
        id=uuid.uuid4(),
        node_id=node_id,
        body=body,
        sha256=sha256,
        version_no=max_no + 1,
        created_by=created_by,
        change_note=change_note,
    )
    session.add(version)
    await session.flush()

    # Prune old versions beyond the cap.
    keep_ids = (
        await session.execute(
            select(NodeVersion.id)
            .where(NodeVersion.node_id == node_id)
            .order_by(NodeVersion.version_no.desc())
            .limit(keep)
        )
    ).scalars().all()

    if keep_ids:
        await session.execute(
            delete(NodeVersion).where(
                NodeVersion.node_id == node_id,
                NodeVersion.id.notin_(keep_ids),
            )
        )
        await session.flush()

    return version


async def list_versions(
    session: AsyncSession,
    *,
    node_id: uuid.UUID,
) -> list[dict[str, Any]]:
    """List all retained versions for a node, newest first.

    Args:
        session: database session.
        node_id: owning node.

    Returns:
        list[dict[str, Any]]: version summaries (no body, just metadata).
    """
    stmt = (
        select(NodeVersion)
        .where(NodeVersion.node_id == node_id)
        .order_by(NodeVersion.version_no.desc())
    )
    rows = (await session.execute(stmt)).scalars().all()
    return [
        {
            "id": str(v.id),
            "version_no": v.version_no,
            "sha256": v.sha256,
            "created_at": v.created_at.isoformat(),
            "created_by": str(v.created_by) if v.created_by else None,
            "change_note": v.change_note,
        }
        for v in rows
    ]


async def get_version(
    session: AsyncSession,
    *,
    version_id: uuid.UUID,
    node_id: uuid.UUID,
) -> NodeVersion:
    """Fetch a specific version row.

    Args:
        session: database session.
        version_id: the version's primary key.
        node_id: owning node (checked to prevent cross-node access).

    Returns:
        NodeVersion: the version row.

    Raises:
        NotFound: when the version does not exist or belongs to another node.
    """
    stmt = select(NodeVersion).where(
        NodeVersion.id == version_id,
        NodeVersion.node_id == node_id,
    )
    version = (await session.execute(stmt)).scalar_one_or_none()
    if version is None:
        raise NotFound("版本不存在", code=ErrorCode.NOT_FOUND)
    return version


def compute_diff(old_body: str, new_body: str) -> str:
    """Compute a unified diff between two body texts.

    Args:
        old_body: the earlier version.
        new_body: the later version.

    Returns:
        str: unified diff string, empty when the bodies are identical.
    """
    old_lines = old_body.splitlines(keepends=True)
    new_lines = new_body.splitlines(keepends=True)
    diff = difflib.unified_diff(
        old_lines,
        new_lines,
        fromfile="old",
        tofile="new",
        lineterm="",
    )
    return "".join(diff)


async def rollback_to_version(
    session: AsyncSession,
    *,
    node_id: uuid.UUID,
    version_id: uuid.UUID,
    actor_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Restore a node's body to a historical version.

    The current body is saved as a new version first (so rollback is
    reversible), then the target version's body replaces the current
    content.

    Args:
        session: database session.
        node_id: owning node.
        version_id: the version to restore.
        actor_id: admin performing the rollback.

    Returns:
        dict[str, Any]: ``{old_sha, new_sha, version_no}`` summary.

    Raises:
        NotFound: when the node or version does not exist.
    """
    # Fetch the target version.
    target = await get_version(session, version_id=version_id, node_id=node_id)

    # Fetch current content.
    content_stmt = select(NodeContent).where(NodeContent.node_id == node_id)
    content = (await session.execute(content_stmt)).scalar_one_or_none()
    if content is None:
        raise NotFound("节点内容不存在", code=ErrorCode.NODE_NOT_FOUND)

    old_sha = content.body_sha256

    # Save current body as a version before overwriting.
    await save_version(
        session,
        node_id=node_id,
        body=content.body,
        sha256=content.body_sha256,
        created_by=actor_id,
        change_note=f"回滚前自动保存（回滚至 v{target.version_no}）",
    )

    # Replace current content.
    content.body = target.body
    content.body_sha256 = target.sha256
    await session.flush()

    return {
        "old_sha": old_sha,
        "new_sha": target.sha256,
        "version_no": target.version_no,
    }
