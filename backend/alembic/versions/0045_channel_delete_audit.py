"""Widen the audit_logs.action CHECK for the channel-delete verb (v2.0.4).

Revision ID: 0045_channel_delete_audit
Revises: 0044_solve_ai_source
Create Date: 2026-12-13 00:00:00 UTC

WHY THIS MIGRATION EXISTS
-------------------------
The site owner asked for channel deletion in the admin console ("模型通道里
可以删除模型"). :class:`~app.models.enums.AuditAction` gains ``CHANNEL_DELETE``
so the destructive operation is auditable under its own verb -- separate from
``CHANNEL_TOGGLE``, because disabling is reversible and deleting is not, and an
operator filtering "who deleted which channel" must not get toggle rows mixed
in.

``audit_logs.action`` is VARCHAR + a CHECK constraint whose literal list was
last widened by 0042_solve_core_v2 (``solve_review``). Without this migration
the Python enum accepts the verb, the ORM sends it, and PostgreSQL rejects the
insert with a ``ck_audit_logs_auditaction_enum`` violation. ``write_audit`` runs
inside the caller's transaction, so the rejection would abort the DELETE
request itself -- the operator could never delete a channel.

WHY DROP + ADD
--------------
PostgreSQL CHECK constraints are immutable; drop + recreate inside the
migration transaction rewrites no data. The new list is a strict superset of
the old one, so every stored row stays legal. Literals are frozen text, never
imported from the live enum (project parity discipline).

REVERSIBILITY
-------------
``downgrade()`` restores the post-0044 list. It fails if any row already
carries ``channel_delete`` -- intentional: a downgrade must not silently delete
compliance records to succeed.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0045_channel_delete_audit"
down_revision: str | None = "0044_solve_ai_source"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Constraint NAME COMPONENT (rendered ``ck_audit_logs_auditaction_enum`` by the
#: project naming convention); passing the rendered name would miss the DROP.
_CONSTRAINT = "auditaction_enum"

#: Full literal list after 0042_solve_core_v2 (frozen text).
_OLD_VALUES: tuple[str, ...] = (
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
    "code_auto_restock",
    "code_admin_bind",
    "space_delete",
    "credit_adjust",
    "trial_register",
    "trial_extend",
    "trial_redeem",
    "sponsor_lookup",
    "sponsor_import",
    "sponsor_delete",
    "trial_mail_sent",
    "trial_data_purge",
    "ai_content_view",
    "ai_content_export",
    "self_build_file_download",
    "solve_review",
)

#: The verb added by this migration (14 chars, inside VARCHAR(40)).
_NEW_VALUES: tuple[str, ...] = ("channel_delete",)


def _replace_constraint(values: tuple[str, ...]) -> None:
    """Drop and recreate the action CHECK with ``values`` (developer constants
    only; single quotes doubled so a literal cannot break out)."""
    quoted = ", ".join("'" + v.replace("'", "''") + "'" for v in values)
    op.drop_constraint(_CONSTRAINT, "audit_logs", type_="check")
    op.create_check_constraint(_CONSTRAINT, "audit_logs", f"action IN ({quoted})")


def upgrade() -> None:
    """Widen the constraint to include channel_delete."""
    _replace_constraint(_OLD_VALUES + _NEW_VALUES)


def downgrade() -> None:
    """Restore the post-0044 constraint; fails if channel_delete rows exist."""
    _replace_constraint(_OLD_VALUES)
