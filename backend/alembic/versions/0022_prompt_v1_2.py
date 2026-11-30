"""Seed the 1.2 prompt versions (feynman personas + re-test; quiz 🔴>🟡 priority).

Revision ID: 0022_prompt_v1_2
Revises: 0021_feynman_pass_entry
Create Date: 2026-11-22

1.2 skill replacement (站主 2026-11-22 直接指令): both uploaded skills changed.

* feynman moves to ``feynman-1.2.0``: two selectable AI personas (好奇的学生 /
  循循善诱的教师), random devil's-advocate on correct answers, mandatory re-test
  after explaining, the fifth severity 「讲后仍未通过」, and a ``passed`` array so
  an all-correct round still writes the board (F63-F74 / 冲突④⑤).
* quiz moves to ``quiz-2``: focus concepts are injected 🔴-first then 🟡, and 🟡
  stems must force the reader to complete the missing conditions/steps/boundaries
  (T42-T47 / 冲突③). The 4-question single-choice contract is unchanged.

Per the versioning discipline established in 0013, a prompt edit adds NEW seed
rows in a later revision rather than overwriting history, so an operator can
still see which prompt produced any past round. Content is imported from the live
code constants (single source of truth); the hash is computed, never hard-coded.
The version labels below are LITERALS so a future bump cannot change what this
historical revision inserts.

Idempotency: keyed on (name, version). Re-running after a downgrade re-inserts.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0022_prompt_v1_2"
down_revision: str | None = "0021_feynman_pass_entry"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Frozen version labels for THIS revision (literals, not the live constants).
_FEYNMAN_VERSION: str = "feynman-1.2.0"
_QUIZ_VERSION: str = "quiz-2"


def upgrade() -> None:
    """Insert the feynman-1.2.0 and quiz-2 rows, preserving prior versions."""
    from app.models.prompt_template import prompt_fingerprint
    from app.services.feynman_prompt_v1_2 import FEYNMAN_SYSTEM_PROMPT_V1_2
    from app.services.quiz_prompt_v2 import QUIZ_PROMPT_V2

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
                "content": FEYNMAN_SYSTEM_PROMPT_V1_2,
                "content_hash": prompt_fingerprint(FEYNMAN_SYSTEM_PROMPT_V1_2),
                "source_ref": (
                    "feynman/SKILL.md; docs/转写对照表_费曼讲解.md "
                    "(F01-F62, N07-N09 1.1, F63-F74 1.2)"
                ),
            },
            {
                "name": "quiz",
                "version": _QUIZ_VERSION,
                "content": QUIZ_PROMPT_V2,
                "content_hash": prompt_fingerprint(QUIZ_PROMPT_V2),
                "source_ref": (
                    "tutor-universal-skills/SKILL.md; docs/转写对照表_tutor测验.md "
                    "(T01-T41, T42-T47 1.2)"
                ),
            },
        ],
    )


def downgrade() -> None:
    """Remove only the 1.2 rows; earlier prompt versions stay intact.

    Versions are LITERALS here, not imported constants: a future bump must not
    silently change what this historical downgrade deletes.
    """
    op.execute(
        sa.text(
            "DELETE FROM prompt_templates WHERE name = 'feynman' AND version = :v"
        ).bindparams(v="feynman-1.2.0")
    )
    op.execute(
        sa.text(
            "DELETE FROM prompt_templates WHERE name = 'quiz' AND version = :v"
        ).bindparams(v="quiz-2")
    )
