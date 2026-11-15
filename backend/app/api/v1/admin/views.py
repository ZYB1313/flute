"""Admin view-share management (D4).

Administrators can see every shared view across the site and force-revoke
any of them. This is the safety valve for when a share link leaks or its
content becomes inappropriate.

All endpoints require admin authentication via ``CurrentAdmin``.
"""

from __future__ import annotations

import logging
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request

from app.api.deps import CurrentAdmin
from app.core.deps import MAX_PAGE_SIZE, DbSession, request_ip
from app.models.enums import AuditAction
from app.schemas.common import ok, page_of
from app.services import view_service
from app.services.audit import write_audit

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.admin.views")

router = APIRouter(prefix="/views", tags=["admin-views"])


@router.get("", summary="全站共享视图列表")
async def list_shared_views(
    session: DbSession,
    _admin: CurrentAdmin,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 50,
) -> dict[str, Any]:
    """List all shared views across the site.

    Args:
        session: request-scoped database session.
        _admin: admin authentication (unused beyond the guard).
        page: 1-based page number.
        size: rows per page.

    Returns:
        dict[str, Any]: paginated list of shared views.
    """
    offset = (max(1, page) - 1) * max(1, min(size, MAX_PAGE_SIZE))
    clamped_size = max(1, min(size, MAX_PAGE_SIZE))

    views, total = await view_service.admin_list_shared_views(
        session, offset=offset, limit=clamped_size
    )

    items = [
        {
            "id": str(v.id),
            "name": v.name,
            "owner_id": str(v.owner_id) if v.owner_id else None,
            "is_shared": v.is_shared,
            "public_token": v.public_token,
            "has_password": v.is_password_protected,
            "expire_at": v.expire_at.isoformat() if v.expire_at else None,
            "visit_count": v.visit_count,
            "watermark_text": v.watermark_text,
            "revoked_at": v.revoked_at.isoformat() if v.revoked_at else None,
            "created_at": v.created_at.isoformat() if v.created_at else None,
            "updated_at": v.updated_at.isoformat() if v.updated_at else None,
        }
        for v in views
    ]

    return page_of(items, page=page, size=clamped_size, total=total)


@router.post("/{view_id}/revoke", summary="强制失效视图分享")
async def revoke_view_share(
    view_id: uuid.UUID,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Force-revoke a view's share link.

    The view itself is preserved; only the public link is killed.

    Args:
        view_id: view UUID.
        request: the incoming request, for the audit IP.
        session: request-scoped database session.
        current: admin authentication.

    Returns:
        dict[str, Any]: ``ok`` envelope.
    """
    view = await view_service.admin_revoke_view_share(session, view_id)

    # Audited HERE rather than in the service function: revocation is the same
    # state change whoever performs it, but only the route knows the actor and
    # the client address. The service keeps its `logger.info` for ordinary
    # debugging; this row is the compliance record.
    #
    # The public token is recorded as a PREFIX only. It is a bearer credential --
    # anyone holding it can open the share -- and the audit table is readable by
    # every admin and exportable as CSV. Enough characters to identify which link
    # was killed, never enough to use it.
    token = view.public_token or ""
    await write_audit(
        session,
        action=AuditAction.VIEW_SHARE_REVOKED,
        actor_user_id=current.user.id,
        target_type="view",
        target_id=str(view_id),
        ip=request_ip(request),
        detail={
            "name": view.name,
            "owner_id": str(view.owner_id) if view.owner_id else None,
            "public_token_prefix": token[:8] if token else None,
            # How many times the link was opened before it was killed. For a
            # leak this is the number that matters most: it is the upper bound
            # on how much was exposed.
            "visit_count": view.visit_count,
        },
    )

    return ok()
