"""0017: reversible code ciphertext + auto-restock audit verb.

Revision ID: 0017_code_display_and_restock
Revises: 0016_paid_channel_balance_guard

Two additive changes:

1. ``activation_codes.code_encrypted`` (nullable VARCHAR 512). The owner asked
   for the paid activation code to be shown, copyable and auto-filled after
   checkout. Codes were hash-only, and a SHA-256 digest cannot be reversed, so
   that request was impossible. This follows the pattern the afdian channel
   already uses (``AfdianOrder.code_encrypted``): Fernet ciphertext whose key
   derives from SECRET_KEY, so a database dump alone still yields no usable
   code. Redemption keeps verifying against ``code_hash``; this column is for
   display to the entitled buyer only.

   Nullable on purpose: codes minted before this revision have no ciphertext.
   They still redeem normally, they just cannot be re-displayed.

2. ``audit_logs.action`` gains ``code_auto_restock`` so the automatic top-up is
   separable from an operator's manual ``code_generate`` in the audit filter.
   Same CHECK-constraint trap as 0006/0014/0016: the literals are baked in at
   table creation, so a new verb is rejected until the constraint is widened.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "0017_code_display_and_restock"
down_revision = "0016_paid_channel_balance_guard"
branch_labels = None
depends_on = None

_NEW_AUDIT_ACTIONS = ("code_auto_restock",)

#: Verbs allowed BEFORE this revision: 0016's list + its addition. Frozen text.
_OLD_AUDIT_ACTIONS = (
    "login",
    "login_failed",
    "logout",
    "code_sent",
    "register",
    "token_refresh",
    "session_kicked",
    "node_read",
    "node_create",
    "node_update",
    "node_delete",
    "node_publish",
    "node_rollback",
    "import_start",
    "import_done",
    "git_sync",
    "code_generate",
    "code_revoke",
    "code_extend",
    "user_disable",
    "user_enable",
    "license_extend",
    "config_update",
    "view_share",
    "view_share_revoked",
    "share_create",
    "asset_download",
    "account_delete",
    "rate_limited",
    "devtools_alert",
    "burst_alert",
    "afdian_order_received",
    "afdian_code_issued",
    "afdian_email_bound",
    "afdian_webhook_rejected",
    "payment_order_created",
    "payment_notify_rejected",
    "payment_paid",
    "payment_cancelled",
    "code_pool_locked",
    "code_pool_released",
    "activation_brute_force_blocked",
    "admin_login_failed",
    "admin_brute_force_blocked",
    "admin_password_changed",
    "admin_totp_enabled",
    "admin_totp_disabled",
    "admin_totp_failed",
    "upload_rejected",
    "node_soft_delete",
    "node_restore",
    "node_replace",
    "channel_create",
    "channel_key_rotate",
    "channel_toggle",
    "tag_create",
    "tag_update",
    "tag_delete",
    "temp_cleanup",
    "import_retry",
    "channel_balance_guard",
)


def _check_sql(column: str, values: Sequence[str]) -> str:
    literals = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({literals})"


def _swap_check(table: str, column: str, name: str, values: Sequence[str]) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, _check_sql(column, values))


def upgrade() -> None:
    op.add_column(
        "activation_codes",
        sa.Column(
            "code_encrypted",
            sa.String(length=512),
            nullable=True,
            comment=(
                "Fernet ciphertext for post-purchase display to the buyer. "
                "Redemption still verifies code_hash; NULL for pre-0017 codes."
            ),
        ),
    )
    _swap_check(
        "audit_logs",
        "action",
        "auditaction_enum",
        (*_OLD_AUDIT_ACTIONS, *_NEW_AUDIT_ACTIONS),
    )


def downgrade() -> None:
    _swap_check("audit_logs", "action", "auditaction_enum", _OLD_AUDIT_ACTIONS)
    op.drop_column("activation_codes", "code_encrypted")
