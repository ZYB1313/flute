"""Property index maintenance: auto-extracted filter dimensions (D1 / D6).

When a document is imported or updated, its frontmatter (or ``.base`` payload)
is scanned for scalar properties.  Each property name becomes a row in
``property_index`` (the catalogue the filter sidebar renders), and each value
is projected into ``property_values`` with the correct typed column populated.

Type inference rules, applied per ``(space_id, prop_name)``:

1. **bool** — Python ``True``/``False`` or the strings ``"true"``/``"false"``.
2. **number** — ``int`` or ``float``, or a string that parses as one.
3. **date** — ISO-8601 date or datetime string (``YYYY-MM-DD`` or with time).
4. **select** — a string value when the property has been seen before with
   at most 50 distinct values across the space.  Once the threshold is
   exceeded the type widens to **text**.
5. **multi** — a list of scalars; each element gets its own row.
6. **text** — fallback for anything else.

The widening rule means the index never silently drops values: if one
document writes ``rating: 3`` and another writes ``rating: "high"``, the
index keeps both as text and the import report notes the conflict.

Why delete-then-insert rather than upsert:

``PropertyValue`` has a unique constraint on ``(node_id, prop_name,
value_text)`` but only for text-valued rows; numeric/date/bool rows have
NULL ``value_text`` and are not constrained.  An upsert would need three
different conflict targets depending on the type, which is fragile.
Delete-then-insert is two statements but always correct, and properties
are small — a document rarely has more than twenty.
"""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime
from typing import Any, Final

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import PropertyType
from app.models.property_index import PropertyIndex, PropertyValue

logger = logging.getLogger("kbsite.property")

__all__ = [
    "infer_type",
    "recalculate_properties",
    "upsert_properties",
]

#: Maximum distinct values before a select widens to text.
_SELECT_THRESHOLD: Final[int] = 50

#: Frontmatter rows processed per batch during a full recalculation.
#:
#: ``recalculate_properties`` used to load every ``Frontmatter`` row in the
#: corpus into a single Python list before touching any of them. Each row carries
#: its parsed JSONB ``data``, so the peak heap scales with the size of the vault
#: -- an OOM risk on a 2GB host whose worker is capped at 288MB (see
#: deploy/docker-compose.low-memory.yml). Batching by node id bounds the peak to
#: a constant while keeping the rebuild idempotent.
_RECALC_BATCH: Final[int] = 200


# ---------------------------------------------------------------------------
# Type inference
# ---------------------------------------------------------------------------

def infer_type(value: Any) -> PropertyType:
    """Guess the property type from a single Python value.

    Args:
        value: the raw parsed value from YAML.

    Returns:
        PropertyType: the inferred type.
    """
    if isinstance(value, bool):
        return PropertyType.BOOL
    if isinstance(value, int | float):
        return PropertyType.NUMBER
    if isinstance(value, list):
        return PropertyType.MULTI
    if isinstance(value, str):
        # Bool-like strings
        if value.lower() in {"true", "false"}:
            return PropertyType.BOOL
        # Number-like strings
        try:
            float(value)
            return PropertyType.NUMBER
        except ValueError:
            pass
        # Date-like strings
        if _try_parse_date(value) is not None:
            return PropertyType.DATE
        return PropertyType.TEXT
    return PropertyType.TEXT


def _widen(existing: PropertyType, new: PropertyType) -> PropertyType:
    """Return the wider of two types when documents disagree.

    The lattice is: bool < number < date < select < text, with multi
    always staying multi (it is structurally different, not a scalar
    widening).

    Args:
        existing: the type already recorded in the index.
        new: the type inferred from the current document.

    Returns:
        PropertyType: the wider type.
    """
    if existing == new:
        return existing
    if existing == PropertyType.MULTI or new == PropertyType.MULTI:
        return PropertyType.TEXT  # mixed multi/scalar → text
    order = {
        PropertyType.BOOL: 0,
        PropertyType.NUMBER: 1,
        PropertyType.DATE: 2,
        PropertyType.SELECT: 3,
        PropertyType.TEXT: 4,
    }
    a = order.get(existing, 4)
    b = order.get(new, 4)
    return existing if a >= b else new


