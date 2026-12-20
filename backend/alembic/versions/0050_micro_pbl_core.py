"""Create the V2.3.0 Micro PBL table family and widen the audit CHECK.

Revision ID: 0050_micro_pbl_core
Revises: 0049_nickname_ai_owner_v220
Create Date: 2026-12-19

Micro PBL（数学建模 PBL 试点）的十张表：

* 内容态 content_sources / pbl_micros / pbl_micro_knowledge / pbl_paths
* 用户态 pbl_sessions / pbl_events / pbl_mastery / pbl_l4_unlocks /
  pbl_path_reviews
* 运营态 pbl_takedowns（版权投诉单）

audit_logs.action 的 CHECK 扩围接受七个 pbl_* 动词（冻结字面量，照 0045 先例）。
site_config 播 pbl_enabled 与 pbl_credit_prices 默认行（ON CONFLICT DO NOTHING，
不覆盖管理员值）。

REVERSIBILITY
-------------
downgrade 先收窄 CHECK（已有 pbl_* 审计行时失败，有意为之：降级不得静默删除
合规记录），再删配置行，最后按依赖逆序删表。
"""

from __future__ import annotations

import json
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0050_micro_pbl_core"
down_revision: str | None = "0049_nickname_ai_owner_v220"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSONB = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
_TS = sa.DateTime(timezone=True)

#: Name component; the project convention renders ``ck_audit_logs_auditaction_enum``.
_CONSTRAINT = "auditaction_enum"

#: Full literal list after 0045_channel_delete_audit (frozen text).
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
)

_NEW_VALUES: tuple[str, ...] = (
    "pbl_micro_edit",
    "pbl_micro_review",
    "pbl_import",
    "pbl_source_review",
    "pbl_path_edit",
    "pbl_prompt_update",
    "pbl_takedown",
)

_CONFIG_SEEDS: dict[str, object] = {
    "pbl_enabled": True,
    "pbl_credit_prices": {"l4_demo": 3, "path_review": 12, "card_draft": 8},
}

_TABLES: tuple[str, ...] = (
    "content_sources",
    "pbl_micros",
    "pbl_micro_knowledge",
    "pbl_paths",
    "pbl_sessions",
    "pbl_events",
    "pbl_mastery",
    "pbl_l4_unlocks",
    "pbl_path_reviews",
    "pbl_takedowns",
)


def _replace_constraint(values: tuple[str, ...]) -> None:
    """Drop and recreate the action CHECK with frozen developer literals."""
    quoted = ", ".join("'" + v.replace("'", "''") + "'" for v in values)
    op.drop_constraint(_CONSTRAINT, "audit_logs", type_="check")
    op.create_check_constraint(_CONSTRAINT, "audit_logs", f"action IN ({quoted})")


