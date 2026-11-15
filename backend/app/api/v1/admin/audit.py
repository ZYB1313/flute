"""Admin audit log query and CSV export (E10).

Two endpoints:

* ``GET /admin/audit`` -- paginated, filtered audit log query.
* ``GET /admin/audit/export`` -- same filters, full CSV download.

The CSV export uses ``PlainTextResponse`` with a ``Content-Disposition``
header so the browser downloads it as a file rather than rendering it
inline. The media type is ``text/csv`` per RFC 4180.

All routes require ``CurrentAdmin``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import StreamingResponse

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession
from app.db.session import get_session_factory
from app.schemas.common import ok
from app.services.audit_query import export_audit_csv_rows, query_audit_logs

__all__ = ["router"]

router = APIRouter(tags=["admin-audit"])


def _parse_ts(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a datetime.

    Args:
        value: ISO-8601 string or None.

    Returns:
        datetime | None: parsed datetime or None.
    """
    if not value:
        return None
    return datetime.fromisoformat(value)


@router.get("/audit")
async def list_audit_logs(
    session: DbSession,
    current: CurrentAdmin,
    actor_user_id: str | None = Query(default=None),
    action: str | None = Query(default=None),
    ip: str | None = Query(default=None),
    start_ts: str | None = Query(default=None),
    end_ts: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> dict[str, Any]:
    """Query audit logs with optional filters.

    Args:
        session: request-scoped database session.
        current: authenticated admin principal.
        actor_user_id: filter by acting user.
        action: filter by audit verb.
        ip: filter by source IP.
        start_ts: inclusive lower bound (ISO-8601).
        end_ts: inclusive upper bound (ISO-8601).
        page: 1-based page number.
        size: rows per page.

    Returns:
        dict[str, Any]: paginated audit entries.
    """
    result = await query_audit_logs(
        session,
        actor_user_id=actor_user_id,
        action=action,
        ip=ip,
        start_ts=_parse_ts(start_ts),
        end_ts=_parse_ts(end_ts),
        page=page,
        size=size,
    )
    return ok(result)


@router.get("/audit/export")
async def export_audit(
    current: CurrentAdmin,
    actor_user_id: str | None = Query(default=None),
    action: str | None = Query(default=None),
    ip: str | None = Query(default=None),
    start_ts: str | None = Query(default=None),
    end_ts: str | None = Query(default=None),
) -> StreamingResponse:
    """Stream audit logs as a CSV download.

    Authorization still happens before anything streams: ``CurrentAdmin`` is an
    endpoint dependency, so an unauthorized caller is rejected with a normal 401
    and never reaches the generator. What changed is only that an authorized one
    gets the file progressively instead of after it has been built whole.

    THE SESSION CANNOT BE THE REQUEST ONE
    -------------------------------------
    The generator opens its own session rather than taking ``DbSession``. Since
    FastAPI 0.106 a dependency that yields is closed BEFORE the response is sent
    -- the whole point of that change was to stop background code touching a
    request scope that no longer exists. A ``StreamingResponse`` body runs exactly
    there, so reusing the request session would query a closed one and fail mid
    stream: partway into a download, with a truncated CSV that looks like a
    successful export.

    The timestamp filters are parsed HERE rather than inside the generator, so a
    malformed value still produces a clean 500-style error before the 200 header
    has been sent. Once streaming has begun the status code cannot change, so an
    error discovered later can only corrupt the file silently.

    Args:
        current: authenticated admin principal (authorization gate).
        actor_user_id: filter by acting user.
        action: filter by audit verb.
        ip: filter by source IP.
        start_ts: inclusive lower bound (ISO-8601).
        end_ts: inclusive upper bound (ISO-8601).

    Returns:
        StreamingResponse: CSV streamed with download headers.
    """
    parsed_start = _parse_ts(start_ts)
    parsed_end = _parse_ts(end_ts)

    async def _body() -> AsyncIterator[str]:
        """Yield CSV lines on a session that outlives the request scope.

        Yields:
            AsyncIterator[str]: header, rows, and a truncation notice if the row
            limit was reached.
        """
        factory = get_session_factory()
        async with factory() as stream_session:
            async for line in export_audit_csv_rows(
                stream_session,
                actor_user_id=actor_user_id,
                action=action,
                ip=ip,
                start_ts=parsed_start,
                end_ts=parsed_end,
            ):
                yield line

    return StreamingResponse(
        _body(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="audit_export.csv"',
            # Without this, nginx buffers the entire stream to disk/memory before
            # forwarding it -- which reintroduces the unbounded accumulation the
            # streaming rewrite exists to prevent, just one hop upstream.
            "X-Accel-Buffering": "no",
            # No length is declared, deliberately: it is not knowable until the
            # query has run, and guessing it would truncate the download.
            "Cache-Control": "no-store",
        },
    )
