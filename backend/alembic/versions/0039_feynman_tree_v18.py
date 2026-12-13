"""Seed feynman-1.8.0 audit row, refresh untouched prefill, widen entry_type.

Revision ID: 0039_feynman_tree_v18
Revises: 0038_ai_prompts_admin_v126
Create Date: 2026-12-11

费曼霓虹对话树（1.8.0）三件事：

* 按版本化纪律播 feynman-1.8.0 审计行（0038 已改读冻结的 1.7.0，历史行
  不再随活常量漂移）。
* ai_feynman_system_prompt 预填条件更新：值==冻结 1.7.0 原文（管理员未改过）
  才更新到 1.8.0 新常量；管理员改过则原样保留。缺行则补插新常量。
* learning_entries.entry_type CHECK 扩围接受 feynman_tree（照 0021 先例，
  DROP+ADD，新列表是严格超集，存量数据不重写）。
"""

from __future__ import annotations

import json
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0039_feynman_tree_v18"
down_revision: str | None = "0038_ai_prompts_admin_v126"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Frozen version labels (literals, not the live constant).
_OLD_VERSION: str = "feynman-1.7.0"
_NEW_VERSION: str = "feynman-1.8.0"

#: NAME COMPONENT, not the rendered name (renders ck_learning_entries_entrytype_enum).
_CONSTRAINT = "entrytype_enum"

#: Values permitted after 0021, verbatim, so downgrade restores exactly them.
_OLD_VALUES: tuple[str, ...] = (
    "weakness",
    "concept",
    "quiz",
    "feynman",
    "widget_quiz",
    "feynman_pass",
)

_NEW_VALUES: tuple[str, ...] = ("feynman_tree",)


def _replace_constraint(values: tuple[str, ...]) -> None:
    """Drop and recreate the entry_type CHECK with ``values`` (0021 pattern)."""
    quoted = ", ".join("'" + v.replace("'", "''") + "'" for v in values)
    op.drop_constraint(_CONSTRAINT, "learning_entries", type_="check")
    op.create_check_constraint(
        _CONSTRAINT,
        "learning_entries",
        f"entry_type IN ({quoted})",
    )


def upgrade() -> None:
    """Seed the 1.8.0 audit row, refresh untouched prefill, widen the CHECK."""
    from app.models.prompt_template import prompt_fingerprint
    from app.services.feynman_prompt_v1_7 import FEYNMAN_SYSTEM_PROMPT_V1_7
    from app.services.feynman_prompt_v1_8 import FEYNMAN_SYSTEM_PROMPT_V1_8

    # 1.10.0 升版冻结纪律（0038 先例）：本迁移播种的 1.8.0 原文改读冻结模块，
    # 历史审计行与预填不再随活常量漂移。冻结文本==0039 当时的生产常量。
    # 条件预填：管理员未改过（值==冻结旧常量）才升到新常量；改过则保留。
    op.execute(
        sa.text(
            "UPDATE site_config SET value_json = CAST(:new AS jsonb) "
            "WHERE key = 'ai_feynman_system_prompt' AND value_json->>'v' = :old"
        ).bindparams(
            new=json.dumps({"v": FEYNMAN_SYSTEM_PROMPT_V1_8}, ensure_ascii=False),
            old=FEYNMAN_SYSTEM_PROMPT_V1_7,
        )
    )
    # 缺行补插（0038 之后被人工删除的场景），已有行不覆盖。
    op.execute(
        sa.text(
            "INSERT INTO site_config (key, value_json, is_secret) "
            "VALUES ('ai_feynman_system_prompt', CAST(:value AS jsonb), false) "
            "ON CONFLICT (key) DO NOTHING"
        ).bindparams(value=json.dumps({"v": FEYNMAN_SYSTEM_PROMPT_V1_8}, ensure_ascii=False))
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
                "content": FEYNMAN_SYSTEM_PROMPT_V1_8,
                "content_hash": prompt_fingerprint(FEYNMAN_SYSTEM_PROMPT_V1_8),
                "source_ref": (
                    "feynman/SKILL.md; docs/转写对照表_费曼讲解.md "
                    "(F01-F74; 1.8.0 对话树额度规则：全章覆盖+追问不占额度+用户追问不限)"
                ),
            },
        ],
    )

    _replace_constraint(_OLD_VALUES + _NEW_VALUES)


def downgrade() -> None:
    """Restore the post-0038 state: constraint, prefill and audit row.

    CHECK 收窄在已有 feynman_tree 行时会失败——有意为之：学习行是用户记录，
    降级不得静默删除。预填只在值==1.8.0 新常量时回退到冻结 1.7.0（对称条件）。
    """
    from app.services.feynman_prompt_v1_7 import FEYNMAN_SYSTEM_PROMPT_V1_7
    from app.services.feynman_prompt_v1_8 import FEYNMAN_SYSTEM_PROMPT_V1_8

    _replace_constraint(_OLD_VALUES)
    op.execute(
        sa.text(
            "UPDATE site_config SET value_json = CAST(:old AS jsonb) "
            "WHERE key = 'ai_feynman_system_prompt' AND value_json->>'v' = :new"
        ).bindparams(
            old=json.dumps({"v": FEYNMAN_SYSTEM_PROMPT_V1_7}, ensure_ascii=False),
            new=FEYNMAN_SYSTEM_PROMPT_V1_8,
        )
    )
    op.execute(
        sa.text("DELETE FROM prompt_templates WHERE name = 'feynman' AND version = :v").bindparams(
            v=_NEW_VERSION
        )
    )
