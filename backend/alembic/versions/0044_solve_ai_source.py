"""Allow AI-generated solve problems: nullable node_id + source column.

Revision ID: 0044_solve_ai_source
Revises: 0043_solve_modes_trial
Create Date: 2026-12-13

V2.0.1 后端 B 组（AI 自动命制知识应用大题）：

* solve_problems.node_id 改可空：AI 生成题不来自任何练习页（NULL）。
  既有 (node_id, ordinal) 唯一键保留——PG 里 NULL 互不相等，对 AI 行天然不生效。
* 新增 source VARCHAR(16) NOT NULL default 'extract'（'extract' / 'ai'）。
  **不加 CHECK**：与 solve_ref_steps.kind 同一纪律，取值来自服务层，
  集合外值只降级不炸请求。既有行由 server_default 回填 'extract'。
* 部分唯一索引 (space_id, ordinal) WHERE source='ai'：AI 题的空间内序号
  幂等键。抽取题（source='extract'）不受该索引约束，页内序号语义不变。

downgrade 对称：删部分唯一索引与 source 列、node_id 恢复 NOT NULL
（库里已有 AI 行时会失败——有意为之，降级不得静默丢题）。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0044_solve_ai_source"
down_revision: str | None = "0043_solve_modes_trial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_AI_INDEX = "uq_solve_problems_ai_space_ordinal"


def upgrade() -> None:
    """Make node_id nullable, add source, pin the AI partial unique index."""
    op.alter_column("solve_problems", "node_id", existing_type=sa.Uuid(), nullable=True)
    op.add_column(
        "solve_problems",
        sa.Column(
            "source",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'extract'"),
        ),
    )
    op.create_index(
        _AI_INDEX,
        "solve_problems",
        ["space_id", "ordinal"],
        unique=True,
        postgresql_where=sa.text("source = 'ai'"),
    )
    print("0044 upgrade: solve_problems.node_id nullable, source added, AI index created")


def downgrade() -> None:
    """Drop the AI index and source column, restore node_id NOT NULL."""
    op.drop_index(_AI_INDEX, table_name="solve_problems")
    op.drop_column("solve_problems", "source")
    op.alter_column("solve_problems", "node_id", existing_type=sa.Uuid(), nullable=False)
    print("0044 downgrade: solve_problems restored to extract-only shape")
