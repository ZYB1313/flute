"""A6 本地预判闸门：在途并发 / rpm / qps / tpm，外加 A7 的 queued 与 A12 的降级。

四个维度，但只有三个来自 A6
------------------------
A6 枚举的是**三维**：在途数（``upstream_max_concurrency``）、rpm
（``upstream_max_rpm``）、tpm（``upstream_max_tpm``）—— 都以「上游真实能力」为基准。

第四维 **qps** 不来自 A6，而来自 C1 的通道字段 ``qps_limit`` 与本阶段验收门禁 2
（「某通道 qps_limit 设为 1，预判生效」）。两点区别值得记清楚：

* ``model_channels`` **没有** ``upstream_max_qps`` 列（A4 只要求 concurrency/rpm/tpm
  三项上游能力），所以 qps 维度**只有自设值、没有上游兜底值**；自设为 NULL 即「本维
  度不设限」（见 :data:`_NO_LIMIT`）。
* qps 窗口是 **1 秒**，rpm 是 60 秒。二者不可互相替代：若共用 60s 窗口，运营设
  ``qps_limit=1`` 会变成「每分钟 1 个」，通道被限死 60 倍，且不报错、只表现为「AI
  一直在排队」。这条由 ``test_qps_window_is_one_second_not_sixty`` 钉住。

为什么是 Lua 而不是「先查后写」
-----------------------------
A6 的价值全在**原子**。写成两条命令（``ZCARD`` 判在途数 → ``ZADD`` 占槽）的话，
两个并发请求会同时读到「在途 = 0」，然后双双占槽 —— 1 并发的通道上同时在途 2
个，上游立刻 429。而门禁 7 要的恰恰是「上游侧 0 个 429」。

本项目的 :mod:`app.core.ratelimit` 已经用 Lua 解决了同一个问题（它的注释写着
「Doing them as three separate commands would let concurrent requests all read
the same pre-increment value」），这里沿用同一手法，且把**四个维度的检查与占槽
合进一个脚本**：任一维度超限就一个都不占，绝不会出现「占了并发槽却因为 rpm 不
够而排队」的泄漏。

四个维度分别怎么存
----------------
* **在途数** —— sorted set，member = request_id，score = 取槽时刻。释放即
  ``ZREM``。这是唯一需要「归还」的维度：并发是一个存量。
* **rpm** —— sorted set，member = request_id，score = 请求时刻，按 60s 窗口剪枝。
  请求次数是一个流量，**不随释放回退**：一条已完成的请求仍然消耗了本分钟的一次
  额度。
* **qps** —— 同 rpm 的 sorted set 形状，但按 **1s** 窗口剪枝，且只在通道设了
  ``qps_limit`` 时才写键（不设限的通道不该在 Redis 里留下永不清理的键 —— J8 要求
  计数键不设 TTL，所以「不写」就是它唯一的回收方式）。
* **tpm** —— hash，field = 6 秒时间桶，value = 该桶累计 token。10 个桶构成 60s
  滑动窗口。用桶而不是逐条 sorted set，是因为 token 数需要**累加**（``HINCRBY``
  天然原子），而 sorted set 的 score 只能存一个数。桶粒度 6 秒意味着窗口边界的
  误差最多 6 秒，对「留 20% 余量」的预判足够。

rpm 与 qps 必须是**两个独立的键**
------------------------------
它们形状相同（都是按窗口剪枝的 sorted set），很容易图省事共用一个键 —— 那会让
qps 的 1s 剪枝把仍在 rpm 60s 窗口内的记录一并删掉，rpm 限制凭空失效，且只在
「请求间隔超过 1 秒」时显现。这是实测变异测试抓到过的一类静默错误，由
``test_qps_window_expiry_does_not_wipe_the_rpm_window`` 钉住（该用例必须发**三**次
请求才看得到后果，原因写在它的 docstring 里）。

在途数的租约（为什么必须有）
--------------------------
uvicorn 只有 1 个 worker（PROJECT_OVERVIEW §2 的硬约束）。进程被 kill 时，
``finally`` 里的 release 不会执行，那条在途记录就永远占着槽 —— 对 1 并发的
GLM-4.7-Flash 来说，之后**所有**费曼请求都会排队，且没有任何报错。

所以每条在途记录带租约：取槽时写入当前时刻，每次判定前先按 score 剪掉超过租约
的条目。租约 :data:`_INFLIGHT_LEASE_SECONDS` = 120 秒，比 A2 允许的最长总超时
（费曼 90 秒）多留 30 秒余量，正常请求绝不会撞上；只有真的死掉的进程才会。

A7：queued 不是失败
-------------------
:class:`AdmissionDecision` 上直接带 ``counts_as_failure`` 字段，本地拦下的一律
``False``。这个区分**做在数据上而不是靠调用方记性**：A7 说本地拦下的记为
queued、不计入失败率、不触发熔断，而如果靠调用方记得「这种别算失败」，第一个
忘了的人就会让自己的限流触发自己的熔断。

A12：Redis 不可用时
-------------------
降级到**进程内**的保守计数，上限减半，且**至少为 1**（「绝不裸奔」的反面是保守，
不是关停）。降级期间同一次故障只告警一次：Redis 挂掉时每个请求都会走降级路径，
逐次告警会让一次故障刷出几百条日志，吃掉 J3 的 3GB 日志上限，也会把 I18 的告警
历史列表刷成同一条，真正的新告警反而看不见。

键纪律
------
所有键在 ``kbsite:aigw:`` 下，与既有的 ``kbsite:rl:*``（限流）、``kbsite:rlf/rlb:*``
（失败锁定）分开，互不干扰。**一律不设 TTL**：J8 明写「队列与并发计数的 key 不设
过期时间」，因为 Redis 若配 volatile-lru，带 TTL 的键会被优先驱逐 —— 而这里被驱逐
的恰好是并发计数，等于限流凭空失效。有界性改由脚本内按窗口/租约剪枝保证。
"""

