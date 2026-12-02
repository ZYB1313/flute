"""Admin visibility of user→AI inputs & self-build files (1.2.1 tasks A/B).

钉死：三模式用户输入落台账、管理端分页查看写审计、签名导出 .md 内容与单次性、
普通用户 token 拒绝、对话端点落库用户提问。

用**迁移库**夹具（非 create_all）：导出端点用独立会话工厂（get_session_factory），
必须与请求会话同库；且对话端点检索依赖迁移 0002 的 kb_ 函数。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.deps import get_db
from app.main import create_app
from app.models.ai_message import AiUserMessage
from app.models.enums import UserRole, UserStatus
from app.models.log import AuditLog
from app.models.user import User
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking

_PREFIX = "/api/v1"


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    admin, name, url = build_migrated_url("kbsite_v121_admin")
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def engine(migrated_url: str) -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest.fixture
async def session(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncSession]:
    """请求会话与独立会话工厂绑定同一迁移库（导出端点用后者）。"""
    import app.db.session as db_session

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(db_session, "_session_factory", factory)
    monkeypatch.setattr(db_session, "_engine", engine)
    async with factory() as s:
        yield s
    # 清掉本测试写入的行，避免跨用例累积。
    from app.db.base import Base

    async with factory() as cleanup:
        for table in ("ai_user_messages", "audit_logs", "login_sessions", "users", "spaces"):
            await cleanup.execute(delete(Base.metadata.tables[table]))
        await cleanup.commit()


@pytest.fixture
async def client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db] = _override_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as test_client:
        yield test_client
    app.dependency_overrides.clear()


async def _reader(session: AsyncSession, email: str) -> User:
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    return user


async def _admin_headers(client: AsyncClient, session: AsyncSession) -> dict[str, str]:
    from app.core.security import hash_password

    admin = User(
        email=f"admin-{uuid.uuid4().hex[:6]}@example.com",
        role=UserRole.ADMIN,
        status=UserStatus.ACTIVE,
        password_hash=hash_password("Admin-Pass-12345"),
    )
    session.add(admin)
    await session.commit()
    resp = await client.post(
        f"{_PREFIX}/auth/admin/login",
        json={"email": admin.email, "password": "Admin-Pass-12345"},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['data']['access_token']}"}


async def _seed_messages(session: AsyncSession) -> User:
    user = await _reader(session, "ai-content-reader@example.com")
    session.add_all(
        [
            AiUserMessage(user_id=user.id, mode="chat", content="epsilon 是什么？"),
            AiUserMessage(
                user_id=user.id,
                mode="feynman",
                content="我用自己的话讲一遍极限",
                chapter="极限",
                turn_index=2,
            ),
            AiUserMessage(user_id=user.id, mode="quiz", content="第1题（答对）：题干｜用户选第0项"),
        ]
    )
    await session.commit()
    return user


@pytest.mark.asyncio
async def test_admin_lists_user_ai_content_and_audits(
    client: AsyncClient, session: AsyncSession
) -> None:
    await _seed_messages(session)
    headers = await _admin_headers(client, session)
    resp = await client.get(f"{_PREFIX}/admin/ai-content", headers=headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["total"] == 3
    modes = {item["mode"] for item in data["items"]}
    assert modes == {"chat", "feynman", "quiz"}
    contents = " ".join(item["content"] for item in data["items"])
    assert "epsilon 是什么" in contents
    assert "我用自己的话讲一遍极限" in contents
    audits = (
        await session.execute(select(AuditLog).where(AuditLog.action == "ai_content_view"))
    ).scalars().all()
    assert len(audits) >= 1


@pytest.mark.asyncio
async def test_admin_ai_content_filter_by_mode(
    client: AsyncClient, session: AsyncSession
) -> None:
    await _seed_messages(session)
    headers = await _admin_headers(client, session)
    resp = await client.get(f"{_PREFIX}/admin/ai-content?mode=feynman", headers=headers)
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["total"] == 1
    assert data["items"][0]["mode"] == "feynman"
    assert data["items"][0]["chapter"] == "极限"


@pytest.mark.asyncio
async def test_plain_user_token_rejected(
    client: AsyncClient, session: AsyncSession
) -> None:
    await _seed_messages(session)
    sent = await client.post(
        f"{_PREFIX}/auth/send-code",
        json={"email": "ai-content-reader@example.com", "purpose": "login"},
    )
    code = sent.json()["data"]["dev_code"]
    login = await client.post(
        f"{_PREFIX}/auth/login", json={"email": "ai-content-reader@example.com", "code": code}
    )
    headers = {"Authorization": f"Bearer {login.json()['data']['access_token']}"}
    resp = await client.get(f"{_PREFIX}/admin/ai-content", headers=headers)
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_signed_export_downloads_markdown_single_use(
    client: AsyncClient, session: AsyncSession
) -> None:
    await _seed_messages(session)
    headers = await _admin_headers(client, session)
    sign = await client.post(f"{_PREFIX}/admin/ai-content/export/sign", headers=headers)
    assert sign.status_code == 200, sign.text
    url = sign.json()["data"]["url"]
    dl = await client.get(url)
    assert dl.status_code == 200, dl.text
    assert "text/markdown" in dl.headers["content-type"]
    assert "attachment" in dl.headers["content-disposition"]
    body = dl.text
    assert "epsilon 是什么" in body
    assert "我用自己的话讲一遍极限" in body
    assert "AI 问答" in body and "费曼讲解" in body and "命题测验" in body
    replay = await client.get(url)
    assert replay.status_code == 403
    audits = (
        await session.execute(select(AuditLog).where(AuditLog.action == "ai_content_export"))
    ).scalars().all()
    assert len(audits) >= 1


@pytest.mark.asyncio
async def test_export_signature_rejects_tampered_filters(
    client: AsyncClient, session: AsyncSession
) -> None:
    await _seed_messages(session)
    headers = await _admin_headers(client, session)
    sign = await client.post(
        f"{_PREFIX}/admin/ai-content/export/sign?mode=chat", headers=headers
    )
    url = sign.json()["data"]["url"]
    tampered = url.replace("mode=chat", "mode=feynman")
    resp = await client.get(tampered)
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_chat_endpoint_records_user_question(
    client: AsyncClient, session: AsyncSession
) -> None:
    from app.models.enums import SpaceVisibility
    from app.models.space import Space

    user = await _reader(session, "chat-ledger@example.com")
    space = Space(
        name="台账书", slug=f"ledger-{uuid.uuid4().hex[:6]}", visibility=SpaceVisibility.PUBLIC
    )
    session.add(space)
    await session.commit()
    sent = await client.post(
        f"{_PREFIX}/auth/send-code", json={"email": user.email, "purpose": "login"}
    )
    code = sent.json()["data"]["dev_code"]
    login = await client.post(f"{_PREFIX}/auth/login", json={"email": user.email, "code": code})
    headers = {"Authorization": f"Bearer {login.json()['data']['access_token']}"}
    resp = await client.post(
        f"{_PREFIX}/ai/spaces/{space.slug}/chat",
        headers=headers,
        json={"mode": "chat", "messages": [{"role": "user", "content": "这本书讲什么？"}]},
    )
    assert resp.status_code == 200
    rows = (
        await session.execute(
            select(AiUserMessage).where(
                AiUserMessage.user_id == user.id, AiUserMessage.mode == "chat"
            )
        )
    ).scalars().all()
    assert any("这本书讲什么" in r.content for r in rows)