# ---------------------------------------------------------------------------
# Database operations
# ---------------------------------------------------------------------------

async def upsert_properties(
    session: AsyncSession,
    *,
    node_id: uuid.UUID,
    space_id: uuid.UUID,
    properties: dict[str, Any],
) -> None:
    """Write a node's property values and update the index catalogue.

    This is the main entry point called by the parse pipeline after
    frontmatter or ``.base`` parsing.  It replaces all existing values
    for this node and ensures the index reflects any new property names
    or type widenings.

    Args:
        session: database session.
        node_id: the node whose properties are being written.
        space_id: the owning space (denormalised into PropertyValue).
        properties: key→value mapping from frontmatter or .base data.
    """
    # Delete existing values for this node.
    await session.execute(
        delete(PropertyValue).where(PropertyValue.node_id == node_id)
    )

    for prop_name, raw_value in properties.items():
        if raw_value is None:
            continue

        inferred = infer_type(raw_value)

        # Ensure the index entry exists and possibly widen its type.
        idx = await _get_or_create_index(session, space_id=space_id, prop_name=prop_name)
        if idx.prop_type != inferred:
            widened = _widen(idx.prop_type, inferred)
            if widened != idx.prop_type:
                idx.prop_type = widened

        idx.node_count = max(idx.node_count, 1)  # will be recalculated by maintenance

        # Write value rows.
        effective_type = idx.prop_type
        if effective_type == PropertyType.MULTI and isinstance(raw_value, list):
            for item in raw_value:
                await _insert_value(session, node_id, space_id, prop_name, item, PropertyType.TEXT)
        else:
            await _insert_value(session, node_id, space_id, prop_name, raw_value, effective_type)

    await session.flush()


async def recalculate_properties(
    session: AsyncSession,
    *,
    space_id: uuid.UUID | str | None = None,
) -> dict[str, int]:
    """Rebuild the property projection for every indexed document.

    Normal writes keep ``property_values`` in step with each document's
    frontmatter, but two situations leave the projection stale and need a
    full pass: a bulk import that added new property dimensions, and a
    change to the type-inference rules. Rather than re-reading files from
    storage, this walks the ``Frontmatter`` rows the parse pipeline already
    persisted -- the parsed mapping is the single source of truth, so the
    rebuild is fast and cannot drift from what the document actually says.

    For ``.base`` payloads the structural keys (``kind`` / ``rows`` /
    ``fields``) describe the file's shape, not filterable properties, so they
    are excluded -- matching what the parse pipeline stores at import time.

    Args:
        session: database session (caller owns the commit boundary).
        space_id: restrict the rebuild to one library. ``None`` rebuilds
            every document the caller can reach.

    Returns:
        dict[str, int]: ``{"nodes": N, "properties": M}`` counting documents
            processed and value rows written, for the task's log line.
    """
    from app.models.node import Frontmatter, Node

    sid: uuid.UUID | None = None
    if space_id is not None:
        sid = space_id if isinstance(space_id, uuid.UUID) else uuid.UUID(str(space_id))

    nodes = 0
    properties = 0
    cursor: uuid.UUID | None = None
    while True:
        # Fetch one batch of frontmatter rows, ordered by the node primary key
        # so the keyset cursor advances monotonically. Loading the WHOLE corpus
        # at once would pull every document's JSONB ``data`` into the worker
        # heap simultaneously; on a 2GB host (see deploy/docker-compose.
        # low-memory.yml) that turns a large vault into an OOM. Batching bounds
        # it to _RECALC_BATCH rows, and because ``upsert_properties`` writes
        # through the same session, an ID cursor also sidesteps the hazard of
        # mutating rows a live result cursor is still iterating.
        stmt = (
            select(Frontmatter, Node.id, Node.space_id)
            .join(Node, Node.id == Frontmatter.node_id)
        )
        if cursor is not None:
            stmt = stmt.where(Node.id > cursor)
        if sid is not None:
            stmt = stmt.where(Node.space_id == sid)
        stmt = stmt.order_by(Node.id).limit(_RECALC_BATCH)

        rows = (await session.execute(stmt)).all()
        if not rows:
            break

        for fm, node_id, node_space_id in rows:
            data = fm.data or {}
            if fm.base_kind is not None:
                props = {k: v for k, v in data.items() if k not in {"kind", "rows", "fields"}}
            else:
                props = dict(data)
            if props:
                await upsert_properties(
                    session,
                    node_id=node_id,
                    space_id=node_space_id,
                    properties=props,
                )
                nodes += 1
                properties += len(props)
            # Advance the keyset on EVERY row, not only the ones with
            # properties: a batch whose trailing rows are all empty must still
            # move the cursor past them, or the next iteration re-reads the
            # same rows forever.
            cursor = node_id

    await session.flush()
    logger.info(
        "property recalculation: %d nodes, %d property rows", nodes, properties
    )
    return {"nodes": nodes, "properties": properties}


