"""Deleting a library keeps students' data; rename libraries (v4.7.0).

Revision ID: 0059_space_detach_rebind
Revises: 0058_solve_error_review
Create Date: 2026-12-31

删库不再连带删掉学生数据。下面六张表的 ``space_id`` 改为可空、外键从 CASCADE 改成
SET NULL，并加 ``origin_space_id``（原库 id，无外键）：

* ``highlights``（另加 ``origin_node_id``；``node_id`` 改可空，外键仍 CASCADE——单篇文档
  物理删除照旧删画线，只有整库删除会先解绑）
* ``learning_entries``、``feynman_sessions``、``solve_attempts``、``solve_error_items``
* ``solve_problems``（另加 ``origin_node_id``）：学生做过的题当作题目快照保留

新表 ``detached_spaces``：每本被删的书一行，存匹配新库用的条目指纹。

外键按实际名字查出来再删（早期库的约束名未必是当前命名约定），新外键用约定名。
降级会把未归属的行删掉（它们的 ``space_id`` 为空，无法恢复 NOT NULL），再改回原样。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0059_space_detach_rebind"
down_revision: str | None = "0058_solve_error_review"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: 只加 origin_space_id 的表；highlights / solve_problems 还加 origin_node_id。
_TABLES: tuple[str, ...] = (
    "highlights",
    "learning_entries",
    "feynman_sessions",
    "solve_problems",
    "solve_attempts",
    "solve_error_items",
)
_WITH_NODE: tuple[str, ...] = ("highlights", "solve_problems")


def _space_fk_names(table: str) -> list[str]:
    """Names of the FKs from ``table.space_id`` to ``spaces``, as the database has them."""
    inspector = sa.inspect(op.get_bind())
    return [
        fk["name"]
        for fk in inspector.get_foreign_keys(table)
        if fk.get("referred_table") == "spaces"
        and list(fk.get("constrained_columns") or []) == ["space_id"]
        and fk.get("name")
    ]


def _swap_space_fk(table: str, ondelete: str) -> None:
    for name in _space_fk_names(table):
        op.drop_constraint(name, table, type_="foreignkey")
    op.create_foreign_key(
        f"fk_{table}_space_id_spaces",
        table,
        "spaces",
        ["space_id"],
        ["id"],
        ondelete=ondelete,
    )


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(table, sa.Column("origin_space_id", sa.Uuid(), nullable=True))
        op.create_index(f"ix_{table}_origin_space_id", table, ["origin_space_id"])
        op.alter_column(table, "space_id", existing_type=sa.Uuid(), nullable=True)
        _swap_space_fk(table, "SET NULL")
    for table in _WITH_NODE:
        op.add_column(table, sa.Column("origin_node_id", sa.Uuid(), nullable=True))
    op.alter_column("highlights", "node_id", existing_type=sa.Uuid(), nullable=True)

    op.create_table(
        "detached_spaces",
        sa.Column("id", sa.Uuid(), nullable=False, comment="surrogate primary key"),
        sa.Column("origin_space_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("slug", sa.String(120), nullable=False),
        sa.Column("visibility", sa.String(16), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=True),
        sa.Column("deleted_by", sa.Uuid(), nullable=True),
        sa.Column(
            "nodes",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column(
            "problems",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("matched_space_id", sa.Uuid(), nullable=True),
        sa.Column("matched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "tried",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_detached_spaces_owner_id_users",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["matched_space_id"],
            ["spaces.id"],
            name="fk_detached_spaces_matched_space_id_spaces",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_detached_spaces"),
        comment="已删知识库的条目指纹；学生数据挂回新库用（v4.7.0）",
    )
    op.create_index(
        "ix_detached_spaces_origin", "detached_spaces", ["origin_space_id"], unique=True
    )
    op.create_index("ix_detached_spaces_owner", "detached_spaces", ["owner_id"])


def downgrade() -> None:
    op.drop_index("ix_detached_spaces_owner", table_name="detached_spaces")
    op.drop_index("ix_detached_spaces_origin", table_name="detached_spaces")
    op.drop_table("detached_spaces")

    # 未归属的行回不到 NOT NULL：先删。被保留下来的题目快照连带其作答一起走 CASCADE。
    op.execute("DELETE FROM solve_error_items WHERE space_id IS NULL")
    op.execute("DELETE FROM solve_attempts WHERE space_id IS NULL")
    op.execute("DELETE FROM solve_problems WHERE space_id IS NULL")
    op.execute("DELETE FROM feynman_sessions WHERE space_id IS NULL")
    op.execute("DELETE FROM learning_entries WHERE space_id IS NULL")
    op.execute("DELETE FROM highlights WHERE space_id IS NULL OR node_id IS NULL")

    op.alter_column("highlights", "node_id", existing_type=sa.Uuid(), nullable=False)
    for table in _WITH_NODE:
        op.drop_column(table, "origin_node_id")
    for table in _TABLES:
        _swap_space_fk(table, "CASCADE")
        op.alter_column(table, "space_id", existing_type=sa.Uuid(), nullable=False)
        op.drop_index(f"ix_{table}_origin_space_id", table_name=table)
        op.drop_column(table, "origin_space_id")
