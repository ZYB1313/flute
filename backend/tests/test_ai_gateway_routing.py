"""A11 写死路由 + P1-1 交接警告的「跳过空 Key 通道」+ 拥堵度分配。

A11 原文只有两句
--------------
「费曼与命题模式优先 GLM-4.7-Flash（吃长上下文与出题质量），普通问答优先
GLM-4-Flash-250414；两者均不可用时才降级为拒答提示。」

本文件把它拆成三条可测的语义，每条都对应一个真实的错误做法：

1. **「优先」= 偏好排序，不是排他。** 后半句「两者均不可用时才降级为拒答」只有
   在「首选不可用时可以用另一个」的前提下才讲得通 —— 否则首选一挂就该直接拒答，
   根本不需要「两者均」这个措辞。所以 ``test_*_falls_back`` 那几条是 A11 的字面
   要求，不是我自己放宽的。
2. **不可用的定义包含「没配 Key」。** P1-1 交接文档第 4 节明写：网关必须跳过
   ``key_encrypted`` 为空的通道，否则空 Key 请求必失败、计入 ``fail_count``、
   连续 3 次熔断（A3）—— **自己把自己关掉**。种子数据的 Key 就是空串，所以这条
   不是理论风险，是第一次跑就会撞上的事。
3. **拥堵度分配。** 阶段短提示词要求「后续接入其余 AI 大模型时，根据拥堵程度
   自动分配」。A13 也说加付费模型只是加一行、不改代码。所以路由必须能处理它
   没听说过的 model 名，而不是只认那两个字符串。

排序为什么必须用非破坏性检查
--------------------------
:class:`CircuitBreaker.allow_request` 有副作用：它会把 OPEN 推进到 HALF_OPEN
并**占用试探名额**。排序阶段若调它，那些「排进了候选但最终没被选中」的通道会
白白烧掉试探名额 —— A3 明写 Half-Open 只放 1 个试探请求，名额被排序消耗掉，
真正的试探就永远发不出去。所以排序用 :meth:`CircuitBreaker.can_accept`（只读），
真正要用的那一个才走 ``allow_request``。
"""

from __future__ import annotations

import uuid

from app.models.ai_channel import ModelChannel
from app.services.ai_gateway.breaker import BreakerState, CircuitBreaker, FailureKind
from app.services.ai_gateway.routing import (
    MODEL_DEEPSEEK_FLASH,
    MODEL_FLASH_47,
    MODEL_FLASH_250414,
    NoChannelAvailable,
    RoutingMode,
    preferred_models_for,
    rank_candidates,
)

#: A4 种子的两行 model 名，与迁移 0010 的 ``_A4_SEED`` 逐字一致。
_SEED_47 = MODEL_FLASH_47
_SEED_250414 = MODEL_FLASH_250414


def _channel(
    *,
    model: str,
    name: str | None = None,
    enabled: bool = True,
    key: str = "encrypted-blob",
    base_url: str = "https://open.bigmodel.cn/api/paas/v4",
    upstream: int = 30,
    weight: int = 10,
    health: int = 100,
) -> ModelChannel:
    """造一个不落库的通道。

    Args:
        model: 上游模型标识。
        name: 通道名，默认随机（避免多个候选共用一个 id）。
        enabled: 启停开关。
        key: ``key_encrypted``。**默认给一个非空值** —— 种子数据的空串是被测
            对象，不该是测试脚手架的默认，否则每条测试都在无意中测同一件事。
        base_url: 上游根地址。
        upstream: 上游真实并发。
        weight: 权重。
        health: 健康分。

    Returns:
        ModelChannel: 瞬态实例，``id`` 已赋值。
    """
    channel = ModelChannel(
        name=name or f"{model}-{uuid.uuid4().hex[:6]}",
        provider="zhipu",
        model=model,
        base_url=base_url,
        key_encrypted=key,
        upstream_max_concurrency=upstream,
        weight=weight,
        enabled=enabled,
        health_score=health,
    )
    channel.id = uuid.uuid4()
    return channel


def _open_breaker() -> CircuitBreaker:
    """造一个已熔断（Open）的熔断器。

    Returns:
        CircuitBreaker: 处于 Open 且冷却未到的实例。
    """
    breaker = CircuitBreaker(rng=lambda: 0.0)
    now = 0.0
    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT, now=now)
    assert breaker.state is BreakerState.OPEN
    return breaker


