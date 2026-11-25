"""Payment orders and gateway callback logs.

Two tables, deliberately separate from ``afdian_orders``:

WHY NOT EXTEND ``afdian_orders``
--------------------------------
That table is shaped by the afdian platform's payload: ``remark``,
``month_count``, ``plan_id``, ``platform_user_private_id`` and a status enum
whose members (``PENDING_EMAIL``, ``REDEEMED``) describe afdian's
"buyer may not have left an email" problem. A hupijiao order has none of
those and has fields afdian lacks (our own ``out_trade_no`` is authoritative
rather than the platform's, and the amount is set by *us* before the buyer
pays, which is what makes the callback's amount check meaningful).

Forcing both into one table would leave a dozen null columns per row and, worse,
would make ``status`` mean two different things depending on ``channel``. New
channels therefore get a channel-neutral order table, and ``afdian_orders``
stays exactly as it is -- including its webhook, which must keep working for
orders already in flight.

WHY A SEPARATE CALLBACK TABLE RATHER THAN ``audit_logs``
--------------------------------------------------------
``AuditLog`` is a compliance record with a small JSON detail blob and permanent
retention. A payment callback needs the opposite: the *entire* raw payload kept
verbatim (it is the only evidence when a buyer says they paid and got nothing,
and the gateway's fields have changed before), a 90-day retention window, and a
query pattern of "every attempt against this order, newest first" rather than
"who changed what".

It is also written **before** signature verification. A rejected notification
that left no trace is undiagnosable -- you cannot tell a lost callback from a
forged one.

SECURITY NOTE ON ``raw_payload``
--------------------------------
The gateway's notification contains a ``hash`` but never the ``appsecret``, so
storing the payload verbatim does not store a credential. Nothing here may ever
contain an activation-code plaintext either: in the pre-generated pool model a
code's plaintext exists only at the instant it is generated and is never
recoverable afterwards, so codes live ONLY as digests in ``activation_codes``.
Unlike the afdian channel -- which minted a code per paid order and kept a
Fernet copy so a buyer could look it up by email -- a pool code cannot be
re-derived, so no encrypted copy is stored here. The buyer needs no code at all:
payment binds the licence to their email and they sign in with a verification
code.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPkMixin
from app.db.types import BigIntPk, Guid, str_enum
from app.models.enums import (
    CallbackDirection,
    CallbackResult,
    PaymentChannel,
    PaymentOrderStatus,
)

if TYPE_CHECKING:
    from app.models.activation import ActivationCode

__all__ = ["PaymentCallback", "PaymentOrder"]


class PaymentOrder(UUIDPkMixin, TimestampMixin, Base):
    """One order placed through a payment gateway.

    State machine: ``pending → paid`` or ``pending → cancelled``. Both edges are
    one-way. Nothing moves a paid order back to pending and nothing reopens a
    cancelled one -- a refund is recorded by the platform and surfaced through
    :attr:`platform_status`, never by rewinding :attr:`status`. That restriction
    is what makes the callback handler idempotent: a notification arriving after
    the order reached a terminal state is recognisable as a duplicate without
    asking the gateway again.

    Attributes:
        channel: which gateway placed the order.
        out_trade_no: *our* merchant order number, sent to the gateway as
            ``trade_order_id`` and echoed back in the notification. Unique, and
            the key the callback deduplicates on -- application-level checking
            alone would race, because two concurrent deliveries can both read
            "not yet paid" and both issue a code.
        status: where this order is in its lifecycle.
        buyer_email: the address that will receive the code. Captured *before*
            payment (that is the whole point of this channel over afdian, where
            the address has to be scraped out of an order note).
        amount: what the buyer must pay, fixed by us at order time and stored as
            ``Numeric(12, 2)`` so the callback comparison uses exact decimal
            arithmetic rather than float. This column is the authority for the
            amount check; the value in the notification is the claim being
            tested against it.
        title: product description sent to the gateway, already sanitised to its
            length and character limits.
        code_id: the activation code locked for this order. Set at creation, so
            an unpaid order already holds its code -- which is why
            :attr:`expire_at` exists.
        transaction_id: the gateway's transaction number, from the notification.
        open_order_id: the gateway's internal order id (confusingly named
            ``openid`` in its response for historical reasons).
        platform_status: the gateway's own status token (``OD`` paid, ``CD``
            refunded, ``RD`` refunding, ``UD`` refund failed, ``WP`` awaiting
            payment). Recorded verbatim so a refund is visible without a second
            source of truth.
        raw_response: the gateway's order-creation response. Kept because its
            fields have changed before and this is what makes an old order
            diagnosable. Never contains a credential.
        expire_at: when the locked code is released if still unpaid. Also the
            point after which the frontend stops polling.
        paid_at: when payment was confirmed.
        cancelled_at: when the order was cancelled and its code released.
    """

    __tablename__ = "payment_orders"
    __table_args__ = (
        # The daily cleanup sweeps "pending and expired", which is exactly this
        # pair; without it the sweep is a full scan that grows with sales.
        Index("ix_payment_orders_status_expire", "status", "expire_at"),
        # Buyer-facing lookup: "show me the orders for this address".
        Index("ix_payment_orders_buyer_email", "buyer_email"),
        # Admin default view: recent orders by status.
        Index("ix_payment_orders_status_created", "status", "created_at"),
        {"comment": "Orders placed through payment gateways"},
    )

    channel: Mapped[PaymentChannel] = mapped_column(
        str_enum(PaymentChannel, length=20),
        default=PaymentChannel.HUPIJIAO,
        nullable=False,
    )
    out_trade_no: Mapped[str] = mapped_column(
        String(32), nullable=False, unique=True, index=True
    )
    status: Mapped[PaymentOrderStatus] = mapped_column(
        str_enum(PaymentOrderStatus, length=16),
        default=PaymentOrderStatus.PENDING,
        nullable=False,
    )

    buyer_email: Mapped[str] = mapped_column(String(320), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    title: Mapped[str] = mapped_column(String(128), nullable=False, default="")

    # ---- v1.4: what this order actually sells -------------------------------
    # Before this, every order sold the same thing at ``hupijiao_price``. A Credits
    # package needs its own price and its own delivery, so the product is recorded
    # on the row rather than inferred from the amount (two products could share a
    # price, and inferring would then deliver the wrong one).
    product_id: Mapped[str] = mapped_column(
        String(40), nullable=False, default="licence", server_default="licence"
    )
    #: Credits to grant on settlement. 0 for a licence order.
    credits_amount: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    #: Buyer's account when already registered (Credits packages). NULL for a
    #: licence purchase, where the buyer has no account yet.
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    code_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("activation_codes.id", ondelete="SET NULL"),
        nullable=True,
    )

    transaction_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    open_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    platform_status: Mapped[str | None] = mapped_column(String(8), nullable=True)
    raw_response: Mapped[str | None] = mapped_column(Text, nullable=True)

    expire_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    #: The locked code, for the admin projection's ``code_prefix``.
    #:
    #: ``foreign_keys`` is required, not optional: ``activation_codes`` holds a
    #: reference back to this table (``order_id``) and this table holds ``code_id``,
    #: so SQLAlchemy cannot infer which FK this relationship follows and raises
    #: AmbiguousForeignKeysError at mapper configuration. The string form is used
    #: because ``ActivationCode`` is imported only under TYPE_CHECKING.
    #:
    #: Default lazy (not ``selectin``): the admin list explicitly passes
    #: ``selectinload(PaymentOrder.code)``, and the callback / poll paths touch
    #: only ``code_id`` (the column), never ``.code``. Eager-loading here would
    #: add a query to every payment callback for a field only the admin console
    #: reads.
    code: Mapped[ActivationCode | None] = relationship(
        "ActivationCode",
        foreign_keys="[PaymentOrder.code_id]",
    )

    @property
    def is_terminal(self) -> bool:
        """Whether the order has left the pending state for good.

        Returns:
            bool: True once paid or cancelled. A callback for a terminal order is
            a duplicate, not a state change.
        """
        return self.status in {PaymentOrderStatus.PAID, PaymentOrderStatus.CANCELLED}

    def __repr__(self) -> str:
        """Return a log-safe representation.

        Returns:
            str: order number, channel and status. The buyer's email, the amount
            and the encrypted code are omitted -- repr output lands in logs, and
            this row carries both personal data and a recoverable secret.
        """
        return (
            f"<PaymentOrder {self.out_trade_no} "
            f"channel={self.channel.value} status={self.status.value}>"
        )


class PaymentCallback(Base):
    """One attempt to tell us about a payment's status.

    Append-only and high-volume: every notification and every outbound query
    poll gets a row, including the ones we reject. Pruned after 90 days by the
    daily maintenance task.

    Attributes:
        id: auto-incrementing surrogate key, never exposed via the API.
            Integer rather than UUID for the same reason as ``AccessLog``: these
            rows are written constantly and pruned in bulk, so a monotonic key
            keeps the index dense and the retention DELETE cheap.
        order_id: the matched order, or NULL when the notification referenced an
            order we do not have. Kept nullable on purpose -- an unmatched
            callback is still worth recording, because "gateway sent something
            for an order that does not exist" is either a stale retry or an
            attack, and both need evidence.
        out_trade_no: the merchant order number as claimed by the payload,
            recorded even when it matched nothing.
        channel: which gateway sent it.
        direction: ``notify`` for an inbound gateway callback, ``query`` for a
            status we fetched ourselves. The distinction diagnoses lost
            notifications: a paid order whose only row says ``query`` means the
            callback never arrived.
        raw_payload: the complete parameter set, verbatim. The primary evidence
            for a disputed payment.
        signature_valid: whether the hash matched. Recorded for every attempt.
        amount_matched: whether the claimed amount equalled the order's. NULL
            when we never got far enough to compare (bad signature, unknown
            order) -- NULL means "not evaluated", which is not the same as
            False.
        result: the verdict, so an operator can filter "show me every rejection
            this week" without parsing payloads.
        error_detail: why it was rejected or what raised. Never contains a
            credential or a code plaintext.
        request_ip: source address, for abuse review.
        created_at: receipt time; also drives the 90-day retention window.
    """

    __tablename__ = "payment_callbacks"
    __table_args__ = (
        # "Every attempt against this order, newest first" -- the first thing
        # looked at when a buyer reports a missing code.
        Index("ix_payment_callbacks_order_created", "order_id", "created_at"),
        # Lookup by claimed order number, used before the order row is known.
        Index("ix_payment_callbacks_out_trade_no", "out_trade_no"),
        # The retention sweep deletes by age.
        Index("ix_payment_callbacks_created", "created_at"),
        # Verdict review: rejections over a time window.
        Index("ix_payment_callbacks_result_created", "result", "created_at"),
        {"comment": "Gateway payment notifications and query results"},
    )

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True, autoincrement=True)
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("payment_orders.id", ondelete="SET NULL"),
        nullable=True,
    )
    out_trade_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    channel: Mapped[PaymentChannel] = mapped_column(
        str_enum(PaymentChannel, length=20),
        default=PaymentChannel.HUPIJIAO,
        nullable=False,
    )
    direction: Mapped[CallbackDirection] = mapped_column(
        str_enum(CallbackDirection, length=12),
        default=CallbackDirection.NOTIFY,
        nullable=False,
    )
    raw_payload: Mapped[str] = mapped_column(Text, nullable=False)
    signature_valid: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    amount_matched: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    result: Mapped[CallbackResult] = mapped_column(
        str_enum(CallbackResult, length=24),
        nullable=False,
    )
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    request_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    def __repr__(self) -> str:
        """Return a log-safe representation.

        Returns:
            str: direction, verdict and order number. The raw payload is omitted
            even though it holds no credential: it is unbounded in size and repr
            output is meant to be short.
        """
        return (
            f"<PaymentCallback {self.direction.value} result={self.result.value} "
            f"order={self.out_trade_no}>"
        )
