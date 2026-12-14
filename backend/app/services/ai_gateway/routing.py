"""A11 写死路由：模式 → 偏好排序 → 拥堵度分配。

A11 原文
--------
「路由策略写死在代码里（不做后台可配项）：费曼与命题模式优先 GLM-4.7-Flash
（吃长上下文与出题质量），普通问答优先 GLM-4-Flash-250414；两者均不可用时才降级
为拒答提示。」

三条可测的语义（每条都对应一个真实错误做法）
--------------------------------------
1. **「优先」= 偏好排序，不是排他。** 后半句「两者均不可用时才降级为拒答」只有在
   「首选不可用时可以用另一个」的前提下才讲得通 —— 否则首选一挂就该直接拒答，
   根本不需要「两者均」这个措辞。所以首选不可用时会 fall back 到次选，这不是
   我自己放宽 A11，而是它的字面要求。
2. **「不可用」包含「没配 Key」。** P1-1 交接文档第 4 节明写：网关必须跳过
   ``key_encrypted`` 为空的通道，否则空 Key 请求必失败、计入 ``fail_count``、连续
   3 次熔断（A3）—— **自己把自己关掉**。A4 的种子数据 Key 就是空串，所以这是
   第一次跑就会撞上的事，不是理论风险。``base_url`` 空同理。
3. **拥堵度分配。** 阶段短提示词要求「后续接入其余 AI 大模型时，根据拥堵程度自动
   分配」，A13 要求加付费模型只是加一行、不改代码。所以本模块必须能处理它没听说
   过的 model 名，而不是只认那两个字符串 —— 否则新加的行会**永远选不中**，且不
   报错，只是静默地把旧通道一路吃到 429。

排序键（依次比较）
--------------
1. **A11 偏好等级**：首选 0、次选 1、其它（未写进路由表的模型）2。写死的偏好优先，
   新模型作为扩容兜底排在后面。
2. **拥堵度 = 在途 / 槽位**，升序。必须是**占比**而不是在途的绝对数：30 并发的
   通道在途 10 个是空闲（10/24 ≈ 42%），1 并发的通道在途 1 个是满载（1/1 = 100%）。
   比绝对数会得出「1 并发的更空闲」这种反直觉且危险的结论 —— 它其实已经满了。
3. **健康分**，降序。两条同样空闲的通道里，最近失败多的那条更可能再失败。不用它
   做 tiebreak 的话，I16 展示的 health_score 就只是个装饰数字。
4. **通道名**，升序。纯粹为了**确定性**：全平手时排序不得随输入顺序或字典迭代
   顺序漂移，否则同样的通道表两次请求选中不同通道，负载分布随机，复现不了也解释
   不了。

满载通道为什么仍留在候选里
----------------------
不能在排序阶段剔除满载通道：A6 的准入判定才是决定「排队还是放行」的地方，而排队
需要一个具体通道来挂队列（A5 的「前面约 N 个请求」是按通道算的）。排序阶段剔除的
话，所有通道都满载时候选会是空的，用户看到「拒答」而不是「排队」—— 那是把**过载**
误报成**故障**，两者的处置完全不同。

只读纪律
--------
本模块**只读**熔断器状态（:meth:`CircuitBreaker.can_accept`），绝不调
``allow_request``。后者会把 OPEN 推进到 HALF_OPEN 并占用那唯一的试探名额，于是
「排进候选但没被选中」的通道会白烧名额，熔断永远恢复不了。这个错误在功能测试里
完全看不出来（路由结果一样对），只在生产中显现。
"""

from __future__ import annotations

import enum
import uuid
from typing import Any

from app.core.errors import AppError, ErrorCode
from app.models.ai_channel import ModelChannel
from app.services.ai_gateway.breaker import CircuitBreaker

__all__ = [
    "MODEL_DEEPSEEK_FLASH",
    "MODEL_FLASH_47",
    "MODEL_FLASH_250414",
    "NoChannelAvailable",
    "RoutingMode",
    "channel_is_configured",
    "describe_status",
    "preferred_models_for",
    "rank_candidates",
]

