"""埋点：把网关的运行时计数记进 Redis，供 Celery 每小时落 channel_usage（C1 / C7 / J9）。

分工（C1 的字面要求）
------------------
C1 说 ``channel_usage`` 是「按天 × 通道 × model 聚合，**由 Celery 每小时落库**」。
所以网关**不直接写数据库**：它把计数累加进 Redis，Celery 定时把增量搬到表里。

这样分工的三个理由：

1. **热路径不碰数据库。** 每次 AI 请求都要记一笔。单 worker + 2GB 内存 + 连接池
   总和不超过 15（J8）的机器上，让流式回答的每一条都去 UPDATE 一行，是在最贵的
   资源上做最频繁的事。
2. **写放大变成一次。** Redis 里累加一千次，Celery 每小时把它们合成一次 upsert。
   ``channel_usage`` 因此是低频更新表，J5 给它设的 fillfactor=80 才真的有用
   （HOT 更新不产生新元组版本，WAL 压力小，而 J5 同时把 max_wal_size 收到
   512MB-1GB）。
3. **失败互不传染。** 数据库卡住时用户仍能拿到回答（计数丢一笔而已）；反过来，
   用量统计写失败也绝不会让一次成功的回答变成 500。

为什么 queued 必须是独立的一项
---------------------------
A7 规定本地预判拦下的记为 queued、**不计入失败率**。如果它和失败混在一个计数里，
J9 的「429 率 > 10%」告警就会被我们自己的限流触发 —— 高峰期排队越多、告警越响，
而那恰恰是系统在正常工作的表现。所以 :class:`RequestOutcome` 把四种结局分开，
落到表里也是四列（``requests_ok / requests_429 / requests_fail / requests_queued``，
C1 明确要求 ``requests_queued`` 独立成列）。

P95 为什么是近似值
---------------
``channel_usage.p95_first_token_ms`` 要算分位数，而分位数需要**保留样本**。按
PROJECT_OVERVIEW §7 的量级（几十到 200 人）一天可能几千条，全存进 Redis 既占内存
（J10 给 Redis 的预算是 0.5G）又违背 J1 的精神。

所以用**固定桶直方图**：9 个对数间隔的桶覆盖 0 到 6.4 秒以上，每条记录只让一个
计数器 +1。内存 O(桶数) 恒定，P95 由累计计数落在哪个桶反推，精度是「桶宽以内」。
这不是偷懒：I18 要展示的是「首字 P95 大概多少」这个量级判断，用它来决定要不要
调 A2 的 6s 阈值 —— 桶宽级别的误差完全够，而精确值需要付 1000 倍的内存。

这一点必须在代码里说清楚，否则将来有人拿它跟真正的 P95 对账会以为算错了。

键为什么没有 TTL，以及有界性怎么保证
--------------------------------
J8 明写「队列与并发计数的 key **不设过期时间**（volatile-lru 下才不会被驱逐）」。
如果被驱逐，Celery 下次来读就是 0，那小时的用量**静默消失** —— 而 I16 的用量表
和 J9 的告警都基于它，运营会以为「昨天没人用 AI」。

落库因此是**快照**语义，不是「搬完即删」的增量语义：``usage_key`` 按天分键，Redis
里累计的是**当天到目前为止**的计数；Celery 每小时读一次当天累计，**覆盖**写进
``channel_usage`` 当天那一行。

为什么必须是快照而不是「读增量→删键」
--------------------------------
``channel_usage`` 存 ``avg_latency_ms`` 与 ``p95_first_token_ms``，这两个是**不可加**
的聚合量：把「9-10 点的平均」与「10-11 点的平均」相加得不到「9-11 点的平均」，P95
更是如此（直方图一旦按小时删掉就无法重算全天分位）。所以当天累计必须**一直留在
Redis 里**，每小时重算一次全量快照覆盖 DB —— 这样当天最后一次快照就是完整的一天。

有界性：当天的键保留（一天最多「通道数 × model 数」个，按 §7 的量级是个位数）；
**往日**的键在跨天后第一次落库时清理（见 :meth:`RedisUsageSink.clear_counters`），
所以 Redis 里最多同时存在两天的键，不会无限累积。
"""

