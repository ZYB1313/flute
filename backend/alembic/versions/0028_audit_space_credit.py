"""Widen audit_logs.action CHECK for space_delete and credit_adjust (v1.6).

Revision ID: 0028_audit_space_credit
Revises: 0027_highlight_color
Create Date: 2026-11-28

v1.6 需求9（管理员删除知识库）与需求11（自定义任意用户 Credits）各引入一个
审计动词。``audit_logs.action`` 是 VARCHAR + CHECK，枚举加成员必须配套迁移，
否则 write_audit 在调用方事务内被数据库拒绝、连带回滚整个请求。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0028_audit_space_credit"
down_revision: str | None = "0027_highlight_color"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NEW_AUDIT_ACTIONS = ("space_delete", "credit_adjust")

#: Verbs allowed BEFORE this revision: 0018's full list including its addition.
#: Frozen text -- never import the live enum here.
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
    "code_auto_restock",
    "code_admin_bind",
)


def _check_sql(column: str, values: Sequence[str]) -> str:
    literals = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({literals})"


def _swap_check(table: str, column: str, name: str, values: Sequence[str]) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, _check_sql(column, values))


def upgrade() -> None:
    """Widen the constraint to include the two v1.6 admin verbs."""
    _swap_check(
        "audit_logs",
        "action",
        "auditaction_enum",
        (*_OLD_AUDIT_ACTIONS, *_NEW_AUDIT_ACTIONS),
    )


def downgrade() -> None:
    """Restore the pre-v1.6 constraint (fails if new verbs already stored)."""
    _swap_check("audit_logs", "action", "auditaction_enum", _OLD_AUDIT_ACTIONS)