"""Seed feynman-1.10.0 audit row and refresh untouched prefill.

Revision ID: 0041_feynman_verdict_guard_v110
Revises: 0040_feynman_dedup_v19
Create Date: 2026-12-12

费曼 1.10.0（判定守卫：收紧未作答＋收尾清单禁空）两件事：

* 按版本化纪律播 feynman-1.10.0 审计行（0040 已改读冻结的 1.9.0，历史行
  不再随活常量漂移）。
* ai_feynman_system_prompt 预填条件更新：值==冻结 1.9.0 原文（管理员未改过）
  才更新到 1.10.0 新常量；管理员改过则原样保留。缺行则补插新常量。
"""

from __future__ import annotations

import json
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0041_feynman_verdict_guard_v110"
down_revision: str | None = "0040_feynman_dedup_v19"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Frozen version labels (literals, not the live constant).
_OLD_VERSION: str = "feynman-1.9.0"
_NEW_VERSION: str = "feynman-1.10.0"


def upgrade() -> None:
    """Seed the 1.10.0 audit row and refresh untouched prefill."""
    from app.models.prompt_template import prompt_fingerprint
    from app.services.feynman_prompt_v1_9 import FEYNMAN_SYSTEM_PROMPT_V1_9
    from app.services.feynman_service import FEYNMAN_SYSTEM_PROMPT

    # 条件预填：管理员未改过（值==冻结旧常量）才升到新常量；改过则保留。
    op.execute(
        sa.text(
            "UPDATE site_config SET value_json = CAST(:new AS jsonb) "
            "WHERE key = 'ai_feynman_system_prompt' AND value_json->>'v' = :old"
        ).bindparams(
            new=json.dumps({"v": FEYNMAN_SYSTEM_PROMPT}, ensure_ascii=False),
            old=FEYNMAN_SYSTEM_PROMPT_V1_9,
        )
    )
    # 缺行补插（0040 之后被人工删除的场景），已有行不覆盖。
    op.execute(
        sa.text(
            "INSERT INTO site_config (key, value_json, is_secret) "
            "VALUES ('ai_feynman_system_prompt', CAST(:value AS jsonb), false) "
            "ON CONFLICT (key) DO NOTHING"
        ).bindparams(value=json.dumps({"v": FEYNMAN_SYSTEM_PROMPT}, ensure_ascii=False))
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
                "version": _NEW_VERSION,
                "content": FEYNMAN_SYSTEM_PROMPT,
                "content_hash": prompt_fingerprint(FEYNMAN_SYSTEM_PROMPT),
                "source_ref": (
                    "feynman/SKILL.md; docs/转写对照表_费曼讲解.md "
                    "(F01-F74; 1.10.0 判定守卫：未作答仅限空回答/明确拒答+收尾非正确档禁空)"
                ),
            },
        ],
    )


def downgrade() -> None:
    """Restore the post-0040 state: prefill and audit row.

    预填只在值==1.10.0 新常量时回退到冻结 1.9.0（对称条件）。
    """
    from app.services.feynman_prompt_v1_9 import FEYNMAN_SYSTEM_PROMPT_V1_9
    from app.services.feynman_service import FEYNMAN_SYSTEM_PROMPT

    op.execute(
        sa.text(
            "UPDATE site_config SET value_json = CAST(:old AS jsonb) "
            "WHERE key = 'ai_feynman_system_prompt' AND value_json->>'v' = :new"
        ).bindparams(
            old=json.dumps({"v": FEYNMAN_SYSTEM_PROMPT_V1_9}, ensure_ascii=False),
            new=FEYNMAN_SYSTEM_PROMPT,
        )
    )
    op.execute(
        sa.text("DELETE FROM prompt_templates WHERE name = 'feynman' AND version = :v").bindparams(
            v=_NEW_VERSION
        )
    )
