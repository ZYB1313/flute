"""J9's alert condition: 429 rate over 10% for FIVE CONSECUTIVE minutes.

Why a streak and not an instantaneous threshold
-----------------------------------------------
A single bad minute is normal: one user retries a long question, one upstream
hiccup. Alerting on that would page someone at 3am for something that resolved
itself. J9 asks for a sustained condition, which is what actually indicates
"the site is degraded" rather than "a request was unlucky".

Why breaker surge is separate
-----------------------------
A burst of circuit-breaker openings means channels are failing NOW. Waiting
five minutes to report that would let the site sit in refusal mode while the
alert politely accumulates evidence. So it fires immediately.

Why consecutive means consecutive
---------------------------------
The window tracks the previous minute index. If the sampling task misses a
tick (worker busy, beat restarted), the streak resets rather than silently
counting non-adjacent samples as a run. A gap is missing evidence, and missing
evidence must not be treated as confirmation.

Pure state machine, no I/O: the caller supplies the numbers and persists the
window. That keeps the boundary cases (exactly 10%, gaps, re-fire after
recovery) unit-testable without a clock or a database.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = [
    "BREAKER_SURGE",
    "RATE_THRESHOLD",
    "STREAK_MINUTES",
    "AlertDecision",
    "AlertWindow",
    "evaluate_alert",
]

#: J9: "429 率大于 10%". Strictly greater — exactly 10% does not fire.
RATE_THRESHOLD: Final[float] = 0.10

#: J9: "连续 5 分钟".
STREAK_MINUTES: Final[int] = 5

#: Breaker openings within one sample that count as a surge. Not specified by
#: J9 numerically; 3 is the breaker's own consecutive-failure trip point, so a
#: single sample seeing 3 openings means multiple channels tripped at once.
BREAKER_SURGE: Final[int] = 3


@dataclass(slots=True)
class AlertWindow:
    """Rolling state for the streak detector.

    Attributes:
        streak: how many consecutive minutes have exceeded the threshold.
        last_minute: index of the previous sample, for adjacency checks.
        active: whether an alert is currently firing (suppresses re-fire).
    """

    streak: int = 0
    last_minute: int | None = None
    active: bool = False


@dataclass(frozen=True, slots=True)
class AlertDecision:
    """Outcome of one evaluation.

    Attributes:
        fire: whether to raise a NEW alert now.
        reason: machine-readable cause, empty when not firing.
        streak: the streak length after this sample.
    """

    fire: bool
    reason: str
    streak: int


def evaluate_alert(
    window: AlertWindow,
    *,
    minute: int,
    rate_429: float,
    breaker_opens: int,
) -> AlertDecision:
    """Evaluate one minute's samples against J9's condition.

    Args:
        window: rolling state, mutated in place.
        minute: monotonically increasing sample index (e.g. epoch minute).
        rate_429: fraction of upstream requests answered with 429, in [0, 1].
        breaker_opens: circuit-breaker openings observed in this sample.

    Returns:
        AlertDecision: whether to fire, why, and the current streak.
    """
    # Breaker surge: independent, immediate.
    if breaker_opens >= BREAKER_SURGE:
        window.active = True
        window.streak = 0
        window.last_minute = minute
        return AlertDecision(True, "breaker_surge", 0)

    over = rate_429 > RATE_THRESHOLD

    if not over:
        # Recovered: clear the streak and the suppression so a later breach
        # can alert again.
        window.streak = 0
        window.active = False
        window.last_minute = minute
        return AlertDecision(False, "", 0)

    # Adjacency: a missed tick breaks the run.
    if window.last_minute is not None and minute != window.last_minute + 1:
        window.streak = 0

    window.streak += 1
    window.last_minute = minute

    if window.streak >= STREAK_MINUTES and not window.active:
        window.active = True
        return AlertDecision(True, "rate_429_sustained", window.streak)

    return AlertDecision(False, "", window.streak)
