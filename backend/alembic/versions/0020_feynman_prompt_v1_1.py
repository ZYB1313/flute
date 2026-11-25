"""Seed the 1.1 feynman prompt version (closing list bound to the round record).

Revision ID: 0020_feynman_prompt_v1_1
Revises: 0019_channel_tier
Create Date: 2026-11-22

1.1 iteration: the feynman closing section now requires the weakness list to be
checked question-by-question against the round's own Q&A record, and states that
the list shares the weakness data plane with the quiz mode (dashboard + re-test).
The prompt constant moved to ``feynman-1.1.0``; per the versioning discipline
established in 0013, a prompt edit adds a NEW seed row in a later revision rather
than overwriting history, so an operator can still see which prompt produced any
past round.

The content is imported from the code constant (single source of truth), exactly
as 0013 does; the hash is computed, never hard-coded.

Idempotency: keyed on (name, version). Re-running after a downgrade re-inserts.
The quiz prompt is unchanged in 1.1, so no new quiz row is seeded here.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0020_feynman_prompt_v1_1"
down_revision: str | None = "0019_channel_tier"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


#: Frozen version label for THIS revision. A literal, not the live constant:
#: a future bump must not change what this historical revision inserts (the
#: same discipline 0013 follows with its frozen 1.0.0 module).
_VERSION: str = "feynman-1.1.0"


def upgrade() -> None:
    """Insert the feynman-1.1.0 prompt row, preserving prior versions."""
    from app.models.prompt_template import prompt_fingerprint

    # 1.2: read a FROZEN copy of the 1.1.0 text, not the live constant. Importing
    # the live constant made this historical revision seed whatever the CURRENT
    # prompt is under the OLD version label (probed: production 1.1.0 hashes to
    # f1516460… while the live 1.2.0 constant hashes to 7afa2300…). Same fix as
    # 0013's frozen 1.0.0 module.
    from app.services.feynman_prompt_v1_1 import FEYNMAN_PROMPT_V1_1_0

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
                "version": _VERSION,
                "content": FEYNMAN_PROMPT_V1_1_0,
                "content_hash": prompt_fingerprint(FEYNMAN_PROMPT_V1_1_0),
                "source_ref": (
                    "feynman-skill/SKILL.md; docs/转写对照表_费曼讲解.md "
                    "(F01-F62, N07-N09 1.1)"
                ),
            },
        ],
    )


def downgrade() -> None:
    """Remove only the 1.1 row; earlier prompt versions stay intact.

    The version is a LITERAL here, not the imported constant: a future bump of
    the constant must not silently change what this historical downgrade deletes.
    """
    op.execute(
        sa.text(
            "DELETE FROM prompt_templates WHERE name = 'feynman' AND version = :v"
        ).bindparams(v="feynman-1.1.0")
    )
