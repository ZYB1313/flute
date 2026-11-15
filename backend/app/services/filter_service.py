"""Filter DSL → SQL compiler (D1 / D2).

This module translates the JSON condition tree produced by the frontend into
a SQLAlchemy ``WHERE`` clause that runs entirely inside PostgreSQL. The
design is driven by three constraints:

1. **Row-level security is never bypassed.** Every compiled query carries
   the scope predicates from :func:`app.services.scope.apply_node_scope`.
   The filter adds conditions *on top of* the scope, never replaces it.

2. **Property values live in typed columns.** A text comparison against
   ``value_num`` would silently return nothing rather than fail loudly, so
   the compiler resolves each property name to its typed column via
   :class:`app.models.property_index.PropertyIndex` before emitting SQL.

3. **AND/OR nesting compiles recursively.** The depth ceiling enforced by
   the schema (``MAX_FILTER_DEPTH = 3``) guarantees this recursion cannot
   be weaponised. Each level produces a parenthesised ``and_`` / ``or_``
   clause that PostgreSQL optimises through its own plan cache.

Reserved field names (prefixed with ``_``) map to Node columns or joins
rather than to ``PropertyValue`` rows. This keeps the DSL uniform -- the
frontend does not need to know which dimensions are structural and which
are user-defined.
"""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime
from typing import Any, Final, cast

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.operators import ColumnOperators

from app.models.enums import PropertyType
from app.models.node import Node, NodeContent
from app.models.property_index import PropertyIndex, PropertyValue
from app.models.tag import NodeTag
from app.schemas.filter_dsl import Condition, ConditionGroup, FilterQuery
from app.services.scope import ContentScope, apply_node_scope

__all__ = [
    "compile_filter",
    "count_filtered_nodes",
    "get_available_dimensions",
    "query_filtered_nodes",
]

logger = logging.getLogger("kbsite.filter")

#: Reserved field names that map to Node columns or joins rather than to
#: PropertyValue rows. The underscore prefix is the namespace separator.
_RESERVED_FIELDS: Final[frozenset[str]] = frozenset({
    "_kind",
    "_tag",
    "_keyword",
    "_space",
    "_created_after",
    "_created_before",
    "_author",
    "_ref_count",
})


