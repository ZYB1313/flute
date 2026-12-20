"""Seed admin-editable mode prompts + feynman-1.7.0 audit row (v1.2.6 需求4).

Revision ID: 0038_ai_prompts_admin_v126
Revises: 0037_parse_job_timing_v125
Create Date: 2026-12-11

费曼/命题/问答三模式的系统提示词改为后台可配：本迁移把现行代码常量全文
预填进 site_config 三行（上线打开管理后台即见填好的内容），运行时
get_config 读它们、缺行/空值回退代码常量；收尾 JSON 契约、命题输出契约
与问答安全底线由代码恒追加（受保护后缀），管理员改正文删不掉契约。

同时按版本化纪律播 feynman-1.7.0 审计行（0034 已改读冻结的 1.6.0，
历史行不再随活常量漂移）。site_config 插入用 ON CONFLICT DO NOTHING：
管理员先改过的值不被覆盖，重跑幂等。
"""

from __future__ import annotations

import json
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0038_ai_prompts_admin_v126"
down_revision: str | None = "0037_parse_job_timing_v125"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Frozen version label for THIS revision (literal, not the live constant).
_FEYNMAN_VERSION: str = "feynman-1.7.0"

#: The three config keys seeded here (downgrade removes exactly these).
_KEYS = (
    "ai_feynman_system_prompt",
    "ai_quiz_system_prompt",
    "ai_chat_system_prompt",
)


def upgrade() -> None:
    """Prefill the three prompt rows and seed the feynman-1.7.0 audit row."""
    from app.api.v1.ai import _SYSTEM_PROMPT_CHAT
    from app.models.prompt_template import prompt_fingerprint
    from app.services.feynman_prompt_v1_7 import FEYNMAN_SYSTEM_PROMPT_V1_7 as FEYNMAN_SYSTEM_PROMPT
    from app.services.quiz_prompt_v4 import QUIZ_SYSTEM_PROMPT_V4 as _SYSTEM_PROMPT_QUIZ

    seeds = {
        "ai_feynman_system_prompt": FEYNMAN_SYSTEM_PROMPT,
        "ai_quiz_system_prompt": _SYSTEM_PROMPT_QUIZ,
        "ai_chat_system_prompt": _SYSTEM_PROMPT_CHAT,
    }
    for key, text in seeds.items():
        op.execute(
            sa.text(
                "INSERT INTO site_config (key, value_json, is_secret) "
                "VALUES (:key, CAST(:value AS jsonb), false) "
                "ON CONFLICT (key) DO NOTHING"
            ).bindparams(key=key, value=json.dumps({"v": text}, ensure_ascii=False))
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
                    "(F01-F74; v1.2.6 需求1/2/3 定性判定+学生口吻+一题一问)"
                ),
            },
        ],
    )


def downgrade() -> None:
    """Remove the three seeded rows and the v1.2.6 audit row only."""
    op.execute(
        sa.text("DELETE FROM site_config WHERE key = ANY(:keys)").bindparams(keys=list(_KEYS))
    )
    op.execute(
        sa.text("DELETE FROM prompt_templates WHERE name = 'feynman' AND version = :v").bindparams(
            v="feynman-1.7.0"
        )
    )