#: A4 种子的两行 model 名，与迁移 0010 的 ``_A4_SEED`` 逐字一致。
MODEL_FLASH_47: str = "glm-4.7-flash"
MODEL_FLASH_250414: str = "glm-4-flash-250414"

#: 付费通道。站主要求「glm 不能用时优先用它」。
#:
#: 站主给的型号字面是 ``deepseek-v1-flash-1017``，但实测该标识在
#: ``api.deepseek.com`` 上**不被接受**（400/404 模型不存在），``GET /models``
#: 也只列出 ``deepseek-flash`` 与 ``deepseek-v4-pro``，且 ``deepseek-flash``
#: 真发一条 1-token 请求成功。所以入库与路由都用**实测可用**的标识；
#: 站主给的字面名记在通道行的 name 里供追溯。
MODEL_DEEPSEEK_FLASH: str = "deepseek-flash"


class RoutingMode(enum.Enum):
    """哪个功能在要通道。

    三个值对应 D8 说的三套 UI 与状态机：普通问答、命题、费曼。

    Attributes:
        CHAT: 普通问答。A11 优先 250414（30 并发，扛得住并发提问）。
        FEYNMAN: 费曼讲解。A11 优先 4.7-Flash（长上下文）。
        QUIZ: 命题测验。A11 与费曼并列，同样优先 4.7-Flash（出题质量）。
        SOLVE: 大题陪写（V2.0.3）。默认偏好与命题一致；站主可在后台为它
            指定专属通道/模型池，经 ``preference_override`` 覆盖默认偏好。
    """

    CHAT = "chat"
    FEYNMAN = "feynman"
    QUIZ = "quiz"
    SOLVE = "solve"


#: A11 的偏好表。**写死在代码里，不做后台可配项**（A11 原文括号里的要求，
#: 与 I16「路由、降级、配额全部写死在代码里，不做成可配置项」一致）。
#:
#: 顺序即优先级：列表第 0 项是首选。次选不是「凑数」，而是 A11「两者均不可用时才
#: 降级为拒答」这句话能成立的前提。
_PREFERENCE: dict[RoutingMode, tuple[str, ...]] = {
    # 付费通道放在**每个模式的末尾**：GLM 免费通道可用时不花钱，GLM 两条都
    # 熔断/禁用/限速时自动落到付费通道，而不是直接拒答。这正符合站主
    # 「glm 不能用的话优先使用」的诉求，也保住 A11「两者均不可用才拒答」。
    #
    # 反过来把付费放首位不符合「免费优先、付费兜底」的成本取向；站主要的是
    # 「不稳定时的后备」，不是「永远走付费」。
    RoutingMode.CHAT: (MODEL_FLASH_250414, MODEL_FLASH_47, MODEL_DEEPSEEK_FLASH),
    RoutingMode.FEYNMAN: (MODEL_FLASH_47, MODEL_FLASH_250414, MODEL_DEEPSEEK_FLASH),
    RoutingMode.QUIZ: (MODEL_FLASH_47, MODEL_FLASH_250414, MODEL_DEEPSEEK_FLASH),
    # V2.0.3：大题陪写默认与命题同序（出题质量优先）；后台「AI 大题陪写」页
    # 配置的专属通道/模型池经 rank_candidates(preference_override=...) 覆盖。
    RoutingMode.SOLVE: (MODEL_FLASH_47, MODEL_FLASH_250414, MODEL_DEEPSEEK_FLASH),
}


class NoChannelAvailable(AppError):
    """所有通道都不可用（A11 的最后一档：降级为拒答提示）。

    继承 :class:`AppError` 而不是自己发明一套异常，是为了让既有的统一错误处理
    （:mod:`app.core.errors`）把它渲染成 ``{code, msg, trace_id}``：K4 禁止向前端
    暴露 traceback、HTTP 状态码原文与英文异常，走既有管道就自动满足。

    用 503 而不是 502：503 是「服务暂时不可用」，符合「稍后重试」的处置；502 会让
    前端以为是上游网关坏了，而真实原因可能是运营还没在 I16 填 Key。
    """

    code = ErrorCode.SERVICE_UNAVAILABLE
    status_code = 503
    #: C7 要求前端永不出现 Key 与 base_url；这里连 model 名也不给 —— 用户看到
    #: 「glm-4.7-flash 不可用」没有任何可操作的下一步，只会去搜这个模型名。
    default_msg = "AI 服务暂时不可用，请稍后重试"


