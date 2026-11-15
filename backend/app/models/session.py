"""Login sessions (refresh tokens) and email verification codes.

Both tables are the state behind the stateless JWT: the access token is
verified by signature alone, but every session it belongs to is a row
here, so "log out", "kick the oldest device" (A4) and "revoke on password
change" all have something to act on.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, UUIDPkMixin
from app.db.types import BigIntPk, Guid

if TYPE_CHECKING:
    from app.models.user import User

__all__ = ["LoginSession", "VerificationCode"]


class LoginSession(UUIDPkMixin, Base):
    """One live login on one device (A4).

    Attributes:
        user_id: owning account.
        audience: ``kb-site-user`` or ``kb-site-admin``. Kept on the row so
            an admin session can never be refreshed into a user session or
            vice versa, matching the JWT audience split (E1).
        refresh_token_hash: SHA-256 of the refresh token. The raw token is
            never stored, so a database leak does not yield live sessions.
        device_fingerprint_hash: SHA-256 of a client-supplied fingerprint,
            used to recognise "same device" without storing anything
            identifying in cleartext.
        user_agent: truncated UA string, shown in the admin session list.
        ip: address the session was created from.
        created_at: login time; ordering by this picks the oldest session
            to evict when MAX_ACTIVE_SESSIONS is exceeded.
        last_used_at: bumped on each successful refresh.
        expired_at: when the refresh token stops working.
        revoked_at: set on explicit logout or forced eviction.
    """

    __tablename__ = "login_sessions"
    __table_args__ = (
        Index("ix_login_sessions_user_created", "user_id", "created_at"),
        Index("ix_login_sessions_active", "user_id", "revoked_at", "expired_at"),
        {"comment": "Live logins; one row per device session"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    audience: Mapped[str] = mapped_column(String(40), nullable=False, default="kb-site-user")
    refresh_token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    device_fingerprint_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    user_agent: Mapped[str | None] = mapped_column(String(300), nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship("User")

    @property
    def is_revoked(self) -> bool:
        """Whether the session was logged out or evicted.

        Returns:
            bool: True when revoked.
        """
        return self.revoked_at is not None

    @property
    def is_live(self) -> bool:
        """Whether the session can still be refreshed, against the clock now.

        Returns:
            bool: True when neither revoked nor expired.
        """
        return self.is_live_at(datetime.now(UTC))

    def is_live_at(self, now: datetime) -> bool:
        """Whether the session is live at a specific instant.

        Args:
            now: reference time. Passed explicitly by the eviction logic so
                that "which session is oldest" and "which are still live"
                are evaluated against one consistent clock reading.

        Returns:
            bool: True when neither revoked nor expired at ``now``.
        """
        if self.revoked_at is not None:
            return False
        return self.expired_at > now

    def __repr__(self) -> str:
        """Return a log-safe representation.

        Returns:
            str: session id and owning user, never the token hash.
        """
        return f"<LoginSession {self.id} user={self.user_id} revoked={self.is_revoked}>"


class VerificationCode(Base):
    """A pending email verification code (A1).

    The code is stored only as a digest bound to the email address, so a
    code leaked from one row cannot be replayed against another account.

    Attributes:
        id: auto-incrementing surrogate key, never exposed via the API.
        email: recipient, lower-cased and trimmed.
        code_hash: SHA-256 of ``"<email>|<code>"``.
        purpose: ``login`` or ``register``. Registering and logging in use
            separate rows so a code requested for one flow cannot complete
            the other.
        attempts: wrong guesses so far; the row is unusable once it reaches
            VERIFY_CODE_MAX_ATTEMPTS.
        expire_at: validity deadline (5 minutes by default).
        consumed: set once the code has been successfully redeemed. Codes
            are single-use -- "burn after reading".
        consumed_at: when it was redeemed, for audit.
        created_at: issue time; also drives the 60-second resend limit.
        request_ip: address that asked for the code, for abuse review.
    """

    __tablename__ = "verification_codes"
    __table_args__ = (
        # Resend throttling and "is there a live code for this address"
        # are both answered by scanning this index.
        Index("ix_verification_codes_email_purpose", "email", "purpose", "created_at"),
        Index("ix_verification_codes_expire", "expire_at"),
        {"comment": "Short-lived email codes; single use"},
    )

    # Auto-incrementing rather than a UUID: these rows are written on every
    # send, consumed within minutes, and pruned constantly. A monotonic
    # integer keeps the index dense and the pruning DELETE cheap, and the id
    # is never exposed in an API response.
    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False, index=True)
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    purpose: Mapped[str] = mapped_column(String(16), nullable=False, default="login")
    attempts: Mapped[int] = mapped_column(default=0, nullable=False, server_default=text("0"))
    expire_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    request_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)

    def __repr__(self) -> str:
        """Return a log-safe representation.

        Returns:
            str: email and purpose only; never the digest or the code.
        """
        return f"<VerificationCode {self.email} purpose={self.purpose} consumed={self.consumed}>"
