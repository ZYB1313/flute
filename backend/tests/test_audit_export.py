"""Audit CSV export must stream, and must not be unbounded.

WHY THIS FILE EXISTS
--------------------
The export used to be ``result.scalars().all()`` followed by building one CSV
string in memory. Audit logs are kept indefinitely, so "all matching rows" grows
forever -- and every filter parameter on the endpoint was optional, meaning a
single click of Export with no date range was an out-of-memory event on a 2GB
host rather than a slow request.

The rewrite streams from a server-side cursor and caps the row count. These tests
pin the two properties that make it safe, because both are invisible at the API
level: a regression to ``.all()`` still returns a correct-looking CSV, and only
the memory profile differs. So the assertions here are about the SHAPE of the
implementation, not just its output.

WHAT IS DELIBERATELY NOT TESTED HERE
------------------------------------
Authorization. ``CurrentAdmin`` is an ordinary endpoint dependency and is covered
by the admin-dependency tests; duplicating it would only slow this file down.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import AuditAction
from app.models.log import AuditLog
from app.services.audit_query import EXPORT_ROW_LIMIT, export_audit_csv_rows

_CSV_FIELDS = [
    "id",
    "actor_user_id",
    "action",
    "target_type",
    "target_id",
    "ip",
    "detail_json",
    "ts",
]


def _now() -> datetime:
    """Timezone-aware current UTC time.

    Returns:
        datetime: now, with tzinfo set.
    """
    return datetime.now(UTC)


async def _add_rows(
    session: AsyncSession,
    count: int,
    *,
    action: AuditAction = AuditAction.LOGIN,
    base_ts: datetime | None = None,
) -> None:
    """Insert ``count`` audit rows with distinct timestamps.

    Distinct timestamps matter: the export orders by ``ts`` descending, and
    identical values would make the order (and therefore which rows survive a
    limit) arbitrary.

    Args:
        session: the test session.
        count: how many rows to create.
        action: audit verb for every row.
        base_ts: OLDEST timestamp; later rows step forward one second each.
    """
    start = base_ts or _now()
    for index in range(count):
        session.add(
            AuditLog(
                action=action,
                target_type="session",
                target_id=f"target-{index}",
                ip="203.0.113.7",
                detail_json={"index": index},
                # Forward-stepping, so the NEWEST row (highest index) is inserted
                # LAST. That is deliberate and load-bearing: the export orders by
                # ts DESCENDING, so if the newest row were inserted first the
                # insertion order and the export order would coincide -- and an
                # ordering assertion would still pass with the ORDER BY deleted
                # entirely. Reversing the two is what gives the sort something to
                # prove.
                ts=start + timedelta(seconds=index),
            )
        )
    await session.flush()


async def _collect(rows: AsyncIterator[str]) -> list[str]:
    """Drain a line iterator into a list.

    Args:
        rows: the streaming export.

    Returns:
        list[str]: every yielded line, in order.
    """
    return [line async for line in rows]


def _parse(lines: list[str]) -> list[dict[str, str]]:
    """Parse CSV lines into dicts keyed by the header.

    Args:
        lines: raw CSV lines including the header.

    Returns:
        list[dict[str, str]]: one mapping per data row.
    """
    reader = csv.DictReader(io.StringIO("".join(lines)))
    return list(reader)


@pytest.mark.asyncio
async def test_the_export_is_a_generator_not_a_materialised_list(
    session: AsyncSession,
) -> None:
    """The function must yield, so nothing is resident until consumed.

    This is the load-bearing assertion of the rewrite. Calling an async generator
    function returns an iterator WITHOUT running any of its body -- so no query is
    issued and no row is materialised at call time. If someone restores
    ``.all()`` inside a plain ``async def`` returning ``str``, this test fails at
    the type check on the result.

    Args:
        session: the test session.
    """
    await _add_rows(session, 3)

    stream = export_audit_csv_rows(session)
    # An async generator: it has __anext__, and the body has not run yet.
    assert hasattr(stream, "__anext__"), "export_audit_csv_rows is not an async generator"
    assert isinstance(stream, AsyncIterator)

    lines = await _collect(stream)
    assert len(lines) == 4, "expected a header plus three rows"


@pytest.mark.asyncio
async def test_the_header_and_columns_are_stable(session: AsyncSession) -> None:
    """Consumers key off the header, so it must be first and complete.

    A CSV whose column order drifts silently mislabels every value in a
    spreadsheet -- the reader sees plausible data under the wrong headings.

    Args:
        session: the test session.
    """
    await _add_rows(session, 2)

    lines = await _collect(export_audit_csv_rows(session))
    header = next(csv.reader(io.StringIO(lines[0])))
    assert header == _CSV_FIELDS


@pytest.mark.asyncio
async def test_rows_come_back_newest_first_with_every_column_populated(
    session: AsyncSession,
) -> None:
    """Ordering and field projection must survive the streaming rewrite.

    Args:
        session: the test session.
    """
    base = _now()
    await _add_rows(session, 3, base_ts=base)

    rows = _parse(await _collect(export_audit_csv_rows(session)))
    assert len(rows) == 3

    timestamps = [datetime.fromisoformat(row["ts"]) for row in rows]
    assert timestamps == sorted(timestamps, reverse=True), "rows are not newest-first"

    for index, row in enumerate(rows):
        assert row["action"] == AuditAction.LOGIN.value
        assert row["ip"] == "203.0.113.7"
        assert row["target_type"] == "session"
        # The column is called detail_json, so it must PARSE as JSON. Python's
        # repr (single quotes) would satisfy a substring check while breaking
        # every consumer of the file, which is why this is json.loads and not
        # `"index" in ...`.
        detail = json.loads(row["detail_json"])
        # The reversed index proves ordering end-to-end rather than by timestamp
        # alone: the newest row carries the highest index.
        assert detail == {"index": 2 - index}


@pytest.mark.asyncio
async def test_the_export_stops_at_the_row_limit(session: AsyncSession) -> None:
    """The cap is what bounds the work, not just the memory.

    Streaming alone would still let an operator export five years of logs, tying
    up a worker and a database cursor for the duration. The limit makes the worst
    case knowable.

    The limit is lowered for this test: inserting 50k rows to prove a 50k cap
    would make this the slowest test in the suite. What matters is that the
    mechanism honours whatever limit it is given.

    Args:
        session: the test session.
    """
    await _add_rows(session, 5)

    lines = await _collect(export_audit_csv_rows(session, limit=3))
    rows = _parse(lines)

    # The notice is itself a CSV row, so it parses as one too. Separate the two:
    # three data rows plus the notice is what a truncated export looks like.
    data_rows = [row for row in rows if row["id"] != "# TRUNCATED"]
    notices = [row for row in rows if row["id"] == "# TRUNCATED"]

    assert len(data_rows) == 3, f"expected the export to stop at 3 rows, got {len(data_rows)}"
    assert len(notices) == 1, "a truncated export must carry exactly one notice"


@pytest.mark.asyncio
async def test_a_truncated_export_says_so(session: AsyncSession) -> None:
    """Silent truncation is worse than refusal.

    A CSV that simply ends mid-history reads as complete. An operator
    investigating an incident would draw a conclusion from a partial record and
    have no reason to doubt it, so the final line must state that the export
    stopped and how to get the rest.

    Args:
        session: the test session.
    """
    await _add_rows(session, 5)

    lines = await _collect(export_audit_csv_rows(session, limit=3))

    assert "TRUNCATED" in lines[-1], f"no truncation notice: {lines[-1]!r}"
    assert "3 rows" in lines[-1], "the notice must say how many rows were emitted"
    # The notice must name the limit ACTUALLY applied, not the module default:
    # an operator told "limit=50000" when the real bound was 3 would look for
    # rows that were never going to arrive.
    assert "limit=3" in lines[-1], f"the notice names the wrong limit: {lines[-1]!r}"

    # The notice is a data row, so the column count must still match -- a ragged
    # trailing line is what makes a CSV unparseable in strict readers.
    notice = next(csv.reader(io.StringIO(lines[-1])))
    assert len(notice) == len(_CSV_FIELDS)


@pytest.mark.asyncio
async def test_an_export_exactly_at_the_limit_is_not_called_truncated(
    session: AsyncSession,
) -> None:
    """A complete export must not claim to be partial.

    Off-by-one here is a false alarm that trains operators to ignore the notice.
    The implementation detects truncation by finding one row PAST the cap rather
    than by comparing counts, which is what makes this hold.

    Args:
        session: the test session.
    """
    await _add_rows(session, 3)

    lines = await _collect(export_audit_csv_rows(session, limit=3))

    assert len(_parse(lines)) == 3
    assert "TRUNCATED" not in "".join(lines), "a complete export was labelled truncated"


@pytest.mark.asyncio
async def test_an_empty_export_is_still_a_valid_csv(session: AsyncSession) -> None:
    """Zero rows must yield a header, not an empty body.

    A file with no header opens as a blank spreadsheet with no column names, which
    reads as a failed download rather than a successful export of nothing.

    Args:
        session: the test session.
    """
    lines = await _collect(export_audit_csv_rows(session))

    assert len(lines) == 1, f"expected only a header, got {lines}"
    assert next(csv.reader(io.StringIO(lines[0]))) == _CSV_FIELDS


@pytest.mark.asyncio
async def test_filters_narrow_the_export(session: AsyncSession) -> None:
    """The filter parameters must still apply after the rewrite.

    Narrowing by time range is the documented way to retrieve more than one
    export's worth of history, so it has to work.

    Args:
        session: the test session.
    """
    base = _now()
    await _add_rows(session, 2, action=AuditAction.LOGIN, base_ts=base)
    await _add_rows(
        session, 2, action=AuditAction.LOGOUT, base_ts=base - timedelta(days=1)
    )

    lines = await _collect(
        export_audit_csv_rows(session, action=AuditAction.LOGOUT.value)
    )
    rows = _parse(lines)
    assert len(rows) == 2
    assert {row["action"] for row in rows} == {AuditAction.LOGOUT.value}

    # And the time bound: only the newer pair falls inside the last hour.
    lines = await _collect(
        export_audit_csv_rows(session, start_ts=base - timedelta(hours=1))
    )
    rows = _parse(lines)
    assert len(rows) == 2
    assert {row["action"] for row in rows} == {AuditAction.LOGIN.value}


@pytest.mark.asyncio
async def test_the_default_limit_is_bounded_and_documented() -> None:
    """The shipped cap must be a sane, finite number.

    Guards the constant itself: someone "temporarily" raising it to 10 million
    during an investigation and forgetting would reintroduce the original problem
    on every deployment at once.

    Args:
        None: the assertion is about the module constant.
    """
    assert 1_000 <= EXPORT_ROW_LIMIT <= 500_000, (
        f"EXPORT_ROW_LIMIT={EXPORT_ROW_LIMIT} is outside the sane range"
    )
