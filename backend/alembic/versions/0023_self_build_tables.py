"""Self-built library tables: parse quota, MinerU token pool, parse jobs (v1.3).

Revision ID: 0023_self_build_tables
Revises: 0022_prompt_v1_2
Create Date: 2026-11-23

三张新表，都是自建库链路专属，**不改动任何既有表**，所以升级对现有功能零影响。

============================================================================
为什么额度是「终身池 + 月上限」而不是每月重置
============================================================================

站主的商业模式是 **18.80 元一次性永久激活码**。若解析额度每月重置，长期用户会
让平台无限期承担模型成本（实测 qwen3.8-flash 约 0.005 元/页，1000 页/月 ≈ 5.4 元/月，
第 4 个月起单个用户就亏本）。所以：

* ``lifetime_pages`` 是**终身**额度池，默认 1500 页（约 3 本教材），成本约 8.1 元，
  对 18.80 元售价毛利约 57%；
* ``month_pages`` / 配置里的月上限（默认 500）**只防挤兑** —— MinerU 每账号每天有
  优先解析额度，站主的三把 token 属**同一账号**，池子是每天 2000 页而非 6000；
* ``bonus_pages`` 单列，便于运营补偿/活动赠额而不污染原始授予记录。

``used_pages`` 只累计**成功**解析的页数。失败不扣费，否则站主要求的「重试按钮」
会变成惩罚，且把 MinerU 的拥堵转嫁给用户。

============================================================================
为什么 MinerU 令牌表记「今日页数 / 到期」而不是「余额」
============================================================================

MinerU 目前免费内测，**没有货币余额**。真正会让链路断掉的是两件事：每账号每日
优先额度用满（降级排队），以及 **token 到期**（官方 14~90 天，到期后每次请求都失败）。
所以本表记 ``day_pages`` / ``day_key`` / ``expires_at`` / ``fail_count`` /
``cooldown_until``，后台据此预警与调度，而不是显示一个不存在的余额数字。

``account_group`` 是调度的关键：同账号多 token **共享**每日额度，按 token 求和会把
容量高估三倍。服务层按组算余量（见 parse_quota_service.pick_token）。

============================================================================
密钥纪律（C7）
============================================================================

``token_encrypted`` 存 Fernet 密文，与 model_channels.key_encrypted 同一套机制。
**本迁移不播种任何 token 明文**：站主提供的三把 token 由后台表单录入（或一次性
脚本经环境变量注入），永不进迁移、不进日志、不进前端。

============================================================================
用户态纪律（沿用 0011 的四条）
============================================================================

``parse_quotas`` 与 ``parse_jobs`` 是用户态数据：不进 search_vector、不被任何外键
**指向**（所以不会污染 links 图谱）、不进 Redis 缓存、不进版本表。``parse_jobs``
的 ``space_id`` 指向 spaces 是允许的方向（任务要知道自己建了哪本书），反向不存在。

``parts_json`` / ``report_json`` 用 JsonDict 同款写法：``sa.JSON()`` 不加 ``::jsonb``
cast（SQLite 会拒绝该专有语法，导致 create_all 失败），PostgreSQL 从列类型推断 jsonb。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0023_self_build_tables"
down_revision: str | None = "0022_prompt_v1_2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the three self-build tables."""
    op.create_table(
        "parse_quotas",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "lifetime_pages", sa.Integer(), server_default=sa.text("1500"), nullable=False
        ),
        sa.Column("used_pages", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("bonus_pages", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("month_pages", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("month_key", sa.Date(), nullable=False),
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
            ["user_id"],
            ["users.id"],
            name=op.f("fk_parse_quotas_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_parse_quotas")),
        sa.UniqueConstraint("user_id", name="uq_parse_quotas_user_id"),
        comment="用户自建库解析额度（终身池 + 月上限）",
    )

    op.create_table(
        "mineru_tokens",
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("token_encrypted", sa.String(length=1000), nullable=False),
        sa.Column(
            "account_group",
            sa.String(length=60),
            server_default=sa.text("'default'"),
            nullable=False,
        ),
        sa.Column(
            "daily_priority_pages",
            sa.Integer(),
            server_default=sa.text("2000"),
            nullable=False,
        ),
        sa.Column("day_pages", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("day_key", sa.Date(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("success_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("fail_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("cooldown_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=400), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mineru_tokens")),
        sa.UniqueConstraint("name", name="uq_mineru_tokens_name"),
        comment="MinerU 解析令牌池（含每日额度与到期）",
    )
    op.create_index(
        "ix_mineru_tokens_enabled_group",
        "mineru_tokens",
        ["enabled", "account_group"],
        unique=False,
    )

    op.create_table(
        "parse_jobs",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("space_id", sa.Uuid(), nullable=True),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("filename", sa.String(length=300), nullable=False),
        sa.Column("storage_key", sa.String(length=500), nullable=False),
        sa.Column("page_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("part_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "stage",
            sa.String(length=24),
            server_default=sa.text("'uploaded'"),
            nullable=False,
        ),
        sa.Column("progress", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column("error_code", sa.String(length=60), nullable=False),
        sa.Column("error_detail", sa.String(length=600), nullable=False),
        sa.Column("retry_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("parts_json", sa.JSON(), server_default=sa.text("'[]'"), nullable=False),
        sa.Column("report_json", sa.JSON(), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("tokens_used", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("charged_pages", sa.Integer(), server_default=sa.text("0"), nullable=False),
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
            ["user_id"],
            ["users.id"],
            name=op.f("fk_parse_jobs_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["space_id"],
            ["spaces.id"],
            name=op.f("fk_parse_jobs_space_id_spaces"),
            # SET NULL: deleting the book must not delete the job's audit trail
            # (the operator still needs to see what was parsed and charged).
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_parse_jobs")),
        comment="用户自建库解析任务（含拆分与重试）",
    )
    op.create_index(
        "ix_parse_jobs_user_created", "parse_jobs", ["user_id", "created_at"], unique=False
    )
    op.create_index(
        "ix_parse_jobs_status_stage", "parse_jobs", ["status", "stage"], unique=False
    )


def downgrade() -> None:
    """Drop the three tables (indexes first)."""
    op.drop_index("ix_parse_jobs_status_stage", table_name="parse_jobs")
    op.drop_index("ix_parse_jobs_user_created", table_name="parse_jobs")
    op.drop_table("parse_jobs")
    op.drop_index("ix_mineru_tokens_enabled_group", table_name="mineru_tokens")
    op.drop_table("mineru_tokens")
    op.drop_table("parse_quotas")
