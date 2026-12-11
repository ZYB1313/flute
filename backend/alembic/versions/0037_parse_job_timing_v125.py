"""ParseJob timing columns for the admin duration view (v1.2.5).

Revision ID: 0037_parse_job_timing_v125
Revises: 0036_glm_base_url_fix_v124
Create Date: 2026-12-11

管理端要看见每个自建库任务的耗时：worker 开跑写 started_at（重试不重置），
任一终态（success/failed/cancelled）写 finished_at。两列均可空——历史任务
没有计时数据，管理端对空值显示「—」，不做回填猜测。

纯加列，无数据改写；downgrade 直接删列（历史任务本就没有这两列的值）。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0037_parse_job_timing_v125"
down_revision: str | None = "0036_glm_base_url_fix_v124"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add nullable started_at / finished_at to parse_jobs."""
    op.add_column(
        "parse_jobs",
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "parse_jobs",
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    """Drop the timing columns (reverse order)."""
    op.drop_column("parse_jobs", "finished_at")
    op.drop_column("parse_jobs", "started_at")
