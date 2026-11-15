"""Payment orders, callback logs, and the activation-code allocation pool.

Revision ID: 0005_payment_and_code_pool
Revises: 0004_audit_action_afdian
Create Date: 2026-10-13 00:00:00 UTC

WHAT THIS ADDS
--------------
1. ``payment_orders`` -- channel-neutral orders for gateways that share a table
   (hupijiao first). ``afdian_orders`` is left completely untouched: its webhook
   must keep working for orders already in flight, and its columns are shaped by
   that platform's payload.
2. ``payment_callbacks`` -- every notification *and* every outbound query poll,
   including rejected ones, with the raw payload verbatim. This is the evidence
   table for "I paid and got nothing".
3. Four columns on ``activation_codes`` -- ``status``, ``order_id``,
   ``user_email``, ``locked_at`` -- turning it into an allocatable pool.

WHY ``status`` IS NOT DERIVABLE FROM THE EXISTING COLUMNS
---------------------------------------------------------
``used_at`` / ``revoked_at`` / ``expire_at`` can express used, revoked and
expired. None of them can express *locked*: a code promised to an order that has
not paid yet. Afdian never needed that state because it mints a code only after
payment, so there was nothing to hold. A pre-generated pool does need it -- without
it, two concurrent orders can both read "this code looks free" and both take it.

BACKFILL
--------
Existing rows arrive with the column default ``available``, which is wrong for
codes that were already consumed. This migration rewrites them from the
timestamps that are already authoritative, in priority order: revoked, then used,
then expired, then available. Revoked wins over used because revocation is an
admin's deliberate act and must not be masked by a later redemption timestamp.

Without this backfill every historical code would re-enter the allocatable pool
and could be handed to a new buyer -- a used code sold twice.

``available`` is the expected result for almost no row: afdian minted codes
per-order, so they are all already used. **The pool starts empty on purpose.**
An operator must generate codes into it before enabling the gateway, and the
admin UI says so; ordering against an empty pool fails cleanly rather than
issuing nothing.

CONSTRAINT CREATION NOTE
------------------------
For the two NEW tables the enum CHECK constraints are emitted by
``op.create_table`` from the ``sa.Enum(..., name=...)`` argument, exactly as
migration 0003 does. For the column ADDED to an existing table, Alembic does not
create a CHECK constraint automatically -- ``op.create_check_constraint`` is
explicit and its name component must be ``activationcodestatus_enum`` so the
project naming convention renders the same
``ck_activation_codes_activationcodestatus_enum`` that ``str_enum`` declares in
the model. Getting that wrong is silent: the column would accept any string and
``tests/test_migration_model_parity.py`` would fail.

TABLE ORDER
-----------
``payment_orders`` is created before the new column on ``activation_codes``,
because that column's foreign key points at ``payment_orders``. The two tables
reference each other (order → code, code → order); creating the order table
first means each foreign key exists by the time it is declared.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005_payment_and_code_pool"
down_revision: str | None = "0004_audit_action_afdian"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Name COMPONENT for the added column's CHECK constraint, not the rendered
#: name. The project naming convention
#: (``ck_%(table_name)s_%(constraint_name)s``, see ``app/db/base.py``) is applied
#: to it, yielding ``ck_activation_codes_activationcodestatus_enum`` -- the same
#: name ``str_enum`` gives the model column. See migration 0004 for why passing
#: an already-rendered name here breaks.
_CODE_STATUS_CONSTRAINT = "activationcodestatus_enum"

#: Members of :class:`~app.models.enums.ActivationCodeStatus`, in declaration
#: order. Must stay in sync with the model; the parity test enforces it.
_CODE_STATUS_VALUES: tuple[str, ...] = (
    "available",
    "locked",
    "used",
    "expired",
    "revoked",
)


def upgrade() -> None:
    """Create the payment tables, then extend and backfill the code pool."""
    op.create_table(
        "payment_orders",
        sa.Column(
            "channel",
            sa.Enum(
                "hupijiao",
                "afdian",
                name="paymentchannel_enum",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("out_trade_no", sa.String(length=32), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "paid",
                "cancelled",
                name="paymentorderstatus_enum",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        sa.Column("buyer_email", sa.String(length=320), nullable=False),
        sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("title", sa.String(length=128), nullable=False),
        sa.Column("code_id", sa.Uuid(), nullable=True),
        sa.Column("transaction_id", sa.String(length=64), nullable=True),
        sa.Column("open_order_id", sa.String(length=64), nullable=True),
        sa.Column("platform_status", sa.String(length=8), nullable=True),
        sa.Column("raw_response", sa.Text(), nullable=True),
        sa.Column("expire_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False, comment="surrogate primary key"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["code_id"],
            ["activation_codes.id"],
            name=op.f("fk_payment_orders_code_id_activation_codes"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_payment_orders")),
        sa.UniqueConstraint("out_trade_no", name=op.f("uq_payment_orders_out_trade_no")),
        comment="Orders placed through payment gateways",
    )
    op.create_index(
        op.f("ix_payment_orders_out_trade_no"), "payment_orders", ["out_trade_no"], unique=True
    )
    op.create_index(
        "ix_payment_orders_status_expire", "payment_orders", ["status", "expire_at"], unique=False
    )
    op.create_index(
        "ix_payment_orders_buyer_email", "payment_orders", ["buyer_email"], unique=False
    )
    op.create_index(
        "ix_payment_orders_status_created",
        "payment_orders",
        ["status", "created_at"],
        unique=False,
    )

    op.create_table(
        "payment_callbacks",
        sa.Column("order_id", sa.Uuid(), nullable=True),
        sa.Column("out_trade_no", sa.String(length=64), nullable=True),
        sa.Column(
            "channel",
            sa.Enum(
                "hupijiao",
                "afdian",
                name="paymentchannel_enum",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column(
            "direction",
            sa.Enum(
                "notify",
                "query",
                "manual",
                name="callbackdirection_enum",
                native_enum=False,
                create_constraint=True,
                length=12,
            ),
            nullable=False,
        ),
        sa.Column("raw_payload", sa.Text(), nullable=False),
        sa.Column(
            "signature_valid",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("amount_matched", sa.Boolean(), nullable=True),
        sa.Column(
            "result",
            sa.Enum(
                "accepted",
                "duplicate",
                "rejected_signature",
                "rejected_amount",
                "rejected_status",
                "not_found",
                "error",
                name="callbackresult_enum",
                native_enum=False,
                create_constraint=True,
                length=24,
            ),
            nullable=False,
        ),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("request_ip", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["payment_orders.id"],
            name=op.f("fk_payment_callbacks_order_id_payment_orders"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_payment_callbacks")),
        comment="Gateway payment notifications and query results",
    )
    op.create_index(
        "ix_payment_callbacks_order_created",
        "payment_callbacks",
        ["order_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_payment_callbacks_out_trade_no",
        "payment_callbacks",
        ["out_trade_no"],
        unique=False,
    )
    op.create_index(
        "ix_payment_callbacks_created", "payment_callbacks", ["created_at"], unique=False
    )
    op.create_index(
        "ix_payment_callbacks_result_created",
        "payment_callbacks",
        ["result", "created_at"],
        unique=False,
    )

    # --- extend activation_codes into an allocatable pool --------------------
    op.add_column(
        "activation_codes",
        sa.Column(
            "status",
            sa.String(length=16),
            # Server default is what lets this run on a populated table without a
            # rewrite: every existing row lands on 'available', then the backfill
            # below corrects the ones whose timestamps say otherwise.
            server_default=sa.text("'available'"),
            nullable=False,
        ),
    )
    op.add_column(
        "activation_codes",
        sa.Column("order_id", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "activation_codes",
        sa.Column("user_email", sa.String(length=320), nullable=True),
    )
    op.add_column(
        "activation_codes",
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
    )

    # Alembic does not create a CHECK constraint for an added Enum column, so it
    # is explicit. Dropping the server default afterwards keeps the model and the
    # database alike: the ORM supplies the default for new rows, and a stale
    # server default would silently mask a service that forgets to set status.
    quoted = ", ".join("'" + v + "'" for v in _CODE_STATUS_VALUES)
    op.create_check_constraint(
        _CODE_STATUS_CONSTRAINT,
        "activation_codes",
        f"status IN ({quoted})",
    )
    op.alter_column("activation_codes", "status", server_default=None)

    op.create_foreign_key(
        op.f("fk_activation_codes_order_id_payment_orders"),
        "activation_codes",
        "payment_orders",
        ["order_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        op.f("ix_activation_codes_user_email"),
        "activation_codes",
        ["user_email"],
        unique=False,
    )

    # Backfill from the timestamps that are already authoritative. Priority
    # order matters: revoked before used, because revocation is an admin's
    # deliberate act and must not be masked by a redemption timestamp.
    op.execute(
        """
        UPDATE activation_codes SET status = 'revoked' WHERE revoked_at IS NOT NULL
        """
    )
    op.execute(
        """
        UPDATE activation_codes
           SET status = 'used'
         WHERE revoked_at IS NULL AND used_at IS NOT NULL
        """
    )
    op.execute(
        """
        UPDATE activation_codes
           SET status = 'expired'
         WHERE revoked_at IS NULL
           AND used_at IS NULL
           AND expire_at IS NOT NULL
           AND expire_at <= now()
        """
    )

    # Built after the backfill so the index covers the real allocatable set.
    # Partial over status = 'available' because used codes are never deleted, so
    # an unfiltered index would grow forever while the pool stays small.
    op.create_index(
        "ix_activation_codes_available",
        "activation_codes",
        ["created_at"],
        unique=False,
        postgresql_where=sa.text("status = 'available'"),
    )


def downgrade() -> None:
    """Remove the payment tables and the code-pool columns.

    Dropping ``activation_codes.status`` discards the pool state, but the
    timestamps it was derived from are still there and still authoritative, so a
    later upgrade can rebuild it exactly. Nothing that grants access is lost:
    ``licenses`` is untouched, and codes that were ``used`` keep their
    ``used_at``.

    ``payment_orders`` rows are dropped with the table. That is deliberate --
    keeping orders while dropping the schema that describes them would leave an
    unreadable table behind. Export the rows first if the history matters.
    """
    op.drop_index("ix_activation_codes_available", table_name="activation_codes")
    op.drop_index(op.f("ix_activation_codes_user_email"), table_name="activation_codes")
    op.drop_constraint(
        op.f("fk_activation_codes_order_id_payment_orders"),
        "activation_codes",
        type_="foreignkey",
    )
    op.drop_constraint(_CODE_STATUS_CONSTRAINT, "activation_codes", type_="check")
    op.drop_column("activation_codes", "locked_at")
    op.drop_column("activation_codes", "user_email")
    op.drop_column("activation_codes", "order_id")
    op.drop_column("activation_codes", "status")

    op.drop_table("payment_callbacks")
    op.drop_table("payment_orders")
