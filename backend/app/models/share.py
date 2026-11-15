"""Single-node public share links (D4 / G7).

Distinct from :class:`app.models.view.View` shares: a ``View`` share
exposes a *filtered result set*, this exposes one *document*. Both render
through the same public page shell and both carry a provenance watermark.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, ForeignKey, String, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.db.types import Guid

if TYPE_CHECKING:
    from app.models.node import Node
    from app.models.user import User

__all__ = ["ShareLink"]


class ShareLink(Base):
    """A token-addressed public link to one node.

    Attributes:
        token: URL-safe random token. Unique and unguessable -- never
            derived from the node id, so enumerating nodes yields nothing.
        node_id: the shared document. ``SET NULL`` rather than ``CASCADE``:
            deleting a document should not silently leave a dangling share
            row that 500s, and the row itself is useful evidence that a share
            once existed.
        password_hash: bcrypt hash when protected; NULL means token-only.
        expire_at: validity deadline.
        allow_download: whether the shared page may offer attachments.
            Defaults to False, because a public link is the least trusted
            context in the system.
        watermark_text: provenance line rendered on the page (F3).
        visit_count: hits, for the admin list.
        created_by: admin who created the share.
        revoked_at: set to kill the link without deleting the row.
        created_at: creation time.
    """

    __tablename__ = "share_links"
    # Single-element tuple, not a bare dict: a dict is mutable so ruff RUF012
    # flags it, while `ClassVar` is rejected by mypy because DeclarativeBase
    # declares __table_args__ as an INSTANCE variable. The tuple form is
    # SQLAlchemy's documented spelling and satisfies both.
    __table_args__ = ({"comment": "Public single-document share links"},)

    # `token` is the primary key rather than a unique column beside a
    # surrogate id. It is what every lookup uses (the public URL carries it
    # and nothing else), it never changes, and it is already unique -- so a
    # separate id column would only add a second index over the same data.
    token: Mapped[str] = mapped_column(String(64), primary_key=True)
    node_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("nodes.id", ondelete="SET NULL"),
        nullable=True,
    )
    password_hash: Mapped[str | None] = mapped_column(String(100), nullable=True)
    expire_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    allow_download: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    watermark_text: Mapped[str | None] = mapped_column(String(300), nullable=True)
    visit_count: Mapped[int] = mapped_column(default=0, nullable=False, server_default=text("0"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    node: Mapped[Node | None] = relationship("Node", lazy="joined")
    creator: Mapped[User | None] = relationship("User")

    @property
    def is_live(self) -> bool:
        """Whether the link currently resolves.

        The node check matters: because ``ondelete=SET NULL`` leaves the row
        behind, a share can outlive its document, and serving it would mean
        rendering an empty page instead of a 404.

        Returns:
            bool: True when unrevoked, unexpired and still pointing at a node.
        """
        if self.revoked_at is not None or self.node_id is None:
            return False
        if self.expire_at is not None and self.expire_at <= datetime.now(UTC):
            return False
        return True

    @property
    def is_password_protected(self) -> bool:
        """Whether a password is required.

        Returns:
            bool: True when a hash is set.
        """
        return bool(self.password_hash)

    def __repr__(self) -> str:
        """Return a log-safe representation.

        Returns:
            str: node id and live state, never the token or hash.
        """
        return f"<ShareLink node={self.node_id} live={self.is_live}>"