def _rank(
    channels: list[ModelChannel],
    mode: RoutingMode,
    *,
    inflight: dict[uuid.UUID, int] | None = None,
    slots: dict[uuid.UUID, int] | None = None,
    breakers: dict[uuid.UUID, CircuitBreaker] | None = None,
    now: float = 0.0,
) -> list[ModelChannel]:
    """调 :func:`rank_candidates`，缺省参数给成「一切健康、毫无负载」。

    Args:
        channels: 候选通道。
        mode: 路由模式。
        inflight: 各通道在途数，默认全 0。
        slots: 各通道槽位数，默认全 24。
        breakers: 各通道熔断器，默认全 Closed。
        now: 判定时刻。冷却与试探租约都是时间判定，必须能精确控制。

    Returns:
        list[ModelChannel]: 排好序的候选。
    """
    return rank_candidates(
        channels,
        mode=mode,
        inflight=inflight or {},
        slots=slots or {channel.id: 24 for channel in channels},
        breakers=breakers or {},
        now=now,
    )


# ---------------------------------------------------------------------------
# A11：模式到首选模型的映射（写死在代码里，不是配置项）
# ---------------------------------------------------------------------------


def test_feynman_prefers_the_long_context_model() -> None:
    """费曼模式优先 GLM-4.7-Flash（A11：吃长上下文与出题质量）。"""
    flash47 = _channel(model=_SEED_47, upstream=1)
    flash250414 = _channel(model=_SEED_250414, upstream=30)

    ranked = _rank([flash250414, flash47], RoutingMode.FEYNMAN)

    assert ranked[0] is flash47


def test_quiz_prefers_the_long_context_model() -> None:
    """命题模式同样优先 GLM-4.7-Flash（A11 把费曼与命题并列）。"""
    flash47 = _channel(model=_SEED_47, upstream=1)
    flash250414 = _channel(model=_SEED_250414, upstream=30)

    ranked = _rank([flash250414, flash47], RoutingMode.QUIZ)

    assert ranked[0] is flash47


def test_chat_prefers_the_high_concurrency_model() -> None:
    """普通问答优先 GLM-4-Flash-250414（A11）。

    这条与上面两条的差别是**整个路由策略存在的理由**：1 并发的 4.7-Flash 若被
    普通问答占用，费曼与命题（A11 指定它俩优先用它）就会全部排队。把高并发的
    250414 留给问答，是在 1 并发这个硬约束下唯一的分配方式。
    """
    flash47 = _channel(model=_SEED_47, upstream=1)
    flash250414 = _channel(model=_SEED_250414, upstream=30)

    ranked = _rank([flash47, flash250414], RoutingMode.CHAT)

    assert ranked[0] is flash250414


def test_preference_is_by_model_not_by_row_order() -> None:
    """偏好按 ``model`` 匹配，与通道在列表里的顺序无关。

    排序若依赖输入顺序，那么 I16 里「加一行通道」就可能悄悄改变路由结果 ——
    而 A13 要求加一行只是扩容、不改行为。
    """
    flash47 = _channel(model=_SEED_47, upstream=1)
    flash250414 = _channel(model=_SEED_250414, upstream=30)

    assert _rank([flash47, flash250414], RoutingMode.FEYNMAN)[0] is flash47
    assert _rank([flash250414, flash47], RoutingMode.FEYNMAN)[0] is flash47


def test_the_non_preferred_model_still_appears_as_a_candidate() -> None:
    """「优先」不等于「只用」：次选必须仍在候选里（A11 后半句的前提）。"""
    flash47 = _channel(model=_SEED_47, upstream=1)
    flash250414 = _channel(model=_SEED_250414, upstream=30)

    ranked = _rank([flash47, flash250414], RoutingMode.FEYNMAN)

    assert len(ranked) == 2
    assert ranked[1] is flash250414


# ---------------------------------------------------------------------------
# A11：降级与拒答
# ---------------------------------------------------------------------------