from __future__ import annotations

import enum
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any, Final

from redis.exceptions import DataError, RedisError

from app.models.ai_channel import ModelChannel
from app.services.ai_gateway.admission import _awaited

__all__ = [
    "FIRST_TOKEN_BUCKETS_MS",
    "RedisUsageSink",
    "RequestOutcome",
    "RequestRecord",
    "UsageCounters",
    "bucket_of",
    "p95_from_histogram",
    "parse_usage_key",
    "usage_glob",
    "usage_key",
    "usage_prefix",
]

logger = logging.getLogger("kbsite.ai.gateway")

#: 用量计数键的前缀。与准入闸的 ``kbsite:aigw:`` 同族但不同子空间。
_USAGE_PREFIX: Final[str] = "kbsite:aigw:usage"

#: 首字延迟直方图键的前缀。
_HIST_PREFIX: Final[str] = "kbsite:aigw:fthist"

#: 首字延迟的桶上界（毫秒），共 9 个桶：0-50 / 50-100 / … / 3200-6400 / 6400+。
#:
#: 对数间隔而不是等间隔，因为延迟分布天然长尾：绝大多数请求在 200ms 内出首字，
#: 而 A2 的超时线在 6000ms。等间隔（比如每 100ms 一桶）要么桶数爆炸，要么在长尾
#: 区间粗到没有意义。6400ms 作为最高桶的上界是因为 A2 的首字超时是 6s —— 超过它
#: 的请求已经被切断了，不会有更大的样本。
FIRST_TOKEN_BUCKETS_MS: Final[tuple[int, ...]] = (
    50,
    100,
    200,
    400,
    800,
    1600,
    3200,
    6400,
)


class RequestOutcome(enum.Enum):
    """一次网关请求的结局。

    四种，对应 ``channel_usage`` 的四列（C1）。**必须分开**，理由见模块 docstring：
    queued 混进 fail 会让 J9 的 429 率告警被我们自己的限流触发。

    Attributes:
        OK: 正常答完（记 ``requests_ok``）。
        RATE_LIMITED: 上游返回 429（记 ``requests_429``）。J9 的告警算的就是它。
        FAILED: 其它失败 —— 5xx / 超时 / 连接失败 / 4xx（记 ``requests_fail``）。
        QUEUED: 本地预判拦下、排队到预算用尽仍没排上（记 ``requests_queued``）。
            **不计入失败率**（A7）。
    """

    OK = "ok"
    RATE_LIMITED = "rate_limited"
    FAILED = "failed"
    QUEUED = "queued"


@dataclass(slots=True, frozen=True)
class RequestRecord:
    """一次请求的埋点记录。

    Attributes:
        channel_id: 通道 id。
        model: 模型名。**冗余存一份**：通道换 Key 或改名后，历史用量仍要能按
            model 聚合（C1 的表结构里 model 是独立列，正是为此）。
        outcome: 结局。
        tokens_in: 输入 token（C7：来自响应体 usage，禁止自估）。
        tokens_out: 输出 token，同上。
        first_token_ms: 首字延迟毫秒数；没吐出任何内容就是 ``None``。
        total_ms: 总耗时毫秒数。
    """

    channel_id: uuid.UUID
    model: str
    outcome: RequestOutcome
    tokens_in: int = 0
    tokens_out: int = 0
    first_token_ms: int | None = None
    total_ms: int | None = None


