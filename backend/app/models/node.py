"""Tree nodes, their content, version history and parsed frontmatter.

Four tables, split for concrete reasons rather than convention:

* ``Node`` holds only what the tree needs -- path, title, kind, ordering,
  publication state. A file tree with 50k entries is then a cheap query.
* ``NodeContent`` holds the current body in a 1:1 side table. Joining it
  is explicit, so listing a folder never drags megabytes of markdown
  through the wire (G3).
* ``NodeVersion`` holds prior bodies, capped at the most recent 10 (E5).
* ``Frontmatter`` holds the parsed property bag as ``jsonb``, which is what
  the filter DSL queries (D1) and what produces the auto-extracted
  dimensions (D6).

``search_vector`` is declared with ``FetchedValue`` rather than
``Computed``: the generating expression lives in Alembic migration 0002
together with the ``kb_search_vector`` function it depends on, and keeping
the DDL in one place means the model never needs a PostgreSQL-only
expression that would fail to compile on another dialect.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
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
from sqlalchemy.schema import FetchedValue

from app.db.base import Base, TimestampMixin, UUIDPkMixin
from app.db.types import Guid, JsonDict, TsVector, str_enum
from app.models.enums import NodeKind, PublishStatus, VisibleScope

if TYPE_CHECKING:
    from app.models.space import Space
    from app.models.user import User

__all__ = ["Frontmatter", "Node", "NodeContent", "NodeVersion"]


class Node(UUIDPkMixin, TimestampMixin, Base):
    """A file-tree entry: folder, markdown document, ``.base`` card or asset.

    Attributes:
        space_id: owning library. Every permission check starts here (F2).
        parent_id: parent folder, ``None`` for space roots. Self-referential
            with ``ondelete=CASCADE`` so removing a folder removes its
            subtree in one statement.
        path: space-relative path, e.g. ``数学/微积分/极限.md``. Unique per
            space, and the key the import pipeline uses with ``sha256`` to
            decide create-vs-update (E2).
        title: display title, from the H1 or frontmatter, falling back to
            the filename.
        kind: ``folder`` / ``md`` / ``base`` / ``asset``.
        mime: content type, meaningful for assets.
        size: byte length, used by the large-attachment warning (E7).
        sha256: digest of the source bytes, for change detection.
        published_status: ``draft`` / ``published`` / ``hidden`` (E4).
        visible_scope: ``all`` / ``batch`` / ``users`` (E4).
        visible_batch: which activation-code batch may see it when the
            scope is ``batch``.
        visible_user_ids: explicit allow-list when the scope is ``users``.
        publish_at: scheduled publication time (E4). ``None`` means publish
            immediately on status change.
        sort_order: manual ordering among siblings, written by drag & drop
            (B1). A float-like integer with gaps is avoided on purpose:
            the service renumbers the affected sibling range, which is
            cheap and keeps the column an indexable integer.
        is_starred_global: admin-level pin, distinct from per-user stars.
        created_by: admin who imported it.
        updated_by: admin who last changed it.
        backlink_count: cached inbound-link count for graph node sizing (B6).
    """

    __tablename__ = "nodes"
    __table_args__ = (
        UniqueConstraint("space_id", "path", name="uq_nodes_space_path"),
        # The tree query: one space, one parent, ordered.
        Index("ix_nodes_space_parent_sort", "space_id", "parent_id", "sort_order"),
        # The browse query: published content inside a space, newest first.
        Index("ix_nodes_space_status_updated", "space_id", "published_status", "updated_at"),
        # Duplicate-title detection (E7) groups by lower-cased title.
        Index("ix_nodes_space_title", "space_id", "title"),
        # I13: every reader-side query (search, graph, tag counts, AI retrieval)
        # excludes soft-deleted rows. Partial index on the LIVE majority --
        # indexing the deleted minority would cost writes without helping any
        # hot query, since nothing browses "only the deleted ones" at scale.
        Index(
            "ix_nodes_live",
            "space_id",
            postgresql_where=text("deleted_at IS NULL"),
        ),
        {"comment": "File-tree entries: folders, documents, .base cards, assets"},
    )

    space_id: Mapped[uuid.UUID] = mapped_column(
        Guid,
        ForeignKey("spaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("nodes.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    path: Mapped[str] = mapped_column(String(1000), nullable=False)
    title: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    kind: Mapped[NodeKind] = mapped_column(str_enum(NodeKind), nullable=False, default=NodeKind.MD)
    mime: Mapped[str | None] = mapped_column(String(160), nullable=True)
    size: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)

    published_status: Mapped[PublishStatus] = mapped_column(
        str_enum(PublishStatus),
        nullable=False,
        default=PublishStatus.DRAFT,
        index=True,
    )
    visible_scope: Mapped[VisibleScope] = mapped_column(
        str_enum(VisibleScope),
        nullable=False,
        default=VisibleScope.ALL,
    )
    visible_batch: Mapped[str | None] = mapped_column(String(120), nullable=True)
    visible_user_ids: Mapped[list[Any] | None] = mapped_column(JsonDict, nullable=True)
    publish_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    is_starred_global: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    backlink_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    #: I13 soft delete. NULL = live.
    #:
    #: Why soft and not physical: a deleted document still carries highlight
    #: anchors that readers may resolve, and the console must offer "restore".
    #: ``highlights.node_id`` is ON DELETE CASCADE, so a physical delete would
    #: silently destroy every reader's annotations on that document -- data loss
    #: the operator never asked for when they clicked "delete this file".
    #:
    #: Soft-deleted rows are excluded from search, graph, tag counts, AI
    #: retrieval and quiz/feynman body sources (I13), but NOT from the admin
    #: file tree, which greys them out and keeps them visible by default.
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    space: Mapped[Space] = relationship("Space", back_populates="nodes")
    creator: Mapped[User | None] = relationship("User", foreign_keys=[created_by])
    updater: Mapped[User | None] = relationship("User", foreign_keys=[updated_by])

    parent: Mapped[Node | None] = relationship(
        "Node",
        remote_side="Node.id",
        back_populates="children",
    )
    children: Mapped[list[Node]] = relationship(
        "Node",
        back_populates="parent",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Node.sort_order",
    )

    content: Mapped[NodeContent | None] = relationship(
        "NodeContent",
        back_populates="node",
        uselist=False,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    frontmatter: Mapped[Frontmatter | None] = relationship(
        "Frontmatter",
        back_populates="node",
        uselist=False,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    versions: Mapped[list[NodeVersion]] = relationship(
        "NodeVersion",
        back_populates="node",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    @property
    def is_folder(self) -> bool:
        """Whether this entry is a directory.

        Returns:
            bool: True for folders.
        """
        return self.kind == NodeKind.FOLDER

    @property
    def is_published(self) -> bool:
        """Whether the node is in the published state.

        Note that this is necessary but not sufficient for visibility: the
        scope filter in ``app.services.scope`` still has to allow the
        requesting licence. Checking this flag alone in a handler would be
        exactly the "hide it in the UI and call it permissions" mistake
        that F2 forbids.

        Returns:
            bool: True when ``published``.
        """
        return self.published_status == PublishStatus.PUBLISHED

    @property
    def filename(self) -> str:
        """Last path segment.

        Returns:
            str: the file or folder name.
        """
        return self.path.rsplit("/", 1)[-1]

    def __repr__(self) -> str:
        """Return a compact representation.

        Returns:
            str: kind and path.
        """
        return f"<Node {self.kind.value}:{self.path}>"


class NodeContent(Base):
    """Current body of a document, 1:1 with ``Node``.

    Kept out of ``Node`` so the tree listing stays a narrow query. Also the
    home of ``search_vector``, the generated column that makes Chinese
    full-text search work (see the module docstring).

    Attributes:
        node_id: primary key and FK to ``nodes``.
        body: markdown (or ``.base``) source text.
        body_sha256: digest of ``body``. Doubles as the render-cache key, so
            two documents with identical content share one cached render
            and an edit produces a new key without any invalidation (G9).
        truncated: set when the stored body was cut at DOC_TRUNCATE_KB, so
            the API can tell the client instead of silently returning less
            text than exists.
        word_count: cached length for the admin empty-document warning (E7).
        cross_space_links: titles this body linked to that were refused by H3
            because they belong to another space. Never a ``links`` row, so the
            broken-link report cannot tell an operator to duplicate a document
            that already exists in another book; see the field comment below.
        updated_at: content modification time.
        search_vector: PostgreSQL tsvector, generated by the database.
    """

    __tablename__ = "node_contents"
    __table_args__ = (
        Index("ix_node_contents_body_sha", "body_sha256"),
        {"comment": "Current document bodies, 1:1 with nodes"},
    )

    node_id: Mapped[uuid.UUID] = mapped_column(
        Guid,
        ForeignKey("nodes.id", ondelete="CASCADE"),
        primary_key=True,
    )
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")
    body_sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    truncated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    word_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    #: H3: wikilink titles refused because they resolve into ANOTHER space.
    #:
    #: Why the titles are kept rather than simply dropped: refusing the edge
    #: alone makes two different situations look identical to the renderer --
    #: "matches nothing anywhere" (a genuinely missing document, worth the
    #: struck-through dead-link styling) and "exists in another book" (must be
    #: plain text; there is nothing to create and nothing the reader may open).
    #: This list is what lets the client tell them apart.
    #:
    #: Lives here rather than on ``Node`` because it is derived from the body and
    #: rebuilt by the same idempotent parse, so a re-import that removes the
    #: cross-space link also clears the entry -- no separate invalidation path to
    #: forget. ``nodes`` stays the narrow table the file tree scans.
    #:
    #: NOT NULL with a ``'[]'`` server default so adding it to a populated table
    #: needs no rewrite: every pre-existing document lands on an empty list, the
    #: only truthful value for a body parsed before the guard existed. The
    #: default is written without a ``::jsonb`` cast, which is PostgreSQL-only
    #: syntax and would break the SQLite ``create_all`` path tests use.
    cross_space_links: Mapped[list[Any]] = mapped_column(
        JsonDict, nullable=False, default=list, server_default=text("'[]'")
    )

    # Owned by migration 0002. `FetchedValue` tells SQLAlchemy the database
    # computes it, so INSERT/UPDATE never mention the column.
    search_vector: Mapped[Any] = mapped_column(
        TsVector,
        server_default=FetchedValue(),
        nullable=True,
        deferred=True,
    )

    node: Mapped[Node] = relationship("Node", back_populates="content")

    def __repr__(self) -> str:
        """Return a compact representation.

        Returns:
            str: node id and body digest prefix, never the body itself.
        """
        return f"<NodeContent node={self.node_id} sha={self.body_sha256[:12]}>"


class NodeVersion(Base):
    """A prior body revision, kept for diff and rollback (E5).

    Only the most recent 10 are retained; the pruning happens in a
    maintenance task, not on write, so an import of 5 000 files does not
    pay for 5 000 prune passes.

    Attributes:
        id: surrogate key.
        node_id: owning node.
        body: the body as it was at this revision.
        sha256: digest of ``body``; lets a no-op save be skipped.
        version_no: monotonically increasing per node, for display.
        created_at: when this revision was superseded.
        created_by: admin whose edit produced it.
        change_note: optional reason recorded by the editor.
    """

    __tablename__ = "node_versions"
    __table_args__ = (
        UniqueConstraint("node_id", "version_no", name="uq_node_versions_node_version"),
        Index("ix_node_versions_node_created", "node_id", "created_at"),
        {"comment": "Prior document bodies; newest 10 retained"},
    )

    id: Mapped[uuid.UUID] = mapped_column(Guid, primary_key=True, default=uuid.uuid4)
    node_id: Mapped[uuid.UUID] = mapped_column(
        Guid,
        ForeignKey("nodes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    version_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    change_note: Mapped[str | None] = mapped_column(String(500), nullable=True)

    node: Mapped[Node] = relationship("Node", back_populates="versions")
    author: Mapped[User | None] = relationship("User")

    def __repr__(self) -> str:
        """Return a compact representation.

        Returns:
            str: node id and version number.
        """
        return f"<NodeVersion node={self.node_id} v{self.version_no}>"


class Frontmatter(Base):
    """Parsed YAML frontmatter or ``.base`` payload (C1 / C3 / D6).

    Stored as one ``jsonb`` document plus a flattened projection into
    ``property_values``. The document is what the properties panel renders;
    the projection is what the filter DSL queries, because a ``jsonb``
    containment check cannot express "date between A and B" across mixed
    types.

    Attributes:
        node_id: primary key and FK.
        data: the raw parsed mapping.
        base_kind: ``card`` / ``dataset`` / unknown, for ``.base`` files.
            Drives template selection (C2).
        schema_errors: validation problems found on import (C4), each with
            the offending line so the import report is actionable.
        updated_at: when the frontmatter was last re-parsed.
    """

    __tablename__ = "frontmatters"
    __table_args__ = (
        Index("ix_frontmatters_base_kind", "base_kind"),
        {"comment": "Parsed YAML frontmatter and .base payloads"},
    )

    node_id: Mapped[uuid.UUID] = mapped_column(
        Guid,
        ForeignKey("nodes.id", ondelete="CASCADE"),
        primary_key=True,
    )
    # `'{}'` and NOT `'{}'::jsonb`.
    #
    # The cast is PostgreSQL-only syntax: SQLite rejects it with
    # `unrecognized token: ":"`, which breaks create_all() for the whole test
    # suite. The uncast literal works on both -- PostgreSQL infers jsonb from
    # the column type (verified: pg_typeof returns jsonb, not text) and SQLite
    # accepts it as a plain string default.
    data: Mapped[dict[str, Any]] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )
    base_kind: Mapped[str | None] = mapped_column(String(40), nullable=True)
    schema_errors: Mapped[list[Any] | None] = mapped_column(JsonDict, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    node: Mapped[Node] = relationship("Node", back_populates="frontmatter")

    def __repr__(self) -> str:
        """Return a compact representation.

        Returns:
            str: node id and property count.
        """
        return f"<Frontmatter node={self.node_id} keys={len(self.data or {})}>"