from __future__ import annotations

import enum
import logging
import time
import uuid
from collections.abc import Awaitable, Sequence
from dataclasses import dataclass
from typing import Any, Final, NamedTuple, Protocol

import redis.asyncio as aioredis
from redis.exceptions import RedisError

from app.models.ai_channel import ModelChannel

__all__ = [
    "INFLIGHT_LEASE_SECONDS",
    "QUEUE_TTL_SECONDS",
    "SAFETY_HEADROOM",
    "AdmissionDecision",
    "AdmissionGate",
    "Alert",
    "Outcome",
]

logger = logging.getLogger("kbsite.ai.gateway")

#: 键前缀。与既有 ``kbsite:rl*`` 分开，见模块 docstring。
_KEY_PREFIX: Final[str] = "kbsite:aigw"

#: A6 的 20% 余量，作用于 rpm 与 tpm 两维。并发维的余量在 A5 的 0.8 里已经扣过
#: （:data:`app.services.ai_gateway.capacity.UPSTREAM_SAFETY_RATIO`），此处不重复扣，
#: 否则 1 并发通道会被扣成 0.64 再向下取整成 0。
SAFETY_HEADROOM: Final[float] = 0.8

#: 在途记录的租约，见模块 docstring。
INFLIGHT_LEASE_SECONDS: Final[int] = 120

#: 排队条目的租约（秒）。v2.0.1 需求7b：客户端断开/放弃时若没走到 cancel_queue
#: （例如进程被 kill），排队 list 里的 rid 就成幽灵，后面所有人位次虚高。与在途
#: 租约同一手法：enqueue 时把入队时刻写进伴随 sorted set，每次判定前剪掉超时条目
#: 并从 list 里 LREM —— 自清理，不依赖 beat 周期任务。取 120s：比排队等待预算
#: （默认 30s）宽裕得多，正常排队者每 0.5s 轮询会刷新自己的时间戳，绝不会撞上。
QUEUE_TTL_SECONDS: Final[int] = 120

#: rpm / tpm 的窗口长度（秒）。上游的 rpm、tpm 都是「每分钟」口径。
_WINDOW_SECONDS: Final[int] = 60

#: qps 维度的窗口长度（秒）。**刻意与 rpm 的 60s 不同**：qps 是「每秒」额度。若共用
#: 60s 窗口，运营设 ``qps_limit=1`` 就会变成「每分钟 1 个」—— 通道被限死 60 倍，而
#: 这个错误不报错，只表现为「AI 一直在排队」，排查时会怀疑到熔断和上游头上去。
_QPS_WINDOW_SECONDS: Final[int] = 1

#: 「本维度不设限」的哨兵值，传给 Lua 后由脚本识别并跳过该维度。
#:
#: 用在 qps 上：``model_channels`` 有 ``qps_limit`` 列但**没有** ``upstream_max_qps``
#: 列（A4 只要求 concurrency/rpm/tpm 三项上游能力），所以 qps 只有自设值、没有上游
#: 兜底值。自设为 NULL 时必须表示「不限制」—— 绝不能用 0（那是「一个都不许发」，
#: 会让 A4 的种子通道彻底不可用），也不该伪造一个巨大的数（那是在用魔法数字表达
#: 「无限制」，读代码的人无法确定它到底够不够大）。
_NO_LIMIT: Final[int] = -1

#: tpm 的桶宽（秒）。60 / 6 = 10 个桶构成一个滑动窗口。
_TPM_BUCKET_SECONDS: Final[int] = 6

#: 降级时进程内上限减半（A12）。
_DEGRADED_DIVISOR: Final[int] = 2

#: 降级后的静默期（秒）：这段时间内**完全不碰 Redis**，直接走进程内计数。
#:
#: 没有它会放大故障：Redis 宕机时每个 ``try_acquire`` 都要重新连接并付满
#: ``socket_connect_timeout``（实测 10 个请求耗掉 12 秒）。uvicorn 只有 1 个
#: worker（PROJECT_OVERVIEW §2），这些阻塞是串行的，于是 Redis 一挂，AI 面板
#: 就从「排队」变成「卡死」—— 而 A12 要的是「降级接管、不雪崩」。
#:
#: 取 5 秒：足够长以吞掉连接超时带来的抖动，又足够短以便 Redis 恢复后能很快
#: 自愈（A12 是降级，不是弃疗）。
_DEFAULT_DEGRADED_QUIET_SECONDS: Final[float] = 5.0