async def _get_or_create_index(
    session: AsyncSession,
    *,
    space_id: uuid.UUID,
    prop_name: str,
) -> PropertyIndex:
    """Fetch or create a PropertyIndex row.

    Args:
        session: database session.
        space_id: owning space.
        prop_name: the property key.

    Returns:
        PropertyIndex: the existing or newly created row.
    """
    stmt = select(PropertyIndex).where(
        PropertyIndex.space_id == space_id,
        PropertyIndex.prop_name == prop_name,
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is not None:
        return row
    new = PropertyIndex(
        id=uuid.uuid4(),
        space_id=space_id,
        prop_name=prop_name,
        prop_type=PropertyType.TEXT,
        node_count=0,
    )
    session.add(new)
    await session.flush()
    return new


async def _insert_value(
    session: AsyncSession,
    node_id: uuid.UUID,
    space_id: uuid.UUID,
    prop_name: str,
    raw_value: Any,
    prop_type: PropertyType,
) -> None:
    """Insert one PropertyValue row with the correct typed column.

    Args:
        session: database session.
        node_id: owning node.
        space_id: owning space.
        prop_name: property key.
        raw_value: the value to store.
        prop_type: which typed column to populate.
    """
    pv = PropertyValue(
        id=uuid.uuid4(),
        node_id=node_id,
        space_id=space_id,
        prop_name=prop_name,
    )

    if prop_type == PropertyType.BOOL:
        if isinstance(raw_value, bool):
            pv.value_bool = raw_value
        elif isinstance(raw_value, str):
            pv.value_bool = raw_value.lower() == "true"
        else:
            pv.value_text = str(raw_value)
    elif prop_type == PropertyType.NUMBER:
        try:
            pv.value_num = float(raw_value)
        except (ValueError, TypeError):
            pv.value_text = str(raw_value)
    elif prop_type == PropertyType.DATE:
        if not isinstance(raw_value, date | datetime):
            parsed = _try_parse_date(str(raw_value))
        else:
            parsed = raw_value
        if isinstance(parsed, datetime):
            pv.value_date = parsed.date()
            pv.value_datetime = parsed
        elif isinstance(parsed, date):
            pv.value_date = parsed
        else:
            pv.value_text = str(raw_value)
    else:
        # TEXT / SELECT / fallback
        pv.value_text = str(raw_value)[:500]

    session.add(pv)


# ---------------------------------------------------------------------------
# Date parsing
# ---------------------------------------------------------------------------

def _try_parse_date(value: str) -> date | datetime | None:
    """Attempt to parse an ISO-8601 date or datetime string.

    Args:
        value: the string to parse.

    Returns:
        date | datetime | None: parsed value, or None on failure.
    """
    # Try datetime first (more specific).
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(value[:19], fmt)
        except ValueError:
            continue
    # Try date.
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None
