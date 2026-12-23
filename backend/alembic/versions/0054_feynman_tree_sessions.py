"""Feynman sessions and dialogue-tree nodes, feynman-2.0.0 prompts (v3.3.0).

Revision ID: 0054_feynman_tree_sessions
Revises: 0053_project_workspaces
Create Date: 2026-12-23

两张用户态表 + 三个后台可改的提示词键（预填）+ prompt_templates 审计行。
旧键 ``ai_feynman_system_prompt`` 不动：旧接口仍读它。
"""

from __future__ import annotations

import json
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0054_feynman_tree_sessions"
down_revision: str | None = "0053_project_workspaces"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSONB = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
_VERSION: str = "feynman-2.0.0"
_NAMES = ("feynman_ask", "feynman_judge", "feynman_branch")


def _stamps() -> list[sa.Column[object]]:
    """created_at / updated_at, matching TimestampMixin."""
    return [
        sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)
        for name in ("created_at", "updated_at")
    ]


def _json_list(name: str) -> sa.Column[object]:
    """A jsonb list column defaulting to empty."""
    return sa.Column(name, _JSONB, server_default=sa.text("'[]'"), nullable=False)


def _text(name: str) -> sa.Column[object]:
    """A text column defaulting to empty."""
    return sa.Column(name, sa.Text(), server_default=sa.text("''"), nullable=False)


def upgrade() -> None:
    """Create both tables, prefill the prompts and seed their audit rows."""
    op.create_table(
        "feynman_sessions",
        sa.Column("id", sa.Uuid(), nullable=False, comment="surrogate primary key"),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("space_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(500), nullable=False),
        _json_list("chapters"),
        sa.Column("level", sa.String(16), nullable=False),
        sa.Column("persona", sa.String(16), nullable=False),
        sa.Column("guide", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), server_default=sa.text("'active'"), nullable=False),
        _json_list("skipped_points"),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        *_stamps(),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_feynman_sessions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["space_id"],
            ["spaces.id"],
            name=op.f("fk_feynman_sessions_space_id_spaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_feynman_sessions")),
        comment="费曼学习会话（用户态）；不进检索/图谱/缓存/版本链路",
    )
    op.create_index(
        "ix_feynman_sessions_user_space_created",
        "feynman_sessions",
        ["user_id", "space_id", "created_at"],
    )
    op.create_table(
        "feynman_nodes",
        sa.Column("id", sa.Uuid(), nullable=False, comment="surrogate primary key"),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("parent_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("concept", sa.String(200), nullable=False),
        _json_list("points"),
        sa.Column("chapter", sa.String(500), server_default=sa.text("''"), nullable=False),
        sa.Column("question_type", sa.String(16), server_default=sa.text("''"), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("verdict", sa.String(16), nullable=True),
        sa.Column("confused", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("by_user", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        _text("gap"),
        _text("question"),
        _text("answer"),
        _text("feedback"),
        _json_list("messages"),
        *_stamps(),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["feynman_sessions.id"],
            name=op.f("fk_feynman_nodes_session_id_feynman_sessions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["feynman_nodes.id"],
            name=op.f("fk_feynman_nodes_parent_id_feynman_nodes"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_feynman_nodes")),
        comment="费曼对话树节点（主线题 / 分叉追问）",
    )
    op.create_index("ix_feynman_nodes_session", "feynman_nodes", ["session_id", "kind", "ordinal"])

    from app.models.prompt_template import prompt_fingerprint
    from app.services.feynman_prompt_v2_0 import (
        ASK_PROMPT_V2_0,
        BRANCH_PROMPT_V2_0,
        JUDGE_PROMPT_V2_0,
    )

    prompts = (ASK_PROMPT_V2_0, JUDGE_PROMPT_V2_0, BRANCH_PROMPT_V2_0)

    for name, content in zip(_NAMES, prompts, strict=True):
        op.execute(
            sa.text(
                "INSERT INTO site_config (key, value_json, is_secret) "
                "VALUES (:key, CAST(:value AS jsonb), false) ON CONFLICT (key) DO NOTHING"
            ).bindparams(key=f"ai_{name}_prompt", value=json.dumps({"v": content}, ensure_ascii=False))
        )
    op.bulk_insert(
        sa.table(
            "prompt_templates",
            sa.column("name", sa.String),
            sa.column("version", sa.String),
            sa.column("content", sa.Text),
            sa.column("content_hash", sa.String),
            sa.column("source_ref", sa.String),
        ),
        [
            {
                "name": name,
                "version": _VERSION,
                "content": content,
                "content_hash": prompt_fingerprint(content),
                "source_ref": "docs/HANDOFF_v3.3.0_费曼对话树.md",
            }
            for name, content in zip(_NAMES, prompts, strict=True)
        ],
    )


def downgrade() -> None:
    """Drop the tables and the rows seeded above."""
    names = sa.bindparam("names", expanding=True)
    op.execute(
        sa.text("DELETE FROM site_config WHERE key IN :names")
        .bindparams(names)
        .bindparams(names=[f"ai_{name}_prompt" for name in _NAMES])
    )
    op.execute(
        sa.text("DELETE FROM prompt_templates WHERE name IN :names")
        .bindparams(names)
        .bindparams(names=list(_NAMES))
    )
    op.drop_table("feynman_nodes")
    op.drop_table("feynman_sessions")
