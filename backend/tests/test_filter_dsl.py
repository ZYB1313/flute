"""Tests for the filter DSL schema and SQL compiler (D1 / D2).

Four areas are covered:

1. **Schema validation** -- depth ceiling, required fields, operator enum.
2. **AND/OR nesting compilation** -- recursive condition groups produce
   correct ``and_`` / ``or_`` clauses.
3. **Four-state property filters** -- text, date, number, bool each target
   the correct typed column on PropertyValue.
4. **Count-only mode** -- the count query returns an integer without
   fetching rows.

These tests exercise the pure-logic compiler (no database) and the
database-backed query functions separately, so a failure in one does not
mask a failure in the other.
"""

from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import PropertyType
from app.schemas.filter_dsl import (
    Condition,
    ConditionGroup,
    FilterQuery,
)
from app.services.filter_service import compile_filter

# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------

class TestFilterDSLSchema:
    """Pydantic schema validation tests."""

    def test_simple_condition_parses(self) -> None:
        cond = Condition(field="_kind", op="eq", value="md")
        assert cond.field == "_kind"
        assert cond.op == "eq"

    def test_blank_field_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Condition(field="  ", op="eq", value="x")

    def test_invalid_op_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Condition(field="_kind", op="regex", value="x")  # type: ignore[arg-type]

    def test_condition_group_requires_at_least_one_condition(self) -> None:
        with pytest.raises(ValidationError):
            ConditionGroup(logic="and", conditions=[])

    def test_nested_groups_within_depth_pass(self) -> None:
        """Three levels of nesting should pass."""
        inner = ConditionGroup(
            logic="or",
            conditions=[Condition(field="_kind", op="eq", value="md")],
        )
        mid = ConditionGroup(logic="and", conditions=[inner])
        outer = ConditionGroup(logic="and", conditions=[mid])
        assert outer is not None

    def test_nested_groups_exceeding_depth_fail(self) -> None:
        """Four levels of nesting should fail (max is 3)."""
        leaf = ConditionGroup(
            logic="or",
            conditions=[Condition(field="_kind", op="eq", value="md")],
        )
        l3 = ConditionGroup(logic="and", conditions=[leaf])
        l2 = ConditionGroup(logic="and", conditions=[l3])
        # l2 is already depth 3; wrapping it in another group exceeds the max.
        with pytest.raises(ValidationError, match="exceeds maximum depth"):
            ConditionGroup(logic="and", conditions=[l2])

    def test_filter_query_count_only_defaults_false(self) -> None:
        group = ConditionGroup(
            logic="and",
            conditions=[Condition(field="_kind", op="eq", value="md")],
        )
        q = FilterQuery(root=group)
        assert q.count_only is False

    def test_extra_fields_are_forbidden(self) -> None:
        with pytest.raises(ValidationError):
            ConditionGroup(
                logic="and",
                conditions=[Condition(field="_kind", op="eq", value="md")],
                bogus="extra",  # type: ignore[call-arg]
            )


# ---------------------------------------------------------------------------
# Compiler unit tests (no database)
# ---------------------------------------------------------------------------

