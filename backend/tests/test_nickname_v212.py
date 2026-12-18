"""v2.1.2 nickname acceptance tests (route level).

判据（用户原话「用户设置的昵称也要和他的账号绑定在一起记录下来」）：
- /auth/me 投影携带 nickname（未设置时为 None，前端回退邮箱）；
- POST /auth/me/nickname 设置昵称 → 落库 users.username、回显完整投影；
- 重名 → 409 CONFLICT（username 唯一约束的服务层前置判定）；
- 首尾空白裁剪；空串/纯空白 = 清除昵称（回退邮箱语义）；
- 超长（>20 字符）→ 400 VALIDATION_FAILED；匿名 → 401。

路由级测试用 httpx AsyncClient + ASGITransport（项目惯例），真迁移库夹具。
昵称复用 users.username 列（0011 已建），无新迁移。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.errors import ErrorCode
from app.core.security import hash_verification_code
from app.models.session import VerificationCode
from app.models.user import User
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking

_PREFIX = "nick_v212"


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    admin, name, url = build_migrated_url(_PREFIX)
    import asyncio

    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest_asyncio.fixture
async def db(migrated_url: str) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(migrated_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
        await session.rollback()
    await engine.dispose()


@pytest_asyncio.fixture
async def client(migrated_url: str, db: AsyncSession) -> AsyncIterator[AsyncClient]:
    from fastapi import FastAPI

    from app.api.v1 import auth as auth_api
    from app.core.deps import get_db
    from app.core.errors import register_exception_handlers

    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(auth_api.router, prefix="/api/v1")

    async def _db() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[get_db] = _db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def _register(client: AsyncClient, db: AsyncSession) -> tuple[str, dict[str, str]]:
    """Register a fresh trial user and return (email, auth headers)."""
    email = f"nick-{uuid.uuid4().hex[:8]}@example.com"
    now = datetime.now(UTC)
    db.add(VerificationCode(
        email=email, code_hash=hash_verification_code(email, "123456"),
        purpose="trial", expire_at=now + timedelta(minutes=5), created_at=now,
    ))
    await db.flush()
    resp = await client.post("/api/v1/auth/register", json={
        "email": email, "code": "123456", "mode": "trial",
    })
    assert resp.status_code == 200, resp.text
    token = resp.json()["data"]["access_token"]
    return email, {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_me_nickname_null_then_set_persist_and_echo(
    client: AsyncClient, db: AsyncSession
) -> None:
    """未设置 → None；设置 → 落库＋/me 回显（账号绑定，跨请求持久）。"""
    email, headers = await _register(client, db)

    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    assert me.json()["data"]["nickname"] is None
    assert me.json()["data"]["email"] == email

    resp = await client.post(
        "/api/v1/auth/me/nickname", json={"nickname": "小明"}, headers=headers
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["nickname"] == "小明"
    # 回显的是完整投影（前端 adopt 直接可用），不是裸字符串。
    assert data["email"] == email
    assert "id" in data and "license_status" in data

    # 持久化：另一个请求读 /me 仍是设置值；数据库行就是 users.username。
    me2 = await client.get("/api/v1/auth/me", headers=headers)
    assert me2.json()["data"]["nickname"] == "小明"
    row = await db.scalar(select(User).where(User.email == email))
    assert row is not None
    await db.refresh(row)
    assert row.username == "小明"


@pytest.mark.asyncio
async def test_nickname_shared_trim_clear_and_validation(
    client: AsyncClient, db: AsyncSession
) -> None:
    """V2.2.0：重名可共用；空白裁剪；空串清除；超长 400；匿名 401。"""
    _, headers_a = await _register(client, db)
    _, headers_b = await _register(client, db)

    ok_a = await client.post(
        "/api/v1/auth/me/nickname", json={"nickname": "星辰"}, headers=headers_a
    )
    assert ok_a.status_code == 200, ok_a.text

    # V2.2.0（需求⑥）：昵称只是展示名，另一账号用同名也成功（不再 409）。
    dup = await client.post(
        "/api/v1/auth/me/nickname", json={"nickname": "星辰"}, headers=headers_b
    )
    assert dup.status_code == 200, dup.text
    assert dup.json()["data"]["nickname"] == "星辰"

    # 首尾空白裁剪后落库。
    trimmed = await client.post(
        "/api/v1/auth/me/nickname", json={"nickname": "  星河  "}, headers=headers_b
    )
    assert trimmed.status_code == 200, trimmed.text
    assert trimmed.json()["data"]["nickname"] == "星河"

    # 改成与 A 相同但带空白 → 裁剪后共用成功。
    dup2 = await client.post(
        "/api/v1/auth/me/nickname", json={"nickname": " 星辰 "}, headers=headers_b
    )
    assert dup2.status_code == 200
    assert dup2.json()["data"]["nickname"] == "星辰"

    # 空串 = 清除昵称（前端回退邮箱）。
    cleared = await client.post(
        "/api/v1/auth/me/nickname", json={"nickname": ""}, headers=headers_b
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["data"]["nickname"] is None
    # 纯空白同样视为清除。
    cleared2 = await client.post(
        "/api/v1/auth/me/nickname", json={"nickname": "   "}, headers=headers_b
    )
    assert cleared2.status_code == 200
    assert cleared2.json()["data"]["nickname"] is None

    # 超长（21 字符）→ 400 字段校验。
    too_long = await client.post(
        "/api/v1/auth/me/nickname", json={"nickname": "长" * 21}, headers=headers_b
    )
    assert too_long.status_code == 400
    assert too_long.json()["code"] == ErrorCode.VALIDATION_FAILED

    # 恰好 20 字符允许（上限含边界）。
    edge = await client.post(
        "/api/v1/auth/me/nickname", json={"nickname": "短" * 20}, headers=headers_b
    )
    assert edge.status_code == 200, edge.text

    # 匿名 → 401。
    anon = await client.post("/api/v1/auth/me/nickname", json={"nickname": "路人"})
    assert anon.status_code == 401
