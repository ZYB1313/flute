"""Dashboard aggregation service for the admin console.

Computes the summary metrics shown on the admin dashboard: document count,
user count, active activation codes, page views over the last 7 days, and
anomalous login attempts today. Each metric is a single efficient query
against indexed columns; no N+1 patterns.

The service is stateless and takes an explicit session so it can be called
from both HTTP handlers and Celery tasks.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.activation import ActivationCode
from app.models.enums import AuditAction, NodeKind
from app.models.log import AccessLog, AuditLog
from app.models.node import Node
from app.models.user import User

__all__ = ["get_dashboard_summary"]

logger = logging.getLogger("kbsite.dashboard")


async def get_dashboard_summary(session: AsyncSession) -> dict[str, Any]:
    """Compute the admin dashboard summary.

    Args:
        session: async database session.

    Returns:
        dict[str, Any]: dashboard metrics matching
            :class:`app.schemas.admin_dashboard.DashboardSummary`.
    """
    now = datetime.now(UTC)

    # Total documents (non-folder nodes).
    doc_stmt = (
        select(func.count())
        .select_from(Node)
        .where(Node.kind != NodeKind.FOLDER)
    )
    doc_result = await session.execute(doc_stmt)
    total_documents = doc_result.scalar() or 0

    # Total users (excluding deleted).
    user_stmt = (
        select(func.count())
        .select_from(User)
        .where(User.status != "deleted")
    )
    user_result = await session.execute(user_stmt)
    total_users = user_result.scalar() or 0

    # Active (redeemable) activation codes.
    code_stmt = (
        select(func.count())
        .select_from(ActivationCode)
        .where(
            ActivationCode.used_at.is_(None),
            ActivationCode.revoked_at.is_(None),
        )
    )
    code_result = await session.execute(code_stmt)
    active_codes = code_result.scalar() or 0

    # PV over the last 7 days, grouped by day.
    #
    # ``literal_column("'day'")`` rather than the Python string ``"day"``. This
    # is not a style preference: asyncpg binds every literal as a numbered
    # parameter, so ``func.date_trunc("day", ts)`` reaches PostgreSQL as
    # ``date_trunc($1::VARCHAR, ts)`` in the SELECT list and
    # ``date_trunc($3::VARCHAR, ts)`` in GROUP BY. Two distinct placeholders
    # are two distinct expressions as far as the planner is concerned, so it
    # rejects the query with "column access_logs.ts must appear in the GROUP BY
    # clause" -- a confusing error, because the column IS in the GROUP BY, just
    # spelled with a different parameter number. Rendering the precision as a
    # literal makes both occurrences textually identical and the query valid.
    seven_days_ago = now - timedelta(days=7)
    day = func.date_trunc(literal_column("'day'"), AccessLog.ts).label("day")
    pv_stmt = (
        select(day, func.count().label("count"))
        .select_from(AccessLog)
        .where(AccessLog.ts >= seven_days_ago)
        .group_by(literal_column("1"))
        .order_by(literal_column("1"))
    )
    pv_result = await session.execute(pv_stmt)
    pv_rows = pv_result.all()
    pv_last_7_days = [
        {
            "date": (
                str(row.day.date())
                if hasattr(row.day, "date")
                else str(row.day)
            ),
            "count": row.count,
        }
        for row in pv_rows
    ]

    # Anomalous logins today: LOGIN_FAILED audit rows in the current calendar
    # day.
    #
    # Read from ``audit_logs``, not ``access_logs``. The two tables look
    # interchangeable for this purpose and are not: a failed login has no
    # authenticated user and touches no content, so the access-log consumer
    # never writes a row for it -- :mod:`app.services.auth` records the failure
    # as an ``AuditAction.LOGIN_FAILED`` audit row instead. Counting access logs
    # here would produce a metric that is always zero, which is worse than no
    # metric at all because the dashboard would look healthy during a brute-force
    # attempt.
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    anomaly_stmt = (
        select(func.count())
        .select_from(AuditLog)
        .where(
            AuditLog.action == AuditAction.LOGIN_FAILED,
            AuditLog.ts >= today_start,
        )
    )
    anomaly_result = await session.execute(anomaly_stmt)
    anomalous_logins_today = anomaly_result.scalar() or 0

    return {
        "total_documents": total_documents,
        "total_users": total_users,
        "active_codes": active_codes,
        "pv_last_7_days": pv_last_7_days,
        "anomalous_logins_today": anomalous_logins_today,
    }
