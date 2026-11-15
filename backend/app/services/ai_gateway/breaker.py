"""A3 熔断三态 + A7 的 queued 隔离 + A8 的实测 429 自动降档。

状态机形状
----------
::

    Closed --连续3次失败 / 60s内失败率>50%--> Open
    Open   --冷却到期--> Half-Open（只放1个试探）
    Half-Open --试探成功--> Closed（退避倍数清零）
    Half-Open --试探失败--> Open（冷却加倍 + jitter）

为什么状态在进程内、而 ``model_channels`` 还有 health_score 与 cooldown_until
--------------------------------------------------------------------------
uvicorn 只有 1 个 worker（PROJECT_OVERVIEW §2 的硬约束），所以进程内状态就是
唯一权威，不存在「多 worker 各算一套」的问题 —— 这也是为什么 A3 没要求把熔断
状态放 Redis。数据库那两列是**镜像**，用途有二：

* I16 的模型通道页要展示「健康分 / 冷却剩余」，那是另一个进程（Celery 或
  下一次请求）读的，必须有落库的副本。
* 进程重启后能知道自己上次熔断到哪了，不至于每次重启都当作全新通道放行。

判定本身永远读进程内状态，不回读数据库：熔断判定在每请求的热路径上，多一次查询
在 2GB 内存的单机上不划算。

失败率为什么要有最小样本门槛
--------------------------
A3 的两个触发条件是「连续 3 次失败」**或**「60s 内失败率 > 50%」。后者若不限
样本量，窗口里只有 1 个请求且它失败了 → 100% > 50% → 立刻熔断。一次网络抖动就
关掉一条健康通道，且与「连续 3 次」这条规则自相矛盾（同一件事一边要 3 次、一边
要 1 次）。所以失败率维度带 :data:`MIN_FAILURE_RATE_SAMPLES` 门槛，小样本只由
连续规则负责。门槛值写进了假设清单。

Half-Open 的试探名额为什么带租约
------------------------------
「只放 1 个试探请求」需要一个「名额已被占用」的标记。若这个标记只能由试探请求
**上报结果**来清除，那么一旦试探请求有去无回 —— 单 worker 进程被 SIGKILL、或
客户端断连导致 ``finally`` 没跑到 —— 标记就永远留着，``allow_request`` 从此恒
返回 False：**这条通道被永久停用，而日志里一行报错都没有**。

这与 A6 在途计数的租约是同一个理由（进程崩溃不会执行清理），但后果更严重：在途
槽漏了顶多吃一次 429，试探名额漏了会让通道彻底停摆。所以名额带
:data:`DEFAULT_PROBE_LEASE_SECONDS` 租约，超时即重新开放试探。

A8 降档为什么只「算出新值」而不直接改库
------------------------------------
:func:`CircuitBreaker.downgrade_on_429` 返回降档后的数值并记一条提示，**由调用
方负责持久化**。理由是熔断器是纯内存对象、一个通道一个，让它持有数据库会话会把
一个热路径上的判定对象和 I/O 耦死；而且降档必须与 ``success_count``/``fail_count``
的落库在同一个事务里，那个事务属于调用方。
"""

from __future__ import annotations

import enum
import logging
import math
import random
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from app.models.ai_channel import ModelChannel

__all__ = [
    "CONSECUTIVE_FAILURE_THRESHOLD",
    "DEFAULT_COOLDOWN_SECONDS",
    "DEFAULT_MAX_COOLDOWN_SECONDS",
    "DEFAULT_PROBE_LEASE_SECONDS",
    "FAILURE_RATE_THRESHOLD",
    "MIN_FAILURE_RATE_SAMPLES",
    "RATE_WINDOW_SECONDS",
    "BreakerState",
    "CircuitBreaker",
    "FailureKind",
]

logger = logging.getLogger("kbsite.ai.gateway")

#: A3「连续 3 次失败」。
CONSECUTIVE_FAILURE_THRESHOLD: Final[int] = 3

#: A3「60s 内失败率 > 50%」。
FAILURE_RATE_THRESHOLD: Final[float] = 0.5

#: 上一条那个 60s 窗口。
RATE_WINDOW_SECONDS: Final[int] = 60