def upgrade() -> None:
    """Create the ten tables, widen the audit CHECK, seed two config rows."""
    op.create_table(
        "content_sources",
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("url", sa.String(length=500), nullable=False),
        sa.Column("license_spdx", sa.String(length=64), nullable=False),
        sa.Column("license_tier", sa.String(length=8), nullable=False),
        sa.Column("attribution", sa.String(length=500), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("fetch_spec", _JSONB, server_default=sa.text("'{}'"), nullable=False),
        sa.Column(
            "review_status",
            sa.Enum(
                "pending",
                "approved",
                "rejected",
                name="pblsourcestatus_enum",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("reviewed_by", sa.Uuid(), nullable=True),
        sa.Column("reviewed_at", _TS, nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False, comment="surrogate primary key"),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["reviewed_by"],
            ["users.id"],
            name=op.f("fk_content_sources_reviewed_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_content_sources")),
        sa.UniqueConstraint("code", name="uq_content_sources_code"),
        comment="V2.3 内容源注册表；approved 才可被已发布微项目引用",
    )

    op.create_table(
        "pbl_micros",
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("hook", sa.String(length=200), nullable=False),
        sa.Column("subject", sa.String(length=32), nullable=False),
        sa.Column("dimension", sa.String(length=32), nullable=False),
        sa.Column("difficulty", sa.String(length=16), nullable=False),
        sa.Column("lang", sa.String(length=16), nullable=False),
        sa.Column("minutes", sa.Integer(), nullable=False),
        sa.Column("tags", _JSONB, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=True),
        sa.Column("source_ref", sa.String(length=200), nullable=False),
        sa.Column("scenario_md", sa.Text(), nullable=False),
        sa.Column("question", sa.String(length=300), nullable=False),
        sa.Column("content", _JSONB, server_default=sa.text("'{}'"), nullable=False),
        sa.Column("demo_md", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "draft",
                "pending",
                "published",
                "archived",
                name="pblmicrostatus_enum",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("review_note", sa.String(length=500), nullable=False),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("published_at", _TS, nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False, comment="surrogate primary key"),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_pbl_micros_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["content_sources.id"],
            name=op.f("fk_pbl_micros_source_id_content_sources"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pbl_micros")),
        sa.UniqueConstraint("code", name="uq_pbl_micros_code"),
        comment="V2.3 微项目（内容态，published 才对学生可见）；content 含答案",
    )
    op.create_index(
        "ix_pbl_micros_status_subject", "pbl_micros", ["status", "subject"], unique=False
    )

    op.create_table(
        "pbl_micro_knowledge",
        sa.Column("micro_id", sa.Uuid(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("brief", sa.Text(), nullable=False),
        sa.Column("recall_q", sa.Text(), nullable=False),
        sa.Column("recall_a", sa.Text(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="surrogate primary key"),
        sa.ForeignKeyConstraint(
            ["micro_id"],
            ["pbl_micros.id"],
            name=op.f("fk_pbl_micro_knowledge_micro_id_pbl_micros"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pbl_micro_knowledge")),
        sa.UniqueConstraint("micro_id", "name", name="uq_pbl_micro_knowledge_micro_name"),
        comment="V2.3 微项目 x 知识点",
    )
    op.create_index("ix_pbl_micro_knowledge_name", "pbl_micro_knowledge", ["name"], unique=False)

    op.create_table(
        "pbl_paths",
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("intro", sa.Text(), nullable=False),
        sa.Column("items", _JSONB, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("published", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="surrogate primary key"),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pbl_paths")),
        sa.UniqueConstraint("code", name="uq_pbl_paths_code"),
        comment="V2.3 路径（聚合视图，微项目各自独立可完成）",
    )

    op.create_table(
        "pbl_sessions",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("micro_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "active",
                "completed",
                "abandoned",
                name="pblsessionstatus_enum",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("act", sa.Integer(), nullable=False),
        sa.Column("content_version", sa.Integer(), nullable=False),
        sa.Column("prediction", sa.String(length=300), nullable=False),
        sa.Column("self_ratings", _JSONB, server_default=sa.text("'{}'"), nullable=False),
        sa.Column("thread_state", _JSONB, server_default=sa.text("'{}'"), nullable=False),
        sa.Column("steps_state", _JSONB, server_default=sa.text("'{}'"), nullable=False),
        sa.Column("delivery", sa.Text(), nullable=False),
        sa.Column("delivery_tier", sa.String(length=16), nullable=False),
        sa.Column("help_count", sa.Integer(), nullable=False),
        sa.Column("coach_count", sa.Integer(), nullable=False),
        sa.Column("judge_count", sa.Integer(), nullable=False),
        sa.Column("coach_log", _JSONB, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("completed_at", _TS, nullable=True),
        sa.Column("deleted_at", _TS, nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False, comment="surrogate primary key"),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["micro_id"],
            ["pbl_micros.id"],
            name=op.f("fk_pbl_sessions_micro_id_pbl_micros"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_pbl_sessions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pbl_sessions")),
        comment="V2.3 微项目学习会话（用户态）",
    )
    op.create_index(
        "ix_pbl_sessions_micro_status", "pbl_sessions", ["micro_id", "status"], unique=False
    )
    op.create_index(
        "ix_pbl_sessions_user_updated", "pbl_sessions", ["user_id", "updated_at"], unique=False
    )
    op.create_index(
        "uq_pbl_sessions_active",
        "pbl_sessions",
        ["user_id", "micro_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active' AND deleted_at IS NULL"),
    )

    op.create_table(
        "pbl_events",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=True),
        sa.Column("micro_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("payload", _JSONB, server_default=sa.text("'{}'"), nullable=False),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="surrogate primary key"),
        sa.ForeignKeyConstraint(
            ["micro_id"],
            ["pbl_micros.id"],
            name=op.f("fk_pbl_events_micro_id_pbl_micros"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["pbl_sessions.id"],
            name=op.f("fk_pbl_events_session_id_pbl_sessions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_pbl_events_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pbl_events")),
        comment="V2.3 微项目事件（append-only）",
    )
    op.create_index(
        "ix_pbl_events_kind_created", "pbl_events", ["kind", "created_at"], unique=False
    )
    op.create_index("ix_pbl_events_session", "pbl_events", ["session_id"], unique=False)

    op.create_table(
        "pbl_mastery",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("knowledge", sa.String(length=80), nullable=False),
        sa.Column("micro_id", sa.Uuid(), nullable=True),
        sa.Column("baseline", sa.String(length=8), nullable=False),
        sa.Column("state", sa.String(length=8), nullable=False),
        sa.Column("stage", sa.Integer(), nullable=False),
        sa.Column("due_at", _TS, nullable=True),
        sa.Column("last_reviewed_at", _TS, nullable=True),
        sa.Column("reminded_at", _TS, nullable=True),
        sa.Column("deleted_at", _TS, nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False, comment="surrogate primary key"),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["micro_id"],
            ["pbl_micros.id"],
            name=op.f("fk_pbl_mastery_micro_id_pbl_micros"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_pbl_mastery_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pbl_mastery")),
        sa.UniqueConstraint("user_id", "knowledge", name="uq_pbl_mastery_user_knowledge"),
        comment="V2.3 知识点掌握度与间隔复习",
    )
    op.create_index("ix_pbl_mastery_user_due", "pbl_mastery", ["user_id", "due_at"], unique=False)

    op.create_table(
        "pbl_l4_unlocks",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("micro_id", sa.Uuid(), nullable=False),
        sa.Column("free", sa.Boolean(), nullable=False),
        sa.Column("credits", sa.Integer(), nullable=False),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="surrogate primary key"),
        sa.ForeignKeyConstraint(
            ["micro_id"],
            ["pbl_micros.id"],
            name=op.f("fk_pbl_l4_unlocks_micro_id_pbl_micros"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_pbl_l4_unlocks_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pbl_l4_unlocks")),
        sa.UniqueConstraint("user_id", "micro_id", name="uq_pbl_l4_unlocks_user_micro"),
        comment="V2.3 示范解锁；一人一微只付一次",
    )

    op.create_table(
        "pbl_path_reviews",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("path_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("credits", sa.Integer(), nullable=False),
        sa.Column("content_md", sa.Text(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="surrogate primary key"),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["path_id"],
            ["pbl_paths.id"],
            name=op.f("fk_pbl_path_reviews_path_id_pbl_paths"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_pbl_path_reviews_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pbl_path_reviews")),
        sa.UniqueConstraint("user_id", "path_id", "seq", name="uq_pbl_path_reviews_user_path_seq"),
        comment="V2.3 路径结项评审",
    )

    op.create_table(
        "pbl_takedowns",
        sa.Column("micro_id", sa.Uuid(), nullable=True),
        sa.Column("micro_title", sa.String(length=160), nullable=False),
        sa.Column("reporter_id", sa.Uuid(), nullable=True),
        sa.Column("contact", sa.String(length=200), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "received",
                "suspended",
                "reviewing",
                "restored",
                "removed",
                name="pbltakedownstatus_enum",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("history", _JSONB, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="surrogate primary key"),
        sa.Column("created_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", _TS, server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["micro_id"],
            ["pbl_micros.id"],
            name=op.f("fk_pbl_takedowns_micro_id_pbl_micros"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["reporter_id"],
            ["users.id"],
            name=op.f("fk_pbl_takedowns_reporter_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pbl_takedowns")),
        comment="V2.3 版权投诉处理",
    )
    op.create_index(
        "ix_pbl_takedowns_status", "pbl_takedowns", ["status", "created_at"], unique=False
    )

    _replace_constraint(_OLD_VALUES + _NEW_VALUES)
    for key, value in _CONFIG_SEEDS.items():
        op.execute(
            sa.text(
                "INSERT INTO site_config (key, value_json, is_secret) "
                "VALUES (:key, CAST(:value AS jsonb), false) "
                "ON CONFLICT (key) DO NOTHING"
            ).bindparams(key=key, value=json.dumps({"v": value}))
        )
    print("0050 upgrade: micro pbl tables created")


def downgrade() -> None:
    """Narrow the CHECK, drop the seeds, drop the tables in reverse order."""
    _replace_constraint(_OLD_VALUES)
    for key in _CONFIG_SEEDS:
        op.execute(sa.text("DELETE FROM site_config WHERE key = :key").bindparams(key=key))
    for table in reversed(_TABLES):
        op.drop_table(table)
    print("0050 downgrade: micro pbl tables dropped")
