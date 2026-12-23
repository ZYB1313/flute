"""Separate prompts per persona and guide mode, feynman-2.1.0 (v3.3.1).

Revision ID: 0055_feynman_persona_guide
Revises: 0054_feynman_tree_sessions
Create Date: 2026-12-23

新增四个后台可改的提示词键；出题 / 判定 / 分叉三份只在管理员没改过（值等于冻结的
2.0.0 原文）时才更新到 2.1.0。
"""

from __future__ import annotations

import json
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0055_feynman_persona_guide"
down_revision: str | None = "0054_feynman_tree_sessions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_VERSION: str = "feynman-2.1.0"


def _base() -> dict[str, tuple[str, str]]:
    """name -> (2.0.0 text, 2.1.0 text)."""
    from app.services import feynman_prompt_v2_0 as old
    from app.services import feynman_tree_prompt as new

    return {
        "ask": (old.ASK_PROMPT_V2_0, new.ASK_PROMPT),
        "judge": (old.JUDGE_PROMPT_V2_0, new.JUDGE_PROMPT),
        "branch": (old.BRANCH_PROMPT_V2_0, new.BRANCH_PROMPT),
    }


def _swap(name: str, before: str, after: str) -> None:
    """Replace a stored prompt only when nobody has edited it."""
    op.execute(
        sa.text(
            "UPDATE site_config SET value_json = CAST(:after AS jsonb) "
            "WHERE key = :key AND value_json->>'v' = :before"
        ).bindparams(
            key=f"ai_feynman_{name}_prompt",
            before=before,
            after=json.dumps({"v": after}, ensure_ascii=False),
        )
    )


def upgrade() -> None:
    """Refresh the untouched prompts, add the four voices, seed audit rows."""
    from app.models.prompt_template import prompt_fingerprint
    from app.services.feynman_tree_prompt import VOICE_PROMPTS

    base = _base()
    for name, (before, after) in base.items():
        _swap(name, before, after)
    for name, content in VOICE_PROMPTS.items():
        op.execute(
            sa.text(
                "INSERT INTO site_config (key, value_json, is_secret) "
                "VALUES (:key, CAST(:value AS jsonb), false) ON CONFLICT (key) DO NOTHING"
            ).bindparams(
                key=f"ai_feynman_{name}_prompt",
                value=json.dumps({"v": content}, ensure_ascii=False),
            )
        )
    texts = {name: after for name, (_, after) in base.items()} | VOICE_PROMPTS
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
                "name": f"feynman_{name}",
                "version": _VERSION,
                "content": content,
                "content_hash": prompt_fingerprint(content),
                "source_ref": "skills/feynman-skill.zip; docs/HANDOFF_v3.3.1",
            }
            for name, content in texts.items()
        ],
    )


def downgrade() -> None:
    """Drop the voices and put the untouched prompts back to 2.0.0."""
    for name, (before, after) in _base().items():
        _swap(name, after, before)
    for name in ("student", "teacher", "exam", "explore"):
        op.execute(
            sa.text("DELETE FROM site_config WHERE key = :key").bindparams(
                key=f"ai_feynman_{name}_prompt"
            )
        )
    op.execute(sa.text("DELETE FROM prompt_templates WHERE version = :v").bindparams(v=_VERSION))