#: 失败率维度的最小样本量，见模块 docstring。
#:
#: 取 10：够大到「10 次里 6 次失败」足以说明通道有问题，又够小 —— 按
#: PROJECT_OVERVIEW §7「常态同时问 AI 的人不超过 5 个」，一条通道在 60s 窗口里
#: 攒够 10 个样本并不困难，门槛设高了失败率规则会形同虚设。
MIN_FAILURE_RATE_SAMPLES: Final[int] = 10

#: A3「Open 冷却 60s」的基础值。
DEFAULT_COOLDOWN_SECONDS: Final[float] = 60.0

#: 退避上限，见 :meth:`CircuitBreaker._cooldown_for`。
#:
#: A3 只说「指数退避加倍」没说封顶，但不封顶的后果是：十几次退避后冷却长到几小时，
#: 运营早忘了这条通道存在，而 I16 只会显示一个越来越大的「冷却剩余」。30 分钟是
#: 「足够长到不给上游添乱」与「短到运营还能想起来」的折中，写进假设清单。
DEFAULT_MAX_COOLDOWN_SECONDS: Final[float] = 1800.0

#: Half-Open 试探名额的租约，见模块 docstring。
#:
#: 必须大于 A2 允许的最长总超时（费曼 90s），否则一个正常的慢试探会在跑完之前
#: 被判为「失踪」，第二个试探请求被放出去 —— Half-Open 就不再是「只放 1 个」。
#: 120s 给 90s 留了 30s 余量。
DEFAULT_PROBE_LEASE_SECONDS: Final[float] = 120.0

#: 默认 jitter 比例（A3「加随机 jitter」）。
_DEFAULT_JITTER_RATIO: Final[float] = 0.2

#: 健康分：失败扣多少、成功回补多少。
_HEALTH_PENALTY: Final[int] = 10
_HEALTH_RECOVERY: Final[int] = 5

#: A8 降档的系数。与 A5 的 0.8 同值但含义不同：A5 是「留余量」，这里是「上游用
#: 429 告诉我们猜大了，砍到八成再试」。
_DOWNGRADE_RATIO: Final[float] = 0.8

#: 失败率窗口的条数上限，见 :meth:`CircuitBreaker._push`。
#:
#: 按 PROJECT_OVERVIEW §7 的量级（常态同时问 AI 的不超过 5 人）这个 deque 只有
#: 几十条，但它必须有界：J1 禁止任何无界增长，而窗口剪枝依赖「记录按时刻升序」，
#: 一旦有时钟回拨导致的乱序，光靠时间剪枝就兜不住了。
_MAX_WINDOW_SAMPLES: Final[int] = 5000


class BreakerState(enum.Enum):
    """熔断三态（A3）。"""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class FailureKind(enum.Enum):
    """一次失败的来源。

    分开是因为三件事各有各的下游：

    Attributes:
        LOCAL_QUEUED: **本地预判拦下**（A6）。A7 明写它不计入失败率、不触发熔断。
        UPSTREAM_429: 上游返回 429。计入失败，且是 A8 降档的唯一依据 —— 它意味着
            我们**猜错了上游能力**，与「上游自己坏了」不是一回事。
        UPSTREAM_5XX: 上游 5xx。计入失败（A9 的幂等可重试错误）。
        TIMEOUT: A2 的三层超时之一被触发。计入失败。
        CONNECT_ERROR: 连不上（含 DNS、TLS、连接被拒）。计入失败。
    """

    LOCAL_QUEUED = "local_queued"
    UPSTREAM_429 = "upstream_429"
    UPSTREAM_4XX = "upstream_4xx"
    UPSTREAM_5XX = "upstream_5xx"
    TIMEOUT = "timeout"
    CONNECT_ERROR = "connect_error"


#: 计入失败率的种类。**LOCAL_QUEUED 不在其中**，这是 A7 的字面要求。
#:
#: UPSTREAM_4XX 计入失败率是有意的：门禁 1 要「Key 故意填错 → 熔断触发」，而 Key
#: 错正是 401/403。它与 5xx 的区别只在**日志语义**（4xx 说明「我们的配置/请求
#: 错了」，5xx 说明「上游坏了」），对失败率的贡献一样。
_COUNTED_KINDS: Final[frozenset[FailureKind]] = frozenset(
    {
        FailureKind.UPSTREAM_429,
        FailureKind.UPSTREAM_4XX,
        FailureKind.UPSTREAM_5XX,
        FailureKind.TIMEOUT,
        FailureKind.CONNECT_ERROR,
    }
)


