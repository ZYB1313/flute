"""Saved-view CRUD and share management (D3 / D4).

Three groups of endpoints:

* **CRUD** -- create, list, update, delete saved filter views. Scoped to
  the authenticated user; one user cannot see another's private views.
* **Share** -- turn a view into a public link with optional password and
  expiry. The share token is returned only to the owner.
* **Resolve** -- not here; the public share page uses the unauthenticated
  ``/share/view/{token}`` endpoint in :mod:`app.api.v1.share`.

Why views are per-user rather than global: a filter that makes sense for
one reader's study plan is noise for another. Admins can still see all
shared views through the admin endpoint.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter

from app.api.deps import CurrentUser
from app.core.deps import DbSession
from app.schemas.common import ok
from app.schemas.view import ViewCreate, ViewShareRequest, ViewUpdate
from app.services import view_service
from app.services.watermark_service import build_watermark_text

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.views")

router = APIRouter(prefix="/views", tags=["views"])


def _view_to_out(view: Any) -> dict[str, Any]:
    """Convert a View model to its public projection.

    Args:
        view: View ORM instance.

    Returns:
        dict[str, Any]: serialisable dict.
    """
    return {
        "id": str(view.id),
        "name": view.name,
        "filters": view.filters_json,
        "result_view": (
            view.result_view.value
            if hasattr(view.result_view, "value")
            else view.result_view
        ),
        "space_id": str(view.space_id) if view.space_id else None,
        "is_shared": view.is_shared,
        "public_token": view.public_token,
        "has_password": view.is_password_protected,
        "expire_at": view.expire_at.isoformat() if view.expire_at else None,
        "visit_count": view.visit_count,
        "watermark_text": view.watermark_text,
        "created_at": view.created_at.isoformat() if view.created_at else None,
        "updated_at": view.updated_at.isoformat() if view.updated_at else None,
    }


@router.post("", summary="保存筛选视图")
async def create_view(
    body: ViewCreate,
    session: DbSession,
    current: CurrentUser,
) -> dict[str, Any]:
    """Save a new filter view for the authenticated user.

    Args:
        body: view creation payload.
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with the created view.
    """
    space_id = uuid.UUID(body.space_id) if body.space_id else None
    view = await view_service.create_view(
        session,
        owner_id=current.user.id,
        name=body.name,
        filters=body.filters,
        result_view=body.result_view,
        space_id=space_id,
    )
    return ok(_view_to_out(view))


@router.get("", summary="我的视图列表")
async def my_views(
    session: DbSession,
    current: CurrentUser,
) -> dict[str, Any]:
    """List all views owned by the authenticated user.

    Args:
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with a list of views.
    """
    views = await view_service.list_user_views(session, current.user.id)
    return ok([_view_to_out(v) for v in views])


@router.put("/{view_id}", summary="更新视图")
async def update_view(
    view_id: uuid.UUID,
    body: ViewUpdate,
    session: DbSession,
    current: CurrentUser,
) -> dict[str, Any]:
    """Update an existing view's mutable fields.

    Args:
        view_id: view UUID.
        body: partial update payload.
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with the updated view.
    """
    view = await view_service.update_view(
        session,
        view_id,
        current.user.id,
        name=body.name,
        filters=body.filters,
        result_view=body.result_view,
    )
    return ok(_view_to_out(view))


@router.delete("/{view_id}", summary="删除视图")
async def delete_view(
    view_id: uuid.UUID,
    session: DbSession,
    current: CurrentUser,
) -> dict[str, Any]:
    """Delete a view. Only the owner may delete.

    Args:
        view_id: view UUID.
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope.
    """
    await view_service.delete_view(session, view_id, current.user.id)
    return ok()


@router.put("/{view_id}/share", summary="更新视图共享设置")
async def update_share(
    view_id: uuid.UUID,
    body: ViewShareRequest,
    session: DbSession,
    current: CurrentUser,
) -> dict[str, Any]:
    """Turn sharing on or off for a view.

    When enabling, mints a fresh token and sets the expiry. The watermark
    text is generated from the user's identity and the view name.

    Args:
        view_id: view UUID.
        body: share settings payload.
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with the updated view including
        the new token (if sharing was enabled).
    """
    watermark = None
    if body.is_shared:
        watermark = build_watermark_text(
            user_email=current.user.email,
            user_id=str(current.user.id),
            label=f"视图《{body.name}》" if hasattr(body, "name") else None,
        )

    view = await view_service.update_share_settings(
        session,
        view_id,
        current.user.id,
        is_shared=body.is_shared,
        password=body.password,
        expire_days=body.expire_days,
        watermark_text=watermark,
    )
    return ok(_view_to_out(view))
