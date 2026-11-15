"""Inter-document links: wikilinks, embeds and resolved references.

This table is the data behind three features at once:

* **Backlinks (B4)** -- "which documents reference the one I am reading"
  is ``WHERE dst_id = :current``.
* **Broken links (E6)** -- a ``[[link]]`` whose target does not exist is
  stored with ``dst_id = NULL`` and ``dst_title`` set. Those rows are the
  bad-link report; nothing has to re-scan every document to produce it.
* **Graph view (B6)** -- the edges are exactly this table, aggregated
  server-side so the browser never computes a whole-vault graph.

Storing dangling links deliberately, rather than dropping them, is the
decision recorded as decision point 1: a nonexistent target creates a
``Link`` row but **no** placeholder ``Node``, so the file tree and the
graph are never polluted by stubs.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.db.types import Guid, str_enum
from app.models.enums import LinkKind

if TYPE_CHECKING:
    from app.models.node import Node

__all__ = ["Link"]


class Link(Base):
    """One outbound reference from a source node.

    Attributes:
        id: surrogate key.
        src_id: the document containing the reference. Cascade-deleted with
            the source, so a removed document cannot leave orphan edges.
        dst_id: resolved target node, or ``NULL`` when the link dangles.
            Nullable by design -- see the module docstring.
        kind: ``wikilink`` (``[[...]]``), ``embed`` (``![[...]]``) or ``ref``
            (a plain markdown link that resolved to a known node).
        dst_title: the link text as written, e.g. the ``极限`` in
            ``[[极限]]``. Retained for dangling links so the bad-link
            report can tell the admin exactly what to create.
        dst_path: resolved path when available, for display.
        anchor: heading fragment, from ``[[文档#小节]]``.
        display: alias text, from ``[[文档|别名]]``.
        created_at: when the link was recorded.

    Note on the self-referential FK: ``dst_id`` points back at ``nodes``
    with ``ondelete=SET NULL`` rather than ``CASCADE``. Deleting a document
    must not delete every link that pointed *at* it -- those become dangling
    links, which is correct and useful, because it is exactly how the
    bad-link report detects "you deleted something 40 documents referenced".
    """

    __tablename__ = "links"
    __table_args__ = (
        Index("ix_links_src", "src_id"),
        # Backlink lookup: the single hottest query in this table.
        Index("ix_links_dst", "dst_id"),
        # Broken-link scan: dangling edges only. `postgresql_where` needs a
        # SQL expression -- a bare string is silently dropped, which would
        # quietly degrade this to a full index. SQLite ignores the kwarg.
        Index(
            "ix_links_dangling",
            "src_id",
            postgresql_where=text("dst_id IS NULL"),
        ),
        {"comment": "Outbound references between nodes, including dangling ones"},
    )

    id: Mapped[uuid.UUID] = mapped_column(Guid, primary_key=True, default=uuid.uuid4)
    src_id: Mapped[uuid.UUID] = mapped_column(
        Guid,
        ForeignKey("nodes.id", ondelete="CASCADE"),
        nullable=False,
    )
    dst_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("nodes.id", ondelete="SET NULL"),
        nullable=True,
    )
    kind: Mapped[LinkKind] = mapped_column(
        str_enum(LinkKind),
        nullable=False,
        default=LinkKind.WIKILINK,
    )
    dst_title: Mapped[str | None] = mapped_column(String(400), nullable=True)
    dst_path: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    anchor: Mapped[str | None] = mapped_column(String(300), nullable=True)
    display: Mapped[str | None] = mapped_column(String(400), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    source: Mapped[Node] = relationship("Node", foreign_keys=[src_id], lazy="joined")
    target: Mapped[Node | None] = relationship("Node", foreign_keys=[dst_id])

    @property
    def is_dangling(self) -> bool:
        """Whether this link points at a document that does not exist.

        Returns:
            bool: True when ``dst_id`` is NULL.
        """
        return self.dst_id is None

    def __repr__(self) -> str:
        """Return a compact representation.

        Returns:
            str: kind and target, marking dangling links.
        """
        target = self.dst_id or f"?{self.dst_title}"
        return f"<Link {self.kind.value} -> {target}>"