def test_falls_back_to_the_other_model_when_the_preferred_one_is_disabled() -> None:
    """首选被停用 → 用次选，**不是**直接拒答（A11：两者均不可用才拒答）。"""
    flash47 = _channel(model=_SEED_47, upstream=1, enabled=False)
    flash250414 = _channel(model=_SEED_250414, upstream=30)

    ranked = _rank([flash47, flash250414], RoutingMode.FEYNMAN)

    assert ranked == [flash250414]


def test_falls_back_when_the_preferred_channel_is_circuit_open() -> None:
    """首选熔断中 → 用次选。

    这条是门禁 1 的「自动跳过」：Key 填错导致熔断后，网关必须跳过它继续服务，
    而不是把失败摆到用户面前。
    """
    flash47 = _channel(model=_SEED_47, upstream=1)
    flash250414 = _channel(model=_SEED_250414, upstream=30)

    ranked = _rank(
        [flash47, flash250414],
        RoutingMode.FEYNMAN,
        breakers={flash47.id: _open_breaker()},
    )

    assert ranked == [flash250414]


def test_refuses_only_when_every_channel_is_unusable() -> None:
    """两者均不可用 → 拒答（A11 的最后一档）。"""
    disabled = _channel(model=_SEED_47, enabled=False)
    open_breaker_channel = _channel(model=_SEED_250414)

    ranked = _rank(
        [disabled, open_breaker_channel],
        RoutingMode.CHAT,
        breakers={open_breaker_channel.id: _open_breaker()},
    )

    assert ranked == []


def test_refusal_message_is_human_readable_and_leaks_nothing() -> None:
    """拒答提示是人话，且不含 Key、base_url、model 名与 traceback（C7 + K4）。

    K4 禁止向前端暴露 traceback、HTTP 状态码原文与英文异常；C7 要求前端永不
    出现 Key 与 base_url。这条消息会原样显示给用户，所以必须两头都干净。
    """
    error = NoChannelAvailable()

    assert error.msg
    assert "glm" not in error.msg.lower()
    assert "http" not in error.msg.lower()
    assert "sk-" not in error.msg
    assert "Traceback" not in error.msg


# ---------------------------------------------------------------------------
# P1-1 交接警告：跳过没配 Key / 没配地址的通道
# ---------------------------------------------------------------------------


def test_channel_without_a_key_is_never_a_candidate() -> None:
    """``key_encrypted`` 为空的通道被跳过（P1-1 交接文档第 4 节的警告）。

    后果链是实的：空 Key 请求上游必然失败 → 计入 ``fail_count`` → 连续 3 次
    熔断（A3）→ **一条本来健康的通道被自己关掉**。而 A4 的种子数据 Key 就是空串，
    所以第一次跑网关就会撞上，不是理论风险。
    """
    no_key = _channel(model=_SEED_47, key="")
    with_key = _channel(model=_SEED_250414)

    ranked = _rank([no_key, with_key], RoutingMode.FEYNMAN)

    assert ranked == [with_key]


def test_channel_without_a_base_url_is_never_a_candidate() -> None:
    """``base_url`` 为空的通道被跳过（种子数据同样是空串）。

    没有地址就无从请求。若不跳过，httpx 会拿空 base_url 拼出 ``/chat/completions``
    这样的相对地址并抛错 —— 同样计入 fail_count、同样会熔断自己。
    """
    no_url = _channel(model=_SEED_47, base_url="")
    with_url = _channel(model=_SEED_250414)

    ranked = _rank([no_url, with_url], RoutingMode.FEYNMAN)

    assert ranked == [with_url]


def test_a_blank_key_of_whitespace_only_is_also_treated_as_missing() -> None:
    """只有空白的 Key 等同未配置。

    运营在 I16 的表单里误粘一个空格是很容易的事；``bool(" ")`` 为 True，只判
    非空会让这种通道通过筛选，然后照样失败、照样熔断自己。
    """
    blank = _channel(model=_SEED_47, key="   ")
    with_key = _channel(model=_SEED_250414)

    ranked = _rank([blank, with_key], RoutingMode.FEYNMAN)

    assert ranked == [with_key]


