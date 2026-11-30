"""Seed quiz-3: body-content-only question rule (v1.6 water-question fix).

Revision ID: 0026_quiz_prompt_v3
Revises: 0025_invite_referral
Create Date: 2026-11-28

v1.6 需求2：命题只针对选定章节正文的知识点，禁止书籍结构/元信息类水问题。
提示词新增规则 6；quiz-2 原文已冻结到 ``quiz_prompt_v2``（0022 改读它）。

Per the versioning discipline established in 0013, a prompt edit adds NEW seed
rows in a later revision rather than overwriting history. Content is imported
from the live code constant (single source of truth); the hash is computed,
never hard-coded. The version label below is a LITERAL so a future bump cannot
change what this historical revision inserts.

Idempotency: keyed on (name, version). Re-running after a downgrade re-inserts.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0026_quiz_prompt_v3"
down_revision: str | None = "0025_invite_referral"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Frozen version label for THIS revision (literal, not the live constant).
_QUIZ_VERSION: str = "quiz-3"


def upgrade() -> None:
    """Insert the quiz-3 row, preserving prior versions."""
    from app.models.prompt_template import prompt_fingerprint
    from app.services.quiz_prompt_v3 import QUIZ_SYSTEM_PROMPT_V3

    table = sa.table(
        "prompt_templates",
        sa.column("name", sa.String),
        sa.column("version", sa.String),
        sa.column("content", sa.Text),
        sa.column("content_hash", sa.String),
        sa.column("source_ref", sa.String),
    )
    op.bulk_insert(
        table,
        [
            {
                "name": "quiz",
                "version": _QUIZ_VERSION,
                "content": QUIZ_SYSTEM_PROMPT_V3,
                "content_hash": prompt_fingerprint(QUIZ_SYSTEM_PROMPT_V3),
                "source_ref": (
                    "tutor-universal-skills/SKILL.md; docs/转写对照表_tutor测验.md "
                    "(T01-T47; v1.6 规则6 正文限定)"
                ),
            },
        ],
    )


def downgrade() -> None:
    """Remove only the quiz-3 row; earlier prompt versions stay intact."""
    op.execute(
        sa.text(
            "DELETE FROM prompt_templates WHERE name = 'quiz' AND version = :v"
        ).bindparams(v="quiz-3")
    )