"""Seed feynman-1.9.0 audit row and refresh untouched prefill.

Revision ID: 0040_feynman_dedup_v19
Revises: 0039_feynman_tree_v18
Create Date: 2026-12-12

费曼 1.9.0（出题判重＋如实判定）两件事：

* 按版本化纪律播 feynman-1.9.0 审计行（0039 已改读冻结的 1.8.0，历史行
  不再随活常量漂移）。
* ai_feynman_system_prompt 预填条件更新：值==冻结 1.8.0 原文（管理员未改过）
  才更新到 1.9.0 新常量；管理员改过则原样保留。缺行则补插新常量。
"""

from __future__ import annotations

import json
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0040_feynman_dedup_v19"
down_revision: str | None = "0039_feynman_tree_v18"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Frozen version labels (literals, not the live constant).
_OLD_VERSION: str = "feynman-1.8.0"
_NEW_VERSION: str = "feynman-1.9.0"


def upgrade() -> None:
    """Seed the 1.9.0 audit row and refresh untouched prefill."""
    from app.models.prompt_template import prompt_fingerprint
    from app.services.feynman_prompt_v1_8 import FEYNMAN_SYSTEM_PROMPT_V1_8
    from app.services.feynman_prompt_v1_9 import FEYNMAN_SYSTEM_PROMPT_V1_9

    # 1.10.0 升版冻结纪律（0038 先例）：本迁移播种的 1.9.0 原文改读冻结模块，
    # 历史审计行与预填不再随活常量漂移。冻结文本==0040 当时的生产常量。
    # 条件预填：管理员未改过（值==冻结旧常量）才升到新常量；改过则保留。
    op.execute(
        sa.text(
            "UPDATE site_config SET value_json = CAST(:new AS jsonb) "
            "WHERE key = 'ai_feynman_system_prompt' AND value_json->>'v' = :old"
        ).bindparams(
            new=json.dumps({"v": FEYNMAN_SYSTEM_PROMPT_V1_9}, ensure_ascii=False),
            old=FEYNMAN_SYSTEM_PROMPT_V1_8,
        )
    )
    # 缺行补插（0039 之后被人工删除的场景），已有行不覆盖。
    op.execute(
        sa.text(
            "INSERT INTO site_config (key, value_json, is_secret) "
            "VALUES ('ai_feynman_system_prompt', CAST(:value AS jsonb), false) "
            "ON CONFLICT (key) DO NOTHING"
        ).bindparams(value=json.dumps({"v": FEYNMAN_SYSTEM_PROMPT_V1_9}, ensure_ascii=False))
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
                "content": FEYNMAN_SYSTEM_PROMPT_V1_9,
                "content_hash": prompt_fingerprint(FEYNMAN_SYSTEM_PROMPT_V1_9),
                "source_ref": (
                    "feynman/SKILL.md; docs/转写对照表_费曼讲解.md "
                    "(F01-F74; 1.9.0 出题判重自查+如实判定不放宽+复测不占额度)"
                ),
            },
        ],
    )


def downgrade() -> None:
    """Restore the post-0039 state: prefill and audit row.

    预填只在值==1.9.0 新常量时回退到冻结 1.8.0（对称条件）。
    """
    from app.services.feynman_prompt_v1_8 import FEYNMAN_SYSTEM_PROMPT_V1_8
    from app.services.feynman_prompt_v1_9 import FEYNMAN_SYSTEM_PROMPT_V1_9

    op.execute(
        sa.text(
            "UPDATE site_config SET value_json = CAST(:old AS jsonb) "
            "WHERE key = 'ai_feynman_system_prompt' AND value_json->>'v' = :new"
        ).bindparams(
            old=json.dumps({"v": FEYNMAN_SYSTEM_PROMPT_V1_8}, ensure_ascii=False),
            new=FEYNMAN_SYSTEM_PROMPT_V1_9,
        )
    )
    op.execute(
        sa.text("DELETE FROM prompt_templates WHERE name = 'feynman' AND version = :v").bindparams(
            v=_NEW_VERSION
        )
    )
