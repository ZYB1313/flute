"""AI Course Studio: authoring sessions, revisions and messages (v4.0.0).

Revision ID: 0057_pbl_authoring
Revises: 0056_notes_and_granularity
Create Date: 2026-12-26

三张新表承载「AI 课程工作室」：一次创作会话、它的内容包修订（每次 AI 改动 / 自动修复 / 人工
改动各一条）、对话记录。保存之前不写 ``pbl_micros``；保存后落到既有审核闸门。

``audit_logs.action`` 的 CHECK 加入 ``pbl_studio``（字面量冻结，不从枚举导入）。降级时若已有
``pbl_studio`` 审计行会失败——有意为之：不能为了降级悄悄删合规记录。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0057_pbl_authoring"
down_revision: str | None = "0056_notes_and_granularity"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSONB = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
_CONSTRAINT = "auditaction_enum"

#: 0050 之后的完整列表（冻结文本）。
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
    "channel_delete",
    "pbl_micro_edit",
    "pbl_micro_review",
    "pbl_import",
    "pbl_source_review",
    "pbl_path_edit",
    "pbl_prompt_update",
    "pbl_takedown",
)
_NEW_VALUES: tuple[str, ...] = ("pbl_studio",)


def _replace_constraint(values: tuple[str, ...]) -> None:
    quoted = ", ".join("'" + v.replace("'", "''") + "'" for v in values)
    op.drop_constraint(_CONSTRAINT, "audit_logs", type_="check")
    op.create_check_constraint(_CONSTRAINT, "audit_logs", f"action IN ({quoted})")


def upgrade() -> None:
    """Create the studio tables and widen the audit CHECK."""
    op.create_table(
        "pbl_authoring_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("title", sa.String(length=160), nullable=False, server_default=""),
        sa.Column("brief", sa.Text(), nullable=False, server_default=""),
        sa.Column("domain", sa.String(length=16), nullable=False, server_default="engineering"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="outline"),
        sa.Column("outline", _JSONB, server_default=sa.text("'{}'"), nullable=False),
        sa.Column("current_revision", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("busy", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("progress", _JSONB, server_default=sa.text("'{}'"), nullable=False),
        sa.Column("saved_micro_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], ondelete="SET NULL",
            name=op.f("fk_pbl_authoring_sessions_created_by_users"),
        ),
        sa.ForeignKeyConstraint(
            ["saved_micro_id"], ["pbl_micros.id"], ondelete="SET NULL",
            name=op.f("fk_pbl_authoring_sessions_saved_micro_id_pbl_micros"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pbl_authoring_sessions")),
        comment="V4.0 AI 课程工作室：创作会话",
    )
    op.create_index(
        "ix_pbl_authoring_sessions_owner", "pbl_authoring_sessions", ["created_by", "updated_at"]
    )
    op.create_table(
        "pbl_authoring_revisions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("n", sa.Integer(), nullable=False),
        sa.Column("pack", _JSONB, server_default=sa.text("'{}'"), nullable=False),
        sa.Column("patch", _JSONB, server_default=sa.text("'{}'"), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False, server_default="ai"),
        sa.Column("note", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("report", _JSONB, server_default=sa.text("'{}'"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["session_id"], ["pbl_authoring_sessions.id"], ondelete="CASCADE",
            name=op.f("fk_pbl_authoring_revisions_session_id_pbl_authoring_sessions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pbl_authoring_revisions")),
        sa.UniqueConstraint("session_id", "n", name="uq_pbl_authoring_revisions_session_n"),
        comment="V4.0 AI 课程工作室：内容包修订",
    )
    op.create_table(
        "pbl_authoring_messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False, server_default=""),
        sa.Column("revision_n", sa.Integer(), nullable=True),
        sa.Column("tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["session_id"], ["pbl_authoring_sessions.id"], ondelete="CASCADE",
            name=op.f("fk_pbl_authoring_messages_session_id_pbl_authoring_sessions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pbl_authoring_messages")),
        comment="V4.0 AI 课程工作室：对话",
    )
    op.create_index(
        "ix_pbl_authoring_messages_session", "pbl_authoring_messages", ["session_id", "created_at"]
    )
    _replace_constraint(_OLD_VALUES + _NEW_VALUES)


def downgrade() -> None:
    """Narrow the CHECK and drop the studio tables."""
    _replace_constraint(_OLD_VALUES)
    op.drop_index("ix_pbl_authoring_messages_session", table_name="pbl_authoring_messages")
    op.drop_table("pbl_authoring_messages")
    op.drop_table("pbl_authoring_revisions")
    op.drop_index("ix_pbl_authoring_sessions_owner", table_name="pbl_authoring_sessions")
    op.drop_table("pbl_authoring_sessions")