class _Keys(NamedTuple):
    """一条通道的六个 Redis 键（具名，见 :meth:`AdmissionGate._keys`）。

    字段顺序**就是** Lua 脚本里 ``KEYS`` 的顺序：``keys`` 作为 list 传给
    ``script(keys=...)`` 时，NamedTuple 会按其定义顺序展开成 ``[inflight, rpm, qps,
    tpm, queue, queue_ts]``，对应 Lua 的 ``KEYS[1..6]``。改字段顺序必须同步改 Lua，
    反之亦然。

    Attributes:
        inflight: 在途并发（sorted set，member=request_id，score=取槽时刻）。
        rpm: 每分钟请求窗口（sorted set，按 60s 剪枝）。
        qps: 每秒请求窗口（sorted set，按 1s 剪枝）。**门禁 2 的 qps_limit 维度**。
        tpm: 每分钟 token（hash，field=时间桶，value=累计 token）。
        queue: 排队队列（list，用于算「前面约 N 个请求」）。
        queue_ts: 排队时间戳（sorted set，member=request_id，score=最近入队/轮询
            时刻）。v2.0.1 需求7b：list 本身没有时间戳，靠它按租约剪掉幽灵条目。
    """

    inflight: str
    rpm: str
    qps: str
    tpm: str
    queue: str
    queue_ts: str


class _RegisteredScript(Protocol):
    """一个已注册的 Lua 脚本的可调用形状。

    ``register_script`` 返回的 :class:`redis.commands.core.Script` 在存根里
    ``__call__`` **没有返回注解**（即 Any），而且同一个类被同步与异步客户端共用。
    标注成 ``object`` 会让调用点报「object not callable」，标注成 ``Any`` 则把整个
    调用点从类型检查里摘出去。

    用 Protocol 只声明我们真正依赖的那一件事 —— 「它可以用 keys 与 args 调用，
    返回某样东西」—— 既让调用点通过检查，又不假装知道返回值的确切类型（返回值
    交给 :func:`_awaited` 断言与调用方的 ``int(...)`` 收窄）。
    """

    def __call__(self, *, keys: Sequence[str], args: list[Any]) -> Any:
        """执行脚本。

        Args:
            keys: KEYS 数组。``Sequence[str]`` 而不是 ``list[str]``：本模块传的是
                :class:`_Keys`（一个 NamedTuple，即 tuple），且 redis-py 自己的签名也
                是 ``Sequence[KeyT]``。收窄成 list 会让合法的 tuple 传参在 mypy 下报错。
            args: ARGV 数组。``list[Any]`` 而不是 ``list[object]`` 是必需的：
                redis 的 ``Script.__call__`` 把这个参数声明为
                ``Iterable[str | bytes | int | float]``，而可调用参数是**逆变**的 ——
                Protocol 的参数类型必须能赋给实现的参数类型，``list[object]`` 做不到
                （object 不是那几个类型之一），``list[Any]`` 可以。

        Returns:
            Any: 脚本的返回值，形状由 Lua 决定。
        """
        ...


async def _awaited(value: Any) -> Any:
    """等待一条 redis 命令的结果，并在运行时断言它确实是 awaitable。

    为什么需要这个
    ------------
    redis-py 5.2 的同步与异步客户端**共用同一批命令类**，所以每条命令的存根返回
    类型都是联合：``ResponseT = Union[Awaitable[Any], Any]``（个别命令更离谱，
    ``lpos`` 标的是 ``Union[str, List, None]``，压根不含 Awaitable）。于是在
    ``mypy --strict`` 下 ``await client.zcard(...)`` 会被判为「int 不可等待」而报
    ``misc`` —— 但运行时它确实是个 awaitable，因为我们拿的是
    :mod:`redis.asyncio` 客户端。

    与其在 9 个调用点各挂一个 ``cast`` 加 ``type: ignore``（每处都要重复解释一遍，
    将来加第 10 处时很容易忘），不如把断言收敛到这一个函数里。**它不是纯粹的
    ``cast``**：``isinstance`` 检查让这个假设可验证 —— 若有人误传了同步客户端，
    这里会立刻抛 ``TypeError``，而不是静默返回一个未等待的对象（那种 bug 的表现
    是「限流时灵时不灵」，极难查）。

    返回 ``Any`` 是刻意的：命令的真实返回类型各不相同（int / list / None），而
    存根已经把它抹成 Any 了。类型安全由**调用方**保证 —— 每处都用 ``int(...)``
    之类的构造器把 Any 收窄成确定类型，mypy 仍会检查那些构造器的参数与返回值。

    Args:
        value: 一条 redis 命令的返回值。

    Returns:
        Any: 等待后的真实结果。

    Raises:
        TypeError: 传入的不是 awaitable（说明调用方用了同步客户端）。
    """
    if not isinstance(value, Awaitable):
        raise TypeError("准入闸只支持异步 Redis 客户端")
    return await value


class Outcome(enum.Enum):
    """准入闸的决定。

    Attributes:
        ADMITTED: 拿到槽，可以发给上游。
        QUEUED: 本地拦下，进自建队列（A7：记 queued，不算失败）。
    """

    ADMITTED = "admitted"
    QUEUED = "queued"


