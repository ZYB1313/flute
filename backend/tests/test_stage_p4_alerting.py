"""J9 监控四项与告警时间窗（P4）。

现有实现只有「每次故障发一条 Alert」，没有 J9 要求的**连续 5 分钟**判定，
也没有 p99。这组用例钉住两件事：

1. 429 率必须**连续 5 分钟**超过 10% 才告警——单分钟毛刺不该半夜叫醒人；
2. 熔断突增是**另一条**独立触发条件，不需要等 5 分钟。
"""

from __future__ import annotations

from app.services.alerting import AlertWindow, evaluate_alert


def test_rate_below_threshold_never_alerts() -> None:
    """低于 10% 无论持续多久都不告警。"""
    window = AlertWindow()
    for minute in range(30):
        decision = evaluate_alert(window, minute=minute, rate_429=0.09, breaker_opens=0)
        assert decision.fire is False


def test_single_spike_does_not_alert() -> None:
    """单分钟毛刺不告警——这正是「连续 5 分钟」存在的理由。"""
    window = AlertWindow()
    assert evaluate_alert(window, minute=0, rate_429=0.50, breaker_opens=0).fire is False
    assert evaluate_alert(window, minute=1, rate_429=0.01, breaker_opens=0).fire is False


def test_five_consecutive_minutes_fires() -> None:
    """连续 5 分钟超过 10% 才触发。"""
    window = AlertWindow()
    fired = []
    for minute in range(5):
        d = evaluate_alert(window, minute=minute, rate_429=0.20, breaker_opens=0)
        fired.append(d.fire)
    assert fired == [False, False, False, False, True]


def test_exactly_ten_percent_does_not_fire() -> None:
    """J9 原文是「大于 10%」，等于不算。"""
    window = AlertWindow()
    for minute in range(10):
        d = evaluate_alert(window, minute=minute, rate_429=0.10, breaker_opens=0)
        assert d.fire is False


def test_gap_resets_the_streak() -> None:
    """中间有一分钟正常就重新计数，不能累计。"""
    window = AlertWindow()
    for minute in range(4):
        evaluate_alert(window, minute=minute, rate_429=0.30, breaker_opens=0)
    evaluate_alert(window, minute=4, rate_429=0.01, breaker_opens=0)  # 打断
    for minute in range(5, 9):
        d = evaluate_alert(window, minute=minute, rate_429=0.30, breaker_opens=0)
        assert d.fire is False
    assert evaluate_alert(window, minute=9, rate_429=0.30, breaker_opens=0).fire is True


def test_non_consecutive_minutes_do_not_count_as_a_streak() -> None:
    """采样跳号（任务漏跑）不算连续。"""
    window = AlertWindow()
    evaluate_alert(window, minute=0, rate_429=0.30, breaker_opens=0)
    evaluate_alert(window, minute=5, rate_429=0.30, breaker_opens=0)
    d = evaluate_alert(window, minute=10, rate_429=0.30, breaker_opens=0)
    assert d.fire is False


def test_breaker_surge_fires_immediately() -> None:
    """熔断突增是独立条件，不必等 5 分钟。"""
    window = AlertWindow()
    d = evaluate_alert(window, minute=0, rate_429=0.0, breaker_opens=5)
    assert d.fire is True
    assert "breaker" in d.reason


def test_no_alert_when_nothing_happens() -> None:
    window = AlertWindow()
    d = evaluate_alert(window, minute=0, rate_429=0.0, breaker_opens=0)
    assert d.fire is False
    assert d.reason == ""


def test_alert_does_not_refire_every_minute_after_firing() -> None:
    """已告警且仍在持续时不重复刷屏，恢复后再坏才重新告警。"""
    window = AlertWindow()
    for minute in range(5):
        evaluate_alert(window, minute=minute, rate_429=0.30, breaker_opens=0)
    d6 = evaluate_alert(window, minute=5, rate_429=0.30, breaker_opens=0)
    assert d6.fire is False


def test_recovery_then_new_breach_alerts_again() -> None:
    window = AlertWindow()
    for minute in range(5):
        evaluate_alert(window, minute=minute, rate_429=0.30, breaker_opens=0)
    evaluate_alert(window, minute=5, rate_429=0.0, breaker_opens=0)  # 恢复
    fired = []
    for minute in range(6, 11):
        fired.append(
            evaluate_alert(window, minute=minute, rate_429=0.30, breaker_opens=0).fire
        )
    assert fired == [False, False, False, False, True]


# ---------------------------------------------------------------------------
# p99
# ---------------------------------------------------------------------------


def test_p99_is_computed_from_the_histogram() -> None:
    """J9 要求 P95 与 P99 两个分位，现有实现只有 P95。"""
    from app.services.ai_gateway.metrics import p99_from_histogram

    # 100 个样本：99 个落在 100ms 桶，1 个落在 5000ms 桶。
    hist = {100: 99, 5000: 1}
    p99 = p99_from_histogram(hist)
    assert p99 is not None
    assert p99 >= 100


def test_p99_of_empty_histogram_is_none() -> None:
    from app.services.ai_gateway.metrics import p99_from_histogram

    assert p99_from_histogram({}) is None


def test_p99_is_at_least_p95() -> None:
    """同一直方图上 P99 不可能小于 P95。"""
    from app.services.ai_gateway.metrics import p95_from_histogram, p99_from_histogram

    hist = {100: 90, 500: 9, 5000: 1}
    p95 = p95_from_histogram(hist)
    p99 = p99_from_histogram(hist)
    assert p95 is not None and p99 is not None
    assert p99 >= p95