def preferred_models_for(mode: RoutingMode) -> tuple[str, ...]:
    """返回一个模式的模型偏好顺序（首选在前）。

    暴露出来是为了让 I16 的只读展示页与测试能核对路由表，而不是去猜。

    Args:
        mode: 路由模式。

    Returns:
        tuple[str, ...]: model 名，按优先级降序。
    """
    return _PREFERENCE[mode]


def channel_is_configured(channel: ModelChannel) -> bool:
    """判断一条通道是否「配置完整、可以真的发请求」。

    Args:
        channel: 通道行。

    Returns:
        bool: True 表示 enabled 且 Key 与 base_url 都已填。
    """
    if not channel.enabled:
        return False
    # strip 后再判空：运营在 I16 表单里误粘空格是很容易的事，而 ``bool(" ")`` 为
    # True，只判非空会让这种通道通过筛选，然后照样请求失败、照样熔断自己。
    if not channel.key_encrypted.strip():
        return False
    return bool(channel.base_url.strip())


def describe_status(
    channels: list[ModelChannel],
    gateway: Any,
    *,
    global_valve: int,
    now: float,
) -> dict[str, Any]:
    """Merge channel rows with live gateway state into the shape the console renders.

    这是一个**纯函数**：只读传入的通道行与网关单例，不碰数据库、不发请求。它原本
    挂在 ``admin/ai_status.py`` 的 HTTP 端点里；该端点前端零调用已移除，但函数本身
    仍是「Key 填错后实时可见失败计数」「不泄漏 Key/base_url」等门禁的测试对象，
    故迁到路由层（它本就依赖本模块的 :func:`channel_is_configured`），与判定逻辑
    同处一地，避免两处定义漂移。

    Args:
        channels: **全部**通道行（含停用与未配 Key 的）。
        gateway: 网关单例，用来读熔断器、降级态与告警。
        global_valve: A5 的动态全局阀（各 enabled 通道槽位之和）。由调用方传入而
            不是在这里重算：算它需要槽位与降级态，网关已经算过一次了。
        now: 当前时刻（单调秒），用来算冷却剩余。**由调用方给定**，否则这个函数
            就没法测（冷却剩余依赖时刻，靠真实时钟只能 sleep 着赌）。

    Returns:
        dict[str, Any]: ``{degraded, alerts, global_valve, channels}``。
        ``channels`` 每项只含展示列与运行时健康态，**绝不含** Key 与 base_url（C7）。
    """
    rows: list[dict[str, Any]] = []
    for channel in channels:
        breaker = gateway.breaker_for(channel.id)
        if breaker is None:
            # 还没跑过任何请求的通道：显示为 Closed / 0 失败，健康分取库里的镜像值。
            # 不能显示成 Open —— 那会让运营以为刚加的通道是坏的。
            state = "closed"
            success_count = 0
            fail_count = 0
            rate_limited = 0
            health = channel.health_score
            cooldown = 0.0
        else:
            state = breaker.state.value
            # 读熔断器的**活动窗口**计数，不读 ``channel.fail_count`` 列：DB 列是
            # 累计镜像（由 Celery 落库），刚发生的失败它还没反映；熔断器窗口每次
            # 交互即时更新，才是「实时」。窗口只有 60s（A3），是「最近一分钟的成败」。
            success_count = breaker.success_count
            fail_count = breaker.failure_count
            rate_limited = breaker.rate_limited_count
            health = breaker.health_score
            cooldown = breaker.cooldown_remaining(now=now)

        rows.append(
            {
                "id": str(channel.id),
                "name": channel.name,
                "provider": channel.provider,
                "model": channel.model,
                "weight": channel.weight,
                "enabled": channel.enabled,
                "upstream_max_concurrency": channel.upstream_max_concurrency,
                "upstream_max_rpm": channel.upstream_max_rpm,
                "upstream_max_tpm": channel.upstream_max_tpm,
                "success_count": success_count,
                "fail_count": fail_count,
                "state": state,
                "health_score": health,
                "cooldown_remaining_seconds": round(cooldown, 1),
                "rate_limited_count": rate_limited,
                "suggested_upstream_concurrency": gateway.suggested_concurrency(channel),
                "usable": channel_is_configured(channel),
                "key_configured": bool((channel.key_encrypted or "").strip()),
                # 刻意**不含** base_url 与 key_encrypted（C7）。
            }
        )

    return {
        "degraded": bool(gateway.degraded),
        "alerts": [
            {
                "reason": alert.reason,
                "raised_at": alert.raised_at,
                "recovered": alert.recovered,
            }
            for alert in gateway.alerts
        ],
        "global_valve": global_valve,
        "channels": rows,
    }


