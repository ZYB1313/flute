"""V2.2.0: shared nicknames + per-account AI problem ownership.

Revision ID: 0049_nickname_ai_owner_v220
Revises: 0048_solve_explain_tiers_v211
Create Date: 2026-12-17

WHY THIS MIGRATION EXISTS
-------------------------
需求⑥：昵称只是展示名，不同用户可以共用同一个昵称。账号身份主键始终是
email / user_id，昵称撞名不影响任何数据归属，因此删除 users.username 的
唯一约束 ``uq_users_username``（0011 建立）。

需求⑧：不同用户生成的 AI 大题/改错题按账号隔离。solve_problems 新增可空
``created_by``（FK users.id, ON DELETE SET NULL）：AI 命制时写入本人 id；
历史行与抽取题为 NULL，视为公共题，所有人可见（查询层 or_ 过滤）。

REVERSIBILITY
-------------
downgrade 删 created_by 列并恢复唯一约束。若库里已存在撞名昵称，恢复
唯一约束会失败——有意为之，降级不得静默合并账号展示名。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0049_nickname_ai_owner_v220"
down_revision: str | None = "0048_solve_explain_tiers_v211"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Drop the nickname uniqueness constraint; add AI problem owner column."""
    op.drop_constraint(op.f("uq_users_username"), "users", type_="unique")
    op.add_column(
        "solve_problems",
        sa.Column("created_by", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        op.f("fk_solve_problems_created_by_users"),
        "solve_problems",
        "users",
        ["created_by"],
        ["id"],
        ondelete="SET NULL",
    )
    print("0049 upgrade: username uniqueness dropped, solve_problems.created_by added")


def downgrade() -> None:
    """Restore the unique nickname constraint; drop the owner column."""
    op.drop_constraint(
        op.f("fk_solve_problems_created_by_users"), "solve_problems", type_="foreignkey"
    )
    op.drop_column("solve_problems", "created_by")
    op.create_unique_constraint(op.f("uq_users_username"), "users", ["username"])
    print("0049 downgrade: username unique again, created_by removed")