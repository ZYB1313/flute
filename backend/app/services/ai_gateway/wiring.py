"""A13 的装配层：把 Settings 的阈值接到网关上，并把数据库里的通道解密成快照。

为什么需要单独一层装配
--------------------
:mod:`app.services.ai_gateway.gateway` 里的每个阈值都是**构造参数**（``max_retries``、
``concurrency_budget``、``breaker_factory``、``policy_factory`` …），默认值是模块常量。
那样设计是为了让编排层能被单独测（不碰数据库、不碰配置）；但代价是：如果没人把
Settings 的值传进去，那些常量就是唯一生效的值，运营改环境变量**毫无作用**，而所有
测试照样全绿 —— 这正是本项目反复踩过的坑（P1-2 交接文档第 3 节：「路由从未挂载」、
「Celery 任务从未注册」都逃过了几百项测试）。

本模块就是那根线：``Settings → AIGateway``。它做的事只有三件，每件都是接线而非机制：

1. :func:`build_channel_loader` —— 查 ``model_channels``、用项目自己的 Fernet 机制
   解密 Key、跳过不可用的行。
2. :func:`build_upstream_factory` —— 用**通道自己的** base_url 与按模式选定的超时
   策略造 :class:`UpstreamClient`。
3. :func:`build_gateway` —— 从 :func:`get_settings` 读出全部阈值，组装出进程级网关。

会话为什么是工厂而不是一个会话
--------------------------
网关实例是**进程级共享**的（单 worker）：熔断器与准入闸的状态必须跨请求累积，每
请求新建的话「连续 3 次失败」永远凑不满。而 FastAPI 的 ``DbSession`` 是请求作用域
的，活不过一个请求。所以 loader 不能绑一个会话，只能拿一个**会话工厂**，每次装载
自己开一个短会话用完即关。

解密失败的通道为什么跳过而不是抛
------------------------------
``derive_fernet_key`` 是确定性的，所以轮换 ``SECRET_KEY`` 会让所有已存密文一次性
失效（``core/security.py`` 的 docstring 明说这是「一次重新加密事件」）。此时正确
行为是「那几条通道不可用」，而不是「AI 整体瘫痪」—— 后者会把一次密钥轮换放大成
全站故障，而运营看到的只是「AI 一直在排队」。跳过的同时记 ERROR 日志，让运营知道
要去 I16 重新填 Key。这与既有 :mod:`app.services.afdian_service` 处理激活码解密
失败的方式一致。

种子通道（空 Key）为什么必须跳过
------------------------------
A4 的种子两行 ``key_encrypted`` 是空串。P1-1 交接文档第 4 节专门警告过：不跳过的
话，空 Key 请求必失败 → 计入 ``fail_count`` → 连续 3 次熔断（A3）→ **网关把自己
两条通道全关掉**。而这是部署完、运营还没填 Key 时的默认状态，等于第一次跑就自杀。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

from cryptography.fernet import InvalidToken
from redis.asyncio import Redis as AsyncRedis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.security import decrypt_secret, derive_fernet_key
from app.models.ai_channel import ModelChannel
from app.services.ai_gateway.admission import AdmissionGate
from app.services.ai_gateway.breaker import CircuitBreaker
from app.services.ai_gateway.gateway import (
    ChannelLoader,
    ChannelSnapshot,
    UpstreamFactory,
)
from app.services.ai_gateway.routing import RoutingMode
from app.services.ai_gateway.stream import TimeoutPolicy, UpstreamClient

__all__ = [
    "ZHIPU_BASE_URL",
    "SessionFactory",
    "build_channel_loader",
    "build_gateway",
    "build_upstream_factory",
    "policy_from_settings",
]

logger = logging.getLogger("kbsite.ai.gateway")

#: 智谱开放平台的官方 API 根地址（公开文档值，非密钥）。zhipu 通道地址为空时
#: 的兜底来源；与迁移 0036 补进库里的值保持一致。
ZHIPU_BASE_URL = "https://open.bigmodel.cn/api/paas/v4"

#: 会话工厂的类型。``async_sessionmaker`` 实例满足它：调用返回 ``AsyncSession``，
#: 而后者本身是异步上下文管理器，用完 ``async with`` 自动关。
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


async def _reserved_ids(session: AsyncSession) -> set[str]:
    """v4.9.0：被 PBL 独占的通道 id（读失败时当作没有独占，绝不拖垮装载）。"""
    from app.models.site_config import SiteConfig
    from app.services.pbl.settings import clean_pool

    try:
        rows = (
            await session.execute(
                select(SiteConfig).where(SiteConfig.key.in_(("pbl_model_pool", "pbl_ai_channel_id")))
            )
        ).scalars().all()
    except Exception:  # noqa: BLE001 - 配置表读不出来不能让全站 AI 不可用
        logger.warning("读取 PBL 专属通道池失败，按无独占处理", exc_info=True)
        return set()
    values = {row.key: row.value for row in rows}
    return set(clean_pool(values.get("pbl_model_pool"), values.get("pbl_ai_channel_id", "")))


def build_channel_loader(session_factory: SessionFactory) -> ChannelLoader:
    """造一个「查库 + 解密 Key + 过滤」的通道装载器。

    Args:
        session_factory: 会话工厂，见模块 docstring 里「为什么是工厂」。

    Returns:
        ChannelLoader: 传给 :class:`AIGateway` 的 loader。
    """

    async def _load() -> list[ChannelSnapshot]:
        """装载当前可用的通道快照。

        Returns:
            list[ChannelSnapshot]: 可用通道 + 明文 Key。不可用的行被跳过（原因记日志）。
        """
        fernet_key = derive_fernet_key(get_settings().secret_key)
        async with session_factory() as session:
            rows = (
                await session.execute(
                    # 只取 enabled 的：停用的通道连 Key 都不必解密（少一次 Fernet
                    # 运算，也少一个「停用了却仍被考虑」的疑点）。I16 的启停开关
                    # 因此在装载层就生效，不必等路由层再过滤一次。
                    select(ModelChannel).where(ModelChannel.enabled.is_(True))
                )
            ).scalars().all()
            reserved = await _reserved_ids(session)

        snapshots: list[ChannelSnapshot] = []
        for channel in rows:
            ciphertext = (channel.key_encrypted or "").strip()
            if not ciphertext:
                # A4 的种子行就是这个状态。跳过理由见模块 docstring：拿空 Key 请求
                # 必失败，而失败会熔断一条本来健康的通道。
                logger.warning("通道 %s 尚未配置 Key，已跳过", channel.name)
                continue
            if not (channel.base_url or "").strip():
                # 没有地址无从请求。httpx 会拿空 base_url 拼出相对地址并抛错，
                # 同样计入 fail_count、同样熔断自己。
                #
                # 例外（v1.2.4 费曼 503 根治）：zhipu 的官方地址是公开常量，
                # 空地址多半是 0010 种子遗留（后台没有补地址的入口，运营填了
                # Key 也永远被跳过 → 单通道扛全量 → 一冷却就 503）。按官方
                # 地址兜底装载；迁移 0036 已把存量补齐，这里防其它写入路径。
                if channel.provider == "zhipu":
                    channel.base_url = ZHIPU_BASE_URL
                    logger.warning(
                        "通道 %s 接口地址为空，已按智谱官方地址兜底（请到后台核实）",
                        channel.name,
                    )
                else:
                    logger.warning("通道 %s 尚未配置接口地址，已跳过", channel.name)
                    continue
            try:
                plaintext = decrypt_secret(ciphertext, fernet_key)
            except (InvalidToken, ValueError) as exc:
                # SECRET_KEY 轮换过、或密文被改坏。只让这一条不可用，不连累其它
                # 通道 —— 否则一次密钥轮换会放大成全站 AI 故障。
                logger.error(
                    "通道 %s 的 Key 解密失败（%s）—— SECRET_KEY 轮换后需要到后台重新填 Key，已跳过",
                    channel.name,
                    exc.__class__.__name__,
                )
                continue
            snapshots.append(
                ChannelSnapshot(
                    channel=channel,
                    api_key=plaintext,
                    reserved_for="pbl" if str(channel.id) in reserved else None,
                )
            )
        return snapshots

    return _load


def build_upstream_factory() -> UpstreamFactory:
    """造生产用的上游客户端工厂。

    测试注入假工厂，生产走这个。它存在的理由是让「policy 有没有真的传到 httpx」
    这件事有一条真实代码路径可查：A2 的三层超时（尤其费曼的 90s）只有在 policy
    被透传进 :class:`UpstreamClient` 时才生效，而测试因为注入假工厂，全都看不见
    这条线断没断。

    base_url **不在这里传**：:class:`UpstreamClient` 是在每次请求时从通道行读
    ``base_url`` 的（见 :func:`app.services.ai_gateway.stream.UpstreamClient.stream`）。
    那更好 —— A13 说「加供应商只是加一行」，若 base_url 在构造客户端时定死，一行
    通道就只能有一个地址，多 Key/多地址的通道行就没法共用了。

    Returns:
        UpstreamFactory: ``(channel, policy) -> UpstreamClient``。
    """

    def _factory(channel: ModelChannel, policy: TimeoutPolicy) -> UpstreamClient:
        """按策略造一个上游客户端（地址在请求时取自通道）。

        Args:
            channel: 通道。此处不用它的字段，签名要它是因为工厂契约如此，且调用方
                可能想按通道做别的分流。
            policy: 按模式选定的三层超时。

        Returns:
            UpstreamClient: 可发流式请求的客户端。
        """
        _ = channel
        return UpstreamClient(policy=policy)

    return _factory


def policy_from_settings(
    settings: Settings | None = None,
) -> Callable[[RoutingMode], TimeoutPolicy]:
    """造一个「按模式选超时策略」的函数，取值全部来自 Settings（A2 + A13）。

    与 :func:`app.services.ai_gateway.gateway._policy_for_mode` 的区别就是数据来源：
    那个用模块常量（A2 的字面数字，作默认值），这个用 config（可线上调整）。两者
    的默认值一致，由 ``tests/test_ai_gateway_settings.py`` 双向钉住。

    Args:
        settings: 配置，默认取进程单例。

    Returns:
        Callable[[RoutingMode], TimeoutPolicy]: 传给 :class:`AIGateway` 的策略工厂。
    """
    cfg = settings or get_settings()
    standard = TimeoutPolicy(
        connect=cfg.ai_connect_timeout_seconds,
        first_byte=cfg.ai_first_byte_timeout_seconds,
        total=cfg.ai_total_timeout_seconds,
    )
    feynman = TimeoutPolicy(
        connect=cfg.ai_connect_timeout_seconds,
        first_byte=cfg.ai_first_byte_timeout_seconds,
        total=cfg.ai_feynman_timeout_seconds,
    )

    def _policy(mode: RoutingMode) -> TimeoutPolicy:
        """按模式取策略。

        Args:
            mode: 路由模式。

        Returns:
            TimeoutPolicy: 该模式该用的三层超时。
        """
        # A2 只点名费曼可放宽到 90s。命题（QUIZ）虽然也优先长上下文模型，但输出是
        # 结构化 4 题（E2），不长，用标准值。
        return feynman if mode is RoutingMode.FEYNMAN else standard

    return _policy


def _breaker_factory_from_settings(cfg: Settings) -> Callable[[], CircuitBreaker]:
    """造一个按 config 阈值建熔断器的工厂（A3 + A13）。

    Args:
        cfg: 配置。

    Returns:
        Callable[[], CircuitBreaker]: 传给 :class:`AIGateway` 的熔断器工厂。
    """

    def _factory() -> CircuitBreaker:
        """建一个熔断器。

        Returns:
            CircuitBreaker: 阈值取自 config 的实例。
        """
        return CircuitBreaker(
            cooldown_seconds=cfg.ai_breaker_cooldown_seconds,
            max_cooldown_seconds=cfg.ai_breaker_max_cooldown_seconds,
            probe_lease_seconds=cfg.ai_breaker_probe_lease_seconds,
            jitter_ratio=cfg.ai_breaker_jitter_ratio,
            failure_threshold=cfg.ai_breaker_failure_threshold,
            rate_window_seconds=cfg.ai_breaker_rate_window_seconds,
            failure_rate_threshold=cfg.ai_breaker_failure_rate,
            min_rate_samples=cfg.ai_breaker_min_rate_samples,
        )

    return _factory


def build_gateway(
    *,
    session_factory: SessionFactory,
    gate_client: AsyncRedis,
    upstream_factory: UpstreamFactory | None = None,
    metrics_sink: Any = None,
    settings: Settings | None = None,
    policy_factory: Callable[[RoutingMode], TimeoutPolicy] | None = None,
) -> Any:
    """从 Settings 组装出进程级网关（A13 的那根线）。

    这是本阶段唯一「把配置真正接上去」的地方。调用一次、把结果存成进程单例即可；
    重复调用会得到互相独立的熔断器状态，那会让「连续 3 次失败」凑不满。

    Args:
        session_factory: 会话工厂，供 loader 查通道。
        gate_client: Redis 客户端，供 A6 准入闸。
        upstream_factory: 上游客户端工厂；``None`` 用 :func:`build_upstream_factory`
            的生产实现（测试注入假的）。
        metrics_sink: 埋点钩子（C7）；``None`` 表示不落库。
        settings: 配置；``None`` 取进程单例。
        policy_factory: v4.0.1 超时策略覆盖；``None`` 用 :func:`policy_from_settings`。
            只给后台长任务用（AI 课程工作室写整节课要几分钟），在线问答不传。

    Returns:
        Any: 组装好的 :class:`AIGateway`。返回类型写成 ``Any`` 只是为了不在这里
        重复一遍完整的类型参数；调用方按 :class:`AIGateway` 用即可。
    """
    # 延迟 import：gateway 模块的类型别名已在上面 import，但 AIGateway 本身在这里
    # 才需要，避免装配层与被装配层在模块加载期互相牵制。
    from app.services.ai_gateway.gateway import AIGateway

    cfg = settings or get_settings()
    return AIGateway(
        loader=build_channel_loader(session_factory),
        upstream_factory=upstream_factory or build_upstream_factory(),
        gate=AdmissionGate(client=gate_client),
        metrics_sink=metrics_sink,
        concurrency_budget=cfg.ai_gateway_concurrency_budget,
        queue_wait_seconds=cfg.ai_queue_wait_seconds,
        queue_poll_seconds=cfg.ai_queue_poll_seconds,
        max_retries=cfg.ai_max_retries,
        breaker_factory=_breaker_factory_from_settings(cfg),
        policy_factory=policy_factory or policy_from_settings(cfg),
    )
