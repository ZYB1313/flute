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
    #
    # 1.1: the feynman seed reads a FROZEN copy of the 1.0.0 text, not the live
    # constant. Importing the live constant made this historical revision seed
    # whatever the CURRENT prompt is under the OLD version label -- so once the
    # prompt was bumped to 1.1.0, a fresh database failed here-and-0020 on the
    # (name, version) unique key. The frozen module reproduces the exact row an
    # upgraded database already has (hash-verified against production).
    from app.models.prompt_template import prompt_fingerprint
    from app.services.feynman_prompt_v1_0_0 import (
        FEYNMAN_PROMPT_V1_0_0,
        FEYNMAN_VERSION_V1_0_0,
    )

    # 1.2: the quiz seed reads a FROZEN copy of the quiz-1 text, not the live
    # constant -- same fix as feynman above. Importing the live constant made
    # this historical revision seed whatever the CURRENT prompt is under the OLD
    # version label, so once the prompt was bumped to quiz-2 a fresh database
    # would collide here-and-0022 on the (name, version) unique key.
    from app.services.quiz_prompt_v1 import QUIZ_PROMPT_V1, QUIZ_VERSION_V1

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
                "version": FEYNMAN_VERSION_V1_0_0,
                "content": FEYNMAN_PROMPT_V1_0_0,
                "content_hash": prompt_fingerprint(FEYNMAN_PROMPT_V1_0_0),
                "source_ref": "feynman-skill/SKILL.md; docs/转写对照表_费曼讲解.md (F01-F62)",
            },
            {
                "name": "quiz",
                "version": QUIZ_VERSION_V1,
                "content": QUIZ_PROMPT_V1,
                "content_hash": prompt_fingerprint(QUIZ_PROMPT_V1),
                "source_ref": "tutor-universal-skills; docs/转写对照表_tutor测验.md (T01-T41)",
            },
        ],
    )


def downgrade() -> None:
    """Drop ``prompt_templates``."""
    op.drop_index("ix_prompt_templates_name", table_name="prompt_templates")
    op.drop_table("prompt_templates")