def test_seeding_state_of_both_channels_yields_no_candidates() -> None:
    """A4 的种子数据（两行都没配 Key 与 base_url）→ 候选为空 → 拒答。

    这条把上面几条串成运营真正会遇到的第一个状态：迁移刚跑完、后台还没填 Key。
    此时正确行为是**明确拒答**，而不是拿着空 Key 去撞上游然后把自己的两条通道
    全熔断 —— 后者会让「填完 Key 就好」变成「填完 Key 还得等冷却或手动重置」。
    """
    seed47 = _channel(model=_SEED_47, name="GLM-4.7-Flash", key="", base_url="", upstream=1)
    seed250414 = _channel(
        model=_SEED_250414, name="GLM-4-Flash-250414", key="", base_url="", upstream=30
    )

    assert _rank([seed47, seed250414], RoutingMode.CHAT) == []


# ---------------------------------------------------------------------------
# 拥堵度分配（阶段短提示词：后续接入其余大模型时按拥堵程度自动分配）
# ---------------------------------------------------------------------------


def test_same_model_picks_the_less_congested_channel() -> None:
    """同一 model 多行时，负载低的那行排前面（多 Key / 多账号轮询，C1）。

    这是「按拥堵程度自动分配」的最小形态。C1 说同一 model 允许多行，若排序不看
    负载，多行就毫无意义 —— 每次都会挑中同一行，另一行永远闲置，而前者一路
    吃到 429。
    """
    busy = _channel(model=_SEED_250414, name="busy")
    idle = _channel(model=_SEED_250414, name="idle")

    ranked = _rank(
        [busy, idle],
        RoutingMode.CHAT,
        inflight={busy.id: 20, idle.id: 2},
        slots={busy.id: 24, idle.id: 24},
    )

    assert ranked[0] is idle


def test_congestion_is_a_ratio_not_an_absolute_count() -> None:
    """拥堵看**占比**（在途 / 槽位），不是看在途的绝对数。

    一条 30 并发的通道在途 10 个是空闲（10/24 ≈ 42%），一条 1 并发的通道在途
    1 个是满载（1/1 = 100%）。若比绝对数，会得出「1 并发的更空闲」这种反直觉
    且危险的结论 —— 它其实已经满了，再发就是 429。
    """
    small = _channel(model=_SEED_250414, name="small", upstream=1)
    large = _channel(model=_SEED_250414, name="large", upstream=30)

    ranked = _rank(
        [small, large],
        RoutingMode.CHAT,
        inflight={small.id: 1, large.id: 10},
        slots={small.id: 1, large.id: 24},
    )

    assert ranked[0] is large


def test_a_channel_with_no_recorded_load_counts_as_idle() -> None:
    """没记到负载的通道视为空闲（占比 0），而不是被当成满载跳过。

    冷启动时 ``inflight`` 是空的。若把「查不到」当成「满」，那么进程刚起来的
    第一个请求就无通道可用 —— 而它本该是最容易成功的那个。
    """
    fresh = _channel(model=_SEED_250414)
    loaded = _channel(model=_SEED_250414)

    ranked = _rank(
        [loaded, fresh],
        RoutingMode.CHAT,
        inflight={loaded.id: 5},
        slots={loaded.id: 24, fresh.id: 24},
    )

    assert ranked[0] is fresh


def test_a_fully_loaded_channel_stays_a_candidate_but_ranks_last() -> None:
    """满载通道仍留在候选里，只排到最后。

    不能在排序阶段就剔除它：A6 的准入判定才是决定「排队还是放行」的地方，而
    排队需要一个具体通道来挂队列（A5 的「前面约 N 个请求」是按通道算的）。
    排序阶段剔除的话，所有通道都满载时候选会是空的，用户看到「拒答」而不是
    「排队」—— 那是把过载误报成故障。
    """
    full = _channel(model=_SEED_250414, name="full")
    free = _channel(model=_SEED_250414, name="free")

    ranked = _rank(
        [full, free],
        RoutingMode.CHAT,
        inflight={full.id: 24, free.id: 0},
        slots={full.id: 24, free.id: 24},
    )

    assert ranked == [free, full]