@dataclass(slots=True)
class AdmissionDecision:
    """一次准入判定。

    Attributes:
        outcome: 放行还是排队。
        position: 排队时的位次 = **排在我前面的请求数**（含正在占槽的那些）。
            A5 要求「能算出前置请求数就显示前面约 N 个请求」。算不出为 ``None``，
            上层显示「正在排队」；A5 禁止编造百分比或秒数，所以这里**只给个数，
            不给预估时间**。
        counts_as_failure: 是否计入失败率与熔断（A7）。本地拦下的一律 ``False``。
    """

    outcome: Outcome
    position: int | None = None
    counts_as_failure: bool = False


@dataclass(slots=True)
class Alert:
    """一条告警，供 I18 的「告警历史列表」展示。

    I18 明列三列：时间、触发条件、当前是否恢复 —— 三个字段一一对应。

    Attributes:
        reason: 触发条件的可读描述。
        raised_at: 触发时刻（Unix 秒）。
        recovered: 当前是否已恢复。
    """

    reason: str
    raised_at: float
    recovered: bool = False


#: 准入脚本：四个限流维度（在途 / rpm / qps / tpm）的原子判定与占槽。
#:
#: KEYS 与 :class:`_Keys` 的字段顺序严格对应（inflight, rpm, qps, tpm, queue,
#: queue_ts），改任一侧的顺序都必须同步改另一侧。返回值 ``{admitted, position}``。
#:
#: 顺序是刻意的：**先剪枝再判定，四个维度全查完才占槽**。任一维度超限就走排队分支
#: 且一个计数键都不写（除了队列本身），所以不存在「占了并发槽却因 qps 不够而排队」
#: 导致槽位泄漏的路径。
_LUA_TRY_ACQUIRE: Final[str] = """
local inflight_key = KEYS[1]
local rpm_key      = KEYS[2]
local qps_key      = KEYS[3]
local tpm_key      = KEYS[4]
local queue_key    = KEYS[5]
local queue_ts_key = KEYS[6]

local now         = tonumber(ARGV[1])
local lease       = tonumber(ARGV[2])
local slots       = tonumber(ARGV[3])
local rpm_budget  = tonumber(ARGV[4])
local tpm_budget  = tonumber(ARGV[5])
local qps_budget  = tonumber(ARGV[6])
local window      = tonumber(ARGV[7])
local qps_window  = tonumber(ARGV[8])
local request_id  = ARGV[9]
local queue_ttl   = tonumber(ARGV[10])

-- 0) 排队自清理（v2.0.1 需求7b）：客户端断开/进程被 kill 时 cancel_queue 可能
--    没执行，list 里留下幽灵 rid 让后面所有人位次虚高。按伴随时间戳剪掉超过
--    租约的条目；活着的排队者每轮轮询都会刷新时间戳，不会被误剪。
local stale = redis.call('ZRANGEBYSCORE', queue_ts_key, '-inf', now - queue_ttl)
for i = 1, #stale do
  redis.call('LREM', queue_key, 0, stale[i])
  redis.call('ZREM', queue_ts_key, stale[i])
end

-- 1) 在途维度。先剪掉超过租约的死条目（进程被 kill 时 release 不会执行）。
redis.call('ZREMRANGEBYSCORE', inflight_key, '-inf', now - lease)
local inflight = redis.call('ZCARD', inflight_key)

-- 2) rpm 维度。按 60s 窗口剪枝后计数；请求次数是流量，不随 release 回退。
redis.call('ZREMRANGEBYSCORE', rpm_key, '-inf', now - window)
local rpm_used = redis.call('ZCARD', rpm_key)

-- 3) qps 维度（门禁 2）。窗口是 1 秒，与 rpm 的 60 秒是**两个独立的键与窗口**：
--    运营设 qps_limit=1 要的是「每秒最多 1 个」，不是「每分钟最多 1 个」。
--    qps_budget < 0 表示该通道没设 qps 限制（model_channels 没有 upstream_max_qps
--    列，所以自设为空时只能是不限制），此时跳过本维度。
local qps_used = 0
if qps_budget >= 0 then
  redis.call('ZREMRANGEBYSCORE', qps_key, '-inf', now - qps_window)
  qps_used = redis.call('ZCARD', qps_key)
end

-- 4) tpm 维度。累加窗口内各时间桶，并顺手删掉窗口外的桶（键因此保持有界，
--    不需要 TTL —— J8 要求计数键不过期）。
local tpm_used = 0
local fields = redis.call('HKEYS', tpm_key)
for i = 1, #fields do
  local at = tonumber(fields[i])
  if at >= now - window then
    tpm_used = tpm_used + tonumber(redis.call('HGET', tpm_key, fields[i]))
  else
    redis.call('HDEL', tpm_key, fields[i])
  end
end

-- LPOS 返回 0 基下标，「在我之前的人数」恰好等于它。必须定义在 enqueue 之前：
-- Lua 的 local function 是先声明后可见，顺序反了这里会解析成 nil 而报
-- 「attempt to call a nil value」，且只在真的走到排队分支时才炸。
local function ahead_of_me(key, rid)
  local idx = redis.call('LPOS', key, rid)
  if idx then
    return idx
  end
  -- 尚未入队：入队后我会排在末尾，前面的人数就是当前长度。
  return redis.call('LLEN', key)
end

local function enqueue()
  -- 已在队列里就不重复入队：前端会轮询位次，重复 RPUSH 会让位次虚高，
  -- 而 A5 禁止编造数字，位次虚高就是编造。
  local existing = redis.call('LPOS', queue_key, request_id)
  if not existing then
    redis.call('RPUSH', queue_key, request_id)
  end
  -- 入队/每轮轮询都刷新时间戳：活着的排队者不会被上面的租约剪枝误伤。
  redis.call('ZADD', queue_ts_key, now, request_id)
  -- 位次 = 排在我前面的请求数 = 占着槽的在途数 + 队列里在我之前的人数。
  return {0, inflight + ahead_of_me(queue_key, request_id)}
end

local qps_exceeded = (qps_budget >= 0) and (qps_used >= qps_budget)
if inflight >= slots or rpm_used >= rpm_budget or tpm_used >= tpm_budget or qps_exceeded then
  return enqueue()
end

-- 四维全过才占槽。三次 ZADD 与判定同处一个脚本，因此不会有两个请求同时
-- 读到「在途 = 0」而双双放行 —— 那正是 429 的来源（A5 原文）。
redis.call('ZADD', inflight_key, now, request_id)
redis.call('ZADD', rpm_key, now, request_id)
if qps_budget >= 0 then
  -- 只在启用 qps 限制时写它的键：不限制的通道不该在 Redis 里留下永不清理的键
  -- （J8 要求计数键不设 TTL，所以「不写」就是它唯一的回收方式）。
  redis.call('ZADD', qps_key, now, request_id)
end
redis.call('LREM', queue_key, 0, request_id)
redis.call('ZREM', queue_ts_key, request_id)
return {1, 0}
"""


