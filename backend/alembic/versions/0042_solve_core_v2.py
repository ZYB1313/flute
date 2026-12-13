"""Create the V2.0.0 solve table family and widen enum CHECKs.

Revision ID: 0042_solve_core_v2
Revises: 0041_feynman_verdict_guard_v110
Create Date: 2026-12-12

V2.0.0 大题刷题与改错题（阶段1最小闭环）：

* 六张新表：solve_problems / solve_ref_steps（内容态，审核后可见）、
  solve_attempts / solve_steps / solve_events / solve_error_items（用户态，
  双键+软删，V-C1）。solve_events append-only（V-C2：步骤事件不进
  learning_entries）。
* learning_entries.entry_type CHECK 扩围接受 solve（照 0039 先例）。
* audit_logs.action CHECK 扩围接受 solve_review（照 0033 先例，冻结字面量）。
* site_config 播 solve_enabled 默认行（ON CONFLICT DO NOTHING，不覆盖管理员值）。

downgrade 对称：收窄 CHECK（已有新值行时失败——有意为之，不静默删数据）、
删开关行、按依赖序删六表。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0042_solve_core_v2"
down_revision: str | None = "0041_feynman_verdict_guard_v110"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSONB = sa.JSON().with_variant(sa.dialects.postgresql.JSONB(astext_type=sa.Text()), "postgresql")

#: entry_type CHECK：0039 之后的完整清单（冻结文本，绝不 import 活枚举）。
_OLD_ENTRY_VALUES: tuple[str, ...] = (
    "weakness",
    "concept",
    "quiz",
    "feynman",
    "widget_quiz",
    "feynman_pass",
    "feynman_tree",
)
_NEW_ENTRY_VALUES: tuple[str, ...] = ("solve",)

#: audit action CHECK：0033 之后的完整清单（冻结文本）。
_OLD_AUDIT_ACTIONS: tuple[str, ...] = (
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
)
_NEW_AUDIT_ACTIONS: tuple[str, ...] = ("solve_review",)


def _check_sql(column: str, values: Sequence[str]) -> str:
    literals = ", ".join("'" + v.replace("'", "''") + "'" for v in values)
    return f"{column} IN ({literals})"


def _swap_check(table: str, column: str, name: str, values: Sequence[str]) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, _check_sql(column, values))


def upgrade() -> None:
    """Create the six solve tables, widen both CHECKs, seed the switch."""
    # ---- 1. solve_problems（内容态）----
    op.create_table(
        "solve_problems",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("space_id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.Uuid(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=400), nullable=False),
        sa.Column("statement_md", sa.Text(), nullable=False),
        sa.Column("answer_md", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("first_error_idx", sa.Integer(), nullable=True),
        sa.Column("meta", _JSONB, server_default=sa.text("'{}'"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["space_id"], ["spaces.id"],
            name=op.f("fk_solve_problems_space_id_spaces"), ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["node_id"], ["nodes.id"],
            name=op.f("fk_solve_problems_node_id_nodes"), ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_solve_problems")),
        sa.UniqueConstraint("node_id", "ordinal", name="uq_solve_problems_node_ordinal"),
        sa.CheckConstraint(
            _check_sql("status", ("draft", "needs_review", "published", "rejected")),
            name="solveproblemstatus_enum",
        ),
    )
    op.create_index("ix_solve_problems_space_status", "solve_problems", ["space_id", "status"])

    # ---- 2. solve_ref_steps（内容态）----
    op.create_table(
        "solve_ref_steps",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("problem_id", sa.Uuid(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("step_md", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["problem_id"], ["solve_problems.id"],
            name=op.f("fk_solve_ref_steps_problem_id_solve_problems"), ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_solve_ref_steps")),
        sa.UniqueConstraint("problem_id", "ordinal", name="uq_solve_ref_steps_problem_ordinal"),
    )

    # ---- 3. solve_attempts（用户态）----
    op.create_table(
        "solve_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("space_id", sa.Uuid(), nullable=False),
        sa.Column("problem_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"],
            name=op.f("fk_solve_attempts_user_id_users"), ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["space_id"], ["spaces.id"],
            name=op.f("fk_solve_attempts_space_id_spaces"), ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["problem_id"], ["solve_problems.id"],
            name=op.f("fk_solve_attempts_problem_id_solve_problems"), ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_solve_attempts")),
        sa.CheckConstraint(
            _check_sql("status", ("in_progress", "completed", "abandoned")),
            name="solveattemptstatus_enum",
        ),
    )
    op.create_index(
        "ix_solve_attempts_user_space_created",
        "solve_attempts",
        ["user_id", "space_id", "created_at"],
    )

    # ---- 4. solve_steps（用户态，随 attempt 级联）----
    op.create_table(
        "solve_steps",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("attempt_id", sa.Uuid(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("latex", sa.Text(), nullable=False),
        sa.Column("verdict", sa.String(length=32), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["attempt_id"], ["solve_attempts.id"],
            name=op.f("fk_solve_steps_attempt_id_solve_attempts"), ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_solve_steps")),
        sa.UniqueConstraint("attempt_id", "ordinal", name="uq_solve_steps_attempt_ordinal"),
        sa.CheckConstraint(
            _check_sql("verdict", ("correct", "incorrect", "uncertain")),
            name="solveverdict_enum",
        ),
    )

    # ---- 5. solve_events（append-only，V-C2）----
    op.create_table(
        "solve_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("attempt_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("payload", _JSONB, server_default=sa.text("'{}'"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["attempt_id"], ["solve_attempts.id"],
            name=op.f("fk_solve_events_attempt_id_solve_attempts"), ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_solve_events")),
    )
    op.create_index("ix_solve_events_attempt_created", "solve_events", ["attempt_id", "created_at"])

    # ---- 6. solve_error_items（用户态，三台阶）----
    op.create_table(
        "solve_error_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("space_id", sa.Uuid(), nullable=False),
        sa.Column("problem_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_id", sa.Uuid(), nullable=True),
        sa.Column("wrong_steps", _JSONB, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("first_error_idx", sa.Integer(), nullable=True),
        sa.Column("standard_reason", sa.Text(), nullable=False),
        sa.Column("stage", sa.String(length=32), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("corrected_latex", sa.Text(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"],
            name=op.f("fk_solve_error_items_user_id_users"), ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["space_id"], ["spaces.id"],
            name=op.f("fk_solve_error_items_space_id_spaces"), ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["problem_id"], ["solve_problems.id"],
            name=op.f("fk_solve_error_items_problem_id_solve_problems"), ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["attempt_id"], ["solve_attempts.id"],
            name=op.f("fk_solve_error_items_attempt_id_solve_attempts"), ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_solve_error_items")),
        sa.CheckConstraint(
            _check_sql("stage", ("none", "located", "explained", "corrected")),
            name="solveerrorstage_enum",
        ),
    )
    op.create_index(
        "ix_solve_error_items_user_space_created",
        "solve_error_items",
        ["user_id", "space_id", "created_at"],
    )

    # ---- 7. 枚举 CHECK 扩围 ----
    _swap_check(
        "learning_entries", "entry_type", "entrytype_enum",
        (*_OLD_ENTRY_VALUES, *_NEW_ENTRY_VALUES),
    )
    _swap_check(
        "audit_logs", "action", "auditaction_enum",
        (*_OLD_AUDIT_ACTIONS, *_NEW_AUDIT_ACTIONS),
    )

    # ---- 8. solve_enabled 默认行（不覆盖管理员值）----
    op.execute(
        sa.text(
            "INSERT INTO site_config (key, value_json, is_secret) "
            "VALUES ('solve_enabled', CAST(:value AS jsonb), false) "
            "ON CONFLICT (key) DO NOTHING"
        ).bindparams(value='{"v": true}')
    )


def downgrade() -> None:
    """Restore the post-0041 state: CHECKs, config row, six tables.

    CHECK 收窄在已有 solve / solve_review 行时会失败——有意为之：学习行与
    审计行是用户/合规记录，降级不得静默删除。
    """
    op.execute(sa.text("DELETE FROM site_config WHERE key = 'solve_enabled'"))
    _swap_check("audit_logs", "action", "auditaction_enum", _OLD_AUDIT_ACTIONS)
    _swap_check("learning_entries", "entry_type", "entrytype_enum", _OLD_ENTRY_VALUES)
    op.drop_index("ix_solve_error_items_user_space_created", table_name="solve_error_items")
    op.drop_table("solve_error_items")
    op.drop_index("ix_solve_events_attempt_created", table_name="solve_events")
    op.drop_table("solve_events")
    op.drop_table("solve_steps")
    op.drop_index("ix_solve_attempts_user_space_created", table_name="solve_attempts")
    op.drop_table("solve_attempts")
    op.drop_table("solve_ref_steps")
    op.drop_index("ix_solve_problems_space_status", table_name="solve_problems")
    op.drop_table("solve_problems")