def test_an_unknown_model_added_later_is_still_routable() -> None:
    """将来加的第三个模型（路由表里没写过它）仍可被选中（A13 + 拥堵分配）。

    A13 要求「后期加付费模型只是加一行、不改代码」。若路由只认那两个硬编码的
    model 名，加一行就等于加了一行**永远选不中**的死数据 —— 而且不会报错，
    只会静默地一直用旧通道直到它们 429。
    """
    seed47 = _channel(model=_SEED_47, upstream=1)
    seed250414 = _channel(model=_SEED_250414, upstream=30)
    newcomer = _channel(model="some-future-paid-model", upstream=50)

    ranked = _rank([newcomer, seed47, seed250414], RoutingMode.CHAT)

    assert newcomer in ranked
    # 但两个已知模型仍按 A11 排在它前面：写死的偏好优先，新模型作为扩容兜底。
    assert ranked.index(newcomer) == 2


def test_unknown_models_are_ordered_among_themselves_by_congestion() -> None:
    """多个未知模型之间按拥堵度排序（这就是「根据拥堵程度自动分配」）。"""
    busy_new = _channel(model="new-a", name="busy-new", upstream=30)
    idle_new = _channel(model="new-b", name="idle-new", upstream=30)
    seed = _channel(model=_SEED_250414, upstream=30)

    ranked = _rank(
        [busy_new, seed, idle_new],
        RoutingMode.CHAT,
        inflight={busy_new.id: 20, idle_new.id: 1, seed.id: 0},
        slots={busy_new.id: 24, idle_new.id: 24, seed.id: 24},
    )

    # 已知的 250414 仍是 CHAT 的首选；两个新模型在其后按拥堵度排。
    assert ranked[0] is seed
    assert ranked[1] is idle_new
    assert ranked[2] is busy_new


def test_ranking_is_deterministic_when_everything_ties() -> None:
    """全平手时排序稳定，不随输入顺序或字典迭代顺序漂移。

    非确定性排序会造成最难查的一类 bug：同样的通道表，两次请求选中不同通道，
    负载分布随机，复现不了也解释不了。用 name 做最后的 tiebreak 保证可复现。
    """
    a = _channel(model=_SEED_250414, name="aaa")
    b = _channel(model=_SEED_250414, name="bbb")

    forward = _rank([a, b], RoutingMode.CHAT)
    backward = _rank([b, a], RoutingMode.CHAT)

    assert forward == backward


def test_healthier_channel_wins_a_congestion_tie() -> None:
    """负载相同时选健康分高的（I16 展示的那个分终于有了用途）。

    健康分是熔断器按失败历史算出来的，两条同样空闲的通道里，最近失败多的那条
    更可能再失败。不用它做 tiebreak 的话，这一列就只是个装饰数字。
    """
    sick = _channel(model=_SEED_250414, name="sick", health=40)
    healthy = _channel(model=_SEED_250414, name="healthy", health=100)

    ranked = _rank([sick, healthy], RoutingMode.CHAT)

    assert ranked[0] is healthy


def test_a_channel_whose_cooldown_has_expired_stays_a_candidate() -> None:
    """冷却已过的 Open 通道必须仍是候选，否则熔断永远恢复不了。

    这条钉住的是**恢复路径的可达性**：若把「非 Closed」一律剔除，那条通道就不
    会再收到任何请求，也就没有任何机会上报成功让它回到 Closed —— 一次抖动等于
    永久停用。注意此刻状态仍是 OPEN（排序只读，不推进状态，见下一条）。
    """
    recovering = _channel(model=_SEED_47, upstream=1)
    other = _channel(model=_SEED_250414, upstream=30)
    breaker = CircuitBreaker(cooldown_seconds=60.0, rng=lambda: 0.0)
    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT, now=0.0)
    assert breaker.state is BreakerState.OPEN

    ranked = _rank(
        [recovering, other],
        RoutingMode.FEYNMAN,
        breakers={recovering.id: breaker},
        now=61.0,
    )

    assert recovering in ranked
    # 排序只读：状态没被推进，试探名额也还在，真正的试探仍能被放出去。
    assert breaker.state is BreakerState.OPEN
    assert breaker.allow_request(now=61.0) is True