class AdmissionGate:
    """四维准入闸（A6 的三维 + C1/门禁 2 的 qps），带 A12 的进程内降级。

    实例是**进程级共享**的：单 worker 下所有请求共用一套计数，这正是 A6 想要的
    （跨请求的在途数必须是全局的）。Redis 可用时状态在 Redis，降级时在实例内。
    """

    def __init__(
        self,
        *,
        client: aioredis.Redis,
        degraded_quiet_seconds: float = _DEFAULT_DEGRADED_QUIET_SECONDS,
    ) -> None:
        """建闸。

        Args:
            client: Redis 客户端。连不上不会在构造时抛错 —— A12 要求降级而非
                拒绝服务，所以故障是在第一次判定时被发现的。
            degraded_quiet_seconds: 降级后的静默期，期内不再试探 Redis（见
                :data:`_DEFAULT_DEGRADED_QUIET_SECONDS` 的解释）。做成参数是为了
                让测试能把它设成 0 来验证「试探路径真的会走」，生产用默认值。
        """
        self._client = client
        self._quiet_seconds = degraded_quiet_seconds
        self._script: _RegisteredScript | None = None
        #: 降级期间的进程内计数：channel_id → {request_id: 取槽时刻}。
        self._local_inflight: dict[uuid.UUID, dict[str, float]] = {}
        self._degraded = False
        self._alerts: list[Alert] = []
        #: 当前这轮故障是否已告警过，保证「同一次故障只告警一次」。
        self._alerted = False
        #: 静默期截止时刻；0 表示「不在静默期，下次判定要试探 Redis」。
        self._quiet_until = 0.0
        self._probes = 0

    # ------------------------------------------------------------------
    # 状态
    # ------------------------------------------------------------------
    @property
    def degraded(self) -> bool:
        """Redis 当前是否不可用（A12）。

        Returns:
            bool: True 表示正在用进程内保守计数。
        """
        return self._degraded

    @property
    def probe_count(self) -> int:
        """降级以来试探过 Redis 的次数。

        I18 的系统状态页要展示网关计数，这个数是「降级是否在被反复触发」的直接
        指标；测试也用它证明静默期真的生效（比 monkeypatch 客户端方法可靠）。

        Returns:
            int: 试探次数。
        """
        return self._probes

    @property
    def alerts(self) -> list[Alert]:
        """已触发的告警，供 I18 展示。

        Returns:
            list[Alert]: 按触发时刻升序。返回副本，避免调用方改动内部状态。
        """
        return list(self._alerts)

    # ------------------------------------------------------------------
    # 判定
    # ------------------------------------------------------------------
    async def try_acquire(
        self, channel: ModelChannel, *, slots: int, request_id: str
    ) -> AdmissionDecision:
        """尝试为一个请求取得通道槽。

        Args:
            channel: 目标通道。
            slots: 该通道的槽位数（A5，由 :func:`capacity.channel_slots` 算出）。
                由调用方传入而不是在这里重算：调用方已经为选通道算过一次，A5 的
                热路径不该算两遍。
            request_id: 本次请求的唯一标识。释放与位次查询都靠它。

        Returns:
            AdmissionDecision: 放行或排队。排队时 ``counts_as_failure`` 为
            ``False``（A7）。
        """
        # 静默期内完全不碰 Redis（见 _DEFAULT_DEGRADED_QUIET_SECONDS）。
        # 否则每个请求都要重付一次连接超时，单 worker 下会串成「卡死」。
        if self._degraded and time.time() < self._quiet_until:
            return self._degraded_decision(channel, slots=slots, request_id=request_id)
        self._probes += 1
        try:
            return await self._acquire_redis(channel, slots=slots, request_id=request_id)
        except RedisError as exc:
            return self._enter_degraded(
                channel, slots=slots, request_id=request_id, cause=exc
            )

    async def _acquire_redis(
        self, channel: ModelChannel, *, slots: int, request_id: str
    ) -> AdmissionDecision:
        """Redis 路径：一个 Lua 脚本完成四维判定与占槽。

        Args:
            channel: 目标通道。
            slots: 槽位数。
            request_id: 请求标识。

        Returns:
            AdmissionDecision: 判定结果。

        Raises:
            RedisError: Redis 不可用，由调用方转成降级。
        """
        script = self._ensure_script()
        keys = self._keys(channel)
        now = time.time()
        rpm_budget = self._budget(channel.rpm_limit, channel.upstream_max_rpm)
        tpm_budget = self._budget(channel.tpm_limit, channel.upstream_max_tpm)
        qps_budget = self._qps_budget(channel.qps_limit)

        # Script.__call__ 在存根里没有返回注解（即 Any），所以不需要 cast；
        # 但它确实是个 async 方法，仍走 _awaited 等待并断言形状。返回的是 Lua 的
        # {admitted, position} 两元素表。
        #
        # args 的顺序必须与 Lua 的 ARGV[1..10] 严格对应（见 _LUA_TRY_ACQUIRE 顶部）。
        raw = await _awaited(
            script(
                keys=keys,
                args=[
                    now,
                    INFLIGHT_LEASE_SECONDS,
                    slots,
                    rpm_budget,
                    tpm_budget,
                    qps_budget,
                    _WINDOW_SECONDS,
                    _QPS_WINDOW_SECONDS,
                    request_id,
                    QUEUE_TTL_SECONDS,
                ],
            )
        )
        # Redis 恢复后要把告警标记为已恢复（I18 的「当前是否恢复」列）。
        self._mark_recovered()

        admitted, position = int(raw[0]), int(raw[1])
        if admitted:
            return AdmissionDecision(Outcome.ADMITTED)
        return AdmissionDecision(Outcome.QUEUED, position=position, counts_as_failure=False)

    def _enter_degraded(
        self,
        channel: ModelChannel,
        *,
        slots: int,
        request_id: str,
        cause: RedisError,
    ) -> AdmissionDecision:
        """Redis 不可用时进入降级：告警一次、开静默期，然后走进程内判定（A12）。

        Args:
            channel: 目标通道。
            slots: 正常槽位数，此处会再减半。
            request_id: 请求标识。
            cause: 触发降级的 Redis 错误，只记类型不记消息（消息可能含 DSN）。

        Returns:
            AdmissionDecision: 判定结果。
        """
        was_healthy = not self._degraded
        self._degraded = True
        # 开静默期：从此刻起一段时间内不再试探 Redis。
        self._quiet_until = time.time() + self._quiet_seconds
        if was_healthy:
            self._raise_alert(
                f"Redis 不可用，AI 网关降级到进程内保守上限（{cause.__class__.__name__}）"
            )
        return self._degraded_decision(channel, slots=slots, request_id=request_id)

    def _degraded_decision(
        self, channel: ModelChannel, *, slots: int, request_id: str
    ) -> AdmissionDecision:
        """降级期间的进程内保守判定（A12）。

        与 :meth:`_enter_degraded` 分开，是因为静默期内的请求会直接调它而不重新
        触发告警、不重开静默期 —— 告警只在该轮故障**首次**发生时记一次。

        Args:
            channel: 目标通道。
            slots: 正常槽位数，此处减半（至少为 1）。
            request_id: 请求标识。

        Returns:
            AdmissionDecision: 判定结果。
        """
        limit = max(1, slots // _DEGRADED_DIVISOR)
        now = time.time()
        bucket = self._local_inflight.setdefault(channel.id, {})
        # 进程内同样要租约，否则被 kill 的协程留下的条目会永久占位。
        for stale in [rid for rid, at in bucket.items() if now - at > INFLIGHT_LEASE_SECONDS]:
            del bucket[stale]

        if len(bucket) >= limit:
            # 降级期间没有 Redis list，算不出真实位次 —— 按 A5「算不出只显示正在
            # 排队」，返回 None 而不是编一个数。
            return AdmissionDecision(Outcome.QUEUED, position=None, counts_as_failure=False)
        bucket[request_id] = now
        return AdmissionDecision(Outcome.ADMITTED)

    # ------------------------------------------------------------------
    # 归还与记账
    # ------------------------------------------------------------------
    async def release(self, channel: ModelChannel, *, request_id: str) -> None:
        """归还一个槽（A10 的「答完一题立即释放通道槽」靠它）。

        ``ZREM`` 天然幂等：重复释放同一个 request_id 不会把在途数减成负数，也不
        会凭空多出一个槽。A9 的重试路径与客户端断连都可能让 ``finally`` 跑两次，
        所以幂等不是可选的。

        Args:
            channel: 通道。
            request_id: 请求标识。
        """
        local = self._local_inflight.get(channel.id)
        if local is not None:
            local.pop(request_id, None)
        if self._degraded:
            return
        keys = self._keys(channel)
        try:
            # 释放失败不能抛给调用方：请求已经成功了，为了归还一个槽而报错，
            # 用户会看到「回答完成但请求失败」。租约会兜底回收。
            await _awaited(self._client.zrem(keys.inflight, request_id))
            await _awaited(self._client.lrem(keys.queue, 0, request_id))
            await _awaited(self._client.zrem(keys.queue_ts, request_id))
        except RedisError as exc:
            logger.warning("释放通道槽失败 channel=%s err=%s", channel.name, exc.__class__.__name__)

    async def record_usage(self, channel: ModelChannel, *, tokens: int) -> None:
        """把**响应体 usage** 的真实 token 数记进 tpm 窗口（C7 禁止自估）。

        Args:
            channel: 通道。
            tokens: 本次请求消耗的 token 总数（in + out）。
        """
        if tokens <= 0:
            return
        key = self._keys(channel).tpm
        # hash field 必须是字符串：Lua 侧读回来时做 ``tonumber(fields[i])``，
        # 传 int 虽然在运行时会被 redis-py 编码成字符串，但存根声明的是 str，
        # 而且依赖隐式编码会让「field 到底是什么形状」变得不明确。
        bucket = str(self._tpm_bucket(time.time()))
        try:
            await _awaited(self._client.hincrby(key, bucket, tokens))
        except RedisError as exc:
            # 记账失败不影响用户拿到回答；只是 tpm 预判会偏松。A8 的自愈路径会兜底。
            logger.warning("token 记账失败 channel=%s err=%s", channel.name, exc.__class__.__name__)

    # ------------------------------------------------------------------
    # 队列（A5 / K2）
    # ------------------------------------------------------------------
    async def queue_position(
        self, channel: ModelChannel, *, request_id: str
    ) -> int | None:
        """查一个排队请求的当前位次，供前端轮询（K2 的近似位次）。

        Args:
            channel: 通道。
            request_id: 请求标识。

        Returns:
            int | None: 排在前面的请求数；不在队列里或 Redis 不可用时为 ``None``
            （前端据此显示「正在排队」，A5 禁止编造数字）。
        """
        keys = self._keys(channel)
        try:
            inflight = await _awaited(self._client.zcard(keys.inflight))
            index = await _awaited(self._client.lpos(keys.queue, request_id))
        except RedisError:
            return None
        if index is None:
            return None
        return int(inflight) + int(index)

    async def inflight_count(self, channel: ModelChannel) -> int:
        """一条通道当前的在途请求数（A5 拥堵度排序的分子）。

        与 :meth:`try_acquire` 里的 Lua 判定分开：这里是**只读**的、给路由排序用
        的近似值，不参与「能否放行」的原子判定。排序只需要一个够用的拥堵信号，
        不必原子；而放行必须原子（那是 Lua 的职责）。

        读之前先剪掉超过租约的死条目 —— 否则一个崩溃进程留下的幽灵在途会让这条
        通道在排序里永远显得最堵，新请求总被排到它后面，而它其实早就空了。

        Args:
            channel: 通道。

        Returns:
            int: 在途数。降级或 Redis 不可用时返回进程内计数（无则 0）。
        """
        local = self._local_inflight.get(channel.id)
        if self._degraded or local is not None:
            # 降级路径：进程内计数就是唯一真相。
            if local is not None:
                now = time.time()
                return sum(
                    1 for at in local.values() if now - at <= INFLIGHT_LEASE_SECONDS
                )
            return 0
        keys = self._keys(channel)
        try:
            now = time.time()
            await _awaited(
                self._client.zremrangebyscore(keys.inflight, "-inf", now - INFLIGHT_LEASE_SECONDS)
            )
            return int(await _awaited(self._client.zcard(keys.inflight)))
        except RedisError:
            return 0

    async def cancel_queue(self, channel: ModelChannel, *, request_id: str) -> None:
        """取消排队（K2 的「可取消按钮」），把位次让给后面的人。

        v2.0.1 需求7b 起也挂在 :meth:`AIGateway.stream` 的拿槽前取消路径上：
        客户端断开/放弃叫停时清掉 list 里的 rid，不留幽灵位次。LREM/ZREM 都
        幂等，没入过队也无害。

        Args:
            channel: 通道。
            request_id: 请求标识。
        """
        keys = self._keys(channel)
        try:
            await _awaited(self._client.lrem(keys.queue, 0, request_id))
            await _awaited(self._client.zrem(keys.queue_ts, request_id))
        except RedisError as exc:
            logger.warning("取消排队失败 channel=%s err=%s", channel.name, exc.__class__.__name__)

    # ------------------------------------------------------------------
    # 测试钩子
    # ------------------------------------------------------------------
    async def backdate_inflight(
        self, channel: ModelChannel, *, request_id: str, seconds_ago: int
    ) -> None:
        """把一条在途记录的时间戳改到过去，模拟「持有它的进程早已崩溃」。

        生产代码不调用它。存在的理由是租约回收这条路径**必须可测**：它防的是
        「进程被 kill 后 1 并发通道永久卡死」，而这个故障在没有它的情况下无法在
        测试里复现（不能真的去 kill 测试进程）。

        Args:
            channel: 通道。
            request_id: 请求标识。
            seconds_ago: 往回拨多少秒。
        """
        keys = self._keys(channel)
        await _awaited(self._client.zadd(keys.inflight, {request_id: time.time() - seconds_ago}))

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    def _ensure_script(self) -> _RegisteredScript:
        """注册 Lua 脚本（每连接一次）。

        Returns:
            _RegisteredScript: 已注册的脚本对象。

        Raises:
            RedisError: 客户端不可用。此处不吞异常 —— 吞掉就等于降级，而降级必须
            由 :meth:`try_acquire` 统一决定并告警，否则故障会被静默。
        """
        if self._script is None:
            self._script = self._client.register_script(_LUA_TRY_ACQUIRE)
        return self._script

    @staticmethod
    def _keys(channel: ModelChannel) -> _Keys:
        """该通道的五个 Redis 键，字段名与 Lua 的 KEYS 一一对应。

        用具名 NamedTuple 而不是位置列表：本模块多处按键取用（``release`` 取在途与
        队列、``record_usage`` 取 tpm、``queue_position`` 取在途与队列…）。用位置索引
        的话，**新增一个维度就会移动所有下标**，而改错的后果不是异常，是「限流静默
        失效」或「释放了错误的键」—— 两种都极难查。具名访问让插入维度只需加一个字段。

        Args:
            channel: 通道。

        Returns:
            _Keys: 五个键，顺序即 Lua 里 KEYS 的顺序。
        """
        cid = str(channel.id)
        return _Keys(
            inflight=f"{_KEY_PREFIX}:inflight:{cid}",
            rpm=f"{_KEY_PREFIX}:rpm:{cid}",
            qps=f"{_KEY_PREFIX}:qps:{cid}",
            tpm=f"{_KEY_PREFIX}:tpm:{cid}",
            queue=f"{_KEY_PREFIX}:queue:{cid}",
            queue_ts=f"{_KEY_PREFIX}:queue_ts:{cid}",
        )

    @staticmethod
    def _tpm_bucket(now: float) -> int:
        """当前时刻所属的 tpm 时间桶。

        Args:
            now: Unix 秒。

        Returns:
            int: 桶编号（秒）。
        """
        return int(now // _TPM_BUCKET_SECONDS) * _TPM_BUCKET_SECONDS

    @staticmethod
    def _budget(self_limit: int | None, upstream_max: int) -> int:
        """算出一维的生效额度：自设额度与上游能力取小，再扣 A6 的 20% 余量。

        C1 说 ``*_limit`` 是「我们自己愿意用到的额度，可以低于上游能力」，为空则
        直接用上游能力。取小是必须的：门禁 2 把 ``qps_limit`` 设成 1 来验证预判
        生效，若这里只认上游值，那条门禁就测不到任何东西。

        Args:
            self_limit: 自设额度，可为空。
            upstream_max: 上游真实能力。

        Returns:
            int: 生效额度，至少为 1（额度 0 等于把通道关掉，而关掉是 ``enabled``
            的职责，不该由取整悄悄完成）。
        """
        base = upstream_max if self_limit is None else min(self_limit, upstream_max)
        return max(1, int(base * SAFETY_HEADROOM))

    @staticmethod
    def _qps_budget(qps_limit: int | None) -> int:
        """算出 qps 维度的生效额度（门禁 2）。

        与 :meth:`_budget` 分开，因为 qps **没有上游兜底值**：``model_channels`` 有
        ``upstream_max_concurrency`` / ``upstream_max_rpm`` / ``upstream_max_tpm`` 三项
        上游能力（A4），但**没有** ``upstream_max_qps``。所以 qps 只有自设值：

        * ``qps_limit`` 为 NULL → 返回 :data:`_NO_LIMIT`，Lua 侧跳过该维度。绝不能用
          0（那是「一个都不许发」，会让 A4 的种子通道彻底不可用），也不该伪造一个
          巨大的数（用魔法数字表达「无限制」，读代码的人无法确定它够不够大）。
        * 有值 → 扣 A6 的 20% 余量，下限 1（额度 0 等于把通道关掉，而关掉是
          ``enabled`` 的职责，不该由取整悄悄完成）。

        Args:
            qps_limit: 自设的每秒请求上限，可为空。

        Returns:
            int: 生效额度，或 :data:`_NO_LIMIT` 表示本维度不设限。
        """
        if qps_limit is None:
            return _NO_LIMIT
        return max(1, int(qps_limit * SAFETY_HEADROOM))

    def _raise_alert(self, reason: str) -> None:
        """记一条告警。

        Args:
            reason: 触发条件。
        """
        alert = Alert(reason=reason, raised_at=time.time())
        self._alerts.append(alert)
        self._alerted = True
        # ERROR 级：J9 要求告警可被监控抓到，warning 会被日志噪音淹没。
        logger.error("ai_gateway_alert reason=%s", reason)

    def _mark_recovered(self) -> None:
        """Redis 恢复后把未恢复的告警标记为已恢复（I18 的第三列）。"""
        if not self._alerted:
            return
        for alert in self._alerts:
            if not alert.recovered:
                alert.recovered = True
        self._degraded = False
        self._alerted = False
        logger.info("ai_gateway_recovered reason=Redis 已恢复，退出降级")
