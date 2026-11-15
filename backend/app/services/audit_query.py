"""Audit log query service (read side).

Separated from :mod:`app.services.audit` which handles **writes**. This
module provides filtered, paginated queries over the ``AuditLog`` table for
the admin console, plus CSV export.

The split is deliberate: write and read have different performance profiles
(writes are transactional and rare; reads are paginated and may scan large
ranges) and different security considerations (writes must never expose
secrets in ``detail_json``; reads must never allow unfiltered dumps).
"""

from __future__ import annotations

import csv
import io
import json
import logging
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.log import AuditLog

__all__ = ["EXPORT_ROW_LIMIT", "export_audit_csv_rows", "query_audit_logs"]

logger = logging.getLogger("kbsite.audit_query")

#: Hard ceiling on one CSV export. Audit logs are kept indefinitely, so an
#: unfiltered export is unbounded by nature -- and on a 2GB host that is an
#: out-of-memory condition rather than a slow request. The cap makes the worst
#: case knowable.
#:
#: Streaming alone is not enough: it bounds the MEMORY, not the work. Without a
#: limit an operator who exports five years of logs ties up a worker and a
#: database cursor for the duration, and the file they receive is one nobody will
#: open. 50k rows is ~20MB of CSV -- large enough for a real investigation,
#: small enough to finish.
#:
#: Operators who need more should narrow the time range, which the endpoint has
#: always accepted. The truncated export says so explicitly rather than ending
#: silently, because a CSV that quietly stops mid-history is worse than one that
#: refuses: the reader believes they have the whole picture.
EXPORT_ROW_LIMIT: Final[int] = 50_000

#: Chunk size for server-side streaming. asyncpg fetches in these batches, so the
#: resident set is one chunk of ORM rows rather than the whole result. 500 keeps
#: each fetch small while making few enough round trips that the export is not
#: dominated by latency.
_EXPORT_CHUNK: Final[int] = 500

_CSV_HEADER: Final[list[str]] = [
    "id",
    "actor_user_id",
    "action",
    "target_type",
    "target_id",
    "ip",
    "detail_json",
    "ts",
]


async def query_audit_logs(
    session: AsyncSession,
    *,
    actor_user_id: str | None = None,
    action: str | None = None,
    ip: str | None = None,
    start_ts: datetime | None = None,
    end_ts: datetime | None = None,
    page: int = 1,
    size: int = 20,
) -> dict[str, Any]:
    """Query audit logs with optional filters and pagination.

    Args:
        session: async database session.
        actor_user_id: filter by acting user UUID.
        action: filter by audit verb.
        ip: filter by source IP address.
        start_ts: inclusive lower bound on timestamp.
        end_ts: inclusive upper bound on timestamp.
        page: 1-based page number.
        size: rows per page.

    Returns:
        dict[str, Any]: ``{"items": [...], "total": int}``.
    """
    # Build WHERE clauses.
    conditions = []
    if actor_user_id is not None:
        conditions.append(AuditLog.actor_user_id == actor_user_id)
    if action is not None:
        conditions.append(AuditLog.action == action)
    if ip is not None:
        conditions.append(AuditLog.ip == ip)
    if start_ts is not None:
        conditions.append(AuditLog.ts >= start_ts)
    if end_ts is not None:
        conditions.append(AuditLog.ts <= end_ts)

    # Count total matching rows.
    count_stmt = select(func.count()).select_from(AuditLog)
    if conditions:
        count_stmt = count_stmt.where(*conditions)
    count_result = await session.execute(count_stmt)
    total = count_result.scalar() or 0

    # Fetch the page.
    offset = (max(1, page) - 1) * size
    data_stmt = (
        select(AuditLog)
        .order_by(AuditLog.ts.desc())
        .offset(offset)
        .limit(size)
    )
    if conditions:
        data_stmt = data_stmt.where(*conditions)
    data_result = await session.execute(data_stmt)
    rows = data_result.scalars().all()

    items = [
        {
            "id": str(row.id),
            "actor_user_id": str(row.actor_user_id) if row.actor_user_id else None,
            "action": row.action.value if hasattr(row.action, "value") else str(row.action),
            "target_type": row.target_type,
            "target_id": row.target_id,
            "ip": row.ip,
            "detail_json": row.detail_json,
            "ts": row.ts.isoformat() if row.ts else None,
        }
        for row in rows
    ]

    return {"items": items, "total": total}


def _csv_line(fields: list[str]) -> str:
    """Render one CSV record, quoting handled by the csv module.

    Args:
        fields: the column values.

    Returns:
        str: the line including its terminator.

    Notes:
        A fresh buffer per row looks wasteful and is not: the alternative is
        hand-rolled quoting, which is how ``detail_json`` containing a comma or a
        quote ends up corrupting the file. ``csv.writer`` already knows RFC 4180;
        the buffer is a few hundred bytes and is garbage immediately.
    """
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="\r\n").writerow(fields)
    return buffer.getvalue()


def _row_fields(row: AuditLog) -> list[str]:
    """Project one audit row into CSV column values.

    Args:
        row: the audit record.

    Returns:
        list[str]: values in :data:`_CSV_HEADER` order. Never None -- an empty
        string keeps the column count stable, which is what makes the file
        parseable rather than merely readable.
    """
    return [
        str(row.id),
        str(row.actor_user_id) if row.actor_user_id else "",
        row.action.value if hasattr(row.action, "value") else str(row.action),
        row.target_type or "",
        row.target_id or "",
        row.ip or "",
        _detail_to_json(row.detail_json),
        row.ts.isoformat() if row.ts else "",
    ]


