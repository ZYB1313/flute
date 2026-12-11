"""Backfill official base_url for zhipu seed channels (v1.2.4 feynman 503 fix).

Revision ID: 0036_glm_base_url_fix_v124
Revises: 0035_ai_reply_ledger_v124
Create Date: 2026-12-11

事故与根因
--------
0010 的两条 GLM 种子行 ``base_url`` 是空串（当时把地址与 Key 一起留给运营填）。
但后台模型通道页的可操作项只有「加通道/改 Key/启停」，**没有补地址的入口**；
网关装载层按「空地址跳过」把这两行永远拒之门外 —— 运营填了 Key 也没用，
费曼/问答只剩 deepseek-flash 单通道，一冷却就 NoChannelAvailable → 前台 503
「AI 服务暂时不可用」。这是结构性死锁，靠运营操作解不开。

修复内容
--------
1. 给 ``provider='zhipu'`` 且地址为空（NULL/空串/纯空白）的行补智谱官方地址
   ``https://open.bigmodel.cn/api/paas/v4``。这是公开文档地址，不是密钥，
   可以进迁移文本（C7 只禁 Key 进版本库）。
2. 清掉这些行的 ``cooldown_until`` —— 历史熔断是空地址时代的误伤，留着会让
   上线后还要干等冷却结束。

只补空、不改非空：运营自设的代理/中转地址绝不覆盖。幂等：条件更新，重跑无副作用。
downgrade 只把**恰好等于官方地址**的行还原为空串（即本迁移补出来的那些），
运营自设成同一地址的行也会被还原 —— 可接受：官方地址本就是随时可再补的公开值，
且 down 通常只在排障时执行。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0036_glm_base_url_fix_v124"
down_revision: str | None = "0035_ai_reply_ledger_v124"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ZHIPU_URL = "https://open.bigmodel.cn/api/paas/v4"


def upgrade() -> None:
    """Backfill blank zhipu base_url and clear stale cooldowns (idempotent)."""
    op.execute(
        sa.text(
            """
            UPDATE model_channels
            SET base_url = :url,
                cooldown_until = NULL,
                updated_at = now()
            WHERE provider = 'zhipu'
              AND btrim(coalesce(base_url, '')) = ''
            """
        ).bindparams(url=_ZHIPU_URL)
    )


def downgrade() -> None:
    """Restore the seeded blank state for rows carrying exactly the official URL."""
    op.execute(
        sa.text(
            """
            UPDATE model_channels
            SET base_url = '',
                updated_at = now()
            WHERE provider = 'zhipu'
              AND base_url = :url
            """
        ).bindparams(url=_ZHIPU_URL)
    )
