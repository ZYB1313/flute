"""Activation codes and the licences they grant (A2 / A3 / A6).

Two tables with deliberately separate jobs:

* ``ActivationCode`` is the *instrument* -- generated in batches, printed
  on a CSV, handed out offline. It records whether it has been consumed.
* ``License`` is the *entitlement* -- one row per user, derived from the
  code they redeemed, carrying the validity window that content access is
  checked against.

Keeping them apart is what makes "extend a user's access" (E-admin) a
single UPDATE on ``licenses.expire_at`` instead of an edit to the code
history, and it lets a revoked code leave already-issued licences to be
handled explicitly rather than as a side effect.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPkMixin
from app.db.types import Guid, JsonDict, str_enum
from app.models.enums import ActivationCodeStatus, CodeKind, LicenseStatus

if TYPE_CHECKING:
    from app.models.user import User

__all__ = ["ActivationCode", "License"]


class ActivationCode(UUIDPkMixin, TimestampMixin, Base):
    """A single redeemable activation code.

    The code itself is never stored -- only its SHA-256 digest, so a
    database leak does not hand over a pile of unused codes. The plaintext
    exists exactly once, in the CSV the admin downloads at generation time.

    Attributes:
        code_hash: SHA-256 of the normalised code. Unique.
        code_prefix: first 8 characters, stored in cleartext purely so an
            admin can identify a code from a user's screenshot without
            being able to use it. Never sufficient to authenticate.
        batch: human label for the generation run, e.g. "2026 秋季学期".
        kind: entitlement tier (full / trial / internal).
        seats: how many accounts may redeem this code; 1 for the default
            single-use semantics of A2.
        seats_used: redemptions consumed so far.
        expire_at: moment after which the code can no longer be redeemed.
            This bounds *redemption*, not access -- access is governed by
            the resulting ``License``.
        valid_from: start of the redemption window (B2). ``None`` means
            "immediately", which is what every pre-existing row means, so
            adding this column changes no current code's behaviour.
        space_id: the single book this code unlocks (B2: "绑定某本书还是全站").
            ``None`` means a whole-site code -- nullability is what makes the
            whole-site case expressible at all.
        used_by_user_id: the redeemer, when ``seats == 1``.
        used_at: when it was redeemed.
        revoked_at: set by an admin to disable the code (A3).
        created_by: admin user id that generated it.
        note: free-text context for the admin's own records.
        status: position in the allocation pool -- see
            :class:`~app.models.enums.ActivationCodeStatus`. Added for the
            pre-generated pool a payment gateway needs. The timestamps above can
            express "used", "revoked" and "expired", but none of them can express
            "held by an order that has not paid yet", and ``locked`` is that
            state. Without it a pre-filled pool would hand the same code to two
            concurrent buyers.
        order_id: the payment order holding this code, while ``status`` is
            ``locked`` and after it becomes ``used`` through a purchase.
        user_email: the buyer's address, captured when the code is locked for an
            order. Deliberately retained after the code is released, so an
            operator can still answer "which codes were ever offered to this
            address" without reconstructing it from order history.
        locked_at: when the code left the pool. Paired with ``status == locked``
            it finds codes stranded by an order that died without being
            cancelled, which is what the daily sweep looks for.
    """

    __tablename__ = "activation_codes"
    __table_args__ = (
        UniqueConstraint("code_hash", name="uq_activation_codes_code_hash"),
        Index("ix_activation_codes_batch", "batch"),
        Index("ix_activation_codes_kind", "kind"),
        # The admin list view filters on "still usable", i.e. not revoked
        # and not yet redeemed. A partial index keeps that cheap as the
        # table grows into tens of thousands of issued codes.
        # `postgresql_where` must receive a SQL expression; a plain string
        # is silently dropped and the index degrades to a full one.
        # The kwarg is dialect-scoped, so SQLite ignores it in tests.
        Index(
            "ix_activation_codes_usable",
            "expire_at",
            postgresql_where=text("revoked_at IS NULL AND used_at IS NULL"),
        ),
        # The payment pool allocates with
        #   WHERE status = 'available' ORDER BY created_at LIMIT 1 FOR UPDATE
        # on every single order. A partial index over just the allocatable rows
        # keeps that an index scan no matter how many used codes accumulate,
        # which matters because used codes are never deleted.
        Index(
            "ix_activation_codes_available",
            "created_at",
            postgresql_where=text(f"status = '{ActivationCodeStatus.AVAILABLE.value}'"),
        ),
        {"comment": "Redeemable activation codes issued offline by admins"},
    )

    code_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    code_prefix: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    #: Fernet ciphertext of the code, so a buyer can be shown THEIR code after
    #: paying (and an operator can re-issue one that was lost).
    #:
    #: Why this exists despite "codes are hash-only": the owner asked for the
    #: paid code to be displayed, copyable and auto-filled after checkout. A
    #: SHA-256 digest cannot be reversed, so that request is impossible with
    #: hashes alone. The afdian channel already solved the same problem the same
    #: way (``AfdianOrder.code_encrypted``), so this follows an established
    #: pattern rather than inventing one.
    #:
    #: The safety property is preserved: the key is derived from SECRET_KEY and
    #: never stored beside the data, so a database dump alone still yields no
    #: usable code. Redemption continues to verify against ``code_hash`` -- this
    #: column is for DISPLAY to the entitled buyer, never for authentication.
    #:
    #: Nullable: codes minted before this column existed have no ciphertext and
    #: simply cannot be re-displayed (they still redeem normally).
    code_encrypted: Mapped[str | None] = mapped_column(String(512), nullable=True)
    batch: Mapped[str] = mapped_column(String(120), nullable=False, default="default")
    kind: Mapped[CodeKind] = mapped_column(
        str_enum(CodeKind, length=16),
        default=CodeKind.FULL,
        nullable=False,
    )
    seats: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    seats_used: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    expire_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: B2's "有效期" needs a START as well as an end. Without it the I17 form can
    #: only express "expires on X", never "starts on X", so an operator cannot
    #: pre-generate next semester's batch and hand it out early.
    #:
    #: Nullable, with NULL meaning "immediately". That is the semantics every
    #: existing row already has, so this column is purely additive: no current
    #: code changes behaviour, and ``is_redeemable`` below stays correct without
    #: modification until the redemption flow (B4, a later stage) starts reading
    #: it. Deliberately NOT folded into ``is_redeemable`` here -- that property
    #: drives the payment pool's allocation decision, and changing it in a
    #: table-only stage would alter live payment behaviour.
    valid_from: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: B2's "绑定 space_id 或全站". NULL = whole-site.
    #:
    #: ``CASCADE`` rather than ``SET NULL``: a code scoped to a book that no
    #: longer exists has lost the thing that defines it. Silently widening it to
    #: a whole-site code (what SET NULL would do) would grant *more* access than
    #: the operator ever authorised -- the exact opposite of safe. Deleting the
    #: book instead removes the code, and ``licenses`` (which carries the actual
    #: access right) keeps its own ``space_ids`` handling untouched.
    space_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("spaces.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    used_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)

    #: Position in the allocation pool. ``server_default`` is what makes this
    #: column safe to add to a table that already holds rows: every existing
    #: code lands on ``available``, and migration 0005 then rewrites the ones
    #: whose timestamps say otherwise. Without the server default the ADD COLUMN
    #: would need a full-table rewrite to satisfy NOT NULL.
    status: Mapped[ActivationCodeStatus] = mapped_column(
        str_enum(ActivationCodeStatus, length=16),
        default=ActivationCodeStatus.AVAILABLE,
        server_default=text(f"'{ActivationCodeStatus.AVAILABLE.value}'"),
        nullable=False,
    )
    #: The order holding this code. ``SET NULL`` rather than ``CASCADE``:
    #: deleting an order row must not silently destroy the code, which may
    #: already have been redeemed and granted someone access.
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("payment_orders.id", ondelete="SET NULL"),
        nullable=True,
    )
    user_email: Mapped[str | None] = mapped_column(String(320), nullable=True, index=True)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    used_by_user: Mapped[User | None] = relationship("User", foreign_keys=[used_by_user_id])
    creator: Mapped[User | None] = relationship("User", foreign_keys=[created_by])
    licences: Mapped[list[License]] = relationship("License", back_populates="code")

    @property
    def is_revoked(self) -> bool:
        """Whether an admin has disabled this code.

        Returns:
            bool: True when revoked.
        """
        return self.revoked_at is not None

    @property
    def is_expired(self) -> bool:
        """Whether the redemption window has closed.

        Returns:
            bool: True when ``expire_at`` is in the past.
        """
        if self.expire_at is None:
            return False
        return self.expire_at <= datetime.now(UTC)

    @property
    def is_not_yet_valid(self) -> bool:
        """Whether the redemption window has not opened yet (B2).

        The counterpart of :attr:`is_expired`: ``valid_from`` is what lets an
        operator pre-generate a future batch and hand it out early without it
        working early. ``None`` means "immediately", which is what every
        pre-existing row carries, so this is False for all of them and adding the
        property changes no current code's behaviour.

        Deliberately NOT folded into :attr:`is_redeemable`. That property drives
        the payment pool's allocation decision, and narrowing it here would alter
        live payment behaviour as a side effect of a redemption-window feature.
        The redemption path (B4) checks this property explicitly instead.

        Returns:
            bool: True when ``valid_from`` is in the future.
        """
        if self.valid_from is None:
            return False
        return self.valid_from > datetime.now(UTC)

    @property
    def seats_left(self) -> int:
        """Remaining redemptions.

        Returns:
            int: seats minus consumed, never negative.
        """
        return max(0, self.seats - self.seats_used)

    @property
    def is_locked(self) -> bool:
        """Whether a pending order is holding this code.

        Returns:
            bool: True when the code has been allocated to an order that has not
            yet been paid or cancelled.
        """
        return self.status == ActivationCodeStatus.LOCKED

    @property
    def is_redeemable(self) -> bool:
        """Whether a new account could redeem this code right now.

        Returns:
            bool: True when not revoked, not expired, not locked by a pending
            order, and seats remain.

        The ``is_locked`` term is what keeps the pre-generated pool honest. A
        locked code has been promised to someone who has not paid yet, so a
        third party who guessed or leaked it must not be able to consume it
        first -- that would strand the paying buyer's order.
        """
        return (
            not self.is_revoked
            and not self.is_expired
            and not self.is_locked
            and self.seats_left > 0
        )

    def __repr__(self) -> str:
        """Return a log-safe representation.

        Returns:
            str: batch and prefix only; never the digest or plaintext.
        """
        return f"<ActivationCode {self.code_prefix}… batch={self.batch} left={self.seats_left}>"


class License(UUIDPkMixin, TimestampMixin, Base):
    """The access entitlement granted by redeeming a code.

    Attributes:
        user_id: holder. Unique -- one email binds exactly one code (A2).
        code_id: the code that produced this licence.
        start_at: when the window opened.
        expire_at: when content access stops. ``None`` means unlimited.
        status: stored rather than always derived, because a *revoked*
            licence must not silently resume when its date passes (A6).
        space_ids: spaces this tier may see; ``None`` means all licensed
            spaces. This is the row-level scope input for F2.
        allow_download: whether attachment downloads are permitted for
            this tier -- the one concrete capability difference between
            tiers besides validity and space set.
        extended_by: admin who last lengthened the window, if any.
        extend_note: reason recorded for the extension.
    """

    __tablename__ = "licenses"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_licenses_user_id"),
        Index("ix_licenses_status_expire", "status", "expire_at"),
        {"comment": "Per-user access entitlement derived from a redeemed code"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    code_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("activation_codes.id", ondelete="SET NULL"),
        nullable=True,
    )
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expire_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[LicenseStatus] = mapped_column(
        str_enum(LicenseStatus, length=16),
        default=LicenseStatus.ACTIVE,
        nullable=False,
        index=True,
    )
    space_ids: Mapped[list[Any] | None] = mapped_column(JsonDict, nullable=True)
    allow_download: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    extended_by: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    extend_note: Mapped[str | None] = mapped_column(String(500), nullable=True)

    user: Mapped[User] = relationship("User", back_populates="entitlement", foreign_keys=[user_id])
    code: Mapped[ActivationCode | None] = relationship("ActivationCode", back_populates="licences")
    extender: Mapped[User | None] = relationship("User", foreign_keys=[extended_by])

    @property
    def is_expired(self) -> bool:
        """Whether the validity window has closed.

        Returns:
            bool: True when ``expire_at`` is in the past.
        """
        if self.expire_at is None:
            return False
        return self.expire_at <= datetime.now(UTC)

    @property
    def effective_status(self) -> LicenseStatus:
        """Current status, reconciling the stored value with the clock.

        A stored ``REVOKED`` always wins. Otherwise an ``ACTIVE`` row whose
        window has closed reports ``EXPIRED``. This is the single place
        that decides, so a caller can never compare raw dates and reach a
        different conclusion than the row's own flag.

        Returns:
            LicenseStatus: the status to enforce.
        """
        if self.status == LicenseStatus.REVOKED:
            return LicenseStatus.REVOKED
        if self.is_expired:
            return LicenseStatus.EXPIRED
        return LicenseStatus.ACTIVE

    @property
    def grants_content(self) -> bool:
        """Whether knowledge-base content may be read (A6 gate).

        Returns:
            bool: True only for an effectively active licence.
        """
        return self.effective_status == LicenseStatus.ACTIVE

    def __repr__(self) -> str:
        """Return a compact representation.

        Returns:
            str: user id and effective status.
        """
        return f"<License user={self.user_id} status={self.effective_status.value}>"