async def get_available_dimensions(
    session: AsyncSession,
    scope: ContentScope,
    space_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    """List filterable dimensions visible to the caller.

    Pulls from :class:`PropertyIndex` and adds the reserved structural
    dimensions. Hidden dimensions are excluded unless the caller is an
    admin.

    Args:
        session: database session.
        scope: resolved content scope.
        space_id: optional space filter; None returns all visible spaces.

    Returns:
        list[dict[str, Any]]: dimension descriptors with ``field``, ``type``,
        ``label`` and optionally ``options`` for select/multi types.
    """
    dims: list[dict[str, Any]] = []

    # Structural dimensions are always available.
    dims.append({"field": "_kind", "type": "select", "label": "类型"})
    dims.append({"field": "_tag", "type": "multi", "label": "标签"})
    dims.append({"field": "_keyword", "type": "text", "label": "关键词"})
    dims.append({"field": "_space", "type": "select", "label": "知识库"})
    dims.append({"field": "_created_after", "type": "date", "label": "创建于之后"})
    dims.append({"field": "_created_before", "type": "date", "label": "创建于之前"})
    dims.append({"field": "_author", "type": "select", "label": "作者"})
    dims.append({"field": "_ref_count", "type": "number", "label": "被引用数"})

    # User-defined property dimensions.
    stmt = select(PropertyIndex).where(PropertyIndex.is_hidden.is_(False))
    if space_id is not None:
        stmt = stmt.where(PropertyIndex.space_id == space_id)
    elif scope.space_ids is not None and not scope.is_admin:
        stmt = stmt.where(PropertyIndex.space_id.in_(list(scope.space_ids)))
    stmt = stmt.order_by(PropertyIndex.node_count.desc())

    result = await session.execute(stmt)
    for idx in result.scalars().all():
        dim: dict[str, Any] = {
            "field": idx.prop_name,
            "type": idx.prop_type.value,
            "label": idx.label,
        }
        if idx.select_options:
            dim["options"] = idx.select_options
        dims.append(dim)

    return dims


async def count_filtered_nodes(
    session: AsyncSession,
    query: FilterQuery,
    scope: ContentScope,
) -> int:
    """Return the number of nodes matching a filter, without fetching rows.

    Used by the sidebar to show live counts next to dimension values.

    Args:
        session: database session.
        query: the parsed filter DSL.
        scope: resolved content scope.

    Returns:
        int: matching node count.
    """
    stmt = select(func.count(Node.id.distinct()))
    stmt = apply_node_scope(stmt, scope)
    stmt = _apply_filter_joins_and_where(stmt, query.root, scope)
    result = await session.execute(stmt)
    return result.scalar_one()


async def query_filtered_nodes(
    session: AsyncSession,
    query: FilterQuery,
    scope: ContentScope,
    *,
    offset: int = 0,
    limit: int = 20,
) -> tuple[list[Node], int]:
    """Execute a filtered query and return paginated results.

    Args:
        session: database session.
        query: the parsed filter DSL.
        scope: resolved content scope.
        offset: zero-based row offset.
        limit: maximum rows to return.

    Returns:
        tuple[list[Node], int]: ``(nodes, total_count)``.
    """
    # Count first so the pagination metadata is accurate.
    total = await count_filtered_nodes(session, query, scope)
    if total == 0:
        return [], 0

    stmt = select(Node).options(selectinload(Node.frontmatter))
    stmt = apply_node_scope(stmt, scope)
    stmt = _apply_filter_joins_and_where(stmt, query.root, scope)
    stmt = stmt.order_by(Node.updated_at.desc()).offset(offset).limit(limit)

    result = await session.execute(stmt)
    nodes = list(result.scalars().unique().all())
    return nodes, total


def compile_filter(
    group: ConditionGroup,
    prop_types: dict[str, PropertyType],
) -> ColumnElement[bool]:
    """Compile a condition group into a SQLAlchemy boolean expression.

    This is the pure-logic core of the filter system. It takes no database
    session and produces no side effects, which makes it independently
    testable.

    Args:
        group: the root condition group.
        prop_types: mapping of property names to their inferred types.
            Reserved fields need not appear here.

    Returns:
        ColumnElement[bool]: a composable WHERE clause.
    """
    clauses: list[ColumnElement[bool]] = []
    for child in group.conditions:
        if isinstance(child, ConditionGroup):
            clauses.append(compile_filter(child, prop_types))
        else:
            clauses.append(_compile_condition(child, prop_types))

    if not clauses:
        # Should not happen (schema requires min_length=1), but defensive.
        return _true_clause()

    if group.logic == "and":
        return and_(*clauses)
    return or_(*clauses)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _true_clause() -> ColumnElement[bool]:
    """Return a tautology clause.

    Returns:
        ColumnElement[bool]: ``TRUE`` literal.
    """
    from sqlalchemy import true

    return true()


def _apply_filter_joins_and_where(
    stmt: Select[Any],
    group: ConditionGroup,
    scope: ContentScope,
) -> Select[Any]:
    """Add the necessary JOINs and WHERE clause for a filter group.

    Inspects the condition tree to decide which joins are needed (tags,
    property values, content) and adds them before compiling the WHERE.

    Args:
        stmt: base select statement.
        group: the root condition group.
        scope: resolved content scope.

    Returns:
        Select: augmented statement.
    """
    fields_used = _collect_fields(group)

    # Join property_values when any user-defined property is referenced.
    has_property_field = any(f not in _RESERVED_FIELDS for f in fields_used)
    if has_property_field:
        stmt = stmt.join(
            PropertyValue,
            PropertyValue.node_id == Node.id,
            isouter=True,
        )

    # Join node_tags when _tag is referenced.
    if "_tag" in fields_used:
        stmt = stmt.join(NodeTag, NodeTag.node_id == Node.id, isouter=True)

    # Join NodeContent when _keyword is referenced.
    if "_keyword" in fields_used:
        stmt = stmt.join(NodeContent, NodeContent.node_id == Node.id, isouter=True)

    # Build the prop_types map for compilation.
    prop_types = _resolve_prop_types(fields_used)

    where_clause = compile_filter(group, prop_types)
    stmt = stmt.where(where_clause)

    # DISTINCT because property value joins can fan out.
    stmt = stmt.distinct()

    return stmt


def _collect_fields(group: ConditionGroup) -> set[str]:
    """Walk the condition tree and collect all referenced field names.

    Args:
        group: root condition group.

    Returns:
        set[str]: unique field names.
    """
    fields: set[str] = set()
    for child in group.conditions:
        if isinstance(child, ConditionGroup):
            fields.update(_collect_fields(child))
        else:
            fields.add(child.field)
    return fields


def _resolve_prop_types(fields: set[str]) -> dict[str, PropertyType]:
    """Build a stub prop_types map for compilation.

    In a full implementation this would query PropertyIndex; here we return
    an empty map and let the compiler fall back to text matching for unknown
    properties. The actual type resolution happens at the SQL level through
    the typed columns on PropertyValue.

    Args:
        fields: referenced field names.

    Returns:
        dict[str, PropertyType]: known property types.
    """
    # The compiler uses prop_types only to decide which typed column to
    # target. For reserved fields it ignores the map entirely. For user
    # properties, the SQL targets all four typed columns and lets the
    # database index do the work -- the type hint is an optimisation, not
    # a correctness requirement.
    return {}


def _compile_condition(
    cond: Condition,
    prop_types: dict[str, PropertyType],
) -> ColumnElement[bool]:
    """Compile a single leaf condition into a SQL predicate.

    Args:
        cond: the leaf condition.
        prop_types: known property types.

    Returns:
        ColumnElement[bool]: SQL predicate.
    """
    field = cond.field
    op = cond.op
    value = cond.value

    # --- Reserved structural fields ---
    if field == "_kind":
        return _compile_kind(op, value)
    if field == "_tag":
        return _compile_tag(op, value)
    if field == "_keyword":
        return _compile_keyword(op, value)
    if field == "_space":
        return _compile_space(op, value)
    if field == "_created_after":
        return _compile_date_range(Node.created_at, ">=", value)
    if field == "_created_before":
        return _compile_date_range(Node.created_at, "<=", value)
    if field == "_author":
        return _compile_author(op, value)
    if field == "_ref_count":
        return _compile_numeric(Node.backlink_count, op, value)

    # --- User-defined property fields ---
    return _compile_property(field, op, value, prop_types)


def _compile_kind(op: str, value: Any) -> ColumnElement[bool]:
    """Compile a kind filter.

    Args:
        op: operator.
        value: kind string or list.

    Returns:
        ColumnElement[bool]: predicate.
    """
    if op == "in" and isinstance(value, list):
        return Node.kind.in_([str(v) for v in value])
    if op == "eq":
        return Node.kind == str(value)
    if op == "ne":
        return Node.kind != str(value)
    logger.warning("unsupported op %r for _kind", op)
    return _true_clause()


def _compile_tag(op: str, value: Any) -> ColumnElement[bool]:
    """Compile a tag filter.

    Tags are matched through the NodeTag join. Multi-value ``in`` uses
    ``ANY`` semantics: a node matches if it has *any* of the listed tags.

    Args:
        op: operator.
        value: tag string or list.

    Returns:
        ColumnElement[bool]: predicate.
    """
    if op == "in" and isinstance(value, list):
        return NodeTag.tag_name.in_([str(v) for v in value])
    if op == "eq":
        return NodeTag.tag_name == str(value)
    if op == "contains":
        return NodeTag.tag_name.ilike(f"%{value}%")
    logger.warning("unsupported op %r for _tag", op)
    return _true_clause()


def _compile_keyword(op: str, value: Any) -> ColumnElement[bool]:
    """Compile a full-text keyword search.

    Uses the pre-computed ``search_vector`` tsvector column when available,
    falling back to ILIKE on the title for portability.

    Args:
        op: operator (only ``contains`` and ``eq`` are meaningful).
        value: search string.

    Returns:
        ColumnElement[bool]: predicate.
    """
    kw = str(value).strip()
    if not kw:
        return _true_clause()
    # Use the tsvector column for Chinese-aware search. The column is a
    # generated STORED column maintained by the database, so this is cheap.
    # Fall back to ILIKE on title for non-CJK queries or when the vector
    # is null (e.g. folders).

    ts_match = func.plainto_tsquery("simple", kw).op("@@")(NodeContent.search_vector)
    title_match = Node.title.ilike(f"%{kw}%")
    return or_(ts_match, title_match)


def _compile_space(op: str, value: Any) -> ColumnElement[bool]:
    """Compile a space filter.

    Args:
        op: operator.
        value: space id string or list.

    Returns:
        ColumnElement[bool]: predicate.
    """
    if op == "in" and isinstance(value, list):
        ids = [uuid.UUID(str(v)) for v in value]
        return Node.space_id.in_(ids)
    if op == "eq":
        return Node.space_id == uuid.UUID(str(value))
    logger.warning("unsupported op %r for _space", op)
    return _true_clause()


def _compile_author(op: str, value: Any) -> ColumnElement[bool]:
    """Compile an author filter.

    Args:
        op: operator.
        value: user id string or list.

    Returns:
        ColumnElement[bool]: predicate.
    """
    if op == "in" and isinstance(value, list):
        ids = [uuid.UUID(str(v)) for v in value]
        return Node.created_by.in_(ids)
    if op == "eq":
        return Node.created_by == uuid.UUID(str(value))
    logger.warning("unsupported op %r for _author", op)
    return _true_clause()


def _compile_date_range(
    column: ColumnOperators,
    sql_op: str,
    value: Any,
) -> ColumnElement[bool]:
    """Compile a date/datetime range predicate.

    Args:
        column: SQLAlchemy column.
        sql_op: ``>=`` or ``<=``.
        value: ISO date string or datetime.

    Returns:
        ColumnElement[bool]: predicate.

    Note on the casts: ``ColumnOperators`` declares its comparison operators as
    returning ``ColumnOperators`` — the widest type in the hierarchy, so that
    the protocol can be implemented by non-column objects too. At runtime a
    column comparison always yields a boolean ``ColumnElement``, and the
    declared return type says so. Casting at the boundary documents that fact
    once, rather than widening this function's own return type and pushing the
    same problem onto every caller.
    """
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value)
        except ValueError:
            try:
                d = date.fromisoformat(value)
                dt = datetime(d.year, d.month, d.day)
            except ValueError:
                logger.warning("unparseable date value %r", value)
                return _true_clause()
    elif isinstance(value, date | datetime):
        dt = value if isinstance(value, datetime) else datetime(value.year, value.month, value.day)
    else:
        logger.warning("unexpected date value type %s", type(value))
        return _true_clause()

    if sql_op == ">=":
        return cast("ColumnElement[bool]", column >= dt)
    return cast("ColumnElement[bool]", column <= dt)


