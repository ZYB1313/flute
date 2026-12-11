"""Seed feynman-1.6.0: concise replies + ASR typo tolerance (v1.2.4 需求9).

Revision ID: 0034_feynman_concise_v124
Revises: 0033_ai_content_admin
Create Date: 2026-12-10

v1.2.4 需求9：费曼回答太啰嗦 → 新增【表达】块（提问一句、点评一两句、讲解
最多三四句）；用户口误/语音转文字错误不再被批评 → 新增【口误宽容】块（按本意
理解，仅影响判定时一句轻提示，不计薄弱点）。其余规则等价压缩保持 4000 字节
门禁内；判定/收尾/配比契约不变。旧版 1.5.0 原文已冻结到 ``feynman_prompt_v1_5``
（0032 改读它），本迁移只播新版行。双档引导段与重读校准块是运行时拼接的
独立常量，不进本表（基础提示词才是版本化对象）。

Per the versioning discipline established in 0013, a prompt edit adds NEW seed
rows in a later revision rather than overwriting history. The version label
below is a LITERAL so a future bump cannot change what this revision inserts.

Idempotency: keyed on (name, version). Re-running after a downgrade re-inserts.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0034_feynman_concise_v124"
down_revision: str | None = "0033_ai_content_admin"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Frozen version label for THIS revision (literal, not the live constant).
_FEYNMAN_VERSION: str = "feynman-1.6.0"


def upgrade() -> None:
    """Insert the feynman-1.6.0 row, preserving prior versions."""
    from app.models.prompt_template import prompt_fingerprint

    # v1.2.6：活常量升 1.7.0 后，本迁移改读冻结模块（冻结纪律，与 0032 同款），
    # 1.6.0 播种内容不再随活常量漂移；0038 播 1.7.0 新行。
    from app.services.feynman_prompt_v1_6 import (
        FEYNMAN_SYSTEM_PROMPT_V1_6 as FEYNMAN_SYSTEM_PROMPT,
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
                    "(F01-F74; v1.2.4 需求9 简洁表达+口误宽容)"
                ),
            },
        ],
    )


def downgrade() -> None:
    """Remove only the v1.2.4 row; earlier prompt versions stay intact."""
    op.execute(
        sa.text(
            "DELETE FROM prompt_templates WHERE name = 'feynman' AND version = :v"
        ).bindparams(v="feynman-1.6.0")
    )
