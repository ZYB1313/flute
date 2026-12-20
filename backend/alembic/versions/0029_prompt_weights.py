"""Seed feynman-1.3.0 / quiz-4: quantified learning-record weights (v1.7).

Revision ID: 0029_prompt_weights
Revises: 0028_audit_space_credit
Create Date: 2026-11-30

v1.7 需求5：命题/费曼提示词加入【量化权重】规则——全量学习记录驱动的
弱点加权、变换考察过关降权、擅长偶尔巩固。旧版原文已冻结到
``feynman_prompt_v1_2`` / ``quiz_prompt_v3``（0022/0026 改读它们）。

Per the versioning discipline established in 0013, a prompt edit adds NEW seed
rows in a later revision rather than overwriting history. The version labels
below are LITERALS so a future bump cannot change what this revision inserts.

Idempotency: keyed on (name, version). Re-running after a downgrade re-inserts.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0029_prompt_weights"
down_revision: str | None = "0028_audit_space_credit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Frozen version labels for THIS revision (literals, not the live constants).
_FEYNMAN_VERSION: str = "feynman-1.3.0"
_QUIZ_VERSION: str = "quiz-4"


def upgrade() -> None:
    """Insert the feynman-1.3.0 and quiz-4 rows, preserving prior versions."""
    from app.models.prompt_template import prompt_fingerprint
    from app.services.feynman_prompt_v1_3 import FEYNMAN_SYSTEM_PROMPT_V1_3
    from app.services.quiz_prompt_v4 import QUIZ_SYSTEM_PROMPT_V4 as _SYSTEM_PROMPT_QUIZ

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
                "name": "feynman",
                "version": _FEYNMAN_VERSION,
                "content": FEYNMAN_SYSTEM_PROMPT_V1_3,
                "content_hash": prompt_fingerprint(FEYNMAN_SYSTEM_PROMPT_V1_3),
                "source_ref": (
                    "feynman/SKILL.md; docs/转写对照表_费曼讲解.md "
                    "(F01-F74; v1.7 量化权重)"
                ),
            },
            {
                "name": "quiz",
                "version": _QUIZ_VERSION,
                "content": _SYSTEM_PROMPT_QUIZ,
                "content_hash": prompt_fingerprint(_SYSTEM_PROMPT_QUIZ),
                "source_ref": (
                    "tutor-universal-skills/SKILL.md; docs/转写对照表_tutor测验.md "
                    "(T01-T47; v1.7 量化权重)"
                ),
            },
        ],
    )


def downgrade() -> None:
    """Remove only the v1.7 rows; earlier prompt versions stay intact."""
    op.execute(
        sa.text(
            "DELETE FROM prompt_templates WHERE name = 'feynman' AND version = :v"
        ).bindparams(v="feynman-1.3.0")
    )
    op.execute(
        sa.text(
            "DELETE FROM prompt_templates WHERE name = 'quiz' AND version = :v"
        ).bindparams(v="quiz-4")
    )
