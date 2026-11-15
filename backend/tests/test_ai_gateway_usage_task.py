"""Celery 每小时把网关计数落库到 channel_usage（C1）+ 任务注册门禁。

两类断言，缺一不可
----------------
1. **落库行为**：读 Redis 计数 → upsert 进 ``channel_usage``（唯一约束
   ``(date, channel_id, model)`` 保证幂等）→ 删键。``requests_queued`` 独立成列且
   不计入失败（A7/C1）；tokens 来自 usage（C7）；P95 由直方图近似算出。
2. **注册**（P1-2 交接文档第 3 节的血泪教训）：任务名在 ``app.tasks.celery_app.app.tasks``
   里、模块在 ``app.conf.imports`` 里、路由到一个 **worker 真的消费**的队列、beat
   里有每小时条目。**只跑一遍函数体是测不到「从未注册」的** —— 那种任务 worker 起来
   注册表为空、beat 调度为空，静默拒绝、无任何报错，却能通过所有行为测试。

为什么这些测试跑在真实迁移库上
--------------------------
``channel_usage`` 的 upsert 依赖 PG 的 ``ON CONFLICT``，而唯一约束
``uq_channel_usage_date_channel_model`` 是迁移 0010 建的。``create_all`` 库也会建这个
约束，所以严格说这里可以用 create_all —— 但为了和既有 P1-1/P1-2 的真实库测试保持
一致（它们都验证迁移产物），这里也用迁移库，顺带确认 upsert 的冲突目标与迁移里建的
约束名对得上（对不上会抛「no unique or exclusion constraint matching」）。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import date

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

from app.core.config import get_settings
from app.models.ai_channel import ChannelUsage, ModelChannel
from app.services.ai_gateway.metrics import (
    RedisUsageSink,
    RequestOutcome,
    RequestRecord,
    parse_usage_key,
    usage_key,
)
from app.tasks.ai_gateway_tasks import flush_channel_usage_async
from tests._migrated_db import (
    build_migrated_url,
    create_database,
    drop_database,
    migrate_blocking,
)

_PREFIX = "kbsite_p13_usage"
_DAY = date(2026, 11, 12)


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """建 scratch 库、跑迁移、结束删库。

    Yields:
        AsyncIterator[str]: 迁移库的 async URL。
    """
    admin, name, url = build_migrated_url(_PREFIX)
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def engine(migrated_url: str) -> AsyncIterator[AsyncEngine]:
    """绑到迁移库的引擎。

    Yields:
        AsyncIterator[AsyncEngine]: 每测试后 dispose。
    """
    eng = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest.fixture
async def db(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """会话，测试后清掉本文件写的行。

    Yields:
        AsyncIterator[AsyncSession]: 会话。
    """
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
        await session.rollback()
        async with factory() as cleanup:
            for row in (
                await cleanup.execute(select(ChannelUsage))
            ).scalars().all():
                await cleanup.delete(row)
            for row in (
                await cleanup.execute(
                    select(ModelChannel).where(ModelChannel.name.like("usage-%"))
                )
            ).scalars().all():
                await cleanup.delete(row)
            await cleanup.commit()


@pytest.fixture
async def redis_client() -> AsyncIterator[aioredis.Redis]:
    """连测试 Redis，前后清 ``kbsite:aigw:*``。

    Yields:
        AsyncIterator[aioredis.Redis]: 客户端。
    """
    client = aioredis.from_url(get_settings().redis_dsn, decode_responses=True)
    await _wipe(client)
    try:
        yield client
    finally:
        await _wipe(client)
        await client.aclose()


async def _wipe(client: aioredis.Redis) -> None:
    """删网关键。

    Args:
        client: Redis 客户端。
    """
    async for key in client.scan_iter(match="kbsite:aigw:*", count=500):
        await client.delete(key)


async def _seed_channel(db: AsyncSession, *, name: str, model: str) -> ModelChannel:
    """插入一条通道（落库任务要靠它把 Redis 计数归到正确的 channel_id/model）。

    Args:
        db: 会话。
        name: 通道名。
        model: 模型标识。

    Returns:
        ModelChannel: 已 commit 的通道。
    """
    channel = ModelChannel(
        name=name,
        provider="zhipu",
        model=model,
        base_url="https://x.test/v1",
        key_encrypted="k",
        upstream_max_concurrency=30,
        weight=10,
        enabled=True,
        health_score=100,
    )
    db.add(channel)
    await db.commit()
    await db.refresh(channel)
    return channel


# ---------------------------------------------------------------------------
# 键解析（单一事实来源：格式与 usage_key 定义在同一处）
# ---------------------------------------------------------------------------


def test_parse_usage_key_round_trips_the_key_format() -> None:
    """``parse_usage_key`` 能还原 ``usage_key`` 写出的 (day, channel_id, model)。

    落库任务靠扫描 Redis 键来发现「哪些 (天,通道,模型) 有待落库的计数」。若解析与
    生成在不同地方各写一遍格式，改一处忘另一处就会静默漏落库 —— 所以两者放在一起
    并用这条往返测试钉住。
    """
    cid = uuid.uuid4()
    key = usage_key(_DAY, cid, "glm-4.7-flash")

    day, channel_id, model = parse_usage_key(key)

    assert day == _DAY
    assert channel_id == cid
    assert model == "glm-4.7-flash"


def test_parse_usage_key_survives_a_model_containing_a_colon() -> None:
    """model 名含冒号时仍能正确解析（model 是最后一段，允许含冒号）。

    day 是 ISO（只有连字符）、channel_id 是 UUID（只有连字符），都不含冒号，所以
    「前缀 + day + uuid」之后的**全部**都是 model。这样即便将来接入某个 model 名里
    带冒号的供应商，也不会把 model 截断。
    """
    cid = uuid.uuid4()
    key = usage_key(_DAY, cid, "vendor:tier:model")

    day, channel_id, model = parse_usage_key(key)

    assert (day, channel_id, model) == (_DAY, cid, "vendor:tier:model")


def test_parse_usage_key_returns_none_for_a_foreign_key() -> None:
    """非本前缀的键返回 None，不误解析（扫描时可能扫到别的网关键，如 inflight）。"""
    assert parse_usage_key("kbsite:aigw:inflight:some-uuid") is None
    assert parse_usage_key("kbsite:rl:login:1.2.3.4") is None


# ---------------------------------------------------------------------------
# 落库行为
# ---------------------------------------------------------------------------


async def test_flush_upserts_counters_into_channel_usage(
    db: AsyncSession, redis_client: aioredis.Redis
) -> None:
    """Redis 计数被 upsert 进 ``channel_usage``（C1 的每小时落库）。"""
    channel = await _seed_channel(db, name="usage-a", model="glm-4-flash-250414")
    sink = RedisUsageSink(client=redis_client, clock=lambda: _DAY)

    # 3 成功、1 个 429、2 失败、5 排队；带 token。
    for _ in range(3):
        await sink(
            RequestRecord(
                channel.id,
                channel.model,
                RequestOutcome.OK,
                tokens_in=10,
                tokens_out=5,
                first_token_ms=100,
                total_ms=800,
            )
        )
    await sink(RequestRecord(channel.id, channel.model, RequestOutcome.RATE_LIMITED))
    for _ in range(2):
        await sink(RequestRecord(channel.id, channel.model, RequestOutcome.FAILED))
    for _ in range(5):
        await sink(RequestRecord(channel.id, channel.model, RequestOutcome.QUEUED))

    result = await flush_channel_usage_async(session=db, redis_client=redis_client, day=_DAY)

    assert result["flushed"] >= 1
    row = (
        await db.execute(
            select(ChannelUsage).where(ChannelUsage.channel_id == channel.id)
        )
    ).scalar_one()
    assert row.requests_ok == 3
    assert row.requests_429 == 1
    assert row.requests_fail == 2
    assert row.requests_queued == 5
    assert row.tokens_in == 30
    assert row.tokens_out == 15


async def test_flush_is_idempotent_via_the_unique_constraint(
    db: AsyncSession, redis_client: aioredis.Redis
) -> None:
    """同一 (day, channel, model) 落库两次仍是一行，且第二次不重复累加。

    这是 C1 表结构里 ``uq_channel_usage_date_channel_model`` 存在的理由：I12 允许
    重跑任务，若 upsert 不幂等，重跑一次数字就翻倍，I16 的用量表与 J9 的告警全错。

    幂等来自**快照覆盖**语义：Redis 里是「当天到目前为止」的累计，每次 flush 读它、
    用 ``ON CONFLICT ... DO UPDATE`` 覆盖 DB 当天那一行。所以同一天连跑两次、期间
    没有新请求，第二次的快照与第一次相同 → 覆盖成同样的值，不翻倍。
    """
    channel = await _seed_channel(db, name="usage-b", model="glm-4-flash-250414")
    sink = RedisUsageSink(client=redis_client, clock=lambda: _DAY)
    await sink(
        RequestRecord(
            channel.id, channel.model, RequestOutcome.OK, tokens_in=7, tokens_out=3
        )
    )

    await flush_channel_usage_async(session=db, redis_client=redis_client, day=_DAY)
    # 第二次：Redis 里仍是当天累计（1 次成功、7 token），覆盖成同样的值。
    await flush_channel_usage_async(session=db, redis_client=redis_client, day=_DAY)

    rows = (
        await db.execute(select(ChannelUsage).where(ChannelUsage.channel_id == channel.id))
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].requests_ok == 1
    assert rows[0].tokens_in == 7


async def test_flush_accumulates_across_runs_within_the_same_day(
    db: AsyncSession, redis_client: aioredis.Redis
) -> None:
    """同一天分两次落库，DB 当天那一行反映**当天累计**（不新增行）。

    快照语义下：Redis 累计当天数据，第一次 flush 时累计=1 次/5token，第二次 flush
    前又来 1 次/5token → 累计=2 次/10token，覆盖进同一行。结果与「增量累加」看起来
    一样，但机理不同 —— 这里是「Redis 累计 + DB 覆盖」，不是「DB 自增」。区别在
    P95/avg 这种不可加量上才显现（见 test_flush_computes_p95_and_avg_from_the_histogram）。
    Celery 每小时跑一次，一天跑 24 次，每次都是当天全量快照。
    """
    channel = await _seed_channel(db, name="usage-c", model="glm-4-flash-250414")
    sink = RedisUsageSink(client=redis_client, clock=lambda: _DAY)

    await sink(
        RequestRecord(
            channel.id, channel.model, RequestOutcome.OK, tokens_in=5, tokens_out=5
        )
    )
    await flush_channel_usage_async(session=db, redis_client=redis_client, day=_DAY)

    await sink(
        RequestRecord(
            channel.id, channel.model, RequestOutcome.OK, tokens_in=5, tokens_out=5
        )
    )
    await flush_channel_usage_async(session=db, redis_client=redis_client, day=_DAY)

    row = (
        await db.execute(select(ChannelUsage).where(ChannelUsage.channel_id == channel.id))
    ).scalar_one()
    assert row.requests_ok == 2
    assert row.tokens_in == 10


async def test_flush_retains_the_current_day_key_for_later_snapshots(
    db: AsyncSession, redis_client: aioredis.Redis
) -> None:
    """落库**当天**的键在 flush 后仍保留（快照语义要求当天累计一直留在 Redis）。

    这是与「搬完即删」的关键区别，也是最容易做错的地方：若当天 flush 后就删键，那么
    同一天第二次 flush（一小时后）读到的是「只有这一小时」的增量，而 avg/P95 是不可
    加量 —— 无法从各小时增量重算全天分位（直方图已删）。所以当天键必须留着，让每次
    flush 都能读到「当天到目前为止」的全量、重算全量快照覆盖 DB。

    有界性由「跨天清理往日键」保证（下一条），不是靠删当天键。
    """
    channel = await _seed_channel(db, name="usage-d", model="glm-4-flash-250414")
    sink = RedisUsageSink(client=redis_client, clock=lambda: _DAY)
    await sink(RequestRecord(channel.id, channel.model, RequestOutcome.OK, first_token_ms=100))

    key = usage_key(_DAY, channel.id, channel.model)
    assert await redis_client.exists(key) == 1

    await flush_channel_usage_async(session=db, redis_client=redis_client, day=_DAY)

    # 当天的键仍在：一天里每小时都要重新快照它。
    assert await redis_client.exists(key) == 1


async def test_flush_clears_prior_day_keys_after_snapshotting_them(
    db: AsyncSession, redis_client: aioredis.Redis
) -> None:
    """往日的键在落库后被清理（J8：键不设 TTL，靠落库回收，否则无限累积）。

    与上一条配对：当天键保留、往日键清理，两者合起来让 Redis 里最多同时存在两天的
    键。若只测「当天保留」，实现可以偷懒成「什么都不删」，键会无限累积吃掉 J10 给
    Redis 的 0.5G 预算。
    """
    channel = await _seed_channel(db, name="usage-d2", model="glm-4-flash-250414")
    yesterday = date(2026, 11, 11)
    sink_yesterday = RedisUsageSink(client=redis_client, clock=lambda: yesterday)
    await sink_yesterday(
        RequestRecord(channel.id, channel.model, RequestOutcome.OK, first_token_ms=100)
    )
    yesterday_key = usage_key(yesterday, channel.id, channel.model)
    assert await redis_client.exists(yesterday_key) == 1

    # flush 今天：顺带清理往日（今天之前）的键。
    await flush_channel_usage_async(session=db, redis_client=redis_client, day=_DAY)

    assert await redis_client.exists(yesterday_key) == 0


async def test_flush_computes_p95_and_avg_from_the_histogram(
    db: AsyncSession, redis_client: aioredis.Redis
) -> None:
    """P95 与平均延迟被算出并写入（C1 的 p95_first_token_ms / avg_latency_ms）。

    95 条快（80ms→100桶）+ 5 条慢（3000ms→3200桶）→ P95 落在 100 桶 → 100。
    平均首字 = (95×80 + 5×3000)/100 = (7600+15000)/100 = 226。
    平均总延迟 avg_latency_ms = (95×500 + 5×5000)/100 = (47500+25000)/100 = 725。
    """
    channel = await _seed_channel(db, name="usage-e", model="glm-4-flash-250414")
    sink = RedisUsageSink(client=redis_client, clock=lambda: _DAY)

    for _ in range(95):
        await sink(
            RequestRecord(
                channel.id,
                channel.model,
                RequestOutcome.OK,
                first_token_ms=80,
                total_ms=500,
            )
        )
    for _ in range(5):
        await sink(
            RequestRecord(
                channel.id,
                channel.model,
                RequestOutcome.OK,
                first_token_ms=3000,
                total_ms=5000,
            )
        )

    await flush_channel_usage_async(session=db, redis_client=redis_client, day=_DAY)

    row = (
        await db.execute(select(ChannelUsage).where(ChannelUsage.channel_id == channel.id))
    ).scalar_one()
    assert row.p95_first_token_ms == 100
    # avg_latency_ms 是平均**总**延迟（total_ms），不是首字延迟。
    assert row.avg_latency_ms == 725


async def test_flush_without_usage_writes_no_tokens(
    db: AsyncSession, redis_client: aioredis.Redis
) -> None:
    """上游没给 usage 的记录落库为 0 token，不编数（C7）。"""
    channel = await _seed_channel(db, name="usage-f", model="glm-4-flash-250414")
    sink = RedisUsageSink(client=redis_client, clock=lambda: _DAY)
    await sink(RequestRecord(channel.id, channel.model, RequestOutcome.OK))

    await flush_channel_usage_async(session=db, redis_client=redis_client, day=_DAY)

    row = (
        await db.execute(select(ChannelUsage).where(ChannelUsage.channel_id == channel.id))
    ).scalar_one()
    assert row.requests_ok == 1
    assert row.tokens_in == 0
    assert row.tokens_out == 0


async def test_flush_leaves_the_database_untouched_when_redis_has_nothing(
    db: AsyncSession, redis_client: aioredis.Redis
) -> None:
    """Redis 里没有计数时，落库任务不写任何行（空跑安全，每小时都会发生）。"""
    await _seed_channel(db, name="usage-g", model="glm-4-flash-250414")

    result = await flush_channel_usage_async(session=db, redis_client=redis_client, day=_DAY)

    assert result["flushed"] == 0
    rows = (await db.execute(select(ChannelUsage))).scalars().all()
    assert rows == []


async def test_flush_survives_a_dead_redis_without_touching_the_db(
    db: AsyncSession,
) -> None:
    """Redis 挂了时落库任务不炸、不写脏数据（A12 精神延伸到落库侧）。

    观测层的故障不该连累账本：读不到计数就如实报告 0 条落库，而不是抛异常让
    Celery 反复重试、或写入半个状态。
    """
    await _seed_channel(db, name="usage-h", model="glm-4-flash-250414")
    dead = aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=1)
    try:
        result = await flush_channel_usage_async(session=db, redis_client=dead, day=_DAY)
        assert result["flushed"] == 0
        rows = (await db.execute(select(ChannelUsage))).scalars().all()
        assert rows == []
    finally:
        await dead.aclose()


# ---------------------------------------------------------------------------
# 注册门禁（P1-2 交接文档：从未注册的任务会静默拒绝，所有行为测试都绿）
# ---------------------------------------------------------------------------


def test_the_flush_task_is_registered_with_celery() -> None:
    """任务名在 Celery 注册表里（worker 起得来就能执行它）。

    P1-2 交接文档记过：``autodiscover_tasks`` 找 ``app/tasks/tasks.py``（不存在）
    → 注册表为空 → worker 静默拒绝一切任务、无任何报错。这条直接查注册表。
    """
    from app.tasks.celery_app import app as celery_app

    assert "app.tasks.ai_gateway_tasks.flush_channel_usage" in celery_app.tasks


def test_the_task_module_is_in_conf_imports() -> None:
    """任务模块在 ``app.conf.imports`` 里（否则 worker 启动时根本不 import 它）。

    导入模块才会执行 ``@app.task`` 装饰器、才会注册。不在 imports 里 = 注册表为空。
    """
    from app.tasks.celery_app import app as celery_app

    assert "app.tasks.ai_gateway_tasks" in celery_app.conf.imports


def test_the_task_routes_to_a_queue_the_worker_consumes() -> None:
    """任务路由到 worker **真的消费**的队列，而不是一个没人听的死队列。

    entrypoint.sh 的 worker 只消费 ``default,mail,import,index,maintenance``。若把
    任务路由到别的队列（比如自创的 ``ai``），它会被投进一个没有消费者的队列 ——
    任务永远 pending，beat 日志显示已调度，worker 日志显示已启动，而它从不执行。
    这比「未注册」更隐蔽。
    """
    from app.tasks.celery_app import app as celery_app

    consumed = {"default", "mail", "import", "index", "maintenance"}
    route = celery_app.conf.task_routes.get("app.tasks.ai_gateway_tasks.*")
    assert route is not None, "flush 任务没有队列路由，会落到 default（虽可用但未显式声明）"
    assert route["queue"] in consumed


def test_beat_schedules_the_flush_hourly() -> None:
    """beat 里有每小时落库的条目（C1「每小时落库」）。

    没有这条，任务注册得再好也永不触发 —— 而 beat 调度为空同样不报错（P1-2 记过
    ``app.tasks.beat`` 不在 imports 里 → 空调度）。

    这里显式 ``import app.tasks.beat``：``beat_schedule`` 是在那个模块被 import 时
    才赋值到 ``app.conf`` 的（模块级副作用），而生产环境由 beat 进程按 ``conf.imports``
    去 import 它。测试若不 import，就等于没有模拟 beat 进程的加载动作，读到的是空
    调度。与 :func:`test_beat_module_is_in_conf_imports` 配对：那条证明「beat 模块在
    imports 里（会被加载）」，这条证明「加载后调度里确有本任务」，两者合起来才是完整
    的注册链。
    """
    import app.tasks.beat  # noqa: F401 - 导入即为触发 beat_schedule 的赋值副作用
    from app.tasks.celery_app import app as celery_app

    names = {entry["task"] for entry in celery_app.conf.beat_schedule.values()}
    assert "app.tasks.ai_gateway_tasks.flush_channel_usage" in names

    entry = next(
        e for e in celery_app.conf.beat_schedule.values()
        if e["task"] == "app.tasks.ai_gateway_tasks.flush_channel_usage"
    )
    # 每小时整点。crontab(minute=0) 把 minute 存成整数 0、hour 存成 "*"（即每小时）。
    # 这两个值是实测 crontab 的内部表示得到的，不是猜的。读内部字段是因为 crontab
    # 没有公开的「每小时吗」判定 API。
    schedule = entry["schedule"]
    assert schedule._orig_minute == 0
    assert schedule._orig_hour == "*"
    # 且路由到 worker 真的消费的队列。
    assert entry["options"]["queue"] == "maintenance"


def test_beat_module_is_in_conf_imports() -> None:
    """``app.tasks.beat`` 在 imports 里（否则 beat_schedule 赋值为空，调度全丢）。"""
    from app.tasks.celery_app import app as celery_app

    assert "app.tasks.beat" in celery_app.conf.imports
