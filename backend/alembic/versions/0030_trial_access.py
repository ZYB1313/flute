"""Free trial access, sponsor lookup and AI daily usage tables (v1.9).

Revision ID: 0030_trial_access
Revises: 0029_prompt_weights
Create Date: 2026-12-01

本次迭代的地基迁移：

1. users 加 trial_started_at / trial_end / trial_extended_by /
   trial_data_purged_at（全部可空，老激活用户与管理员保持 NULL）。
2. highlights / learning_entries 加 deleted_at（D3 逻辑删除标记）。
3. 新表 ai_daily_usage（D2 每日 AI 动作持久化台账）与 sponsor_lookup
   （D6 赞助凭据→激活码对照，凭据只存哈希）。
4. audit_logs.action CHECK 放宽 8 个 v1.9 审计动词（冻结字面量）。
5. D7 存量补发：未激活、非管理员的既有账号统一补 7 天试用，起点=上线
   当天（迁移运行日，北京时间），到期口径同 D1。可重入：只补
   trial_started_at IS NULL 的行，跑两遍不重复发。管理员与已有 licence
   的账号绝不补。处理条数写入 migration_seed 审计行并打印。

downgrade 真实实现：删新表、删新列、还原 CHECK。存量补发的 trial 字段
随列删除一并消失（回滚不动业务数据本身）。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import sqlalchemy as sa

from alembic import op

revision: str = "0030_trial_access"
down_revision: str | None = "0029_prompt_weights"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: v1.9 新增审计动词（冻结字面量，与 enums.AuditAction 同步）。
_NEW_AUDIT_ACTIONS = (
    "trial_register",
    "trial_extend",
    "trial_redeem",
    "sponsor_lookup",
    "sponsor_import",
    "sponsor_delete",
    "trial_mail_sent",
    "trial_data_purge",
)

#: 0028 之后的完整动词清单（0028 的 63 个 + space_delete + credit_adjust）。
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
)

_BEIJING = ZoneInfo("Asia/Shanghai")
#: D7 补发的试用天数（与 Settings.trial_days 默认一致，冻结字面量）。
_BACKFILL_TRIAL_DAYS = 7


def _check_sql(column: str, values: Sequence[str]) -> str:
    literals = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({literals})"


def _swap_check(table: str, column: str, name: str, values: Sequence[str]) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, _check_sql(column, values))


def _backfill_trial_start() -> tuple[datetime, datetime]:
    """Compute D7 backfill window: start = migration day (Beijing), end per D1.

    Returns:
        tuple[datetime, datetime]: (trial_started_at, trial_end) in UTC.
    """
    now = datetime.now(UTC)
    start_day = now.astimezone(_BEIJING).date()
    # 起点取上线当天北京时间 00:00:00（统一口径，便于审计对账）。
    from datetime import timedelta

    start = datetime(start_day.year, start_day.month, start_day.day, tzinfo=_BEIJING).astimezone(UTC)
    end_day = start_day + timedelta(days=_BACKFILL_TRIAL_DAYS)
    end = datetime(end_day.year, end_day.month, end_day.day, tzinfo=_BEIJING).astimezone(UTC)
    return start, end


def upgrade() -> None:
    """Add trial columns, new tables, widen audit CHECK, backfill D7."""
    # ---- 1. users 试用字段 ----
    op.add_column("users", sa.Column("trial_started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("trial_end", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("trial_extended_by", sa.Integer(), nullable=True))
    op.add_column(
        "users", sa.Column("trial_data_purged_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index("ix_users_trial_end", "users", ["trial_end"])

    # ---- 2. 逻辑删除标记（D3）----
    op.add_column(
        "highlights", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "learning_entries", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True)
    )

    # ---- 3a. ai_daily_usage（D2 持久化台账）----
    op.create_table(
        "ai_daily_usage",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("used", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_ai_daily_usage_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_daily_usage")),
        sa.UniqueConstraint("user_id", "day", name="uq_ai_daily_usage_user_day"),
    )
    op.create_index("ix_ai_daily_usage_user_id", "ai_daily_usage", ["user_id"])

    # ---- 3b. sponsor_lookup（D6 凭据对照，只存哈希）----
    op.create_table(
        "sponsor_lookup",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "credential_type",
            sa.String(length=16),
            nullable=False,
        ),
        sa.Column("credential_hash", sa.String(length=64), nullable=False),
        sa.Column("code_id", sa.Uuid(), nullable=True),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'unused'"),
            nullable=False,
        ),
        sa.Column("source_note", sa.String(length=500), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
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
        sa.CheckConstraint(
            _check_sql("credential_type", ("order_no", "email")),
            name="sponsorcredentialtype_enum",
        ),
        sa.CheckConstraint(
            _check_sql("status", ("unused", "issued", "redeemed")),
            name="sponsorlookupstatus_enum",
        ),
        sa.ForeignKeyConstraint(
            ["code_id"],
            ["activation_codes.id"],
            name=op.f("fk_sponsor_lookup_code_id_activation_codes"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_sponsor_lookup_created_by_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sponsor_lookup")),
        sa.UniqueConstraint(
            "credential_type", "credential_hash", name="uq_sponsor_lookup_credential"
        ),
    )
    op.create_index("ix_sponsor_lookup_code_id", "sponsor_lookup", ["code_id"])
    op.create_index("ix_sponsor_lookup_status", "sponsor_lookup", ["status"])

    # ---- 4. 审计动词 CHECK 放宽 ----
    _swap_check(
        "audit_logs",
        "action",
        "auditaction_enum",
        (*_OLD_AUDIT_ACTIONS, *_NEW_AUDIT_ACTIONS),
    )

    # ---- 5. D7 存量补发（可重入：只补 trial_started_at IS NULL）----
    start, end = _backfill_trial_start()
    result = op.get_bind().execute(
        sa.text(
            """
            UPDATE users
            SET trial_started_at = :start, trial_end = :end
            WHERE trial_started_at IS NULL
              AND role <> 'admin'
              AND status <> 'deleted'
              AND id NOT IN (SELECT user_id FROM licenses)
            """
        ),
        {"start": start, "end": end},
    )
    backfilled = int(result.rowcount or 0)
    # 处理条数落审计（id 自增、ts 默认 now()，与 AuditLog 模型一致）。
    import json

    detail = json.dumps(
        {
            "revision": revision,
            "event": "trial_backfill",
            "backfilled": backfilled,
            "trial_start": start.isoformat(),
            "trial_end": end.isoformat(),
        }
    )
    op.get_bind().execute(
        sa.text(
            """
            INSERT INTO audit_logs (action, target_type, detail_json)
            VALUES ('config_update', 'migration', CAST(:detail AS jsonb))
            """
        ),
        {"detail": detail},
    )
    print(f"[0030_trial_access] D7 trial backfill: {backfilled} accounts (start {start.isoformat()})")


def downgrade() -> None:
    """Drop new tables/columns and restore the pre-v1.9 audit CHECK."""
    _swap_check("audit_logs", "action", "auditaction_enum", _OLD_AUDIT_ACTIONS)
    op.drop_index("ix_sponsor_lookup_status", table_name="sponsor_lookup")
    op.drop_index("ix_sponsor_lookup_code_id", table_name="sponsor_lookup")
    op.drop_table("sponsor_lookup")
    op.drop_index("ix_ai_daily_usage_user_id", table_name="ai_daily_usage")
    op.drop_table("ai_daily_usage")
    op.drop_column("learning_entries", "deleted_at")
    op.drop_column("highlights", "deleted_at")
    op.drop_index("ix_users_trial_end", table_name="users")
    op.drop_column("users", "trial_data_purged_at")
    op.drop_column("users", "trial_extended_by")
    op.drop_column("users", "trial_end")
    op.drop_column("users", "trial_started_at")