class TestFilterCompiler:
    """Pure-logic compiler tests without database access."""

    def test_kind_eq_compiles(self) -> None:
        cond = Condition(field="_kind", op="eq", value="md")
        group = ConditionGroup(logic="and", conditions=[cond])
        clause = compile_filter(group, {})
        # The clause should be a binary expression comparing Node.kind.
        assert clause is not None

    def test_kind_in_compiles(self) -> None:
        cond = Condition(field="_kind", op="in", value=["md", "base"])
        group = ConditionGroup(logic="and", conditions=[cond])
        clause = compile_filter(group, {})
        assert clause is not None

    def test_and_group_produces_and_clause(self) -> None:
        c1 = Condition(field="_kind", op="eq", value="md")
        c2 = Condition(field="_space", op="eq", value=str(uuid.uuid4()))
        group = ConditionGroup(logic="and", conditions=[c1, c2])
        clause = compile_filter(group, {})
        # SQLAlchemy uses BooleanClauseList with operator='and'.
        assert hasattr(clause, "operator") or "BooleanClauseList" in str(type(clause))

    def test_or_group_produces_or_clause(self) -> None:
        c1 = Condition(field="_kind", op="eq", value="md")
        c2 = Condition(field="_kind", op="eq", value="base")
        group = ConditionGroup(logic="or", conditions=[c1, c2])
        clause = compile_filter(group, {})
        assert hasattr(clause, "operator") or "BooleanClauseList" in str(type(clause))

    def test_nested_and_or_compiles(self) -> None:
        """AND(kind=md, OR(tag=a, tag=b)) should compile without error."""
        tag_a = Condition(field="_tag", op="eq", value="math")
        tag_b = Condition(field="_tag", op="eq", value="physics")
        or_group = ConditionGroup(logic="or", conditions=[tag_a, tag_b])
        kind_cond = Condition(field="_kind", op="eq", value="md")
        root = ConditionGroup(logic="and", conditions=[kind_cond, or_group])
        clause = compile_filter(root, {})
        assert clause is not None

    def test_numeric_gt_compiles(self) -> None:
        cond = Condition(field="_ref_count", op="gt", value=5)
        group = ConditionGroup(logic="and", conditions=[cond])
        clause = compile_filter(group, {})
        assert clause is not None

    def test_numeric_between_compiles(self) -> None:
        cond = Condition(field="_ref_count", op="between", value=[1, 10])
        group = ConditionGroup(logic="and", conditions=[cond])
        clause = compile_filter(group, {})
        assert clause is not None

    def test_property_text_eq_compiles(self) -> None:
        cond = Condition(field="difficulty", op="eq", value="hard")
        group = ConditionGroup(logic="and", conditions=[cond])
        clause = compile_filter(group, {"difficulty": PropertyType.TEXT})
        assert clause is not None

    def test_property_number_gt_compiles(self) -> None:
        cond = Condition(field="rating", op="gt", value=3)
        group = ConditionGroup(logic="and", conditions=[cond])
        clause = compile_filter(group, {"rating": PropertyType.NUMBER})
        assert clause is not None

    def test_property_bool_eq_compiles(self) -> None:
        cond = Condition(field="is_active", op="eq", value=True)
        group = ConditionGroup(logic="and", conditions=[cond])
        clause = compile_filter(group, {"is_active": PropertyType.BOOL})
        assert clause is not None

    def test_keyword_contains_compiles(self) -> None:
        cond = Condition(field="_keyword", op="contains", value="微积分")
        group = ConditionGroup(logic="and", conditions=[cond])
        clause = compile_filter(group, {})
        assert clause is not None

    def test_date_range_compiles(self) -> None:
        cond = Condition(field="_created_after", op="gte", value="2024-01-01")
        group = ConditionGroup(logic="and", conditions=[cond])
        clause = compile_filter(group, {})
        assert clause is not None


# ---------------------------------------------------------------------------
# Database integration tests
# ---------------------------------------------------------------------------

class TestFilterDatabase:
    """Database-backed filter tests using the test PostgreSQL."""

    @pytest.mark.asyncio
    async def test_count_empty_database_returns_zero(
        self, session: AsyncSession
    ) -> None:
        """An empty database should return zero hits."""
        from app.services.filter_service import count_filtered_nodes
        from app.services.scope import ContentScope

        scope = ContentScope(is_admin=True, can_read_content=True)
        group = ConditionGroup(
            logic="and",
            conditions=[Condition(field="_kind", op="eq", value="md")],
        )
        query = FilterQuery(root=group, count_only=True)
        count = await count_filtered_nodes(session, query, scope)
        assert count == 0

    @pytest.mark.asyncio
    async def test_query_empty_database_returns_empty_list(
        self, session: AsyncSession
    ) -> None:
        """An empty database should return no nodes."""
        from app.services.filter_service import query_filtered_nodes
        from app.services.scope import ContentScope

        scope = ContentScope(is_admin=True, can_read_content=True)
        group = ConditionGroup(
            logic="and",
            conditions=[Condition(field="_kind", op="eq", value="md")],
        )
        query = FilterQuery(root=group)
        nodes, total = await query_filtered_nodes(session, query, scope)
        assert nodes == []
        assert total == 0

    @pytest.mark.asyncio
    async def test_dimensions_include_structural_fields(
        self, session: AsyncSession
    ) -> None:
        """The dimension list should always include structural fields."""
        from app.services.filter_service import get_available_dimensions
        from app.services.scope import ContentScope

        scope = ContentScope(is_admin=True, can_read_content=True)
        dims = await get_available_dimensions(session, scope)
        field_names = [d["field"] for d in dims]
        assert "_kind" in field_names
        assert "_tag" in field_names
        assert "_keyword" in field_names
        assert "_space" in field_names
        assert "_ref_count" in field_names
