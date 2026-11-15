"""Filter DSL schemas (D1 / D2).

The frontend builds a tree of conditions -- ``kind == 'md' AND (tag IN
['math'] OR rating > 3)`` -- and posts it as JSON. This module defines the
wire shape and, crucially, enforces a **depth ceiling** at parse time so a
malicious or buggy client cannot submit a 50-level nesting that produces a
stack overflow in the SQL compiler.

Why Pydantic validators rather than a runtime check in the service:

* The error surfaces as a 422 with field paths, not a 500 from recursion.
* The service can trust its input is bounded, which simplifies the compiler.
* The same schema is reused by the view-save endpoint, so saved views are
  also guaranteed to be within bounds.

The three condition value types (``str``, ``float``, ``bool``) map to the
four typed columns on :class:`app.models.property_index.PropertyValue`.
Dates arrive as ISO strings and are parsed by the service, not here, because
Pydantic's date coercion would silently accept ``"2024-13-01"`` as
``2025-01-01`` and we want explicit control over that failure.
"""

from __future__ import annotations

from typing import Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

__all__ = [
    "MAX_FILTER_DEPTH",
    "Condition",
    "ConditionGroup",
    "FilterQuery",
]

#: Maximum nesting depth for condition groups. Three levels cover every
#: realistic UI composition (top-level AND of per-dimension OR groups) while
#: making stack-overflow attacks impossible. Raising this requires updating
#: the recursive CTE in the SQL compiler as well.
MAX_FILTER_DEPTH: int = 3


class Condition(BaseModel):
    """A single leaf predicate.

    Attributes:
        field: the dimension name. Reserved names (``_kind``, ``_tag``,
            ``_keyword``, ``_space``, ``_created_after``, ``_created_before``,
            ``_author``, ``_ref_count``) are handled specially by the
            compiler; anything else is matched against ``PropertyIndex``.
        op: comparison operator. ``eq`` / ``ne`` / ``gt`` / ``gte`` / ``lt``
            / ``lte`` / ``in`` / ``contains`` / ``between``. Not every
            operator is valid for every type; the service rejects mismatches.
        value: the right-hand side. Type depends on the field and operator.
    """

    model_config = ConfigDict(extra="forbid")

    field: str = Field(min_length=1, max_length=200)
    op: Literal[
        "eq", "ne", "gt", "gte", "lt", "lte", "in", "contains", "between"
    ] = "eq"
    value: Any = None

    @field_validator("field")
    @classmethod
    def _strip_field(cls, v: str) -> str:
        """Reject blank field names after stripping.

        Args:
            v: raw field value.

        Returns:
            str: stripped field name.

        Raises:
            ValueError: when the result is empty.
        """
        stripped = v.strip()
        if not stripped:
            raise ValueError("field must not be blank")
        return stripped


# Forward reference resolved below via model_rebuild.
_ConditionOrGroup = Union[Condition, "ConditionGroup"]


class ConditionGroup(BaseModel):
    """An AND/OR node that nests conditions or further groups.

    Attributes:
        logic: ``and`` or ``or``.
        conditions: child predicates. At least one is required so an empty
            group cannot silently match everything.
    """

    model_config = ConfigDict(extra="forbid")

    logic: Literal["and", "or"] = "and"
    conditions: list[_ConditionOrGroup] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_depth(self) -> ConditionGroup:
        """Enforce the nesting ceiling.

        Returns:
            ConditionGroup: self, if within bounds.

        Raises:
            ValueError: when nesting exceeds MAX_FILTER_DEPTH.
        """
        depth = _measure_depth(self)
        if depth > MAX_FILTER_DEPTH:
            raise ValueError(
                f"filter nesting exceeds maximum depth of {MAX_FILTER_DEPTH}"
            )
        return self


# Resolve the forward reference now that ConditionGroup is defined.
ConditionGroup.model_rebuild()


class FilterQuery(BaseModel):
    """Top-level filter request body.

    Attributes:
        root: the outermost condition group. Always a group so the wire
            format is uniform; a single-condition filter wraps it in a
            one-element AND.
        count_only: when True, the service returns only the hit count
            without fetching rows. Used by the sidebar to show live counts
            next to each dimension value.
    """

    model_config = ConfigDict(extra="forbid")

    root: ConditionGroup
    count_only: bool = False


def _measure_depth(group: ConditionGroup, current: int = 1) -> int:
    """Recursively measure the maximum nesting depth of a condition tree.

    Args:
        group: the node to measure.
        current: depth accumulated so far.

    Returns:
        int: the deepest level reached.
    """
    max_child = 0
    for child in group.conditions:
        if isinstance(child, ConditionGroup):
            max_child = max(max_child, _measure_depth(child, current + 1))
    return max(current, max_child)
