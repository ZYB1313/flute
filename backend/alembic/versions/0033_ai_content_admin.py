"""AI user-input ledger, multi-file self-build, admin audit verbs (1.2.1 task B).

Revision ID: 0033_ai_content_admin
Revises: 0032_feynman_scope_v121
Create Date: 2026-12-02

1.2.1 任务B（站主明确要求，改约早期 I20「后台看不到对话内容」）：
1. 新表 ai_user_messages：用户发给 AI 的内容台账（chat/feynman/quiz 三模式，
   只存用户原话不存模型回复，append-only）。管理端经独立端点查看/导出 .md。
2. parse_jobs 加 files_json：多文件有序批次（任务五b，多选按序合并成一个库）。
3. audit_logs.action CHECK 放宽 3 个管理端动词（冻结字面量）。

downgrade：删新表、删新列、还原 CHECK。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0033_ai_content_admin"
down_revision: str | None = "0032_feynman_scope_v121"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: 本轮新增审计动词（冻结字面量，与 enums.AuditAction 同步）。
_NEW_AUDIT_ACTIONS = (
    "ai_content_view",
    "ai_content_export",
    "self_build_file_download",
)

#: 0030 之后的完整动词清单（0028 的 65 个 + v1.9 的 8 个）。
#: 冻结文本——绝不 import 活枚举。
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
)


def _check_sql(column: str, values: Sequence[str]) -> str:
    literals = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({literals})"


def _swap_check(table: str, column: str, name: str, values: Sequence[str]) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, _check_sql(column, values))


def upgrade() -> None:
    """Add the ledger table, multi-file column, widen audit CHECK."""
    # ---- 1. ai_user_messages（用户→AI 输入台账）----
    op.create_table(
        "ai_user_messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("space_id", sa.Uuid(), nullable=True),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("chapter", sa.String(length=300), server_default=sa.text("''"), nullable=False),
        sa.Column("turn_index", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("round_id", sa.String(length=64), server_default=sa.text("''"), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_ai_user_messages_user_id_users"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["space_id"], ["spaces.id"], name=op.f("fk_ai_user_messages_space_id_spaces"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_user_messages")),
    )
    op.create_index("ix_ai_user_messages_user_id", "ai_user_messages", ["user_id"])
    op.create_index("ix_ai_user_messages_space_id", "ai_user_messages", ["space_id"])
    op.create_index("ix_ai_user_messages_mode", "ai_user_messages", ["mode"])
    op.create_index("ix_ai_user_messages_created_at", "ai_user_messages", ["created_at"])

    # ---- 2. parse_jobs.files_json（多文件有序批次）----
    op.add_column(
        "parse_jobs",
        sa.Column(
            "files_json",
            sa.JSON().with_variant(sa.dialects.postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
    )

    # ---- 3. 审计动词 CHECK 放宽 ----
    _swap_check(
        "audit_logs",
        "action",
        "auditaction_enum",
        (*_OLD_AUDIT_ACTIONS, *_NEW_AUDIT_ACTIONS),
    )


def downgrade() -> None:
    """Drop the ledger table and column, restore the audit CHECK."""
    _swap_check("audit_logs", "action", "auditaction_enum", _OLD_AUDIT_ACTIONS)
    op.drop_column("parse_jobs", "files_json")
    op.drop_index("ix_ai_user_messages_created_at", table_name="ai_user_messages")
    op.drop_index("ix_ai_user_messages_mode", table_name="ai_user_messages")
    op.drop_index("ix_ai_user_messages_space_id", table_name="ai_user_messages")
    op.drop_index("ix_ai_user_messages_user_id", table_name="ai_user_messages")
    op.drop_table("ai_user_messages")
