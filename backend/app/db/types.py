"""Portable column types shared by every model.

Two problems are solved once here instead of being re-solved (or missed)
in each model file:

* **jsonb vs JSON** -- PostgreSQL gets native ``jsonb`` so frontmatter
  and filter payloads are indexable; other dialects fall back to plain
  ``JSON`` via ``with_variant``. Without the variant the test suite
  cannot build the schema at all, because SQLite has no ``jsonb``.

* **Enum storage** -- SQLAlchemy persists an enum member's *name* by
  default, not its *value*. For a member declared ``MD = "md"`` that
  writes the string ``"MD"`` to the column while the API contract, the
  seed data and the filter DSL all say ``"md"``. Every comparison then
  silently fails and the failure looks like missing data rather than a
  type bug. :func:`str_enum` pins ``values_callable`` so the stored text
  is always the member value.

``native_enum=False`` is deliberate: it renders as VARCHAR + CHECK
instead of a PostgreSQL ENUM type, so adding a member later is an
``ALTER TABLE ... DROP/ADD CONSTRAINT`` rather than the far more
awkward ``ALTER TYPE``, and ``alembic downgrade`` stays trivial.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Final, TypeVar

from sqlalchemy import JSON, BigInteger, Enum, Integer, Text, Uuid
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR

__all__ = ["BigIntPk", "E", "Guid", "JsonDict", "TsVector", "str_enum"]

#: JSON column type: ``jsonb`` on PostgreSQL, ``json`` elsewhere.
JsonDict: Final[Any] = JSON().with_variant(JSONB, "postgresql")

#: Portable UUID column type. Renders as native ``uuid`` on PostgreSQL and
#: ``CHAR(32)`` on SQLite, so every model -- primary keys and foreign keys
#: alike -- uses one type and the test suite builds the same schema without
#: a dialect branch. Always pair with ``as_uuid=True`` semantics (default).
Guid: Final[Any] = Uuid(as_uuid=True)

#: Auto-incrementing 64-bit PK. ``BIGINT`` on PostgreSQL; on SQLite it must
#: degrade to ``INTEGER``, because only an ``INTEGER PRIMARY KEY`` is a
#: rowid alias that auto-increments -- a ``BIGINT PRIMARY KEY`` silently
#: inserts NULL and breaks every test that relies on generated ids.
BigIntPk: Final[Any] = BigInteger().with_variant(Integer, "sqlite")

#: Full-text search vector. Native ``tsvector`` on PostgreSQL (where the
#: generated column and GIN index from migration 0002 live); plain ``TEXT``
#: elsewhere so the schema still builds on SQLite for the test suite. The
#: column is never queried through the ORM on non-PG dialects.
TsVector: Final[Any] = TSVECTOR().with_variant(Text(), "sqlite")

E = TypeVar("E", bound=StrEnum)


def str_enum(enum_type: type[E], *, length: int = 32, name: str | None = None) -> Enum:
    """Build a VARCHAR-backed enum column type storing member *values*.

    The return annotation is plain ``Enum``, not ``Enum[E]``: SQLAlchemy's
    ``Enum`` is not generic at runtime, so a parameterised annotation makes
    mypy report "expects no type arguments". Callers still get value-level
    typing through ``Mapped[SomeStrEnum]`` on the column.

    Args:
        enum_type: a ``StrEnum`` subclass.
        length: VARCHAR width; defaults to 32, enough for every enum here.
        name: constraint name. Defaults to the lower-cased class name,
            which keeps generated DDL stable across Alembic runs.

    Returns:
        Enum: a VARCHAR-backed column type usable in ``mapped_column``.

    Note:
        ``create_constraint=True`` is what makes this safe. Without it
        SQLAlchemy's ``Enum`` emits a bare VARCHAR and relies on
        ``validate_strings`` -- but that check only runs inside the ORM.
        Anything writing through raw SQL (a migration, a psql session, a
        bulk import, a future service that skips the ORM) could store
        ``role='SUPERUSER'`` and every permission comparison would silently
        fail. Verified by inserting an illegal role against a live database
        before and after this fix.
    """
    return Enum(
        enum_type,
        name=name or f"{enum_type.__name__.lower()}_enum",
        native_enum=False,
        length=length,
        create_constraint=True,
        validate_strings=True,
        values_callable=lambda member: [item.value for item in member],
    )