@dataclass(slots=True)
class _Sample:
    """失败率窗口里的一条记录。

    Attributes:
        at: 时刻（Unix 秒）。
        failed: 是否为失败。
    """

    at: float
    failed: bool


class CircuitBreaker:
    """一条通道的熔断器（A3）。

    **一条通道一个实例**，进程级常驻。构造时不碰数据库、不碰 Redis，所以它可以
    在每请求的热路径上被无成本地查询。
    """

    def __init__(
        self,
        *,
        cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
        max_cooldown_seconds: float = DEFAULT_MAX_COOLDOWN_SECONDS,
        probe_lease_seconds: float = DEFAULT_PROBE_LEASE_SECONDS,
        jitter_ratio: float = _DEFAULT_JITTER_RATIO,
        failure_threshold: int = CONSECUTIVE_FAILURE_THRESHOLD,
        rate_window_seconds: int = RATE_WINDOW_SECONDS,
        failure_rate_threshold: float = FAILURE_RATE_THRESHOLD,
        min_rate_samples: int = MIN_FAILURE_RATE_SAMPLES,
        rng: Callable[[], float] | None = None,
    ) -> None:
        """建熔断器。

        Args:
            cooldown_seconds: Open 的基础冷却（A3 的 60s）。
            max_cooldown_seconds: 指数退避的封顶。
            probe_lease_seconds: Half-Open 试探名额的租约，见模块 docstring。
            jitter_ratio: 抖动占冷却的比例。
            failure_threshold: A3「连续 N 次失败」的 N。
            rate_window_seconds: A3「N 秒内失败率」的窗口长度。
            failure_rate_threshold: A3 的失败率阈值。
            min_rate_samples: 失败率维度的最小样本量，见模块 docstring。
            rng: 抖动随机源，返回 ``[0, 1)``；``None`` 表示用 :func:`random.random`。
                **可注入是为了可测**：随机数不可注入就没法断言「加倍」与「有
                jitter」，见测试文件 docstring。

        Notes:
            后四个阈值做成参数而不是读模块常量，是 A13「不改代码即可线上调整」的
            要求：常量只是**默认值**，权威来源是 config。少了这层注入，运营改
            ``AI_BREAKER_FAILURE_THRESHOLD`` 会毫无作用，而测试照样全绿 —— 装配层
            测试（``tests/test_ai_gateway_wiring.py``）专门钉这件事。
        """
        self._cooldown_seconds = cooldown_seconds
        self._max_cooldown_seconds = max_cooldown_seconds
        self._probe_lease_seconds = probe_lease_seconds
        self._jitter_ratio = jitter_ratio
        self._failure_threshold = failure_threshold
        self._rate_window_seconds = rate_window_seconds
        self._failure_rate_threshold = failure_rate_threshold
        self._min_rate_samples = min_rate_samples
        self._rng: Callable[[], float] = rng if rng is not None else random.random

        self._state = BreakerState.CLOSED
        self._consecutive = 0
        self._rate_limited = 0
        self._health = 100
        #: 失败率窗口，双端队列按时刻升序，剪枝只需从头弹。
        self._window: deque[_Sample] = deque()
        self._cooldown_until = 0.0
        #: 连续第几次退避，成功后清零（见 :meth:`record_success`）。
        self._backoff_step = 0
        #: Half-Open 试探名额被取走的时刻；``None`` 表示名额空闲。
        self._probe_taken_at: float | None = None
        #: A8 已提示过的降档，元素为 ``(旧值, 新值)``。
        self._notices: dict[tuple[int, int], str] = {}

    # ------------------------------------------------------------------
    # 只读状态
    # ------------------------------------------------------------------
    @property
    def state(self) -> BreakerState:
        """当前三态之一。

        Returns:
            BreakerState: 状态。
        """
        return self._state

    @property
    def health_score(self) -> int:
        """健康分 0-100，供 I16 展示与落库。

        Returns:
            int: 当前健康分。
        """
        return self._health

    @property
    def failure_count(self) -> int:
        """窗口内的失败次数（**不含** LOCAL_QUEUED，A7）。

        这是**失败率**维度的分子，窗口滚动了才归零 —— 一次成功**不会**清空它，
        否则交替的「失败-成功-失败」永远攒不够失败率，A3 的第二个触发条件就废了。
        「连续失败」是另一回事，见 :attr:`consecutive_failures`。

        Returns:
            int: 失败数。
        """
        return sum(1 for sample in self._window if sample.failed)

    @property
    def success_count(self) -> int:
        """窗口内的成功次数。

        与 :attr:`failure_count` 对称，供 I16 的「成功数」列显示。同样只统计**窗口
        内**（60s）的样本，不是累计值 —— 累计值属于 ``model_channels.success_count``
        列，由 Celery 落库任务维护（本阶段未接，见交接文档的已知缺口）。两者语义
        不同：窗口值回答「现在这条通道稳不稳」，累计值回答「历史上成功过多少次」。
        I16 关心的是前者，所以后台状态读这个。

        Returns:
            int: 成功数。
        """
        return sum(1 for sample in self._window if not sample.failed)

    @property
    def consecutive_failures(self) -> int:
        """当前**连续**失败次数（A3 的第一个触发条件的计数器）。

        与 :attr:`failure_count` 分开：这个一次成功就清零，那个要等窗口滚过 60s。
        I16 若想显示「最近是否连续出错」读这个。

        Returns:
            int: 连续失败数。
        """
        return self._consecutive

    @property
    def rate_limited_count(self) -> int:
        """上游 429 的次数，A8 降档与 J9 的「429 率」告警都读它。

        Returns:
            int: 429 次数。
        """
        return self._rate_limited

    @property
    def downgrade_notices(self) -> list[str]:
        """A8 已发出的降档提示，供 I18 与日志核对。

        Returns:
            list[str]: 提示文本，按发生顺序。
        """
        return list(self._notices.values())

    def cooldown_remaining(self, *, now: float | None = None) -> float:
        """本轮冷却还剩多少秒（I16 的「冷却剩余」列）。

        Args:
            now: 当前时刻，默认取系统时间。

        Returns:
            float: 剩余秒数；未处于 Open 时为 0。
        """
        moment = time.time() if now is None else now
        return max(0.0, self._cooldown_until - moment)

    # ------------------------------------------------------------------
    # 判定
    # ------------------------------------------------------------------
    def can_accept(self, *, now: float | None = None) -> bool:
        """**只读地**报告当前能否接一个请求。

        与 :meth:`allow_request` 的唯一区别是**没有副作用**：不推进状态、不占用
        Half-Open 的试探名额。

        为什么必须有这个只读版本
        ----------------------
        A11 的路由排序要按可用性过滤通道。若排序时调 :meth:`allow_request`，那些
        「排进了候选但最终没被选中」的通道会白白烧掉试探名额 —— A3 明写 Half-Open
        只放 1 个试探请求，名额被排序消耗掉，真正的试探就永远发不出去，通道从此
        无法恢复。

        这种错误的隐蔽之处在于：功能测试全绿（路由结果一样对），只在生产中表现为
        「熔断的通道永远恢复不了」。

        Args:
            now: 当前时刻，默认取系统时间。

        Returns:
            bool: True 表示此刻派一个请求给它不会被立刻拒绝。
        """
        moment = time.time() if now is None else now

        if self._state is BreakerState.CLOSED:
            return True
        if self._state is BreakerState.OPEN:
            # 冷却已过 → allow_request 会推进到 Half-Open 并放行试探，所以答案是
            # 「能」。这里只报告，不真的推进。
            return moment >= self._cooldown_until
        # HALF_OPEN：名额空闲，或名额已被占用但租约已过期（试探请求失踪）。
        if self._probe_taken_at is None:
            return True
        return moment - self._probe_taken_at >= self._probe_lease_seconds

    def allow_request(self, *, now: float | None = None) -> bool:
        """当前是否放行一个请求。

        Args:
            now: 当前时刻，默认取系统时间。**做成参数**是因为冷却与租约都是时间
                判定，测试必须能精确控制时刻，否则只能靠 ``sleep`` 赌 —— 那会 flaky。

        Returns:
            bool: True 表示放行。副作用：冷却到期时会把状态推进到 Half-Open 并
            占用试探名额，所以这个方法**不是纯查询**，调用方放行后必须最终上报
            结果（:meth:`record_success` 或 :meth:`record_failure`）。
        """
        moment = time.time() if now is None else now

        # 判定复用只读的 can_accept，两处逻辑不会漂移；本方法只负责**副作用**。
        if not self.can_accept(now=moment):
            return False

        if self._state is BreakerState.OPEN:
            # 冷却已过：推进到 Half-Open 并占用试探名额。
            self._state = BreakerState.HALF_OPEN
            self._probe_taken_at = moment
            logger.info("熔断进入 Half-Open，放一个试探请求")
            return True

        if self._state is BreakerState.HALF_OPEN:
            if self._probe_taken_at is not None:
                # 走到这里说明租约已过期、上一个试探失踪（进程被 kill / finally
                # 没跑）。重新开放名额，否则这条通道会永久停摆且没有任何报错。
                logger.warning("Half-Open 试探请求超过租约未上报，重新开放试探名额")
            self._probe_taken_at = moment
            return True

        # CLOSED
        return True

    # ------------------------------------------------------------------
    # 上报
    # ------------------------------------------------------------------
    def record_success(self, *, now: float | None = None) -> None:
        """上报一次成功。

        Args:
            now: 当前时刻，默认取系统时间。
        """
        moment = time.time() if now is None else now
        self._consecutive = 0
        self._health = min(100, self._health + _HEALTH_RECOVERY)
        self._push(_Sample(at=moment, failed=False), now=moment)

        if self._state is BreakerState.HALF_OPEN:
            # 试探通过：恢复，并把退避倍数清零。不清零的话，一条曾经故障过、
            # 现已稳定运行数月的通道会在下一次抖动时直接冷却几百秒。
            self._state = BreakerState.CLOSED
            self._probe_taken_at = None
            self._backoff_step = 0
            self._cooldown_until = 0.0
            logger.info("熔断恢复 Closed")

    def record_failure(self, kind: FailureKind, *, now: float | None = None) -> None:
        """上报一次失败或一次本地排队。

        Args:
            kind: 失败来源。**LOCAL_QUEUED 不计入失败率、不触发熔断**（A7），
                也不打断「连续失败」计数 —— 它根本不是一次上游交互，若把它当成功
                处理，过载时「失败-排队-失败-排队」就永远凑不满连续 3 次，熔断器
                在最该生效的场景下反而失效。
            now: 当前时刻，默认取系统时间。
        """
        if kind not in _COUNTED_KINDS:
            # 目前只有 LOCAL_QUEUED 落在这里。用集合判定而不是 ``is LOCAL_QUEUED``，
            # 是为了让「哪些算失败」有唯一的字面来源：将来再加一种「不算失败」的
            # 来源，只改 _COUNTED_KINDS 即可，不必回来动这个 if。
            return

        moment = time.time() if now is None else now
        self._consecutive += 1
        self._health = max(0, self._health - _HEALTH_PENALTY)
        if kind is FailureKind.UPSTREAM_429:
            self._rate_limited += 1
        self._push(_Sample(at=moment, failed=True), now=moment)

        if self._state is BreakerState.HALF_OPEN:
            # 试探失败 → 回 Open 并加倍冷却（A3）。
            self._probe_taken_at = None
            self._open(now=moment)
            return

        if self._state is BreakerState.OPEN:
            # 已经 Open 了，只更新计数与冷却时刻，不重复触发告警。
            return

        if self._consecutive >= self._failure_threshold or self._rate_exceeded():
            self._open(now=moment)

    # ------------------------------------------------------------------
    # A8 降档
    # ------------------------------------------------------------------
    def downgrade_on_429(self, channel: ModelChannel) -> int:
        """按 A8 算出降档后的上游并发值，并记一条提示。

        A8 原文：「通道能力与官方公布值不符时，以首次探测到的真实 429 行为为准
        自动降档，并写日志提示我到后台改数」。数据库里写的
        ``upstream_max_concurrency`` 是我们**以为**的能力；上游用 429 说我们猜错
        了，那就以事实为准。

        Args:
            channel: 收到 429 的通道。

        Returns:
            int: 建议的新并发值，恒 ``>= 1``。**调用方负责持久化**（见模块
            docstring：这里不碰数据库）。
        """
        current = channel.upstream_max_concurrency
        lowered = max(1, math.floor(current * _DOWNGRADE_RATIO))

        pair = (current, lowered)
        if pair in self._notices:
            # 同一档位反复收到 429 只提示一次：一次配额故障会连着来几十个 429，
            # 逐条打提示的话运营看到第一条就会忽略后面的（与 A12 告警同理）。
            return lowered

        notice = (
            f"通道 {channel.name} 实测到上游 429，上游并发已自动降档 "
            f"{current} → {lowered}；请到后台「模型通道」页核对并改成实测值（A8）"
        )
        self._notices[pair] = notice
        # WARNING 而非 ERROR：这是自愈动作，不是故障；但必须显眼到运营会去改数。
        logger.warning(
            "ai_gateway_downgrade channel=%s from=%s to=%s", channel.name, current, lowered
        )
        return lowered

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    def _open(self, *, now: float) -> None:
        """进入 Open 并设好冷却。

        Args:
            now: 当前时刻。
        """
        self._state = BreakerState.OPEN
        self._backoff_step += 1
        cooldown = self._cooldown_for(self._backoff_step)
        self._cooldown_until = now + cooldown
        self._consecutive = 0
        logger.error(
            "熔断触发 → Open，冷却 %.1fs（第 %d 次退避）", cooldown, self._backoff_step
        )

    def _cooldown_for(self, step: int) -> float:
        """算第 ``step`` 次退避的冷却时长（A3：加倍 + jitter + 封顶）。

        Args:
            step: 第几次退避，从 1 开始。

        Returns:
            float: 冷却秒数。
        """
        # 2.0 而不是 2：typeshed 里 int.__pow__ 对可能为负的指数返回 Any（无法静态
        # 判定结果是 int 还是 float），Any 会顺着乘法一路污染到返回值，触发 mypy
        # 的 no-any-return。float.__pow__ 的返回类型是确定的。
        doubled = self._cooldown_seconds * (2.0 ** (step - 1))
        capped = min(doubled, self._max_cooldown_seconds)
        # jitter 的目的是**打散**多条通道同时 Half-Open 的时刻，避免它们一起把
        # 试探流量打向上游（惊群）。所以是加一个正的随机量，不是可正可负。
        jitter = capped * self._jitter_ratio * self._rng()
        return capped + jitter

    def _rate_exceeded(self) -> bool:
        """窗口内失败率是否超过 A3 的阈值（含最小样本门槛）。

        Returns:
            bool: True 表示该由失败率维度触发熔断。
        """
        total = len(self._window)
        if total < self._min_rate_samples:
            # 样本太少，失败率没有统计意义；小样本只由「连续 N 次」规则负责。
            return False
        failed = sum(1 for sample in self._window if sample.failed)
        return (failed / total) > self._failure_rate_threshold

    def _push(self, sample: _Sample, *, now: float) -> None:
        """把一条记录压进窗口，并剪掉窗口外的旧记录。

        Args:
            sample: 记录。
            now: 当前时刻。
        """
        self._window.append(sample)
        cutoff = now - self._rate_window_seconds
        # 双端队列按时刻升序，所以从头弹到第一个仍在窗口内的即可。
        while self._window and self._window[0].at < cutoff:
            self._window.popleft()
        # 窗口只保留窗口期内的记录。按 PROJECT_OVERVIEW §7 的量级（同时问 AI 的不
        # 超过 5 人）这个 deque 只有几十条，但它必须有界：J1 禁止任何无界增长，而
        # 时间剪枝依赖「记录按时刻升序」，一旦有时钟回拨导致的乱序，光靠时间剪枝
        # 就兜不住了。
        while len(self._window) > _MAX_WINDOW_SAMPLES:
            self._window.popleft()
