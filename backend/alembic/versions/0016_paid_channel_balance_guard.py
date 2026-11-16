"""0016: paid-channel balance guard (audit verb + auto-disable marker).

Revision ID: 0016_paid_channel_balance_guard
Revises: 0015_search_path_restore

Two small additive changes, both needed by the balance watchdog:

1. ``audit_logs.action`` gains ``channel_balance_guard``. The audit column is
   VARCHAR + CHECK with the literals baked in at table creation, so a new verb
   is rejected by the database until the constraint is widened -- the same trap
   0006 and 0014 hit, and ``test_migration_model_parity.py`` exists precisely to
   catch a model edit that forgets its migration.

2. ``model_channels.auto_disabled_reason`` records WHY the watchdog disabled a
   row. Without it the guard cannot tell "I turned this off because the balance
   ran out" from "an operator turned this off on purpose", and resuming on
   balance recovery would silently override a human decision. Nullable string:
   NULL means "never auto-disabled", so existing rows need no backfill and an
   operator-disabled channel stays disabled no matter what the balance does.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision = "0016_paid_channel_balance_guard"
down_revision = "0015_search_path_restore"
branch_labels = None
depends_on = None

#: Verbs this revision adds.
_NEW_AUDIT_ACTIONS = ("channel_balance_guard",)

#: Every verb allowed BEFORE this revision: 0014's old list + 0014's new list.
#: Frozen on purpose -- a migration must not re-read the model, or a later model
#: edit would silently rewrite what this historical revision means.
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
)


def _check_sql(column: str, values: Sequence[str]) -> str:
    literals = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({literals})"


def _swap_check(table: str, column: str, name: str, values: Sequence[str]) -> None:
    """Drop and recreate one enum CHECK constraint (same helper as 0014)."""
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, _check_sql(column, values))


def upgrade() -> None:
    op.add_column(
        "model_channels",
        sa.Column(
            "auto_disabled_reason",
            sa.String(length=60),
            nullable=True,
            comment=(
                "Set by the balance watchdog when it disables a channel "
                "('balance_low'); NULL otherwise. Lets the watchdog resume only "
                "what IT stopped, never an operator's manual decision."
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
    op.drop_column("model_channels", "auto_disabled_reason")
