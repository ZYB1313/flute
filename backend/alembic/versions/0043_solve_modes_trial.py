"""Add solve_error_items.source for auto-generated correction problems.

Revision ID: 0043_solve_modes_trial
Revises: 0042_solve_core_v2
Create Date: 2026-12-12

V2.0.0 补充需求（刷题大模式 = 大题陪写 + 改错题，试用各 5 道额度）：

* solve_error_items 加 source 列（'attempt' = 陪写真实作答产生的错题；
  'auto' = 系统自动命制的改错题，attempt_id 为空）。既有行回填 'attempt'。
* attempt_id 在 0042 已是 nullable（SET NULL），auto 条目无需再改。
* 试用额度按行数计（终身总量、含软删行防刷额度），不需要新表/新列。

downgrade 对称：删 CHECK 与 source 列。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0043_solve_modes_trial"
down_revision: str | None = "0042_solve_core_v2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CHECK_NAME = "solveerrorsource_enum"
_CHECK_SQL = "source IN ('attempt', 'auto')"


def upgrade() -> None:
    """Add the source column, backfill existing rows, pin the CHECK."""
    op.add_column(
        "solve_error_items",
        sa.Column(
            "source",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'attempt'"),
        ),
    )
    op.create_check_constraint(_CHECK_NAME, "solve_error_items", _CHECK_SQL)
    print("0043 upgrade: solve_error_items.source added (backfilled 'attempt')")


def downgrade() -> None:
    """Drop the CHECK and the source column (symmetric)."""
    op.drop_constraint(_CHECK_NAME, "solve_error_items", type_="check")
    op.drop_column("solve_error_items", "source")
    print("0043 downgrade: solve_error_items.source dropped")
