"""Register compressed system prompts with version and content hash (D1).

Revision ID: 0013_prompt_templates
Revises: 0012_cross_space_link_guard
Create Date: 2026-11-13

D1 requires the prompt injected at runtime to be a compressed version carrying a
version number and a content hash. P2-1 shipped the quiz prompt as a code
constant only; this revision adds the table and seeds BOTH compressed prompts so
an operator can answer "which prompt produced this round" from the database.

Why the seed imports the constants instead of pasting the text
--------------------------------------------------------------
A migration that pasted its own copy of the prompt would create two
hand-maintained versions of the same text, and they would drift the first time
someone edited the constant. Importing ``feynman_service`` / ``quiz_service``
makes the code the single source of truth and the table a faithful record of it.

The import is safe here: both modules import only models, stdlib and SQLAlchemy
-- no settings, no engine, no network -- so importing them during a migration
cannot open a connection or require configuration.

``content_hash`` is computed from the imported text, never hard-coded, so the
stored hash cannot disagree with the stored content.

Idempotency
-----------
The seed is an upsert keyed on ``(name, version)``. Re-running ``upgrade`` after
a ``downgrade`` re-inserts; running the seed twice in one upgrade cannot happen
because the unique constraint would reject it. Editing a prompt therefore means
bumping its version constant and adding a NEW seed row in a later revision --
history is preserved rather than overwritten, which is the point of versioning.

``downgrade`` drops the table. Nothing else references it: learning records store
the hash as a plain string in ``payload``, not a foreign key, so dropping the
table cannot orphan a user's learning history.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0013_prompt_templates"
down_revision: str | None = "0012_cross_space_link_guard"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create ``prompt_templates`` and seed the two compressed prompts."""
    op.create_table(
        "prompt_templates",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("version", sa.String(length=64), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("source_ref", sa.String(length=200), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", "version", name="uq_prompt_templates_name_version"),
        comment="Compressed system prompts with version and content hash (D1)",
    )
    op.create_index("ix_prompt_templates_name", "prompt_templates", ["name"])

    # Imported here, not at module scope: alembic loads every revision file to
    # build the graph, and a top-level app import would run for unrelated
    # revisions too.
    from app.models.prompt_template import prompt_fingerprint
    from app.services.feynman_service import (
        FEYNMAN_PROMPT_VERSION,
        FEYNMAN_SYSTEM_PROMPT,
    )

    # ``_SYSTEM_PROMPT_QUIZ`` is private to its module, and importing it here is
    # deliberate: the alternative -- exporting it just for this seed, or pasting
    # a second copy of the text -- would either widen the module's public surface
    # for no runtime reason or create a copy that drifts. A migration is part of
    # the same codebase, not an external consumer.
    from app.services.quiz_service import _SYSTEM_PROMPT_QUIZ, QUIZ_PROMPT_VERSION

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
                "version": FEYNMAN_PROMPT_VERSION,
                "content": FEYNMAN_SYSTEM_PROMPT,
                "content_hash": prompt_fingerprint(FEYNMAN_SYSTEM_PROMPT),
                "source_ref": "feynman-skill/SKILL.md; docs/转写对照表_费曼讲解.md (F01-F62)",
            },
            {
                "name": "quiz",
                # QUIZ_PROMPT_VERSION is an int (1); the column is a string so
                # both prompts share one version format. Prefixed with the name
                # to match feynman's ``feynman-1.0.0`` shape.
                "version": f"quiz-{QUIZ_PROMPT_VERSION}",
                "content": _SYSTEM_PROMPT_QUIZ,
                "content_hash": prompt_fingerprint(_SYSTEM_PROMPT_QUIZ),
                "source_ref": "tutor-universal-skills; docs/转写对照表_tutor测验.md (T01-T41)",
            },
        ],
    )


def downgrade() -> None:
    """Drop ``prompt_templates``."""
    op.drop_index("ix_prompt_templates_name", table_name="prompt_templates")
    op.drop_table("prompt_templates")
