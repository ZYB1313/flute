"""Tags and the node-to-tag association (B5).

Tags are a global vocabulary rather than per-space strings. ``a/b/c``
nesting is represented literally in the name, which keeps the storage
trivial while letting the service layer derive the hierarchy: the parent
of ``a/b/c`` is ``a/b``, and the tag cloud is built by counting prefixes.
That avoids a self-referential tag table whose every insert would have to
create intermediate rows.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.db.types import Guid

if TYPE_CHECKING:
    from app.models.node import Node

__all__ = ["NodeTag", "Tag"]


class Tag(Base):
    """A tag in the global vocabulary.

    Attributes:
        name: the tag text, e.g. ``数学/微积分``. Primary key, lower-cased.
        slug: normalised form used in URLs (``/`` -> ``--``).
        parent_name: immediate parent tag, derived from ``name``. Indexed so
            the nested tag tree can be assembled in one query.
        depth: slash count, so ``a`` is 0 and ``a/b/c`` is 2. Lets the UI
            indent without string parsing at render time.
        node_count: cached usage count for the tag cloud (B5). Maintained
            by the import and maintenance tasks, not on every read.
        created_at: first-seen time.
    """

    __tablename__ = "tags"
    __table_args__ = (
        Index("ix_tags_parent", "parent_name"),
        Index("ix_tags_slug", "slug"),
        {"comment": "Global tag vocabulary; nesting encoded in the name"},
    )

    name: Mapped[str] = mapped_column(String(200), primary_key=True)
    slug: Mapped[str] = mapped_column(String(220), nullable=False, default="")
    parent_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    depth: Mapped[int] = mapped_column(default=0, nullable=False, server_default=text("0"))
    node_count: Mapped[int] = mapped_column(default=0, nullable=False, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    node_tags: Mapped[list[NodeTag]] = relationship(
        "NodeTag",
        back_populates="tag",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    @staticmethod
    def split_parent(name: str) -> tuple[str | None, int]:
        """Derive the parent name and depth from a nested tag.

        Args:
            name: tag text, e.g. ``a/b/c``.

        Returns:
            tuple[str | None, int]: ``(parent_name, depth)``. A top-level
            tag yields ``(None, 0)``.
        """
        parts = [p for p in name.split("/") if p]
        if len(parts) <= 1:
            return None, 0
        return "/".join(parts[:-1]), len(parts) - 1

    def __repr__(self) -> str:
        """Return a compact representation.

        Returns:
            str: the tag name and usage count.
        """
        return f"<Tag {self.name} n={self.node_count}>"


class NodeTag(Base):
    """Association between a node and a tag.

    Attributes:
        node_id: the tagged node (composite PK).
        tag_name: the tag (composite PK).
        source: where the tag came from -- ``inline`` for ``#tag`` in the
            body, ``frontmatter`` for the YAML block. Kept so a re-import
            can drop body-derived tags without disturbing ones the author
            declared in frontmatter.
        created_at: when the association was recorded.
    """

    __tablename__ = "node_tags"
    __table_args__ = (
        UniqueConstraint("node_id", "tag_name", name="uq_node_tags_node_tag"),
        Index("ix_node_tags_tag_node", "tag_name", "node_id"),
        {"comment": "Node-to-tag links with provenance"},
    )

    node_id: Mapped[uuid.UUID] = mapped_column(
        Guid,
        ForeignKey("nodes.id", ondelete="CASCADE"),
        primary_key=True,
    )
    tag_name: Mapped[str] = mapped_column(
        String(200),
        ForeignKey("tags.name", ondelete="CASCADE"),
        primary_key=True,
    )
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="inline")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    tag: Mapped[Tag] = relationship("Tag", back_populates="node_tags")
    node: Mapped[Node] = relationship("Node", lazy="joined")

    def __repr__(self) -> str:
        """Return a compact representation.

        Returns:
            str: node id and tag name.
        """
        return f"<NodeTag {self.tag_name} node={self.node_id}>"
