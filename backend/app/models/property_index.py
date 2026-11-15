"""Property index: the flattened projection that powers filtering (D1 / D6).

Frontmatter lives as one ``jsonb`` document per node, which is ideal for
rendering the properties panel (C3) and hopeless for querying: a single
jsonb containment test cannot express "due date between A and B", "status
in {draft, review}" or "rating > 3" across documents whose values have
different types.

So every scalar property is projected into ``property_values`` with typed
columns -- text, date, number, bool -- and the filter DSL compiles into
plain indexed SQL against those columns. ``property_index`` is the
catalogue of which property names exist, of what type, in which space; it
is what the filter sidebar renders with no manual configuration (D6).

Type inference is recorded as one authoritative decision per
(space, property). When documents disagree -- one writes ``rating: 3``,
another ``rating: "high"`` -- the index keeps the widest compatible type
and the import report notes the conflict, rather than silently coercing or
dropping values.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPkMixin
from app.db.types import Guid, str_enum
from app.models.enums import PropertyType

if TYPE_CHECKING:
    from app.models.node import Node

__all__ = ["PropertyIndex", "PropertyValue"]


class PropertyIndex(UUIDPkMixin, TimestampMixin, Base):
    """A discovered property dimension, scoped to one space.

    Attributes:
        space_id: owning space. Scoped per space because the same property
            name can legitimately mean different things in different
            libraries, and because a filter sidebar must only offer
            dimensions that exist in the space being browsed.
        prop_name: the key as written in frontmatter, e.g. ``难度``.
        prop_type: inferred type, deciding which ``PropertyValue`` column is
            populated and which filter control the UI renders.
        display_name: optional human label, falling back to ``prop_name``.
        node_count: how many nodes carry this property. Dimensions used by
            one stray document sort to the bottom of the sidebar.
        select_options: for ``select``/``multi`` types, the observed value
            set. Populated by the scan so the UI can render a real dropdown
            instead of a free-text box.
        is_hidden: lets an admin suppress a noisy auto-extracted dimension
            without deleting the data.
    """

    __tablename__ = "property_index"
    __table_args__ = (
        UniqueConstraint("space_id", "prop_name", name="uq_property_index_space_prop"),
        Index("ix_property_index_space_type", "space_id", "prop_type"),
        {"comment": "Auto-extracted filter dimensions per space"},
    )

    space_id: Mapped[uuid.UUID] = mapped_column(
        Guid,
        ForeignKey("spaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    prop_name: Mapped[str] = mapped_column(String(200), nullable=False)
    prop_type: Mapped[PropertyType] = mapped_column(
        str_enum(PropertyType),
        nullable=False,
        default=PropertyType.TEXT,
    )
    display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    node_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    select_options: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_hidden: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    # No `values` relationship: PropertyValue rows are matched to an index
    # entry by (space_id, prop_name), and prop_name is not a foreign key.
    # A mapped relationship here would need a composite primaryjoin that
    # SQLAlchemy cannot resolve at configure time, and would fail mapper
    # configuration with a missing reverse_property. Deletion is handled by
    # the space_id / node_id foreign keys instead.

    @property
    def label(self) -> str:
        """The name to show in the filter sidebar.

        Returns:
            str: ``display_name`` when set, otherwise ``prop_name``.
        """
        return self.display_name or self.prop_name

    def __repr__(self) -> str:
        """Return a compact representation.

        Returns:
            str: property name, type and usage count.
        """
        return f"<PropertyIndex {self.prop_name}:{self.prop_type.value} n={self.node_count}>"


class PropertyValue(Base):
    """One node's value for one property.

    Exactly one of the typed columns is populated, chosen by the
    ``PropertyIndex.prop_type``. Multi-valued properties (``multi``) get one
    row per value rather than a delimited string, so ``WHERE value_text =
    'x'`` stays an indexable equality instead of a ``LIKE '%x%'`` scan that
    would also match ``'xyz'``.

    Attributes:
        id: surrogate key.
        node_id: the document owning the value.
        space_id: denormalised from the node so a space-scoped filter never
            has to join back through ``nodes``.
        prop_name: the property key, matching ``PropertyIndex.prop_name``.
        value_text: text/select/multi values.
        value_date: date and datetime values, stored as a date for the
            "between" range filter.
        value_datetime: the full timestamp, kept separately so "updated in
            the last 7 days" does not lose the time component.
        value_num: numeric values, enabling ``>`` / ``<`` / ``between``.
        value_bool: boolean values.
        updated_at: when this projection was last written.
    """

    __tablename__ = "property_values"
    __table_args__ = (
        # Deduplicates multi-valued properties. Note the SQL semantics:
        # value_text is nullable, and NULLs never compare equal in a unique
        # constraint, so rows for numeric/date/bool properties (whose
        # value_text is NULL) are not constrained by this. That is fine --
        # the property service rewrites a node's rows delete-then-insert
        # rather than upserting, so duplicates cannot accumulate.
        UniqueConstraint(
            "node_id",
            "prop_name",
            "value_text",
            name="uq_property_values_node_prop_text",
        ),
        # The workhorse index: every text/select filter resolves through it.
        Index("ix_property_values_space_prop_text", "space_id", "prop_name", "value_text"),
        Index("ix_property_values_space_prop_num", "space_id", "prop_name", "value_num"),
        Index("ix_property_values_space_prop_date", "space_id", "prop_name", "value_date"),
        Index("ix_property_values_node", "node_id"),
        {"comment": "Typed projection of frontmatter values for filtering"},
    )

    id: Mapped[uuid.UUID] = mapped_column(Guid, primary_key=True, default=uuid.uuid4)
    node_id: Mapped[uuid.UUID] = mapped_column(
        Guid,
        ForeignKey("nodes.id", ondelete="CASCADE"),
        nullable=False,
    )
    space_id: Mapped[uuid.UUID] = mapped_column(
        Guid,
        ForeignKey("spaces.id", ondelete="CASCADE"),
        nullable=False,
    )
    prop_name: Mapped[str] = mapped_column(String(200), nullable=False)
    value_text: Mapped[str | None] = mapped_column(String(500), nullable=True)
    value_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    value_datetime: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    value_num: Mapped[float | None] = mapped_column(Float, nullable=True)
    value_bool: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # No ORM relationship to PropertyIndex here. Matching on
    # (space_id, prop_name) spans two columns and only one of them is a
    # foreign key, so a mapped relationship would need a composite
    # primaryjoin that SQLAlchemy cannot resolve at mapper-configuration
    # time. The service layer joins explicitly, which is also cheaper:
    # the filter compiler already knows the space and property names.
    #
    # PropertyIndex.values therefore only cascades on space deletion;
    # PropertyValue rows are removed by their node_id / space_id FKs.

    node: Mapped[Node] = relationship("Node", lazy="noload")

    @property
    def is_empty(self) -> bool:
        """Whether every typed column is null.

        An empty projection row is never written, but this guard keeps a
        malformed frontmatter value from creating a row that matches
        nothing and inflates ``node_count``.

        Returns:
            bool: True when no value column is populated.
        """
        return all(
            v is None
            for v in (
                self.value_text,
                self.value_date,
                self.value_datetime,
                self.value_num,
                self.value_bool,
            )
        )

    def __repr__(self) -> str:
        """Return a compact representation.

        Returns:
            str: property name and whichever value is set.
        """
        value = next(
            (
                v
                for v in (self.value_text, self.value_date, self.value_num, self.value_bool)
                if v is not None
            ),
            None,
        )
        return f"<PropertyValue {self.prop_name}={value!r} node={self.node_id}>"
