"""Celery task: flush gateway usage counters into channel_usage hourly (C1).

分工（C1 的字面要求）
------------------
C1 说 ``channel_usage`` 是「按天 × 通道 × model 聚合，**由 Celery 每小时落库**」。
所以网关**不直接写这张表**：它把计数累加进 Redis（:mod:`app.services.ai_gateway.metrics`），
本任务定时把 Redis 的当天累计**快照**进表。这样做的三个理由（热路径不碰库、写放大
变成一次、失败互不传染）写在 metrics 的模块 docstring 里，此处不重复。

快照，不是增量
------------
本任务用 ``ON CONFLICT ... DO UPDATE`` 把 DB 当天那一行**覆盖**成 Redis 里的当天累计，
而不是 ``+= 增量``。原因见 metrics docstring：``avg_latency_ms`` 与 ``p95_first_token_ms``
是**不可加**的聚合量 —— 「9-10 点的平均」加「10-11 点的平均」得不到「9-11 点的平均」，
P95 更是如此（直方图删掉就无法重算全天分位）。所以当天累计必须一直留在 Redis，
每小时读全量、重算全量、覆盖 DB。当天最后一次快照就是完整的一天。

对**可加**的计数列（requests_*、tokens_*）来说，快照覆盖与增量累加结果相同；但对
不可加列只有快照是对的。统一用快照，避免两套语义并存。

键的清理（J8：键不设 TTL，靠本任务回收）
------------------------------------
当天的键落库后**保留**（同日每小时都要重新快照它）；**往日**的键在跨天后第一次落库
时清理。于是 Redis 里最多同时存在两天的键，有界，不会无限累积吃掉 J10 给 Redis 的
0.5G 预算。清理前一定先快照，绝不丢账。

Redis 故障时（A12 精神延伸到落库侧）
--------------------------------
读不到计数（Redis 挂了）就如实返回 ``flushed=0``、不写库、不抛。观测层的故障不该
连累账本，更不该让 Celery 反复重试一个注定失败的任务。这与 metrics 里「读计数失败
要抛」是配对的两半：底层如实抛，任务层接住并降级。

注册的纪律（P1-2 交接文档的血泪教训）
--------------------------------
任务光定义出来没用，必须：① 模块名进 ``celery_app.py`` 的 ``app.conf.imports``
（否则 worker 启动不 import 它、``@app.task`` 装饰器不执行、注册表为空、静默拒绝）；
② 路由到一个 worker **真的消费**的队列（entrypoint 只消费 default/mail/import/index/
maintenance，路由到别的队列会 pending 到天荒地老且无报错）；③ beat 里有每小时条目
（否则注册得再好也永不触发）。这三条由 tests/test_ai_gateway_usage_task.py 的注册
门禁逐一钉住。
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_channel import ChannelUsage
from app.services.ai_gateway.metrics import (
    RedisUsageSink,
    UsageCounters,
    p95_from_histogram,
    parse_usage_key,
    usage_glob,
)
from app.services.channel_balance import check_channel_balances
from app.tasks.celery_app import app, run_async, task_session

__all__ = [
    "check_channel_balances_task",
    "flush_channel_usage",
    "flush_channel_usage_async",
    "probe_channels_task",
]

logger = logging.getLogger("kbsite.tasks.ai_gateway")


async def flush_channel_usage_async(
    *,
    session: AsyncSession | None = None,
    redis_client: Any,
    day: date,
) -> dict[str, Any]:
    """Snapshot every usage key into the table and prune keys from earlier days.

    Args:
        session: 会话；``None`` 时经 :func:`task_session` 开一个 worker 会话（生产
            路径）。测试传入 fixture 会话，以便观察它在同一事务里写的行。
        redis_client: 异步 Redis 客户端。
        day: 「今天」。早于它的键落库后清理，等于它的键保留（供同日后续快照）。

    Returns:
        dict[str, Any]: ``{"flushed": int}`` —— 成功快照落库的 (day, channel, model)
        组数。Redis 不可用时为 0。
    """
    sink = RedisUsageSink(client=redis_client, clock=lambda: day)
    flushed = 0

    async with task_session(session) as db:
        try:
            # 扫全部用量键（不只当天）：当天的要快照，往日的要快照后清理。用宽 glob
            # 一次扫完，避免「只扫当天」漏掉需要清理的往日键。
            async for key in redis_client.scan_iter(match=usage_glob(), count=500):
                parsed = parse_usage_key(key)
                if parsed is None:
                    # 扫到形状不对的键（例如别的子空间）：跳过，不让一个坏键毁掉整轮。
                    continue
                key_day, channel_id, model = parsed

                counters = await sink.read_counters(key_day, channel_id, model)
                await _upsert_snapshot(
                    db,
                    day=key_day,
                    channel_id=channel_id,
                    model=model,
                    counters=counters,
                )
                flushed += 1

                if key_day < day:
                    # 往日：快照已进库，可以回收键了（J8 的有界性靠这一步）。
                    await sink.clear_counters(key_day, channel_id, model)
            await db.commit()
        except RedisError as exc:
            # Redis 挂了：如实报告 0，不写库、不抛（见模块 docstring）。回滚半截事务，
            # 避免把已 upsert 的几行留在一个不一致的状态里。
            await db.rollback()
            logger.warning(
                "channel_usage 落库跳过：Redis 不可用（%s）", exc.__class__.__name__
            )
            return {"flushed": 0}

    logger.info("channel_usage 落库完成：%d 组快照", flushed)
    return {"flushed": flushed}


async def _upsert_snapshot(
    db: AsyncSession,
    *,
    day: date,
    channel_id: Any,
    model: str,
    counters: UsageCounters,
) -> None:
    """Upsert one day's counter snapshot into ``channel_usage`` (overwrite, not add).

    Args:
        db: 会话。
        day: 自然日。
        channel_id: 通道 id。
        model: 模型名。
        counters: 从 Redis 读回的当天累计。

    Notes:
        ``ON CONFLICT (date, channel_id, model) DO UPDATE`` 的冲突目标就是迁移 0010
        建的唯一约束 ``uq_channel_usage_date_channel_model``。覆盖式 SET（不是
        ``col = col + excluded.col``）是快照语义的关键：见模块 docstring。
    """
    p95 = p95_from_histogram(counters.histogram or {})
    avg_latency = (
        counters.total_ms_sum // counters.total_ms_count
        if counters.total_ms_count > 0
        else None
    )

    values: dict[str, Any] = {
        "date": day,
        "channel_id": channel_id,
        "model": model,
        "requests_ok": counters.requests_ok,
        "requests_429": counters.requests_429,
        "requests_fail": counters.requests_fail,
        "requests_queued": counters.requests_queued,
        "tokens_in": counters.tokens_in,
        "tokens_out": counters.tokens_out,
        "p95_first_token_ms": p95,
        "avg_latency_ms": avg_latency,
    }
    stmt = pg_insert(ChannelUsage).values(**values)
    # 覆盖式更新：每一列都取本次快照的值（excluded.*），不做累加。updated_at 用
    # now() 让 I16/排查能看出「统计任务最近一次在跑」的时刻。
    stmt = stmt.on_conflict_do_update(
        index_elements=["date", "channel_id", "model"],
        set_={
            "requests_ok": stmt.excluded.requests_ok,
            "requests_429": stmt.excluded.requests_429,
            "requests_fail": stmt.excluded.requests_fail,
            "requests_queued": stmt.excluded.requests_queued,
            "tokens_in": stmt.excluded.tokens_in,
            "tokens_out": stmt.excluded.tokens_out,
            "p95_first_token_ms": stmt.excluded.p95_first_token_ms,
            "avg_latency_ms": stmt.excluded.avg_latency_ms,
            "updated_at": func.now(),
        },
    )
    await db.execute(stmt)


async def _flush_today_async(session: AsyncSession | None = None) -> dict[str, Any]:
    """Worker path: resolve today, get the Redis client, open a session, then flush.

    Args:
        session: 会话；生产传 ``None``（由 ``task_session`` 开 worker 会话）。

    Returns:
        dict[str, Any]: 落库结果。
    """
    from app.core.cache import get_cache

    client = get_cache().client
    if client is None:
        # 缓存被显式关闭（只在测试里发生）。没有 Redis 就没有计数可落，如实返回 0。
        logger.warning("channel_usage 落库跳过：Redis 客户端不可用")
        return {"flushed": 0}
    return await flush_channel_usage_async(
        session=session, redis_client=client, day=date.today()
    )


@app.task(name="app.tasks.ai_gateway_tasks.flush_channel_usage")
def flush_channel_usage() -> dict[str, Any]:
    """Celery entry point: flush gateway usage counters hourly (C1).

    beat 每小时调度它（见 :mod:`app.tasks.beat`）。同步壳，内部 ``run_async`` 跑异步
    实现 —— 与既有 maintenance 任务同一形状。

    Returns:
        dict[str, Any]: ``{"flushed": int}``。
    """
    return run_async(_flush_today_async())


async def _check_balances_async() -> dict[str, Any]:
    from app.core.config import get_settings
    from app.core.security import derive_fernet_key

    async with task_session() as session:
        return await check_channel_balances(
            session, derive_fernet_key(get_settings().secret_key)
        )


@app.task(name="app.tasks.ai_gateway_tasks.check_channel_balances")
def check_channel_balances_task() -> dict[str, Any]:
    """Celery entry point: paid-channel balance watchdog (every 5 minutes).

    beat 每 5 分钟调度它（见 :mod:`app.tasks.beat`）。余额 <= 下限自动停用、
    恢复后自动恢复，均记审计。查询失败不改任何状态。

    Returns:
        dict[str, Any]: ``{"checked": int, "suspended": int, "resumed": int}``。
    """
    return run_async(_check_balances_async())


async def _probe_channels_async(session: AsyncSession | None = None) -> dict[str, Any]:
    """Worker path: probe gateway channels, self-build pool, solve pool, MinerU.

    四套体系都探：``model_channels`` 的启用行＋自建库主通道/模型池＋陪写模型池
    ＋MinerU 令牌（v2.0.6 需求⑧⑩）。结果写 Redis 缓存供管理端展示；探测证明
    恢复健康的池条目/令牌由探测函数**立即解除冷却**（恢复健康状态），但不改
    通道启停——自动停用有余额看门狗与熔断器各管各的。

    Args:
        session: 会话；生产传 None（task_session 开 worker 会话），测试传夹具会话。

    Returns:
        dict[str, Any]: 各侧 ``*_checked``/``*_ok`` 计数汇总。单侧失败只记
        日志，不连累另一侧。
    """
    from app.core.config import get_settings
    from app.core.security import derive_fernet_key
    from app.services.channel_probe import (
        probe_mineru_tokens,
        probe_model_channels,
        probe_selfbuild,
        probe_solve_pool,
    )

    summary: dict[str, Any] = {
        "channels_checked": 0,
        "channels_ok": 0,
        "selfbuild_checked": 0,
        "selfbuild_ok": 0,
        "solve_checked": 0,
        "solve_ok": 0,
        "mineru_checked": 0,
        "mineru_ok": 0,
    }
    async with task_session(session) as owned:
        try:
            channels = await probe_model_channels(
                owned, derive_fernet_key(get_settings().secret_key)
            )
            summary["channels_checked"] = channels["checked"]
            summary["channels_ok"] = channels["ok"]
        except Exception:
            logger.warning("channel connectivity sweep failed", exc_info=True)
        try:
            sb = await probe_selfbuild(owned)
            items = sb["items"]
            summary["selfbuild_checked"] = len(items)
            summary["selfbuild_ok"] = sum(1 for item in items if item["ok"])
        except Exception:
            logger.warning("selfbuild connectivity sweep failed", exc_info=True)
        try:
            sp = await probe_solve_pool(owned)
            items = sp["items"]
            summary["solve_checked"] = len(items)
            summary["solve_ok"] = sum(1 for item in items if item["ok"])
        except Exception:
            logger.warning("solve pool connectivity sweep failed", exc_info=True)
        try:
            mt = await probe_mineru_tokens(owned)
            items = mt["items"]
            summary["mineru_checked"] = len(items)
            summary["mineru_ok"] = sum(1 for item in items if item["ok"])
        except Exception:
            logger.warning("mineru token connectivity sweep failed", exc_info=True)
    return summary


@app.task(name="app.tasks.ai_gateway_tasks.probe_channels")
def probe_channels_task() -> dict[str, Any]:
    """Celery entry point: connectivity sweep (every 5 minutes, v2.0.5).

    beat 每 5 分钟调度它（见 :mod:`app.tasks.beat`）。站主要求「网站可以自动
    检测模型通道连通性」：上游大面积失败（如监控台当日成功率 5%）时，管理端
    列表五分钟内就能看到红牌，而不是等用户报障。只观测不处置、失败不抛。

    Returns:
        dict[str, Any]: 两侧巡检的计数汇总。
    """
    return run_async(_probe_channels_async())