@dataclass(slots=True)
class UsageCounters:
    """从一个 Redis 计数键读回来的一天用量。

    Celery 落库任务的中间形态：读出 → upsert 进 ``channel_usage`` → 删键。

    Attributes:
        requests_ok: 成功数。
        requests_429: 上游 429 数。
        requests_fail: 其它失败数。
        requests_queued: 本地排队数（不计失败率）。
        tokens_in: 输入 token 合计。
        tokens_out: 输出 token 合计。
        first_token_ms_sum: 首字延迟合计，与 count 一起算 avg。
        first_token_ms_count: 参与首字统计的样本数。
        total_ms_sum: 总耗时合计。
        total_ms_count: 参与总耗时统计的样本数。
        histogram: 首字延迟直方图，桶上界 → 计数。
    """

    requests_ok: int = 0
    requests_429: int = 0
    requests_fail: int = 0
    requests_queued: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    first_token_ms_sum: int = 0
    first_token_ms_count: int = 0
    total_ms_sum: int = 0
    total_ms_count: int = 0
    histogram: dict[int, int] | None = None


def bucket_of(milliseconds: int) -> int:
    """把一个延迟值归到直方图的桶上界。

    Args:
        milliseconds: 延迟毫秒数。

    Returns:
        int: 该桶的上界；超过最高桶的归到 ``最高桶 × 2``（即 12800），作为「溢出」
        桶。溢出桶必须存在，否则一个 10 秒的异常样本会被硬塞进 6400 桶，把 P95
        算低 —— 而 P95 正是用来看「有没有异常慢」的，把它算低等于把要报的信号
        抹掉。
    """
    for bound in FIRST_TOKEN_BUCKETS_MS:
        if milliseconds <= bound:
            return bound
    return FIRST_TOKEN_BUCKETS_MS[-1] * 2