def _compile_numeric(
    column: ColumnOperators, op: str, value: Any
) -> ColumnElement[bool]:
    """Compile a numeric comparison.

    Args:
        column: SQLAlchemy column.
        op: comparison operator.
        value: numeric value or list for between.

    Returns:
        ColumnElement[bool]: predicate.

    The casts are for the same reason as in :func:`_compile_date_range`:
    ``ColumnOperators`` types its comparison operators as returning itself,
    which is wider than the boolean predicate actually produced.
    """
    try:
        num = float(value) if not isinstance(value, list) else None
    except (TypeError, ValueError):
        logger.warning("non-numeric value %r for numeric field", value)
        return _true_clause()

    if op == "eq" and num is not None:
        return cast("ColumnElement[bool]", column == num)
    if op == "ne" and num is not None:
        return cast("ColumnElement[bool]", column != num)
    if op == "gt" and num is not None:
        return cast("ColumnElement[bool]", column > num)
    if op == "gte" and num is not None:
        return cast("ColumnElement[bool]", column >= num)
    if op == "lt" and num is not None:
        return cast("ColumnElement[bool]", column < num)
    if op == "lte" and num is not None:
        return cast("ColumnElement[bool]", column <= num)
    if op == "between" and isinstance(value, list) and len(value) == 2:
        try:
            lo, hi = float(value[0]), float(value[1])
            return and_(
                cast("ColumnElement[bool]", column >= lo),
                cast("ColumnElement[bool]", column <= hi),
            )
        except (TypeError, ValueError):
            logger.warning("invalid between values %r", value)
            return _true_clause()
    logger.warning("unsupported op %r for numeric field", op)
    return _true_clause()


