"""A13：网关阈值必须走环境变量，不改代码即可线上调整。

为什么不能只断言「字段存在」
--------------------------
A13 的原话是「所有阈值走环境变量或 config 表，**不改代码即可线上调整**」。字段
存在不等于能调：pydantic-settings 的字段名到环境变量的映射是可以被打破的（拼错
名字、加了 ``alias``、或者 ``case_sensitive`` 变了）。所以每条都**真的从环境变量
构造一次 Settings**，断言值被读进去了。

为什么还要断言默认值等于 A 组条款的数字
------------------------------------
:mod:`app.services.ai_gateway.stream` 里有一组模块常量（``CONNECT_TIMEOUT_SECONDS``
等），是 A2 的字面数字；config 里又有一组默认值。**两处必须一致**，否则会出现
「config 说 5s、代码说 6s」的漂移，而漂移的方向取决于谁读谁 —— 这种 bug 在测试
里看不出来，只在生产里表现为超时行为与文档不符。所以这里直接拿服务层的常量来比。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.services.ai_gateway.breaker import (
    CONSECUTIVE_FAILURE_THRESHOLD,
    DEFAULT_COOLDOWN_SECONDS,
    DEFAULT_MAX_COOLDOWN_SECONDS,
    DEFAULT_PROBE_LEASE_SECONDS,
    FAILURE_RATE_THRESHOLD,
    RATE_WINDOW_SECONDS,
)
from app.services.ai_gateway.capacity import DEFAULT_CONCURRENCY_BUDGET
from app.services.ai_gateway.gateway import DEFAULT_QUEUE_WAIT_SECONDS, MAX_RETRIES
from app.services.ai_gateway.stream import (
    CONNECT_TIMEOUT_SECONDS,
    FEYNMAN_TOTAL_TIMEOUT_SECONDS,
    FIRST_BYTE_TIMEOUT_SECONDS,
    TOTAL_TIMEOUT_SECONDS,
)


def _settings(monkeypatch: pytest.MonkeyPatch, **env: str) -> Settings:
    """把 ``env`` 设成**真实的环境变量**，再构造一个 Settings。

    为什么必须走真环境变量，而不是 ``Settings(**env)``
    ------------------------------------------------
    初版这里写的是 ``Settings(**env)``，把 ``AI_TOTAL_TIMEOUT_SECONDS="45"`` 当
    构造参数传进去。那样**测不到任何东西**：pydantic-settings 的 init 关键字参数
    是按**字段名**匹配的，大写的 ``AI_TOTAL_TIMEOUT_SECONDS`` 不等于字段名
    ``ai_total_timeout_seconds``，于是它变成一个未知参数，而本项目的
    ``model_config`` 设了 ``extra="ignore"`` —— 它被**静默丢弃**，Settings 拿到
    的是默认值。测试于是变成「断言默认值等于默认值」，A13 的「不改代码即可线上
    调整」完全没被验证。

    A13 说的「走环境变量」是运维在 ``.env`` / 容器环境里写 ``AI_TOTAL_TIMEOUT_SECONDS=45``
    这条路，所以只能真的设进环境去测。

    Args:
        monkeypatch: pytest 的夹具，测试结束自动还原环境。
        **env: 环境变量键值（大写下划线形式，与运维实际写法一致）。

    Returns:
        Settings: 新构造的实例。
    """
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    # _env_file=None：项目根有 .env，若不显式排除，开发机上的 .env 会与这里设的
    # 变量竞争，测试就变成「测开发机的 .env」而不是「测配置映射」。
    # 环境变量的优先级高于 .env，但显式排除能让意图更清楚。
    return Settings(_env_file=None)  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# A2：三层超时
# ---------------------------------------------------------------------------


def test_timeout_defaults_match_the_a2_numbers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """默认值就是 A2 的三个数：连接 5s / 首字 6s / 总 60s / 费曼 90s。

    直接与服务层常量比对（见模块 docstring：两处必须一致）。
    """
    settings = _settings(monkeypatch)

    assert settings.ai_connect_timeout_seconds == CONNECT_TIMEOUT_SECONDS == 5.0
    assert settings.ai_first_byte_timeout_seconds == FIRST_BYTE_TIMEOUT_SECONDS == 6.0
    assert settings.ai_total_timeout_seconds == TOTAL_TIMEOUT_SECONDS == 60.0
    assert settings.ai_feynman_timeout_seconds == FEYNMAN_TOTAL_TIMEOUT_SECONDS == 90.0


def test_timeouts_can_be_changed_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """三层超时都能用环境变量改（A13「不改代码即可线上调整」）。

    费曼这里填 100 而不是更大：``_guard_ai_gateway_timeouts`` 要求 Half-Open 试探
    租约（默认 120s）必须**大于**最长的总超时，所以费曼超时的可调上限被租约绑住。
    要填 120 以上就得同时调大 ``AI_BREAKER_PROBE_LEASE_SECONDS`` —— 那个耦合由
    下面那条租约测试专门钉住。
    """
    settings = _settings(
        monkeypatch,
        AI_CONNECT_TIMEOUT_SECONDS="2.5",
        AI_FIRST_BYTE_TIMEOUT_SECONDS="3.5",
        AI_TOTAL_TIMEOUT_SECONDS="45",
        AI_FEYNMAN_TIMEOUT_SECONDS="100",
    )

    assert settings.ai_connect_timeout_seconds == 2.5
    assert settings.ai_first_byte_timeout_seconds == 3.5
    assert settings.ai_total_timeout_seconds == 45.0
    assert settings.ai_feynman_timeout_seconds == 100.0


# ---------------------------------------------------------------------------
# A3：熔断
# ---------------------------------------------------------------------------


def test_breaker_defaults_match_the_a3_numbers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """熔断默认值就是 A3 的数：连续 3 次 / 60s 内 >50% / 冷却 60s。"""
    settings = _settings(monkeypatch)

    assert settings.ai_breaker_failure_threshold == CONSECUTIVE_FAILURE_THRESHOLD == 3
    assert settings.ai_breaker_rate_window_seconds == RATE_WINDOW_SECONDS == 60
    assert settings.ai_breaker_failure_rate == FAILURE_RATE_THRESHOLD == 0.5
    assert settings.ai_breaker_cooldown_seconds == DEFAULT_COOLDOWN_SECONDS == 60.0
    assert settings.ai_breaker_max_cooldown_seconds == DEFAULT_MAX_COOLDOWN_SECONDS == 1800.0
    assert settings.ai_breaker_probe_lease_seconds == DEFAULT_PROBE_LEASE_SECONDS == 120.0


def test_breaker_thresholds_can_be_changed_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """熔断阈值都能用环境变量改（A13）。"""
    settings = _settings(
        monkeypatch,
        AI_BREAKER_FAILURE_THRESHOLD="5",
        AI_BREAKER_RATE_WINDOW_SECONDS="30",
        AI_BREAKER_FAILURE_RATE="0.7",
        AI_BREAKER_COOLDOWN_SECONDS="15",
    )

    assert settings.ai_breaker_failure_threshold == 5
    assert settings.ai_breaker_rate_window_seconds == 30
    assert settings.ai_breaker_failure_rate == 0.7
    assert settings.ai_breaker_cooldown_seconds == 15.0


# ---------------------------------------------------------------------------
# A5 / A9：并发预算与重试
# ---------------------------------------------------------------------------


def test_concurrency_budget_defaults_to_the_capacity_module_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """并发预算默认值与 capacity 模块一致（同一件事不能有两个数）。"""
    settings = _settings(monkeypatch)
    assert settings.ai_gateway_concurrency_budget == DEFAULT_CONCURRENCY_BUDGET == 64


def test_retry_and_queue_defaults_match_the_modules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """重试次数与排队预算的默认值与服务层常量一致。"""
    settings = _settings(monkeypatch)

    assert settings.ai_max_retries == MAX_RETRIES == 2
    assert settings.ai_queue_wait_seconds == DEFAULT_QUEUE_WAIT_SECONDS == 30.0


def test_budget_retry_and_queue_can_be_changed_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """并发预算、重试次数、排队等待都能用环境变量改（A13）。"""
    settings = _settings(
        monkeypatch,
        AI_GATEWAY_CONCURRENCY_BUDGET="32",
        AI_MAX_RETRIES="1",
        AI_QUEUE_WAIT_SECONDS="10",
    )

    assert settings.ai_gateway_concurrency_budget == 32
    assert settings.ai_max_retries == 1
    assert settings.ai_queue_wait_seconds == 10.0


# ---------------------------------------------------------------------------
# 取值范围守卫：填错不该让网关裸奔或停摆
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env_key", "bad_value", "why"),
    [
        # 总超时 0 → 每个请求立刻超时，全站 AI 不可用，且不报错（只表现为一直排队）。
        ("AI_TOTAL_TIMEOUT_SECONDS", "0", "0 秒超时等于全站不可用"),
        # 并发预算 0 → A5 全局阀变 0 → 所有请求被拒，同样不报错。
        ("AI_GATEWAY_CONCURRENCY_BUDGET", "0", "预算 0 等于停摆而非保守"),
        # A9 的字面要求是「最多 2 次」，调大即违反 A9，而违反不会有任何报错。
        ("AI_MAX_RETRIES", "9", "A9 的上限是 2 次"),
        # 失败率 0 → 任何失败都熔断（一次抖动就关掉通道）。
        ("AI_BREAKER_FAILURE_RATE", "0", "失败率 0 等于一次抖动就熔断"),
        # 失败率 > 1 永远达不到 → 悄悄关掉 A3 的失败率维度。
        ("AI_BREAKER_FAILURE_RATE", "1.5", "失败率 >1 等于关掉该维度"),
        # 冷却 0 → 熔断形同虚设，Open 立刻回到 Half-Open。
        ("AI_BREAKER_COOLDOWN_SECONDS", "0", "冷却 0 等于没有熔断"),
        # 试探租约小于最长总超时（费曼 90s）→ 慢试探会被误判失踪，
        # 第二个试探被放出去，Half-Open 不再是「只放 1 个」（A3）。
        ("AI_BREAKER_PROBE_LEASE_SECONDS", "10", "租约短于总超时会破坏只放 1 个试探"),
    ],
)
def test_absurd_values_are_rejected_at_startup(
    monkeypatch: pytest.MonkeyPatch, env_key: str, bad_value: str, why: str
) -> None:
    """把阈值填成荒谬值时**启动即失败**，而不是带着它上线。

    这与 ``_guard_production`` 是同一个思路：这些值的共同点是**填错了不会报错**，
    只会让 AI 功能以一种看起来像「上游很慢」或「一直排队」的方式静默失效，而运营
    是前端小白（PROJECT_OVERVIEW §8），定位不了这类问题。

    参数化而不是一个测试里连写四个 ``with pytest.raises``：后者共用一份环境，
    前一个块设的变量会残留到后一个块，于是后面的断言会因为**错误的字段**而通过
    —— 一个典型的假绿。参数化让每个用例拿到独立的 monkeypatch。

    Args:
        monkeypatch: 独立的环境夹具。
        env_key: 要填坏的环境变量名。
        bad_value: 荒谬值。
        why: 这个值为什么荒谬（进失败消息，便于定位）。
    """
    # ``(?i)``：字段级校验（如 AI_TOTAL_TIMEOUT_SECONDS=0 撞 gt=0）的错误里是小写
    # 字段名 ai_total_timeout_seconds，而 model_validator（费曼/租约那两条）的错误里
    # 是我写的大写环境变量名。两种都要匹配，所以大小写不敏感。
    with pytest.raises(ValidationError, match="(?i)ai_"):
        _settings(monkeypatch, **{env_key: bad_value})


def test_feynman_timeout_must_not_be_shorter_than_the_normal_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """费曼总超时不得短于普通总超时。

    A2 说费曼「可到 90s」，是个**放宽**。若运营把它填得比 60s 还小，费曼反而比
    普通问答更容易被切断 —— 而费曼单轮输出更长（D5 的讲解四步 + D7 的收尾 JSON），
    于是必然出现「费曼总是回答中断」。这是纯配置错误，同样不报错，所以启动时挡住。
    """
    with pytest.raises(ValidationError, match="(?i)ai_feynman_timeout_seconds"):
        _settings(
            monkeypatch,
            AI_TOTAL_TIMEOUT_SECONDS="60",
            AI_FEYNMAN_TIMEOUT_SECONDS="30",
        )


def test_a_probe_lease_shorter_than_the_longest_timeout_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """试探租约必须大于**最长**的总超时（即费曼那个）。

    config 里 ``ai_breaker_probe_lease_seconds`` 的注释写了这条约束。写成注释而不
    实现，等于留一个「看起来受保护其实没有」的假象 —— 那比不写更糟。
    """
    with pytest.raises(ValidationError, match="(?i)ai_breaker_probe_lease_seconds"):
        _settings(
            monkeypatch,
            AI_FEYNMAN_TIMEOUT_SECONDS="200",
            AI_BREAKER_PROBE_LEASE_SECONDS="150",
        )


def test_the_settings_snapshot_does_not_leak_anything_new(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``safe_repr`` 仍能正常工作（新增字段没有把密钥带进日志）。

    本阶段没有新增任何密钥字段，但 config 是共享文件、``safe_repr`` 会把所有字段
    dump 进启动日志，所以钉一下：新增的阈值字段应当以明文出现（它们不是密钥），
    而已有的密钥字段仍被掩码。
    """
    snapshot = _settings(monkeypatch).safe_repr()

    assert snapshot["ai_total_timeout_seconds"] == 60.0
    assert snapshot["secret_key"] == "***set***"
