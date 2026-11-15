"""Knowledge-base spaces (the top-level library container).

A space is the unit that row-level permissions are scoped to (F2): a
licence names the spaces it may see, a node belongs to exactly one space,
and every content query is filtered through both. Multi-space is the
default model (decision Q5), and a single-library deployment simply has
one row.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, ForeignKey, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPkMixin
from app.db.types import Guid, str_enum
from app.models.enums import SpaceVisibility

if TYPE_CHECKING:
    from app.models.node import Node
    from app.models.user import User

__all__ = ["Space"]


class Space(UUIDPkMixin, TimestampMixin, Base):
    """A named knowledge-base library.

    Attributes:
        name: display name.
        slug: URL-safe identifier, unique. Used in routes so a space can be
            renamed without breaking bookmarks.
        description: short blurb shown on the space card.
        visibility: ``private`` (owner only), ``licensed`` (any holder of a
            licence listing this space), ``public`` (share pages only).
        protection_level: when true, readers get the anti-copy/anti-print
            shell (F4). Per-space so a sensitive library can be locked
            down without affecting the rest.
        owner_id: creating admin.
        node_count: denormalised document count for the dashboard; kept
            approximate on purpose -- recomputed by a maintenance task
            rather than counted on every request.
        sort_order: display ordering among spaces.
        is_archived: archived spaces stay readable but drop out of imports
            and the default listings.
    """

    __tablename__ = "spaces"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_spaces_slug"),
        {"comment": "Top-level knowledge-base libraries"},
    )

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    visibility: Mapped[SpaceVisibility] = mapped_column(
        str_enum(SpaceVisibility, length=16),
        default=SpaceVisibility.LICENSED,
        nullable=False,
    )
    protection_level: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    node_count: Mapped[int] = mapped_column(default=0, nullable=False, server_default=text("0"))
    sort_order: Mapped[int] = mapped_column(default=0, nullable=False, server_default=text("0"))
    is_archived: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    owner: Mapped[User | None] = relationship("User")
    nodes: Mapped[list[Node]] = relationship("Node", back_populates="space")

    def __repr__(self) -> str:
        """Return a compact representation.

        Returns:
            str: slug and visibility.
        """
        return f"<Space {self.slug} visibility={self.visibility.value}>"
