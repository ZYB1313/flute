"""0019: channel tier (free / paid) for cost-aware routing.

Revision ID: 0019_channel_tier
Revises: 0018_admin_bind_audit

站主要求：管理员端接入 API 时要分免费模型/付费模型，路由按分类分配
（免费有空位走免费；免费全满载、付费有空位时付费提前，加快响应）。

分类是通道属性，新增通道时选定。用普通 VARCHAR 而非枚举：``provider``
同款做法，取值合法性在 API 层用 Literal 把关，不引入 CHECK 约束，因此
``test_migration_model_parity`` 的枚举一致性门禁不受影响。

NOT NULL + server_default 'free'：既有行升级后自动落 'free'，与升级前
「全部按免费对待」的行为完全一致，不需要 UPDATE 回填。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision = "0019_channel_tier"
down_revision = "0018_admin_bind_audit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the tier column with a free default for existing rows."""
    op.add_column(
        "model_channels",
        sa.Column(
            "tier",
            sa.String(length=8),
            nullable=False,
            server_default=sa.text("'free'"),
            comment="免费/付费分类：free|paid，路由按它做成本感知分配",
        ),
    )


def downgrade() -> None:
    """Drop the tier column."""
    op.drop_column("model_channels", "tier")