def _congestion(
    channel: ModelChannel,
    inflight: dict[uuid.UUID, int],
    slots: dict[uuid.UUID, int],
) -> float:
    """算一条通道的拥堵度（在途 / 槽位），供排序用。

    Args:
        channel: 通道。
        inflight: 各通道在途数。
        slots: 各通道槽位数。

    Returns:
        float: 拥堵占比，``[0, +∞)``。**查不到在途数时返回 0**（视为空闲）：冷启动
        时 ``inflight`` 是空的，若把「查不到」当成「满」，进程刚起来的第一个请求
        就无通道可用 —— 而它本该是最容易成功的那个。
    """
    capacity = slots.get(channel.id, 0)
    if capacity <= 0:
        # 槽位未知或为 0：无从算占比。给一个中性的高值让它排后，但不剔除 ——
        # 剔除等于把配置不全的通道变成故障，而 A5 的槽位是每次动态算的，
        # 调用方没传只是暂时的。
        return 1.0
    return inflight.get(channel.id, 0) / capacity


def rank_candidates(
    channels: list[ModelChannel],
    *,
    mode: RoutingMode,
    inflight: dict[uuid.UUID, int],
    slots: dict[uuid.UUID, int],
    breakers: dict[uuid.UUID, CircuitBreaker],
    now: float,
    preference_override: tuple[str, ...] | None = None,
) -> list[ModelChannel]:
    """按 A11 偏好与拥堵度给可用通道排序。

    在 A11 之上有一条**条件性例外**（站主要求：接入时分免费/付费模型，有请求
    排队时优先接入付费通道）：当可用的**免费**通道（``tier != "paid"``）全部
    满载、而付费通道尚有空位时，把付费提到最前，免得请求在免费通道上白等
    ``ai_queue_wait_seconds``（默认 30 秒）才落到一条从一开始就接得下的通道。
    都空闲时仍走免费通道，都满载时仍按原偏好 ——
    见 :func:`_should_prefer_paid_when_queued`。

    Args:
        channels: 全部通道行（含 disabled 的，由本函数过滤）。
        mode: 哪个功能在要通道。
        inflight: 各通道当前在途数，键为通道 id。
        slots: 各通道槽位数（A5），键为通道 id。
        breakers: 各通道熔断器。**缺失视为 Closed** —— 通道刚建、还没跑过任何请求
            时没有熔断器实例，此时它显然是可用的。
        now: 判定时刻。冷却与试探租约都是时间判定，必须由调用方给定，否则测试
            只能靠 ``sleep`` 赌，会 flaky。
        preference_override: V2.0.3 后台可配的偏好覆盖（大题陪写专属通道/模型池）。
            非 None 时整体替代 ``_PREFERENCE[mode]``；调用方负责把默认偏好拼在
            覆盖项之后，保证「首选不可用可降级」的 A11 语义不被覆盖破坏。
            None（默认）时行为与 A11 写死路由完全一致。

    Returns:
        list[ModelChannel]: 排好序的可用候选。**可能为空列表**（调用方据此抛
        :class:`NoChannelAvailable`），本函数自己不抛 —— 排序是纯函数，把「空候选
        意味着什么」的语义留给调用方，它才知道该拒答还是该排队。
    """
    preference = preference_override if preference_override is not None else _PREFERENCE[mode]
    usable: list[ModelChannel] = []

    for channel in channels:
        if not channel_is_configured(channel):
            continue
        breaker = breakers.get(channel.id)
        # 只读检查，见模块 docstring 的「只读纪律」。
        if breaker is not None and not breaker.can_accept(now=now):
            continue
        usable.append(channel)

    # 站主要求：**有请求排队时优先接入付费通道（DeepSeek）**，加快响应；
    # 且分类以通道行的 ``tier`` 为准（后台新增通道时选定免费/付费）。
    #
    # 为什么需要这条例外：排序键里偏好等级压过拥堵度，所以一条**满载**的免费
    # 通道仍然排在空闲的付费通道之前。而满载意味着请求要挂在它的队列上等
    # （``ai_queue_wait_seconds`` 默认 30 秒），等预算耗尽才轮到付费通道 ——
    # 那条通道从第一秒起就接得下。用户白等半分钟，纯粹是排序造成的。
    #
    # 为什么是条件性的、不是把付费放首位：都空闲时仍走免费（成本取向不变），
    # 都满载时仍按原偏好（提前只是换个地方排队，白花钱）。只有「免费确实要
    # 排队」且「付费确实接得下」两个条件同时成立才提前。
    #
    # 放在过滤**之后**是必须的：空 Key 与已熔断的通道已被剔除，所以它们不可能
    # 借这条规则被选中（空 Key 请求必失败并把自己熔断，P1-1 交接文档第 4 节）。
    jump_ahead = _should_prefer_paid_when_queued(usable, inflight, slots)

    def sort_key(channel: ModelChannel) -> tuple[int, int, float, int, str]:
        """排序键，五项依次比较。

        Args:
            channel: 通道。

        Returns:
            tuple[int, int, float, int, str]: ``(排队让位标记, 偏好等级, 拥堵度,
            负健康分, 名字)``。健康分取负是因为要**降序**（分高的在前），而元组
            比较是升序的。
        """
        try:
            rank = preference.index(channel.model)
        except ValueError:
            # 路由表里没有的模型（A13：将来加的付费模型）→ 排在两个已知模型之后。
            # 不能剔除它，否则「加一行」就是加一行永远选不中的死数据。
            rank = len(preference)
        return (
            0 if (jump_ahead and channel.tier == "paid") else 1,
            rank,
            _congestion(channel, inflight, slots),
            -channel.health_score,
            channel.name,
        )

    return sorted(usable, key=sort_key)