def test_a_half_open_channel_with_its_probe_in_flight_is_not_a_candidate() -> None:
    """Half-Open 且试探请求正在跑时，不再派新请求给它（A3：只放 1 个试探）。

    与上一条配对，也钉住 A3 在路由层的落地：恢复要可达，但同一时刻只能有一个
    试探。若这里放行，试探就名存实亡 —— 一批请求会同时涌向一条已知有问题的
    通道，失败面直接扩大。
    """
    probing = _channel(model=_SEED_47, upstream=1)
    other = _channel(model=_SEED_250414, upstream=30)
    breaker = CircuitBreaker(cooldown_seconds=60.0, rng=lambda: 0.0)
    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT, now=0.0)
    # 冷却已过，试探名额被真实地取走了（这才是 HALF_OPEN 的实际形态：
    # allow_request 把状态推进与占用名额做成同一步，不存在「HALF_OPEN 但名额空闲」）。
    assert breaker.allow_request(now=61.0) is True
    assert breaker.state is BreakerState.HALF_OPEN

    ranked = _rank(
        [probing, other],
        RoutingMode.FEYNMAN,
        breakers={probing.id: breaker},
        now=62.0,
    )

    assert ranked == [other]


def test_ranking_does_not_consume_the_probe_slot() -> None:
    """排序不得推进熔断状态、也不得占用试探名额（见模块 docstring）。

    这条钉住的是**副作用**，不是结果：排序用只读的 ``can_accept``，所以排完之后
    试探名额必须仍然可用。若实现里误用了 ``allow_request``，上面那两条的排序结果
    照样是对的、功能测试完全看不出来，只会在生产中表现为「熔断的通道永远恢复
    不了」—— 名额在排序阶段就被烧掉了。
    """
    recovering = _channel(model=_SEED_47, upstream=1)
    breaker = CircuitBreaker(cooldown_seconds=60.0, rng=lambda: 0.0)
    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT, now=0.0)

    # 冷却已过的时刻，且只有这一条通道：它必然被排进候选，排序必然真的访问过
    # 它的熔断器。这样才能证明「访问了但没有副作用」。
    ranked = _rank([recovering], RoutingMode.FEYNMAN, breakers={recovering.id: breaker}, now=61.0)
    assert ranked == [recovering]

    assert breaker.state is BreakerState.OPEN
    assert breaker.allow_request(now=61.0) is True


def test_empty_channel_table_yields_no_candidates() -> None:
    """通道表为空 → 候选为空（不抛异常，让上层走拒答）。"""
    assert _rank([], RoutingMode.CHAT) == []


def test_ranking_never_returns_a_disabled_channel() -> None:
    """停用的通道绝不出现在候选里，无论模式与负载如何。

    I16 的三个可操作项之一就是启停。若停用只在「首选」层面生效、次选里又冒出
    来，那个开关就不是开关了。
    """
    off = _channel(model=_SEED_250414, enabled=False)

    for mode in RoutingMode:
        assert _rank([off], mode) == []


# ---------------------------------------------------------------------------
# 站主要求：有请求排队时优先接入 DeepSeek，加快响应
# ---------------------------------------------------------------------------
#
# 为什么这不是「把付费通道放首位」
# ------------------------------
# 既有偏好表把付费通道放在每个模式的末尾，理由是「免费优先、付费兜底」的成本
# 取向。站主这次的诉求不是推翻它，而是补一个**它没覆盖的情形**：首选通道已经
# 满载、请求要在它上面排队（``ai_queue_wait_seconds`` 默认 30 秒），而付费通道
# 明明空闲。此时死守偏好顺序会让用户白等最多 30 秒，然后才落到那条一开始就能
# 立刻服务的通道 —— 排序键里偏好等级压过拥堵度，正是这个后果的来源。
#
# 所以规则是**条件性**的：只有首选确实要排队、且 DeepSeek 确实接得下时才提前。
# 都空闲时仍走免费通道（成本取向不变），都满载时仍按原偏好（不无谓花钱）。


