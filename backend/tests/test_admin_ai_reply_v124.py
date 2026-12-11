"""v1.2.4：管理端列表与 .md 导出必须同时含用户提问与 AI 回复。

复用 1.2.1 管理端台账测试的迁移库夹具（请求会话与独立会话工厂同库）。
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_message import AiUserMessage
from tests.test_admin_ai_content_v121 import (  # noqa: F401 - pytest 夹具按名注入
    _admin_headers,
    _reader,
    client,
    engine,
    migrated_url,
    session,
)

_PREFIX = "/api/v1"


async def _seed_with_reply(session: AsyncSession) -> None:
    """造一条带 AI 回复的 chat 台账。

    Args:
        session: 造数会话。
    """
    user = await _reader(session, "reply-admin@example.com")
    session.add(
        AiUserMessage(
            user_id=user.id,
            mode="chat",
            content="epsilon 是什么？",
            reply_content="epsilon 是任意小的正数。",
        )
    )
    await session.commit()


@pytest.mark.asyncio
async def test_admin_list_includes_ai_reply(
    client: AsyncClient, session: AsyncSession
) -> None:
    """列表每行带 reply_content，提问与回复同屏可查。"""
    await _seed_with_reply(session)
    headers = await _admin_headers(client, session)
    resp = await client.get(f"{_PREFIX}/admin/ai-content", headers=headers)
    assert resp.status_code == 200, resp.text
    items = resp.json()["data"]["items"]
    assert len(items) == 1
    assert items[0]["content"] == "epsilon 是什么？"
    assert items[0]["reply_content"] == "epsilon 是任意小的正数。"


@pytest.mark.asyncio
async def test_admin_export_contains_both_sides(
    client: AsyncClient, session: AsyncSession
) -> None:
    """签名导出 .md 同时含用户提问与 AI 回复全文。"""
    await _seed_with_reply(session)
    headers = await _admin_headers(client, session)
    sign = await client.post(f"{_PREFIX}/admin/ai-content/export/sign", headers=headers)
    assert sign.status_code == 200, sign.text
    dl = await client.get(sign.json()["data"]["url"])
    assert dl.status_code == 200, dl.text
    body = dl.text
    assert "epsilon 是什么？" in body
    assert "epsilon 是任意小的正数。" in body
    assert "AI" in body  # 回复段有明确标识