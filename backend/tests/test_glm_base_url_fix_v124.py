"""GLM 种子通道空地址修复（v1.2.4：费曼/问答 503 的代码级根治）。

事故现场（站主截图三连）
----------------------
前台费曼报「AI 服务暂时不可用，请稍后重试」；后台模型通道页两条 GLM 通道
成功/失败恒为 0/0、按天用量只有 deepseek-flash 一条在扛。

根因（已核对代码确认）
--------------------
0010 的种子两行 ``base_url`` 是空串（当时理由：地址与 Key 一样留给运营填）。
但后台「模型通道」页的可操作项只有 加通道/改 Key/启停 —— **没有任何入口能补
地址**。于是 wiring 的 loader 按「空地址跳过」把两条 GLM 永远拒之门外：运营
填了 Key 也没用，费曼只剩 deepseek-flash 单通道，一冷却就 NoChannelAvailable
→ 503。这是结构性死锁，不是运营忘了填。

修复形状（两层）
--------------
1. 迁移 0036：给 provider='zhipu' 且地址为空的行补官方地址
   ``https://open.bigmodel.cn/api/paas/v4``（公开文档地址，非密钥，可进迁移），
   并清掉这些行的 ``cooldown_until``（历史熔断是空地址时代的误伤）。
2. loader 兜底：zhipu 行地址为空时按官方地址装载（并记 warning），防其它
   写入路径再产出空地址行。

运行：需要本机 pg（kbsite-v17-pg, 55432）与 redis（kbsite-v17-rd, 56379）。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import redis.asyncio as aioredis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.config import get_settings, reset_settings_cache
from app.core.security import derive_fernet_key, encrypt_secret
from app.models.ai_channel import ModelChannel
from app.services.ai_gateway.gateway import GatewayEventKind
from app.services.ai_gateway.routing import MODEL_FLASH_250414, RoutingMode
from app.services.ai_gateway.wiring import build_channel_loader, build_gateway
from tests._migrated_db import (
    build_migrated_url,
    create_database,
    drop_database,
    migrate_blocking,
)

pytestmark = pytest.mark.asyncio

_PREFIX = "kbsite_glmfix_"

_ZHIPU_URL = "https://open.bigmodel.cn/api/paas/v4"

_SEED_NAMES = ("GLM-4.7-Flash", "GLM-4-Flash-250414")

_MESSAGES = [{"role": "user", "content": "hi"}]


@pytest.fixture(scope="module")
def migrated_url() -> Any:
    """Scratch database built by ``alembic upgrade head`` (含全部种子与修复)."""
    admin, name, url = build_migrated_url(_PREFIX)
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def engine(migrated_url: str) -> AsyncIterator[AsyncEngine]:
    """绑到迁移库的引擎。"""
    eng = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest.fixture
async def db(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """会话；测试后删本文件造的行并还原种子行（模块库共享，不能留脏）。"""
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
        await session.rollback()
        async with factory() as cleanup:
            rows = (
                await cleanup.execute(
                    select(ModelChannel).where(ModelChannel.name.like("glmfix-%"))
                )
            ).scalars().all()
            for row in rows:
                await cleanup.delete(row)
            seeds = (
                await cleanup.execute(
                    select(ModelChannel).where(ModelChannel.name.in_(_SEED_NAMES))
                )
            ).scalars().all()
            for seed in seeds:
                seed.base_url = _ZHIPU_URL
                seed.key_encrypted = ""
                seed.cooldown_until = None
            await cleanup.commit()


@pytest.fixture
async def gate_redis() -> AsyncIterator[aioredis.Redis]:
    """测试 Redis，前后清网关键。"""
    client = aioredis.from_url(get_settings().redis_dsn, decode_responses=True)
    await _wipe(client)
    try:
        yield client
    finally:
        await _wipe(client)
        await client.aclose()


async def _wipe(client: aioredis.Redis) -> None:
    """删网关键。"""
    async for key in client.scan_iter(match="kbsite:aigw:*", count=500):
        await client.delete(key)


def _configure_seed_key(db: AsyncSession, seed: ModelChannel) -> None:
    """给种子行填一个假 Key（项目 Fernet 加密；绝不使用真实凭据）。"""
    seed.key_encrypted = encrypt_secret(
        "sk-test-glmfix-not-real", derive_fernet_key(get_settings().secret_key)
    )
    db.add(seed)


class _OkUpstream:
    """假上游：吐一个 delta + done，不发任何真实网络请求。"""

    def __init__(self) -> None:
        self.calls = 0

    async def stream(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        """假装流式返回。"""
        from app.services.ai_gateway.stream import EventKind, StreamEvent

        self.calls += 1
        yield StreamEvent(kind=EventKind.DELTA, text="好")
        yield StreamEvent(kind=EventKind.DONE)


# ---------------------------------------------------------------------------
# 迁移 0036：种子地址补齐 + 历史冷却清除
# ---------------------------------------------------------------------------


async def test_migration_backfills_zhipu_seed_base_url(db: AsyncSession) -> None:
    """迁移后的库里，两条 GLM 种子行的地址必须是智谱官方地址。

    会让这条测试失败的生产改动：只写手工修复脚本不加迁移（新部署/重建库仍是
    空地址死锁），或迁移漏掉其中一条种子行。
    """
    seeds = (
        await db.execute(select(ModelChannel).where(ModelChannel.name.in_(_SEED_NAMES)))
    ).scalars().all()
    assert {s.name for s in seeds} == set(_SEED_NAMES), "种子两行必须存在"
    for seed in seeds:
        assert seed.base_url == _ZHIPU_URL, f"{seed.name} 的地址未被迁移补齐"


async def test_migration_clears_stale_cooldown_on_repaired_rows(
    migrated_url: str, engine: AsyncEngine
) -> None:
    """空地址时代被误熔断的行，迁移要顺手清掉 cooldown_until。

    做法：把库退回 0035（模拟修复前的线上库），给种子行造一个未来冷却时刻，
    再 upgrade head —— 修复迁移必须把它清掉，否则上线后还要干等冷却结束。
    """
    from tests._migrated_db import run_alembic

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    code, out = run_alembic(migrated_url, "downgrade", "0035_ai_reply_ledger_v124")
    assert code == 0, out[-2000:]
    try:
        async with factory() as session:
            seeds = (
                await session.execute(
                    select(ModelChannel).where(ModelChannel.name.in_(_SEED_NAMES))
                )
            ).scalars().all()
            for seed in seeds:
                seed.cooldown_until = datetime.now(UTC) + timedelta(hours=1)
            await session.commit()

        code, out = run_alembic(migrated_url, "upgrade", "head")
        assert code == 0, out[-2000:]

        async with factory() as session:
            seeds = (
                await session.execute(
                    select(ModelChannel).where(ModelChannel.name.in_(_SEED_NAMES))
                )
            ).scalars().all()
            for seed in seeds:
                assert seed.cooldown_until is None, f"{seed.name} 的误熔断冷却未清除"
                assert seed.base_url == _ZHIPU_URL
    finally:
        # 无论断言成败都把库带回 head，别把共享模块库留在旧版本。
        run_alembic(migrated_url, "upgrade", "head")


async def test_migration_preserves_custom_base_url(migrated_url: str, engine: AsyncEngine) -> None:
    """运营自设了地址的 zhipu 行，迁移绝不覆盖（只补空，不改非空）。

    会让这条测试失败的生产改动：UPDATE 不带「地址为空」条件 —— 那会把运营
    精心配置的代理/中转地址悄悄改回官方直连。
    """
    from tests._migrated_db import run_alembic

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    custom = "https://my-proxy.example.com/v4"

    async with factory() as session:
        session.add(
            ModelChannel(
                name="glmfix-custom",
                provider="zhipu",
                model=MODEL_FLASH_250414,
                base_url=custom,
                key_encrypted="",
                upstream_max_concurrency=30,
                weight=10,
                enabled=True,
            )
        )
        await session.commit()

    code, out = run_alembic(migrated_url, "downgrade", "0035_ai_reply_ledger_v124")
    assert code == 0, out[-2000:]
    code, out = run_alembic(migrated_url, "upgrade", "head")
    assert code == 0, out[-2000:]

    async with factory() as session:
        row = await session.scalar(
            select(ModelChannel).where(ModelChannel.name == "glmfix-custom")
        )
        assert row is not None
        assert row.base_url == custom, "自设地址被迁移覆盖了"


# ---------------------------------------------------------------------------
# loader 兜底：zhipu 空地址按官方地址装载
# ---------------------------------------------------------------------------


async def test_loader_falls_back_to_official_url_for_blank_zhipu_row(
    db: AsyncSession,
) -> None:
    """zhipu 行配了 Key 但地址为空 → loader 用官方地址装载，不再静默跳过。

    这是事故的第二道保险：任何写入路径（脚本/手工 SQL）再产出空地址行时，
    网关仍能把它用起来，而不是重演「填了 Key 也永远 0/0」。
    """
    row = ModelChannel(
        name="glmfix-blank",
        provider="zhipu",
        model=MODEL_FLASH_250414,
        base_url="",
        key_encrypted=encrypt_secret(
            "sk-test-glmfix-blank", derive_fernet_key(get_settings().secret_key)
        ),
        upstream_max_concurrency=30,
        weight=10,
        enabled=True,
    )
    db.add(row)
    await db.commit()

    loader = build_channel_loader(session_factory=lambda: db)
    snapshots = await loader()

    matching = [s for s in snapshots if s.channel.name == "glmfix-blank"]
    assert len(matching) == 1, "空地址的 zhipu 行被跳过了（事故根因未修）"
    assert matching[0].channel.base_url == _ZHIPU_URL
    assert matching[0].api_key == "sk-test-glmfix-blank"


async def test_loader_still_skips_blank_url_for_other_providers(
    db: AsyncSession,
) -> None:
    """非 zhipu 供应方的空地址行仍被跳过 —— 兜底只对已知官方地址生效。

    会让这条测试失败的生产改动：兜底不分 provider，给 deepseek 行也塞智谱
    地址 —— 请求会拿 deepseek 的 Key 打智谱接口，401 计入失败率又把自己熔断。
    """
    row = ModelChannel(
        name="glmfix-other",
        provider="deepseek",
        model="deepseek-flash",
        base_url="",
        key_encrypted=encrypt_secret(
            "sk-test-glmfix-other", derive_fernet_key(get_settings().secret_key)
        ),
        upstream_max_concurrency=5,
        weight=10,
        enabled=True,
    )
    db.add(row)
    await db.commit()

    loader = build_channel_loader(session_factory=lambda: db)
    names = {s.channel.name for s in await loader()}
    assert "glmfix-other" not in names


async def test_loader_still_skips_empty_key_even_with_url(db: AsyncSession) -> None:
    """地址补齐后，没配 Key 的种子行仍必须跳过（防止空 Key 撞上游自熔断）。

    会让这条测试失败的生产改动：把「空地址跳过」整段删掉时顺手把「空 Key
    跳过」也删了 —— 那会回到 0010 docstring 警告的「第一次跑就自杀」。
    """
    loader = build_channel_loader(session_factory=lambda: db)
    names = {s.channel.name for s in await loader()}
    assert set(_SEED_NAMES).isdisjoint(names), "空 Key 的种子行不该被装载"


# ---------------------------------------------------------------------------
# 端到端：填好 Key 后费曼不再 503
# ---------------------------------------------------------------------------


async def test_feynman_streams_once_seed_key_is_configured(
    db: AsyncSession, gate_redis: aioredis.Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """事故的端到端复现与修复验证：给种子行填 Key → 费曼正常出字，不 503。

    修复前：种子地址为空 → loader 跳过 → 库里无可用通道 → NoChannelAvailable
    → 前台「AI 服务暂时不可用」。修复后地址已在库里，填 Key 即通。
    """
    reset_settings_cache()
    seeds = (
        await db.execute(select(ModelChannel).where(ModelChannel.name.in_(_SEED_NAMES)))
    ).scalars().all()
    for seed in seeds:
        _configure_seed_key(db, seed)
    await db.commit()

    upstream = _OkUpstream()
    gateway = build_gateway(
        session_factory=lambda: db,
        gate_client=gate_redis,
        upstream_factory=lambda ch, policy: upstream,
    )
    events = [e async for e in gateway.stream(mode=RoutingMode.FEYNMAN, messages=_MESSAGES)]

    assert upstream.calls >= 1, "费曼没有打到任何通道（种子仍被跳过）"
    assert any(e.kind is GatewayEventKind.DONE for e in events), events
    assert not any(e.kind is GatewayEventKind.ERROR for e in events), events