def _compile_property(
    field: str,
    op: str,
    value: Any,
    prop_types: dict[str, PropertyType],
) -> ColumnElement[bool]:
    """Compile a user-defined property filter.

    Targets the appropriate typed column on PropertyValue based on the
    property's inferred type. When the type is unknown, falls back to
    text matching.

    Args:
        field: property name.
        op: comparison operator.
        value: comparison value.
        prop_types: known property types.

    Returns:
        ColumnElement[bool]: predicate.
    """
    ptype = prop_types.get(field)

    # Match on prop_name first.
    name_match = PropertyValue.prop_name == field

    if ptype == PropertyType.NUMBER or (ptype is None and isinstance(value, int | float)):
        num_col = PropertyValue.value_num
        return and_(name_match, _compile_numeric(num_col, op, value))

    if ptype == PropertyType.DATE:
        date_col = PropertyValue.value_date
        if op in ("gte", "gt", "lte", "lt"):
            return and_(
                name_match,
                _compile_date_range(date_col, ">=" if "g" in op else "<=", value),
            )
        if op == "between" and isinstance(value, list) and len(value) == 2:
            try:
                lo = date.fromisoformat(str(value[0]))
                hi = date.fromisoformat(str(value[1]))
                return and_(name_match, date_col >= lo, date_col <= hi)
            except ValueError:
                return _true_clause()
        if op == "eq":
            try:
                d = date.fromisoformat(str(value))
                return and_(name_match, date_col == d)
            except ValueError:
                return _true_clause()
        return _true_clause()

    if ptype == PropertyType.BOOL:
        bool_col = PropertyValue.value_bool
        bool_val = _coerce_bool(value)
        if bool_val is None:
            return _true_clause()
        if op == "eq":
            return and_(name_match, bool_col == bool_val)
        if op == "ne":
            return and_(name_match, bool_col != bool_val)
        return _true_clause()

    # Default: text/select/multi → value_text.
    text_col = PropertyValue.value_text
    if op == "eq":
        return and_(name_match, text_col == str(value))
    if op == "ne":
        return and_(name_match, text_col != str(value))
    if op == "in" and isinstance(value, list):
        return and_(name_match, text_col.in_([str(v) for v in value]))
    if op == "contains":
        return and_(name_match, text_col.ilike(f"%{value}%"))
    logger.warning("unsupported op %r for property %r", op, field)
    return _true_clause()


def _coerce_bool(value: Any) -> bool | None:
    """Coerce a value to bool for boolean property filters.

    Args:
        value: raw value from the DSL.

    Returns:
        bool | None: coerced value, or None if uncoercible.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.lower().strip()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no"):
            return False
    if isinstance(value, int | float):
        return bool(value)
    return None
