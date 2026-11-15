"""Admin dashboard endpoint (E-admin).

A single GET endpoint returning aggregated metrics for the admin console's
landing page. The data is computed on-the-fly by
:func:`app.services.dashboard_service.get_dashboard_summary`; nothing is
cached because the dashboard is low-traffic and stale numbers would be worse
than a slightly slower page load.

All routes require ``CurrentAdmin``.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession
from app.schemas.common import ok
from app.services.dashboard_service import get_dashboard_summary

__all__ = ["router"]

router = APIRouter(tags=["admin-dashboard"])


@router.get("/dashboard")
async def dashboard(
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Return the admin dashboard summary.

    Args:
        session: request-scoped database session.
        current: authenticated admin principal.

    Returns:
        dict[str, Any]: dashboard metrics wrapped in the standard envelope.
    """
    data = await get_dashboard_summary(session)
    return ok(data)
