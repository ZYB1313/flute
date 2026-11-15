"""Afdian (爱发电) sales orders and the activation codes they produce.

Why a dedicated table rather than reusing ``ActivationCode``:

An ``ActivationCode`` row is an *instrument* -- it records that a code exists
and whether it has been consumed. It has nowhere to put the facts that matter
about a sale: which platform order paid for it, how much, what the buyer wrote
in the order note, and whether we could extract an address from that note.
Merging the two would force every offline-issued code to carry a dozen null
sales columns, and would make "show me every order that is paid but unbound"
a query over a table that mostly holds unrelated rows.

The platform's ``out_trade_no`` is the natural key and is what makes the
webhook idempotent: the official guide warns that delivery may repeat, so the
unique constraint on it -- not application-level checking -- is the thing that
stops one payment from minting two codes.

One design note that is easy to get wrong: the buyer's email is stored in
cleartext here, unlike ``User.email`` which is the account identity. That is
intentional and is not a leak of the same kind -- this address arrived from a
third party *before* any account existed, and an admin must be able to read it
to bind a parked order. It is still never returned by the public API.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Index, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPkMixin
from app.db.types import Guid, str_enum
from app.models.enums import AfdianOrderStatus

if TYPE_CHECKING:
    from app.models.activation import ActivationCode
    from app.models.user import User

__all__ = ["AfdianOrder"]


class AfdianOrder(UUIDPkMixin, TimestampMixin, Base):
    """One order reported by the afdian platform.

    Attributes:
        out_trade_no: the platform's order number. Unique, and the key the
            webhook deduplicates on.
        status: where this site is in turning the order into usable access
            (see :class:`AfdianOrderStatus`).
        buyer_email: address parsed from ``remark``, or bound by an admin for
            a parked order. Null until one of those happens.
        remark: the buyer's order note, kept verbatim. It is the only channel
            the platform gives us for the address, and the raw text is what an
            admin reads when parsing failed.
        total_amount: what the buyer actually paid, as a string in the
            platform's payload. Stored as ``Numeric(12, 2)`` so totals can be
            summed without float drift.
        show_amount: the pre-discount figure the platform displays.
        platform_user_id: the buyer's afdian user id.
        platform_user_private_id: the stable per-creator buyer id (the guide
            likens it to a WeChat unionid).
        plan_id: the purchased plan, empty when the buyer chose freely.
        product_type: ``0`` for a regular plan, ``1`` for a sales product.
        raw_payload: the whole order object as received. Kept because the
            platform's fields have changed before, and this is what makes an
            old order diagnosable after the fact.
        code_id: the activation code minted for this order, once issued.
        bound_by: admin who bound the email by hand, for parked orders.
        bound_at: when the binding happened.
        redeemed_at: when the buyer consumed the code, closing the loop.
    """

    __tablename__ = "afdian_orders"
    __table_args__ = (
        Index("ix_afdian_orders_status", "status"),
        Index("ix_afdian_orders_buyer_email", "buyer_email"),
        # The admin's default view is "paid but not yet turned into access",
        # which is a status filter over recent rows; the composite keeps that
        # cheap without a separate index per column.
        Index("ix_afdian_orders_status_created", "status", "created_at"),
        {"comment": "Orders reported by the afdian sales platform"},
    )

    out_trade_no: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, index=True
    )
    status: Mapped[AfdianOrderStatus] = mapped_column(
        str_enum(AfdianOrderStatus, length=24),
        default=AfdianOrderStatus.UNPAID,
        nullable=False,
    )

    buyer_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    remark: Mapped[str | None] = mapped_column(Text, nullable=True)

    total_amount: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    show_amount: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    month_count: Mapped[int | None] = mapped_column(Integer, nullable=True)

    platform_user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    platform_user_private_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    plan_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    product_type: Mapped[int | None] = mapped_column(Integer, nullable=True)
    redeem_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # JSONB via JsonDict would suit this, but the payload is write-once and
    # never queried by field, so Text keeps the row small and the migration
    # trivial. Parsed back only when an admin inspects one order.
    raw_payload: Mapped[str | None] = mapped_column(Text, nullable=True)

    code_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("activation_codes.id", ondelete="SET NULL"),
        nullable=True,
    )
    #: The minted code, encrypted (Fernet, key from SECRET_KEY).
    #:
    #: This is the ONE place a code is stored reversibly, and it exists solely
    #: so a buyer can look their code up by the email they paid with. The
    #: linked ``ActivationCode`` still stores only its digest; this column is
    #: a display copy. A database leak yields ciphertext, not usable codes --
    #: the secret lives in SECRET_KEY, not here. Null until a code is minted.
    code_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    bound_by: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    bound_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    redeemed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    code: Mapped[ActivationCode | None] = relationship("ActivationCode", foreign_keys=[code_id])
    binder: Mapped[User | None] = relationship("User", foreign_keys=[bound_by])

    @property
    def is_paid(self) -> bool:
        """Whether the platform has reported this order as successfully paid.

        Returns:
            bool: True for any status past the unpaid stage.
        """
        return self.status in {
            AfdianOrderStatus.PENDING_EMAIL,
            AfdianOrderStatus.ISSUED,
            AfdianOrderStatus.REDEEMED,
        }

    def __repr__(self) -> str:
        """Return a log-safe representation.

        Returns:
            str: order number and status. The buyer's email and the remark are
            omitted: both can carry personal data, and repr output lands in
            logs.
        """
        return f"<AfdianOrder {self.out_trade_no} status={self.status.value}>"
