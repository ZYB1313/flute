"""Add reply_content to ai_user_messages (v1.2.4: AI 回复同落台账).

Revision ID: 0035_ai_reply_ledger_v124
Revises: 0034_feynman_concise_v124
Create Date: 2026-12-10

站主改约（继 1.2.1 I20 之后）：管理后台不仅看用户发给 AI 的内容，还要同时
看到 AI 的反馈，且两侧都能随 .md 导出下载。新增 ``reply_content`` 列：
NOT NULL + server_default ''，旧行自动兼容；回复在流结束后由独立会话补写
（请求会话在流阶段已被 FastAPI 关闭，与 admin 导出端点同一坑）。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0035_ai_reply_ledger_v124"
down_revision: str | None = "0034_feynman_concise_v124"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the reply column; existing rows get '' via server default."""
    op.add_column(
        "ai_user_messages",
        sa.Column("reply_content", sa.Text(), nullable=False, server_default=""),
    )


def downgrade() -> None:
    """Drop the reply column (ledger rows themselves stay intact)."""
    op.drop_column("ai_user_messages", "reply_content")