def p95_from_histogram(histogram: dict[int, int]) -> int | None:
    """从直方图反推近似 P95（毫秒）。

    Args:
        histogram: 桶上界 → 计数。

    Returns:
        int | None: 近似 P95，取「第 95 百分位样本所落桶的上界」。**样本为空时返回
        ``None``** 而不是 0：``channel_usage.p95_first_token_ms`` 是可空列，0 会被
        I18 显示成「首字 0ms」—— 那是一个假的好消息，比空白更糟。

    Notes:
        精度是「桶宽以内」，见模块 docstring。返回上界而不是桶中点，是因为上界
        是**保守方向**：宁可把 P95 报得略高一点，让运营更早去查，也不要报低了
        掩盖住一条正在变慢的通道。
    """
    if not histogram:
        return None
    total = sum(histogram.values())
    if total <= 0:
        return None
    # 第 95 百分位是第 ceil(0.95 * total) 个样本（1 基）。
    target = -(-95 * total // 100)  # ceil division without float
    running = 0
    for bound in sorted(histogram):
        running += histogram[bound]
        if running >= target:
            return bound
    # 理论上到不了这里（running 最终等于 total >= target）。
    return max(histogram)


def p99_from_histogram(histogram: dict[int, int]) -> int | None:
    """从直方图反推近似 P99（毫秒）。J9 要求 P95 与 P99 两个分位。

    与 :func:`p95_from_histogram` 同一套口径（桶上界、空样本返回 None），
    只把百分位换成 99。单独一个函数而不是给 p95 加参数，是为了让调用点
    读起来就是「取 P99」，也让两个分位可以各自被单测钉住。

    P99 的意义：P95 看的是「大多数人的体验」，P99 看的是「最倒霉的那批」。
    一条通道 P95 正常而 P99 飙高，说明它在间歇性抽风 —— 只看 P95 会漏掉。

    Args:
        histogram: 桶上界 → 计数。

    Returns:
        int | None: 近似 P99；样本为空时返回 ``None`` 而不是 0（同 P95 的理由：
        0 会被显示成「首字 0ms」，是个假的好消息）。
    """
    if not histogram:
        return None
    total = sum(histogram.values())
    if total <= 0:
        return None
    target = -(-99 * total // 100)  # ceil(0.99 * total)
    running = 0
    for bound in sorted(histogram):
        running += histogram[bound]
        if running >= target:
            return bound
    return max(histogram)


def usage_key(day: date, channel_id: uuid.UUID, model: str) -> str:
    """一天的用量计数键。

    Args:
        day: 自然日。
        channel_id: 通道 id。
        model: 模型名。

    Returns:
        str: Redis 键。**不设 TTL**，见模块 docstring（J8）。
    """
    return f"{_USAGE_PREFIX}:{day.isoformat()}:{channel_id}:{model}"


def usage_prefix(day: date) -> str:
    """某一天的用量键前缀，供落库任务用 ``SCAN match=`` 只扫当天。

    与 :func:`usage_key` 共用同一个 ``_USAGE_PREFIX`` 常量，所以格式只有一处定义。
    落库任务只关心「今天」的计数（每小时把当天增量搬进表），用带日期的前缀扫描
    可以避免扫到历史残留键，也让 ``match`` 模式更窄、SCAN 更快。

    Args:
        day: 自然日。

    Returns:
        str: ``kbsite:aigw:usage:<day>:*`` 形式的 glob 前缀（含结尾星号）。
    """
    return f"{_USAGE_PREFIX}:{day.isoformat()}:*"


def usage_glob() -> str:
    """匹配**所有**天的用量键的 glob，供落库任务发现待清理的往日键。

    快照语义下当天键要保留（供同日多次快照），只有往日的键在落库后清理。要找到往日
    键就得扫全部用量键再按日期筛，所以需要一个不带日期的宽 glob。与 :func:`usage_key`
    共用 ``_USAGE_PREFIX``，格式仍是单一来源。

    Returns:
        str: ``kbsite:aigw:usage:*`` 形式的 glob。
    """
    return f"{_USAGE_PREFIX}:*"


def parse_usage_key(key: str) -> tuple[date, uuid.UUID, str] | None:
    """把 :func:`usage_key` 写出的键还原成 ``(day, channel_id, model)``。

    落库任务靠扫描 Redis 键发现「哪些 (天,通道,模型) 有待落库的计数」。**解析与生成
    放在一起、并有一条往返测试钉住**，是为了避免格式在两处各写一遍：改一处忘另一处
    会让落库任务静默漏掉某些键（键还在、计数还在，就是没人去读它），而这种漏账不会
    报错，只会让 I16 的用量表少一天。

    Args:
        key: 一个 Redis 键。

    Returns:
        tuple[date, uuid.UUID, str] | None: ``(day, channel_id, model)``；不是本前缀
        的键、或形状对不上（day/uuid 解析失败）时返回 ``None``，让调用方跳过它。

    Notes:
        model 取**剩余全部**，允许含冒号：day 是 ISO（只有连字符）、channel_id 是
        UUID（只有连字符），两者都不含冒号，所以「前缀 + day + uuid + 冒号」之后的
        整段都是 model。这样将来接入 model 名里带冒号的供应商（``vendor:tier:model``）
        也不会把 model 截断。
    """
    prefix = f"{_USAGE_PREFIX}:"
    if not key.startswith(prefix):
        return None
    remainder = key[len(prefix) :]
    # maxsplit=2：day、channel_id 各一段，剩下的整段是 model（可含冒号）。
    parts = remainder.split(":", 2)
    if len(parts) != 3:
        return None
    day_text, channel_text, model = parts
    try:
        day = date.fromisoformat(day_text)
        channel_id = uuid.UUID(channel_text)
    except ValueError:
        # day 不是合法 ISO 日期，或 channel_id 不是合法 UUID —— 不是我们写的键，
        # 或已被写坏。跳过，别让整个落库任务因为一个坏键而失败。
        return None
    if not model:
        return None
    return day, channel_id, model


def histogram_key(day: date, channel_id: uuid.UUID, model: str) -> str:
    """一天的首字延迟直方图键。

    Args:
        day: 自然日。
        channel_id: 通道 id。
        model: 模型名。

    Returns:
        str: Redis 键。
    """
    return f"{_HIST_PREFIX}:{day.isoformat()}:{channel_id}:{model}"


class RedisUsageSink:
    """把埋点记录累加进 Redis（C7 的埋点钩子的生产实现）。

    签名与 :data:`app.services.ai_gateway.gateway.MetricsSink` 兼容：网关在每次
    请求终结时调一次 ``__call__``。
    """

    def __init__(self, *, client: Any, clock: Callable[[], date] | None = None) -> None:
        """建 sink。

        Args:
            client: Redis 客户端（异步）。
            clock: 取当前自然日的函数，默认用系统日期。可注入是为了让「跨天」这个
                边界可测 —— 23:59 的请求必须记进当天而不是次日。
        """
        self._client = client
        self._clock = clock or date.today

    async def __call__(self, record: RequestRecord) -> None:
        """累加一条记录。

        **失败绝不向上抛**：埋点是观测，不是业务。Redis 挂了的话用户仍应拿到回答
        （A12 的降级精神延伸到观测层）；把统计失败变成 500 会让「Redis 故障」
        放大成「AI 不可用」，而前者本该只影响后台数字。

        J7 内存降级时**整条跳过**：可用内存低于 150MB 时，连这里的 hincrby 都要停。
        一次请求要写 6~10 个字段，在内存告急时这正是压垮机器的最后一根稻草。
        统计缺一段是可接受的（后台数字少几分钟），OOM 把整站打掉不是。

        Args:
            record: 埋点记录。
        """
        # 局部导入避免模块级循环：resource_state 不认识网关，网关认识它。
        from app.services.resource_state import current_state

        state = current_state()
        if state is not None and state.memory.degrade:
            return

        day = self._clock()
        key = usage_key(day, record.channel_id, record.model)
        hist_key = histogram_key(day, record.channel_id, record.model)
        try:
            field = _outcome_field(record.outcome)
            await _awaited(self._client.hincrby(key, field, 1))
            if record.tokens_in or record.tokens_out:
                await _awaited(self._client.hincrby(key, "tokens_in", record.tokens_in))
                await _awaited(self._client.hincrby(key, "tokens_out", record.tokens_out))
            if record.first_token_ms is not None:
                await _awaited(
                    self._client.hincrby(key, "ft_sum", record.first_token_ms)
                )
                await _awaited(self._client.hincrby(key, "ft_count", 1))
                await _awaited(
                    self._client.hincrby(
                        hist_key, str(bucket_of(record.first_token_ms)), 1
                    )
                )
            if record.total_ms is not None:
                await _awaited(self._client.hincrby(key, "total_sum", record.total_ms))
                await _awaited(self._client.hincrby(key, "total_count", 1))
        except DataError as exc:
            # **程序 bug**，不是 Redis 故障：说明我们传了非法的值（例如把 None 传进
            # hincrby）。DataError 是 RedisError 的子类，所以一句 except RedisError
            # 会把它和连接故障混成同一条 WARNING —— 后果是将来有人改坏某个字段时，
            # 用量数字静默缺失，而日志里只有一堆例行的「Redis 抖动」，没人会想到那是
            # 个类型错误。实测这条就是被变异测试的日志（err=DataError）撞出来的。
            #
            # 记全文是安全的：DataError 的消息描述的是我们传的**值**，不含 DSN 与
            # 密码（那类是连接异常的消息才有的）。
            logger.error(
                "埋点数据非法（这是代码 bug，不是 Redis 故障）outcome=%s err=%s",
                record.outcome.value,
                exc,
            )
        except RedisError as exc:
            # **基础设施故障**：Redis 重启、网络抖动。这类是常态，用 WARNING 而非
            # ERROR —— 否则每次 Redis 重启都触发 J9 的告警，狼来了几次之后真告警就
            # 没人看了。只记类型名：RedisError 的消息可能含 DSN（含密码）。
            logger.warning(
                "埋点写入失败 outcome=%s err=%s", record.outcome.value, exc.__class__.__name__
            )

    async def read_counters(
        self, day: date, channel_id: uuid.UUID, model: str
    ) -> UsageCounters:
        """读回一天的计数（Celery 落库任务用）。

        Args:
            day: 自然日。
            channel_id: 通道 id。
            model: 模型名。

        Returns:
            UsageCounters: 计数；键不存在时是全 0（不是 None —— 调用方要判断
            「有没有内容可落库」，用 ``total_requests == 0`` 比判 None 清楚）。
        """
        key = usage_key(day, channel_id, model)
        hist_key = histogram_key(day, channel_id, model)
        raw = await _awaited(self._client.hgetall(key)) or {}
        hist_raw = await _awaited(self._client.hgetall(hist_key)) or {}
        histogram = {int(field): int(count) for field, count in hist_raw.items()}
        return UsageCounters(
            requests_ok=_int(raw.get("ok")),
            requests_429=_int(raw.get("c429")),
            requests_fail=_int(raw.get("fail")),
            requests_queued=_int(raw.get("queued")),
            tokens_in=_int(raw.get("tokens_in")),
            tokens_out=_int(raw.get("tokens_out")),
            first_token_ms_sum=_int(raw.get("ft_sum")),
            first_token_ms_count=_int(raw.get("ft_count")),
            total_ms_sum=_int(raw.get("total_sum")),
            total_ms_count=_int(raw.get("total_count")),
            histogram=histogram or None,
        )

    async def clear_counters(
        self, day: date, channel_id: uuid.UUID, model: str
    ) -> None:
        """删掉一天的计数键（Celery 成功落库后调用）。

        这就是「键不设 TTL 但仍有界」的另一半：TTL 交给落库任务，而不是交给 Redis
        的过期机制 —— 后者会在还没落库时就把数据丢掉。

        Args:
            day: 自然日。
            channel_id: 通道 id。
            model: 模型名。
        """
        await _awaited(
            self._client.delete(
                usage_key(day, channel_id, model),
                histogram_key(day, channel_id, model),
            )
        )


def _outcome_field(outcome: RequestOutcome) -> str:
    """把结局映射成 Redis hash 的字段名。

    ``c429`` 而不是 ``429``：hash 字段以数字开头在有些工具里会被当成数组下标，
    而 ``requests_429`` 太长。这个名字只活在 Redis 与落库任务之间，不是对外契约。

    Args:
        outcome: 结局。

    Returns:
        str: 字段名。
    """
    return {
        RequestOutcome.OK: "ok",
        RequestOutcome.RATE_LIMITED: "c429",
        RequestOutcome.FAILED: "fail",
        RequestOutcome.QUEUED: "queued",
    }[outcome]


def _int(value: Any) -> int:
    """把 Redis 读回的值安全转成非负整数。

    Args:
        value: 原始值（可能是 str、bytes、None）。

    Returns:
        int: 整数；转不了就是 0。
    """
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def record_from_channel(channel: ModelChannel, **kwargs: Any) -> RequestRecord:
    """从通道行造一条埋点记录的便捷函数。

    存在的唯一理由是避免调用方每次都手写 ``channel_id=channel.id,
    model=channel.model`` —— 那两个字段必须成对且取自同一行，写两遍就有写歪的
    机会（拿了 A 通道的 id 配 B 通道的 model，用量会记到错误的行上，而 I16 的
    表看不出异常）。

    Args:
        channel: 通道行。
        **kwargs: 其余 :class:`RequestRecord` 字段。

    Returns:
        RequestRecord: 记录。
    """
    return RequestRecord(channel_id=channel.id, model=channel.model, **kwargs)
