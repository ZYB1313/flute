"""Declarative base and shared model mixins.

Alembic imports this module so ``target_metadata`` sees every mapped
class. New model files must be re-exported from ``app/models/__init__.py``
(batch 3), which Alembic's env.py imports in turn.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, MetaData, Uuid, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

__all__ = ["Base", "TimestampMixin", "UUIDPkMixin", "naming_convention"]

# Explicit constraint names make Alembic autogenerate emit stable,
# reversible migrations. Without a convention, SQLAlchemy derives names
# from a hash of the metadata object, so the same schema produces
# different names between runs and downgrade scripts drift.
naming_convention: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Declarative base for all ORM models.

    The naming convention must be attached to ``MetaData`` -- there is no
    ``metadata_naming_convention`` class attribute in SQLAlchemy, so
    setting one on the class would be silently ignored.
    """

    metadata = MetaData(naming_convention=naming_convention)

    def to_dict(self) -> dict[str, Any]:
        """Render column values as a plain dict, for logging and debugging.

        Returns:
            dict[str, Any]: column name to value.
        """
        return {name: getattr(self, name) for name in self.__table__.columns.keys()}


class UUIDPkMixin:
    """Adds a UUID primary key generated client-side.

    Client-side generation matters here: the id is known before the
    INSERT, so services can wire relationships and log identifiers
    without waiting for a round trip.

    ``Uuid`` rather than ``postgresql.UUID``: it renders as native UUID
    on PostgreSQL and as CHAR(32) on SQLite, so the test suite can build
    the same schema without a dialect-specific branch.
    """

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="surrogate primary key",
    )


class TimestampMixin:
    """Adds created_at / updated_at maintained by the database.

    ``server_default`` / ``onupdate`` push the clock to PostgreSQL, so the
    values stay correct for rows written by migrations or scripts that
    bypass the ORM.

    This mixin intentionally does NOT declare ``__table_args__``. A mixin
    that does would be silently shadowed by any model defining its own
    ``__table_args__``, which is how index and constraint declarations
    quietly disappear.
    """

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