def test_idle_deepseek_wins_over_a_saturated_preferred_channel() -> None:
    """首选满载、DeepSeek 空闲 → DeepSeek 排第一（站主：排队时优先接它）。

    会让这条测试失败的生产改动：把偏好等级继续放在拥堵度之前比较（即现状），
    或只在「首选被熔断」时才考虑付费通道 —— 满载不是熔断，通道是健康的，
    只是槽位用尽，现状会让请求在它上面等到 30 秒预算耗尽。
    """
    saturated = _channel(model=_SEED_250414, name="glm-full", upstream=30)
    deepseek = _channel(
        model=MODEL_DEEPSEEK_FLASH,
        name="deepseek-paid-fallback",
        base_url="https://api.deepseek.com",
        upstream=5,
        weight=30,
    )
    deepseek.tier = "paid"

    ranked = _rank(
        [saturated, deepseek],
        RoutingMode.CHAT,
        inflight={saturated.id: 24, deepseek.id: 0},
        slots={saturated.id: 24, deepseek.id: 4},
    )

    assert ranked[0] is deepseek
    # 免费通道仍在候选里：DeepSeek 万一失败，仍要能落回它而不是直接拒答。
    assert saturated in ranked


def test_the_rule_holds_for_every_routing_mode() -> None:
    """三个模式都适用（站主说的是「所有 AI 服务」，不只普通问答）。

    会让这条测试失败的生产改动：只给 CHAT 加这条例外，忘了费曼与命题 ——
    它们的首选是 1 并发的 4.7-Flash，最容易满载，恰恰是最需要这条规则的模式。
    """
    for mode in RoutingMode:
        preferred_model = preferred_models_for(mode)[0]
        saturated = _channel(model=preferred_model, name="glm-full", upstream=1)
        deepseek = _channel(
            model=MODEL_DEEPSEEK_FLASH,
            name="deepseek-paid-fallback",
            base_url="https://api.deepseek.com",
            upstream=5,
            weight=30,
        )
        deepseek.tier = "paid"

        ranked = _rank(
            [saturated, deepseek],
            mode,
            inflight={saturated.id: 1, deepseek.id: 0},
            slots={saturated.id: 1, deepseek.id: 4},
        )

        assert ranked[0] is deepseek, f"{mode} 没有让空闲的 DeepSeek 优先"


def test_free_channel_still_wins_when_nothing_is_queued() -> None:
    """都空闲时仍走免费通道（成本取向没被这次改动推翻）。

    会让这条测试失败的生产改动：无条件把 DeepSeek 提到偏好表首位。那样每次
    提问都花钱，而免费通道明明闲着 —— 站主要的是「排队时才优先」，不是「永远
    走付费」。这条与上一条互为正对照，缺了它就无法区分两种实现。
    """
    free = _channel(model=_SEED_250414, name="glm-free", upstream=30)
    deepseek = _channel(
        model=MODEL_DEEPSEEK_FLASH,
        name="deepseek-paid-fallback",
        base_url="https://api.deepseek.com",
        upstream=5,
        weight=30,
    )

    ranked = _rank([deepseek, free], RoutingMode.CHAT)

    assert ranked[0] is free


def test_deepseek_does_not_jump_a_queue_it_would_also_join() -> None:
    """DeepSeek 自己也满载时不提前（提前只是换个地方排队，白花钱）。

    会让这条测试失败的生产改动：只判断「首选满载」就把 DeepSeek 提到最前，
    不看它接不接得下。那样两条都满载时请求会先在付费通道排队、失败再回免费
    通道，既花了钱又没更快。
    """
    saturated = _channel(model=_SEED_250414, name="glm-full", upstream=30)
    deepseek_full = _channel(
        model=MODEL_DEEPSEEK_FLASH,
        name="deepseek-full",
        base_url="https://api.deepseek.com",
        upstream=5,
        weight=30,
    )

    ranked = _rank(
        [saturated, deepseek_full],
        RoutingMode.CHAT,
        inflight={saturated.id: 24, deepseek_full.id: 4},
        slots={saturated.id: 24, deepseek_full.id: 4},
    )

    assert ranked[0] is saturated


def test_an_unconfigured_deepseek_never_jumps_the_queue() -> None:
    """没填 Key 的 DeepSeek 不参与这条规则（种子行就是空 Key）。

    会让这条测试失败的生产改动：在 ``channel_is_configured`` 过滤之前就按
    model 名把 DeepSeek 提前。空 Key 通道请求必失败、计入 fail_count、连续
    三次把自己熔断 —— 这正是 P1-1 交接文档第 4 节警告的事。
    """
    saturated = _channel(model=_SEED_250414, name="glm-full", upstream=30)
    unconfigured = _channel(
        model=MODEL_DEEPSEEK_FLASH,
        name="deepseek-empty",
        key="",
        base_url="https://api.deepseek.com",
    )

    ranked = _rank(
        [saturated, unconfigured],
        RoutingMode.CHAT,
        inflight={saturated.id: 24},
        slots={saturated.id: 24, unconfigured.id: 4},
    )

    assert ranked == [saturated]


