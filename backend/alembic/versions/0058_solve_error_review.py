"""Error book review schedule and error type (v4.5.0).

Revision ID: 0058_solve_error_review
Revises: 0057_pbl_authoring
Create Date: 2026-12-30

``solve_error_items`` 加四列，让两种改错（改自己的错、找 AI 造的错）串起来并按遗忘规律重做：

* ``error_rule``：这道错题属于哪一类概念错（``concept_perturb`` 的规则名）。学生自己的错由
  ``classify_own_error`` 判出，找茬题记下注入的规则；对不上为 NULL。
* ``self_fixed``：陪写时写错、又当场改对的那一步。这种错也进错题本，但第一次复习排在一天后。
* ``review_round``：已经按时重做过几轮（0 起），满 3 轮算掌握。
* ``review_due_at``：下一次该重做的时间；NULL = 还没订正完或已掌握。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0058_solve_error_review"
down_revision: str | None = "0057_pbl_authoring"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("solve_error_items", sa.Column("error_rule", sa.String(40), nullable=True))
    op.add_column(
        "solve_error_items",
        sa.Column("self_fixed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "solve_error_items",
        sa.Column("review_round", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.add_column(
        "solve_error_items",
        sa.Column("review_due_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_solve_error_items_user_due",
        "solve_error_items",
        ["user_id", "review_due_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_solve_error_items_user_due", table_name="solve_error_items")
    op.drop_column("solve_error_items", "review_due_at")
    op.drop_column("solve_error_items", "review_round")
    op.drop_column("solve_error_items", "self_fixed")
    op.drop_column("solve_error_items", "error_rule")
