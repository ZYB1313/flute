"""Account-synced personal project books (v2.5.0).

Revision ID: 0053_project_workspaces
Revises: 0052_ai_charts_cancel_quota
Create Date: 2026-12-20

One JSON snapshot per account with an optimistic revision. The existing
``kbsite.projects`` local snapshot is claimed by the signed-in user on first
load and uploaded through the normal API; other accounts never reuse it.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0053_project_workspaces"
down_revision: str | None = "0052_ai_charts_cancel_quota"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSONB = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    """Create the one-row-per-user project workspace table."""
    op.create_table(
        "project_workspaces",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("projects", _JSONB, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_project_workspaces_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_project_workspaces")),
        comment="用户账号同步的项目本快照（乐观版本号）",
    )
    print("0053 upgrade: project_workspaces ready")


def downgrade() -> None:
    """Drop the account-synced project workspace."""
    op.drop_table("project_workspaces")
    print("0053 downgrade: project_workspaces removed")