def test_a_tripped_deepseek_never_jumps_the_queue() -> None:
    """已熔断的 DeepSeek 不参与这条规则（不能把请求送去已知故障的通道）。

    会让这条测试失败的生产改动：把提前逻辑写在熔断过滤之前，或用
    ``allow_request`` 判定 —— 后者还会顺手烧掉试探名额（见模块 docstring）。
    """
    saturated = _channel(model=_SEED_250414, name="glm-full", upstream=30)
    deepseek = _channel(
        model=MODEL_DEEPSEEK_FLASH,
        name="deepseek-tripped",
        base_url="https://api.deepseek.com",
    )

    ranked = _rank(
        [saturated, deepseek],
        RoutingMode.CHAT,
        inflight={saturated.id: 24},
        slots={saturated.id: 24, deepseek.id: 4},
        breakers={deepseek.id: _open_breaker()},
    )

    assert ranked == [saturated]


def test_tier_paid_jumps_a_saturated_free_channel_even_for_an_unknown_model() -> None:
    """分类是通道属性：将来加的付费模型（路由表没写过）也享受排队提前。

    会让这条测试失败的生产改动：继续按 model 名认付费通道。那样 A13「加一行
    只是扩容」就失效 —— 新付费通道满载时永远排在免费后面白等 30 秒。
    """
    free = _channel(model=_SEED_250414, name="glm-full", upstream=30)
    paid_new = _channel(model="some-future-paid-model", name="new-paid", upstream=50)
    paid_new.tier = "paid"

    ranked = _rank(
        [free, paid_new],
        RoutingMode.CHAT,
        inflight={free.id: 24, paid_new.id: 0},
        slots={free.id: 24, paid_new.id: 40},
    )

    assert ranked[0] is paid_new


def test_tier_free_deepseek_row_is_not_treated_as_paid() -> None:
    """分类以通道行的 tier 为准：标成免费的 DeepSeek 行不享受提前。

    会让这条测试失败的生产改动：按 model 名（deepseek-flash）认付费。站主在
    后台把某条 DeepSeek 标成免费（比如赠送额度），它就该按免费对待。
    """
    free_glm = _channel(model=_SEED_250414, name="glm-full", upstream=30)
    free_ds = _channel(
        model=MODEL_DEEPSEEK_FLASH,
        name="deepseek-free-tier",
        base_url="https://api.deepseek.com",
    )
    free_ds.tier = "free"

    ranked = _rank(
        [free_glm, free_ds],
        RoutingMode.CHAT,
        inflight={free_glm.id: 24, free_ds.id: 0},
        slots={free_glm.id: 24, free_ds.id: 4},
    )

    # 两条都算免费：免费组里还有空位（free_ds），不触发「全满载才提前」。
    assert ranked[0] is free_glm


def test_partially_loaded_preferred_channel_is_not_treated_as_queued() -> None:
    """首选只是有点忙、还没满 → 不算排队，仍走免费通道。

    会让这条测试失败的生产改动：把判定写成「拥堵度 > 0」而不是「>= 1」。
    那样只要有一个在途请求就切付费，免费通道的 30 并发几乎永远用不上，
    成本取向被实质推翻，而用户并没有真的在排队。
    """
    busy_but_free = _channel(model=_SEED_250414, name="glm-busy", upstream=30)
    deepseek = _channel(
        model=MODEL_DEEPSEEK_FLASH,
        name="deepseek-paid-fallback",
        base_url="https://api.deepseek.com",
        upstream=5,
        weight=30,
    )

    ranked = _rank(
        [busy_but_free, deepseek],
        RoutingMode.CHAT,
        inflight={busy_but_free.id: 23, deepseek.id: 0},
        slots={busy_but_free.id: 24, deepseek.id: 4},
    )

    assert ranked[0] is busy_but_free
