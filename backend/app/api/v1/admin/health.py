"""Admin health report endpoint (E7).

Returns four categories of content health warnings: broken links, duplicate
titles, empty documents, and large attachments. Each category is computed by
:mod:`app.services.health_service` using indexed queries.

All routes require ``CurrentAdmin``.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession
from app.schemas.common import ok
from app.services.health_service import get_health_report

__all__ = ["router"]

router = APIRouter(tags=["admin-health"])


@router.get("/health/report")
async def health_report(
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Return the composite content health report.

    Args:
        session: request-scoped database session.
        current: authenticated admin principal.

    Returns:
        dict[str, Any]: health report wrapped in the standard envelope.
    """
    report = await get_health_report(session)
    return ok(report)
