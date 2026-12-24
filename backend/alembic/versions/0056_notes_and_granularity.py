"""Note AI results, and the build granularity of self-built libraries (v3.6.0).

Revision ID: 0056_notes_and_granularity
Revises: 0055_feynman_persona_guide
Create Date: 2026-12-24

新表 ``note_ai_results``；``parse_jobs`` 加 ``granularity``，旧任务一律为 standard，
与此前的建库行为相同。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0056_notes_and_granularity"
down_revision: str | None = "0055_feynman_persona_guide"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSONB = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    """Create the results table and add the granularity column."""
    op.create_table(
        "note_ai_results",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("level", sa.Integer(), server_default=sa.text("3"), nullable=False),
        sa.Column("source_text", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("sources", _JSONB, server_default=sa.text("'[]'"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_note_ai_results_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["node_id"],
            ["nodes.id"],
            name=op.f("fk_note_ai_results_node_id_nodes"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_note_ai_results")),
        comment="笔记的 AI 整理/详略/解释结果，不覆盖原文",
    )
    op.create_index(op.f("ix_note_ai_results_user_id"), "note_ai_results", ["user_id"])
    op.create_index(
        "ix_note_ai_results_node_created", "note_ai_results", ["node_id", "created_at"]
    )
    op.add_column(
        "parse_jobs",
        sa.Column(
            "granularity",
            sa.String(length=16),
            server_default=sa.text("'standard'"),
            nullable=False,
        ),
    )
    print("0056 upgrade: note_ai_results ready, parse_jobs.granularity added")


def downgrade() -> None:
    """Drop both."""
    op.drop_column("parse_jobs", "granularity")
    op.drop_table("note_ai_results")
    print("0056 downgrade: done")
