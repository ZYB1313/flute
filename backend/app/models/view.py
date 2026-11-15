"""Saved filter views and their public share links (D4).

A ``View`` is a named filter definition. Saving one is private by default;
turning on ``is_shared`` mints a ``public_token`` that renders the same
result set through a read-only page requiring no login, optionally behind a
password and always behind a 7-day expiry (D4).

The share token is generated from ``secrets.token_urlsafe``, never derived
from the view id or the owner, so tokens are unguessable and enumerating
view ids yields nothing.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPkMixin
from app.db.types import Guid, JsonDict, str_enum
from app.models.enums import ResultView

if TYPE_CHECKING:
    from app.models.user import User

__all__ = ["View"]


class View(UUIDPkMixin, TimestampMixin, Base):
    """A named, optionally shared filter definition.

    Attributes:
        name: display name chosen by the saver.
        owner_id: creator. ``None`` means a built-in/system view.
        space_id: the space the view was built against. Nullable so a view
            can span spaces (a global tag view), but the scope filter still
            applies per row at query time.
        filters_json: the compiled filter DSL (condition groups, AND/OR
            nesting). Stored verbatim so replaying a view reproduces the
            exact result set even after the DSL grows new operators.
        result_view: which of the four presentations to open with (D3).
        is_shared: whether a public link exists.
        public_token: URL-safe token for the read-only page. Unique.
        password_hash: bcrypt hash when the share is password protected.
            ``None`` means open to anyone holding the token.
        expire_at: share expiry. Shares are capped at 7 days per D4; the
            service enforces the ceiling, the column records the outcome.
        visit_count: hits on the public page, for the admin share list.
        watermark_text: provenance line rendered on the shared page (F3),
            e.g. "来自 KB Site · 视图《期末复习》". Stored rather than
            composed per request so a later site rename does not change
            what an already-distributed link says about itself.
        revoked_at: set to kill a share without deleting the view.
    """

    __tablename__ = "views"
    __table_args__ = (
        UniqueConstraint("public_token", name="uq_views_public_token"),
        Index("ix_views_owner", "owner_id"),
        Index("ix_views_shared_expire", "is_shared", "expire_at"),
        {"comment": "Saved and shared filter views"},
    )

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    space_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("spaces.id", ondelete="CASCADE"),
        nullable=True,
    )
    # `'{}'` and NOT `'{}'::jsonb` -- see Frontmatter.data for the reason:
    # the cast is PostgreSQL-only and breaks create_all() on SQLite.
    filters_json: Mapped[dict[str, Any]] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )
    result_view: Mapped[ResultView] = mapped_column(
        str_enum(ResultView, length=16),
        default=ResultView.LIST,
        nullable=False,
    )
    is_shared: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    public_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    password_hash: Mapped[str | None] = mapped_column(String(100), nullable=True)
    expire_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    visit_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    watermark_text: Mapped[str | None] = mapped_column(String(300), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    owner: Mapped[User | None] = relationship("User")

    @property
    def is_share_live(self) -> bool:
        """Whether the public link currently resolves.

        All four conditions must hold. Checking them in one place is what
        stops a revoked-but-unexpired share from being served by a handler
        that only looked at ``expire_at``.

        Returns:
            bool: True when shared, tokened, unexpired and unrevoked.
        """
        if not self.is_shared or not self.public_token or self.revoked_at is not None:
            return False
        if self.expire_at is None:
            return False
        return self.expire_at > datetime.now(UTC)

    @property
    def is_password_protected(self) -> bool:
        """Whether the share requires a password.

        Returns:
            bool: True when a password hash is set.
        """
        return bool(self.password_hash)

    def __repr__(self) -> str:
        """Return a compact representation.

        Returns:
            str: name and share state, never the token or hash.
        """
        return f"<View {self.name!r} shared={self.is_shared} live={self.is_share_live}>"
