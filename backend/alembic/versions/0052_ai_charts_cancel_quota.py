"""AI learning diagrams and the weekly Credits-order cancellation quota.

Revision ID: 0052_ai_charts_cancel_quota
Revises: 0051_quiz5_pbl_prompts
Create Date: 2026-12-20

``ai_charts`` stores validated diagram specs together with the AI answer they
were generated from. ``payment_cancel_usages`` is a per-user, per-week atomic
counter; it is deliberately separate from orders because expiry/system
cancellations must not consume a learner's allowance.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0052_ai_charts_cancel_quota"
down_revision: str | None = "0051_quiz5_pbl_prompts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSONB = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    """Create account-owned charts and cancellation counters."""
    op.create_table(
        "ai_charts",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("title", sa.String(length=80), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("answer_markdown", sa.Text(), nullable=False),
        sa.Column("spec", _JSONB, server_default=sa.text("'{}'"), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="generating", nullable=False),
        sa.Column("credits_cost", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("tokens_used", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("error_text", sa.String(length=200), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_ai_charts_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_charts")),
        comment="用户 AI 交互图解与绑定的文字回答",
    )
    op.create_index(
        "ix_ai_charts_user_created", "ai_charts", ["user_id", "created_at"], unique=False
    )
    op.create_index(
        "ix_ai_charts_status_updated", "ai_charts", ["status", "updated_at"], unique=False
    )
    op.create_table(
        "payment_cancel_usages",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("used", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("used >= 0", name=op.f("ck_payment_cancel_usages_used_nonnegative")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_payment_cancel_usages_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_payment_cancel_usages")),
        sa.UniqueConstraint(
            "user_id",
            "week_start",
            name="uq_payment_cancel_usages_user_week",
        ),
        comment="用户每周主动取消待支付加量包订单次数",
    )
    print("0052 upgrade: ai_charts ready, payment_cancel_usages ready")


def downgrade() -> None:
    """Remove the two v2.4.0 tables."""
    op.drop_table("payment_cancel_usages")
    op.drop_index("ix_ai_charts_status_updated", table_name="ai_charts")
    op.drop_index("ix_ai_charts_user_created", table_name="ai_charts")
    op.drop_table("ai_charts")
    print("0052 downgrade: ai_charts and payment_cancel_usages removed")