def _detail_to_json(detail: Any) -> str:
    r"""Serialise the audit detail column as real JSON.

    Not ``str(detail)``. That produces Python's repr -- single quotes, ``None``,
    ``True`` -- under a column the header calls ``detail_json``. Excel would show
    it as opaque text and ``pandas.read_csv`` + ``json.loads`` would fail on every
    non-empty row, which is the whole reason an operator exports in the first
    place. The column name is a contract; this keeps it true.

    ``ensure_ascii=False`` because the detail routinely carries Chinese messages,
    and ``\\uXXXX`` escapes are unreadable in a spreadsheet. The response is
    declared UTF-8, so the bytes are valid.

    Args:
        detail: the JSON column value, possibly None.

    Returns:
        str: a JSON object, or an empty string when there is no detail.
    """
    if not detail:
        return ""
    try:
        return json.dumps(detail, ensure_ascii=False, default=str, sort_keys=True)
    except (TypeError, ValueError):
        # A value the encoder cannot represent must not abort the whole export --
        # losing every other row because one is malformed is the wrong trade.
        # Fall back to the repr so the data is at least visible and recoverable,
        # and log it: this means an audit row holds something unserialisable,
        # which is worth knowing about independently of the export.
        logger.warning("audit detail not JSON-serialisable; exported as repr")
        return str(detail)


async def export_audit_csv_rows(
    session: AsyncSession,
    *,
    actor_user_id: str | None = None,
    action: str | None = None,
    ip: str | None = None,
    start_ts: datetime | None = None,
    end_ts: datetime | None = None,
    limit: int = EXPORT_ROW_LIMIT,
) -> AsyncIterator[str]:
    """Stream filtered audit logs as CSV lines.

    Uses the same filters as :func:`query_audit_logs`, newest first.

    WHY THIS IS A GENERATOR
    -----------------------
    The previous version did ``result.scalars().all()`` and then built one big
    string. Both halves were unbounded: every matching row became a resident ORM
    object, and the rendered CSV doubled that. Audit logs are kept indefinitely,
    so "every matching row" grows forever, and on a 2GB host an operator clicking
    Export with no filters was an out-of-memory event rather than a slow request.

    Streaming with ``yield_per`` makes the resident set one chunk of rows and one
    line of text, independent of how much is exported. The response is also
    flushed progressively, so a large export starts downloading instead of
    appearing to hang.

    Args:
        session: async database session.
        actor_user_id: filter by acting user UUID.
        action: filter by audit verb.
        ip: filter by source IP address.
        start_ts: inclusive lower bound.
        end_ts: inclusive upper bound.
        limit: maximum rows to emit; see :data:`EXPORT_ROW_LIMIT`.

    Yields:
        AsyncIterator[str]: the header, then one line per row, then -- only if the
        limit was hit -- a final line saying so.
    """
    conditions = []
    if actor_user_id is not None:
        conditions.append(AuditLog.actor_user_id == actor_user_id)
    if action is not None:
        conditions.append(AuditLog.action == action)
    if ip is not None:
        conditions.append(AuditLog.ip == ip)
    if start_ts is not None:
        conditions.append(AuditLog.ts >= start_ts)
    if end_ts is not None:
        conditions.append(AuditLog.ts <= end_ts)

    stmt = select(AuditLog).order_by(AuditLog.ts.desc())
    if conditions:
        stmt = stmt.where(*conditions)
    # yield_per is what makes this a stream rather than a fetch. Without it the
    # driver buffers the entire result on the client side and the generator would
    # only be lazily *formatting* rows it already holds in memory.
    stmt = stmt.execution_options(yield_per=_EXPORT_CHUNK)

    yield _csv_line(_CSV_HEADER)

    emitted = 0
    truncated = False
    # ``session.stream`` is a COROUTINE returning an AsyncResult, and AsyncResult
    # is not an async context manager (no __aenter__), so ``async with`` would
    # raise TypeError -- caught here rather than by mypy, because this parameter
    # used to be typed ``Any``. The cursor is closed in a finally: the generator
    # is normally abandoned mid-stream when a client disconnects, and a server-side
    # cursor left open holds a database connection from the pool until it times
    # out. Awaiting inside the finally is legal for an async generator during
    # aclose(); yielding there would not be.
    result = await session.stream(stmt)
    try:
        async for row in result.scalars():
            if emitted >= limit:
                # One row past the cap proves more existed. Detected rather than
                # assumed, so an export of exactly `limit` rows is not falsely
                # labelled incomplete.
                truncated = True
                break
            yield _csv_line(_row_fields(row))
            emitted += 1
    finally:
        await result.close()

    if truncated:
        logger.warning(
            "audit CSV export truncated at %d rows (filters: action=%s ip=%s range=%s..%s)",
            emitted,
            action,
            ip,
            start_ts,
            end_ts,
        )
        # A trailing notice rather than a silent stop. CSV has no comment syntax,
        # so this is a data row -- but a reader who scrolls to the end learns the
        # file is partial, whereas an export that simply ends mid-history reads as
        # complete and misleads whoever is investigating an incident.
        yield _csv_line(
            [
                "# TRUNCATED",
                f"export stopped at {emitted} rows",
                f"narrow the time range to retrieve the remainder (limit={limit})",
                "",
                "",
                "",
                "",
                "",
            ]
        )
