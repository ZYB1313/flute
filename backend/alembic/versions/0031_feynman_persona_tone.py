"""Seed feynman-1.4.0: livelier student persona tone (v1.2.1).

Revision ID: 0031_feynman_persona_tone
Revises: 0030_trial_access
Create Date: 2026-12-01

1.2.1 需求8：好奇的学生语气更活泼——偶尔少量简短神态描写与句尾语气词，
每轮至多一两处、不幼稚；判定/收尾/权重等纪律逐字不变。旧版 1.3.0 原文已
冻结到 ``feynman_prompt_v1_3``（0029 改读它），本迁移只播新版行。

Per the versioning discipline established in 0013, a prompt edit adds NEW seed
rows in a later revision rather than overwriting history. The version label
below is a LITERAL so a future bump cannot change what this revision inserts.

Idempotency: keyed on (name, version). Re-running after a downgrade re-inserts.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0031_feynman_persona_tone"
down_revision: str | None = "0030_trial_access"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Frozen version label for THIS revision (literal, not the live constant).
_FEYNMAN_VERSION: str = "feynman-1.4.0"


def upgrade() -> None:
    """Insert the feynman-1.4.0 row, preserving prior versions."""
    from app.models.prompt_template import prompt_fingerprint

    # 1.2.1 任务三：活常量升 1.5.0 后，本迁移改读冻结模块（冻结纪律，
    # 与 0013/0020/0029 同款）；冻结原文哈希与生产历史行逐字一致。
    from app.services.feynman_prompt_v1_4 import FEYNMAN_SYSTEM_PROMPT_V1_4 as FEYNMAN_SYSTEM_PROMPT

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
                "content": FEYNMAN_SYSTEM_PROMPT,
                "content_hash": prompt_fingerprint(FEYNMAN_SYSTEM_PROMPT),
                "source_ref": (
                    "feynman/SKILL.md; docs/转写对照表_费曼讲解.md "
                    "(F01-F74; v1.2.1 学生语气活泼化)"
                ),
            },
        ],
    )


def downgrade() -> None:
    """Remove only the v1.2.1 row; earlier prompt versions stay intact."""
    op.execute(
        sa.text(
            "DELETE FROM prompt_templates WHERE name = 'feynman' AND version = :v"
        ).bindparams(v="feynman-1.4.0")
    )
