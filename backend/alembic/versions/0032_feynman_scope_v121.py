"""Seed feynman-1.5.0: chapter-scope anti-drift boundary (1.2.1 task 3).

Revision ID: 0032_feynman_scope_v121
Revises: 0031_feynman_persona_tone
Create Date: 2026-12-02

1.2.1 任务三（防漂移）：提问与讲解严格限定注入章节、禁越界它章；其余规则
等价压缩保持 4000 字节门禁内。旧版 1.4.0 原文已冻结到 ``feynman_prompt_v1_4``
（0031 改读它），本迁移只播新版行。双档引导段与重读校准块是运行时拼接的
独立常量，不进本表（基础提示词才是版本化对象）。

v1.2.4：本迁移改读冻结模块 ``feynman_prompt_v1_5``（1.5.0 原文逐字冻结），
活常量升级到 1.6.0 后本迁移播种内容不再随之漂移（0034 播 1.6.0 新行）。

Per the versioning discipline established in 0013, a prompt edit adds NEW seed
rows in a later revision rather than overwriting history. The version label
below is a LITERAL so a future bump cannot change what this revision inserts.

Idempotency: keyed on (name, version). Re-running after a downgrade re-inserts.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0032_feynman_scope_v121"
down_revision: str | None = "0031_feynman_persona_tone"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Frozen version label for THIS revision (literal, not the live constant).
_FEYNMAN_VERSION: str = "feynman-1.5.0"


def upgrade() -> None:
    """Insert the feynman-1.5.0 row, preserving prior versions."""
    from app.models.prompt_template import prompt_fingerprint
    from app.services.feynman_prompt_v1_5 import (
        FEYNMAN_SYSTEM_PROMPT_V1_5 as FEYNMAN_SYSTEM_PROMPT,
    )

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
                    "(F01-F74; 1.2.1 任务三 章节边界防漂移)"
                ),
            },
        ],
    )


def downgrade() -> None:
    """Remove only the 1.2.1 task-3 row; earlier prompt versions stay intact."""
    op.execute(
        sa.text(
            "DELETE FROM prompt_templates WHERE name = 'feynman' AND version = :v"
        ).bindparams(v="feynman-1.5.0")
    )
