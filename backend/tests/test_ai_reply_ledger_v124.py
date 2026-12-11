"""v1.2.4 需求：AI 回答同落台账——提问与回答都可查看、可下载。

站主改约（继 1.2.1 I20 之后）：管理后台不仅要看用户发给 AI 的内容，还要
同时看到 **AI 的反馈**，且两侧都能随 .md 导出下载。钉死四件事：

* chat 端点流式回答的 delta 累积后落 ``reply_content``（独立会话——请求
  会话在流阶段已被 FastAPI 关闭，这是 admin 导出端点注释过的同一坑）；
* 空检索短路拒答也落回答（用户确实收到了那句固定模板）；
* feynman 普通轮的回答落库；
* feynman 收尾轮存解析成功的原始报文（与薄弱点帧同源）。

全 Mock：假网关吐脚本事件，不烧真实 token、不真联网。夹具复用既有真迁移库。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import get_user_context
from app.api.v1 import ai as ai_api
from app.api.v1 import feynman as feynman_api
from app.core.deps import get_db
from app.core.errors import register_exception_handlers
from app.models.ai_message import AiUserMessage
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.ai_gateway.routing import RoutingMode
from app.services.rag_context import REFUSAL_TEMPLATE
from tests.test_feynman_guide_v121 import (  # noqa: F401 - pytest 夹具按名注入
    _TURN,
    db,
    migrated_url,
    session_factory,
)
from tests.test_stage_p1_4_rag import (
    _CHAT,
    _app,
    _auth_context,
    _client,
    _grant_licence,
    _make_node,
    _make_space,
    _make_user,
    _sse_events,
    _two_books,
)

#: 学科相关但书内必然检不到的问题（AND 语义下 xyz 尾缀保证零命中）。
_UNRELATED_QUERY = "量子色动力学里的渐近自由是什么xyz"

#: 合法的费曼收尾报文（与 parse_closing_payload 契约一致）。
_CLOSING_PAYLOAD = json.dumps(
    {
        "weaknesses": [
            {
                "concept_name": "换元积分",
                "severity": "含糊",
                "evidence": "第 2 题：换元后忘了换微分",
                "suggestion": "重做换元例题并口述每一步",
            }
        ]
    },
    ensure_ascii=False,
)


@pytest.fixture(autouse=True)
def _bind_factory(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """端点流阶段的独立会话工厂必须绑到本测试的迁移库。"""
    import app.db.session as db_session

    monkeypatch.setattr(db_session, "_session_factory", session_factory)


class _ScriptedReplyGateway:
    """按脚本吐事件、记录 stream 入参的假网关（chat/feynman 通用）。

    Attributes:
        calls: 每次 stream 的 messages。
        scripts: 每次 stream 吐出的事件序列；耗尽后默认一帧 delta + done。
    """

    def __init__(self, scripts: list[list[GatewayEvent]] | None = None) -> None:
        """建假网关。

        Args:
            scripts: 每次调用吐出的事件序列。
        """
        self.calls: list[list[dict[str, str]]] = []
        self.scripts: list[list[GatewayEvent]] = list(scripts or [])

    async def ensure_available(self, mode: RoutingMode) -> None:
        """假装有可用通道。

        Args:
            mode: 路由模式。
        """

    async def stream(
        self,
        *,
        mode: RoutingMode,
        messages: Any,
        request_id: str | None = None,
        enable_search: bool = False,
    ) -> AsyncIterator[GatewayEvent]:
        """记录入参并播放下一段脚本。

        Args:
            mode: 路由模式。
            messages: 组装好的上下文。
            request_id: 请求标识。
            enable_search: 联网开关透传值。

        Yields:
            AsyncIterator[GatewayEvent]: 脚本事件。
        """
        self.calls.append([dict(m) for m in messages])
        events = self.scripts.pop(0) if self.scripts else [
            GatewayEvent(GatewayEventKind.DELTA, text="默认回答"),
            GatewayEvent(GatewayEventKind.DONE),
        ]
        for event in events:
            yield event


def _delta_events(*texts: str) -> list[GatewayEvent]:
    """把若干文本段拼成 delta…done 事件脚本。

    Args:
        *texts: 逐段回答文本。

    Returns:
        list[GatewayEvent]: 事件序列。
    """
    return [GatewayEvent(GatewayEventKind.DELTA, text=t) for t in texts] + [
        GatewayEvent(GatewayEventKind.DONE)
    ]


async def _chat_client(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    gateway: _ScriptedReplyGateway,
) -> tuple[Any, Any]:
    """造两本书 + 持照读者 + 指定假网关的 chat 客户端。

    Args:
        db: 造数会话。
        session_factory: 应用依赖用的会话工厂。
        gateway: 假网关。

    Returns:
        tuple: ``(client, user)``。
    """
    await _two_books(db)
    user = await _make_user(db, email=f"reply-{uuid.uuid4().hex[:8]}@example.com")
    await _grant_licence(db, user)
    application = _app(gateway, session_factory, _auth_context(user))
    return _client(application), user


async def _feynman_client(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    gateway: _ScriptedReplyGateway,
) -> tuple[Any, Any]:
    """造一本书 + 持照读者 + 费曼路由的客户端。

    Args:
        db: 造数会话。
        session_factory: 应用依赖用的会话工厂。
        gateway: 假网关。

    Returns:
        tuple: ``(client, user)``。
    """
    space = await _make_space(db, slug="book-a", name="书 A")
    await _make_node(
        db,
        space=space,
        path="concepts/05-不定积分.md",
        title="05-不定积分",
        body="# 不定积分\n\n不定积分是求导的逆运算，换元与分部是两大方法。\n",
    )
    user = await _make_user(db, email=f"reply-f-{uuid.uuid4().hex[:8]}@example.com")
    await _grant_licence(db, user)
    await db.commit()

    application = FastAPI()
    register_exception_handlers(application)

    async def _override_user() -> Any:
        return _auth_context(user)

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    application.dependency_overrides[get_user_context] = _override_user
    application.dependency_overrides[get_db] = _override_db
    application.dependency_overrides[ai_api.get_gateway] = lambda: gateway
    application.include_router(feynman_api.router, prefix="/api/v1")
    return _client(application), user


async def _latest_row(
    session_factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID, mode: str
) -> AiUserMessage:
    """取该用户指定模式最新一条台账行。

    Args:
        session_factory: 会话工厂。
        user_id: 作者。
        mode: chat / feynman。

    Returns:
        AiUserMessage: 台账行。
    """
    async with session_factory() as session:
        return (
            await session.execute(
                select(AiUserMessage)
                .where(AiUserMessage.user_id == user_id, AiUserMessage.mode == mode)
                .order_by(AiUserMessage.created_at.desc())
                .limit(1)
            )
        ).scalar_one()


@pytest.mark.asyncio
async def test_chat_reply_is_persisted_alongside_the_question(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """流式回答的 delta 累积落 reply_content，与提问同行可查。"""
    gateway = _ScriptedReplyGateway(
        scripts=[_delta_events("epsilon 是", "任意小的正数。")]
    )
    client, user = await _chat_client(db, session_factory, gateway)
    async with client:
        response = await client.post(
            _CHAT.format(slug="book-a"),
            json={"messages": [{"role": "user", "content": "epsilon 是什么？"}]},
        )
    assert response.status_code == 200, response.text
    row = await _latest_row(session_factory, user.id, "chat")
    assert "epsilon 是什么" in row.content
    assert row.reply_content == "epsilon 是任意小的正数。"


@pytest.mark.asyncio
async def test_refusal_shortcut_also_records_the_reply(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """空检索短路拒答：用户收到的固定模板同样是 AI 反馈，须落库。"""
    gateway = _ScriptedReplyGateway()
    client, user = await _chat_client(db, session_factory, gateway)
    async with client:
        response = await client.post(
            _CHAT.format(slug="book-a"),
            json={"messages": [{"role": "user", "content": _UNRELATED_QUERY}]},
        )
    assert response.status_code == 200, response.text
    assert gateway.calls == [], "默认关联网时空检索不得调上游"
    row = await _latest_row(session_factory, user.id, "chat")
    assert row.reply_content == REFUSAL_TEMPLATE


@pytest.mark.asyncio
async def test_feynman_normal_turn_reply_is_persisted(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """费曼普通轮：AI 的点评/追问落 reply_content。"""
    gateway = _ScriptedReplyGateway(
        scripts=[_delta_events("你讲对了主思路，", "再想想换元后的微分。")]
    )
    client, user = await _feynman_client(db, session_factory, gateway)
    async with client:
        response = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-不定积分",
                "turn_index": 2,
                "user_text": "我用自己的话讲一遍换元",
            },
        )
    assert response.status_code == 200, response.text
    row = await _latest_row(session_factory, user.id, "feynman")
    assert row.reply_content == "你讲对了主思路，再想想换元后的微分。"


@pytest.mark.asyncio
async def test_feynman_closing_reply_is_persisted(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """费曼收尾轮：解析成功的原始报文落 reply_content（薄弱点帧同源）。"""
    gateway = _ScriptedReplyGateway(scripts=[_delta_events(_CLOSING_PAYLOAD)])
    client, user = await _feynman_client(db, session_factory, gateway)
    async with client:
        response = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-不定积分",
                "turn_index": 6,
                "user_text": "我讲完了",
                "closing": True,
            },
        )
    assert response.status_code == 200, response.text
    events = _sse_events(response.text)
    assert any(e.get("type") == "weaknesses" for e in events)
    row = await _latest_row(session_factory, user.id, "feynman")
    assert row.reply_content == _CLOSING_PAYLOAD