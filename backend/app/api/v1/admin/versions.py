"""Admin version-history routes: list, diff and rollback (E5).

All routes sit behind ``CurrentAdmin``.  Version data is read-only except
for rollback, which replaces the current body with a historical version.

Rollback is itself versioned: the current body is saved as a new version
before the replacement, so every rollback is reversible.  The audit log
records the actor and the target version number.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter
from sqlalchemy import select

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession
from app.core.errors import ErrorCode, NotFound
from app.models.enums import AuditAction
from app.models.node import NodeContent
from app.schemas.common import ok
from app.schemas.import_schema import DiffOut, VersionOut
from app.services import version_service
from app.services.audit import write_audit

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.admin.versions")

router = APIRouter(prefix="/versions", tags=["admin-versions"])


@router.get("/{node_id}", summary="版本列表")
async def list_versions(
    node_id: str,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """List all retained versions for a node.

    Args:
        node_id: node UUID.
        session: database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``ok`` envelope with version summaries.
    """
    try:
        nid = uuid.UUID(node_id)
    except ValueError:
        raise NotFound(
            "节点不存在", code=ErrorCode.NODE_NOT_FOUND
        ) from None

    versions = await version_service.list_versions(session, node_id=nid)
    items = [VersionOut(**v).model_dump() for v in versions]
    return ok(items)


@router.get("/{node_id}/diff/{version_id}", summary="版本差异")
async def get_diff(
    node_id: str,
    version_id: str,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Compute the unified diff between a version and the current body.

    Args:
        node_id: node UUID.
        version_id: version UUID to diff against the current body.
        session: database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``ok`` envelope with :class:`DiffOut`.
    """
    try:
        nid = uuid.UUID(node_id)
        vid = uuid.UUID(version_id)
    except ValueError:
        raise NotFound(
            "节点或版本不存在", code=ErrorCode.NOT_FOUND
        ) from None

    version = await version_service.get_version(
        session, version_id=vid, node_id=nid
    )

    content_stmt = select(NodeContent).where(NodeContent.node_id == nid)
    content = (await session.execute(content_stmt)).scalar_one_or_none()
    if content is None:
        raise NotFound("节点内容不存在", code=ErrorCode.NODE_NOT_FOUND)

    diff_text = version_service.compute_diff(version.body, content.body)
    return ok(
        DiffOut(
            old_version_no=version.version_no,
            new_version_no=0,  # 0 means "current"
            diff=diff_text,
        ).model_dump()
    )


@router.post("/{node_id}/rollback/{version_id}", summary="回滚到指定版本")
async def rollback(
    node_id: str,
    version_id: str,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Restore a node's body to a historical version.

    Args:
        node_id: node UUID.
        version_id: version UUID to restore.
        session: database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``ok`` envelope with rollback summary.
    """
    try:
        nid = uuid.UUID(node_id)
        vid = uuid.UUID(version_id)
    except ValueError:
        raise NotFound(
            "节点或版本不存在", code=ErrorCode.NOT_FOUND
        ) from None

    result = await version_service.rollback_to_version(
        session,
        node_id=nid,
        version_id=vid,
        actor_id=current.user_id,
    )

    await write_audit(
        session,
        actor_user_id=current.user_id,
        action=AuditAction.NODE_ROLLBACK,
        target_type="node",
        target_id=str(nid),
        detail={
            "version_no": result["version_no"],
            "old_sha": result["old_sha"],
        },
    )
    await session.commit()

    return ok(result)