def _should_prefer_paid_when_queued(
    usable: list[ModelChannel],
    inflight: dict[uuid.UUID, int],
    slots: dict[uuid.UUID, int],
) -> bool:
    """判断「免费要排队、而付费通道接得下」是否同时成立。

    分类以通道行的 ``tier`` 为准（后台新增时选定），不再按 model 名认付费 ——
    这样 A13「将来加付费模型只是加一行」也享受排队提前，而标成免费的 DeepSeek
    行（比如赠送额度）则按免费对待。

    只在两个条件都成立时返回 True，这样调用方才敢把付费通道提到最前：

    1. **每一条可用的免费通道都已满载**（拥堵度 >= 1）。只要还有一条免费通道
       接得下，就不该花钱 —— 站主要的是「排队时优先」，不是「永远走付费」。
       用 ``>= 1`` 而不是 ``> 0``：有点忙但没满不构成排队，否则一个在途请求就
       切付费，免费通道的并发额度几乎永远用不上。
    2. **至少有一条付费通道尚未满载**。它自己也满的话，提前只是换个地方排队，
       既花了钱又没更快。

    Args:
        usable: 已过滤掉未配置与已熔断的通道。
        inflight: 各通道在途数。
        slots: 各通道槽位数。

    Returns:
        bool: True 表示应把付费通道提到候选最前。
    """
    free = [channel for channel in usable if channel.tier != "paid"]
    # 免费通道一条可用的都没有（全熔断/全没配 Key）：原有的偏好排序已经会把
    # 付费排在前面，不需要这条例外，也不该由它来改变语义。
    if not free:
        return False
    if any(_congestion(channel, inflight, slots) < 1.0 for channel in free):
        return False
    return any(
        channel.tier == "paid" and _congestion(channel, inflight, slots) < 1.0
        for channel in usable
    )
