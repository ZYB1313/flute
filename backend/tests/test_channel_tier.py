"""通道免费/付费分类（站主要求：接入 API 时分免费模型/付费模型）。

分类是**通道的属性**，在后台新增通道时选定，之后不可改（I16 的可操作项仍只有
加通道/改 Key/启停）。路由的分配原则改为按分类走：

* 免费通道有空位 → 走免费（成本取向）；
* 免费全满载、付费有空位 → 付费提前（排队时优先，加快响应）；
* 都满载 → 按原偏好；付费没配 Key/已熔断 → 不参与提前。

为什么用普通字符串列而不是枚举
------------------------------
``provider`` 就是普通 str；枚举会带 CHECK 约束，触发
``test_migration_model_parity`` 的枚举一致性门禁与 0016 那种换约束的痛苦。
取值合法性在 API 层用 ``Literal["free", "paid"]`` 把关，数据库只存字符串。

运行：需要本机 pg（kbsite-d-pg）与 redis（kbsite-d-rd），见 conftest。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from tests._migrated_db import (
    build_migrated_url,
    create_database,
    drop_database,
    migrate_blocking,
)

pytestmark = pytest.mark.asyncio

_PREFIX = "kbsite_tier_"

_WIPED = (
    "audit_logs",
    "channel_usage",
    "model_channels",
    "login_sessions",
    "licenses",
    "users",
)


@pytest.fixture(scope="module")
def migrated_url() -> Any:
    """Scratch database built by ``alembic upgrade head`` (not create_all)."""
    import asyncio

    admin, name, url = build_migrated_url(_PREFIX)
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def engine(migrated_url: str) -> Any:
    """Engine bound to the migrated scratch database."""
    eng = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest.fixture
async def session(engine: AsyncEngine, monkeypatch: Any) -> Any:
    """Session that wipes its rows afterwards; points the app at the scratch DB."""
    import app.db.session as db_session
    from app.api.v1.ai import reset_gateway
    from app.db.base import Base

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(db_session, "get_session_factory", lambda: factory)
    reset_gateway()

    async with factory() as test_session:
        yield test_session
    reset_gateway()
    async with factory() as cleanup:
        for table in _WIPED:
            await cleanup.execute(delete(Base.metadata.tables[table]))
        await cleanup.commit()


@pytest.fixture
async def admin_client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """带真实中间件与异常处理器的后台客户端（管理员已登录）。"""
    from app.core.deps import get_db
    from app.main import create_app
    from app.models.enums import UserRole, UserStatus
    from app.models.user import User
    from app.services.auth import create_session_pair, get_user_by_email

    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db] = _override_db
    session.add(
        User(
            email="tier-admin@example.com",
            role=UserRole.ADMIN,
            status=UserStatus.ACTIVE,
        )
    )
    await session.flush()
    admin = await get_user_by_email(session, "tier-admin@example.com")
    await session.commit()

    pair = await create_session_pair(
        session, user=admin, audience="kb-site-admin", request_ip="127.0.0.1"
    )
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"Authorization": f"Bearer {pair.access_token}"},
    ) as client:
        yield client
    app.dependency_overrides.clear()


def _create_payload(**over: Any) -> dict[str, Any]:
    """形状真实的新增通道入参（假 Key，绝不使用真实凭据）。"""
    base: dict[str, Any] = {
        "name": "tier-test-channel",
        "provider": "deepseek",
        "model": "deepseek-flash",
        "base_url": "https://api.deepseek.com",
        "api_key": "sk-test-tier-0123456789abcdef",
        "upstream_max_concurrency": 5,
        "upstream_max_rpm": 60,
        "upstream_max_tpm": 200000,
        "weight": 30,
    }
    base.update(over)
    return base


# ---------------------------------------------------------------------------
# 迁移：列必须真的存在于迁移后的库里
# ---------------------------------------------------------------------------


async def test_migration_adds_tier_column_with_free_default(session: AsyncSession) -> None:
    """迁移后的 model_channels 必须有 tier 列，默认 'free'。

    会让这条测试失败的生产改动：只改模型不加迁移（create_all 的测试库看得见、
    真迁移库看不见 ——  parity 门禁存在的理由），或 server_default 漏写导致
    既有行升级后 tier 为 NULL。
    """
    row = (
        await session.execute(
            text(
                "SELECT column_default, is_nullable FROM information_schema.columns "
                "WHERE table_name='model_channels' AND column_name='tier'"
            )
        )
    ).first()
    assert row is not None, "迁移后缺少 tier 列"
    assert "free" in (row[0] or ""), "tier 的 server_default 必须是 'free'"
    assert row[1] == "NO", "tier 必须 NOT NULL"


# ---------------------------------------------------------------------------
# API：新增时可选分类，列表回显分类，非法值被拒
# ---------------------------------------------------------------------------


async def test_create_channel_accepts_paid_tier_and_list_shows_it(
    admin_client: AsyncClient, session: AsyncSession
) -> None:
    """新增时选「付费」→ 入库 tier=paid，列表回显 tier。

    会让这条测试失败的生产改动：ChannelCreateIn 没有 tier 字段（extra=forbid
    会直接 422），或 _channel_out 的白名单没加 tier（列表看不到分类）。
    """
    response = await admin_client.post(
        "/api/v1/admin/channels", json=_create_payload(tier="paid")
    )
    assert response.status_code == 200, response.text
    created = response.json()["data"]
    assert created["tier"] == "paid"

    listed = await admin_client.get("/api/v1/admin/channels")
    assert listed.status_code == 200
    row = next(r for r in listed.json()["data"]["items"] if r["id"] == created["id"])
    assert row["tier"] == "paid"


async def test_create_channel_defaults_to_free_when_tier_omitted(
    admin_client: AsyncClient,
) -> None:
    """不填 tier → 默认免费（既有调用方与种子行为不变）。

    会让这条测试失败的生产改动：把 tier 设成必填。那会破坏所有既有创建调用
    （脚本、测试、旧前端），属于无谓的破坏性变更。
    """
    response = await admin_client.post("/api/v1/admin/channels", json=_create_payload())
    assert response.status_code == 200, response.text
    assert response.json()["data"]["tier"] == "free"


async def test_create_channel_rejects_an_unknown_tier(admin_client: AsyncClient) -> None:
    """tier 只收 free/paid，别的值被拒（取值合法性在 API 层把关）。

    项目约定校验错误渲染为 400 + 中文提示（K4 不暴露英文原文），不是 FastAPI
    默认的 422 —— 断言跟着项目约定走。

    会让这条测试失败的生产改动：把 tier 声明成裸 str。那样 'premium' 也能入库，
    路由按分类分配时它就两边不靠，成为永远选不中的死数据。
    """
    response = await admin_client.post(
        "/api/v1/admin/channels", json=_create_payload(tier="premium")
    )
    assert response.status_code == 400, response.text
    assert response.json()["code"] == 40001


async def test_existing_rows_keep_free_tier_after_upgrade(session: AsyncSession) -> None:
    """升级前建的行（不写 tier）升级后读出来是 'free'，不是 NULL。

    会让这条测试失败的生产改动：迁移只加列不给 server_default。PostgreSQL 对
    既有行填 NULL，路由把 NULL 当免费还好，当付费就全乱 —— 默认值必须落在库里。
    """
    from app.core.config import get_settings
    from app.core.security import derive_fernet_key, encrypt_secret
    from app.models.ai_channel import ModelChannel

    channel = ModelChannel(
        name="legacy-row",
        provider="zhipu",
        model="glm-4-flash-250414",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        key_encrypted=encrypt_secret(
            "sk-test-legacy", derive_fernet_key(get_settings().secret_key)
        ),
        upstream_max_concurrency=30,
        upstream_max_rpm=60,
        upstream_max_tpm=100000,
        weight=10,
        enabled=True,
    )
    session.add(channel)
    await session.flush()
    await session.commit()

    refreshed = await session.scalar(select(ModelChannel).where(ModelChannel.name == "legacy-row"))
    assert refreshed is not None
    assert refreshed.tier == "free"
