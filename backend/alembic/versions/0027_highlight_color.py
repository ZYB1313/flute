"""Add highlighter color column to highlights (v1.6 palette feature).

Revision ID: 0027_highlight_color
Revises: 0026_quiz_prompt_v3
Create Date: 2026-11-28

v1.6 需求6：画线可选荧光笔颜色。旧行默认 yellow，与历史渲染观感一致。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0027_highlight_color"
down_revision: str | None = "0026_quiz_prompt_v3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the color column with a yellow default."""
    op.add_column(
        "highlights",
        sa.Column(
            "color",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'yellow'"),
        ),
    )


def downgrade() -> None:
    """Drop the color column."""
    op.drop_column("highlights", "color")