"""Quantified concept weights from ALL learning records (v1.7 需求5).

Why this module exists
----------------------
``mastery_service.compute_mastery`` already consumes every quiz / weakness /
feynman_pass row, but its output only feeds the dashboard. The quiz / feynman
prompts previously received a *frequency top-6* profile and a 🔴>🟡 ordering --
no quantified weight, no forgetting decay, no cross-round pass gate, and strong
concepts were simply dropped instead of down-weighted. This module turns the
same append-only rows into a per-concept weight that question allocation and
the feynman question mix can consume:

* weak concepts gain weight with error frequency, severity and recency
  (half-life decay), so a long-forgotten mistake fades while a fresh one bites;
* a weak concept only *loses* weight after it has been re-tested in at least
  two distinct examination forms (quiz / feynman / widget) with accuracy >= 80%
  -- "变换方式考察后正确率足够才过关";
* mastered concepts keep a small weight so they are occasionally reinforced
  rather than never asked again.

量级安全：C6 caps one user's rows in one book at ~300, so in-memory aggregation
is cheap (same decision as ``compute_mastery``).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import EntryType
from app.models.learning import LearningEntry
from app.services.isolation import UserScopedRepository

__all__ = [
    "ConceptWeight",
    "allocate_quota",
    "build_concept_weights",
    "format_weight_block",
    "passed_gate",
]

#: Forgetting half-life in days: a mistake's contribution halves every 14 days.
_HALF_LIFE_DAYS: Final[float] = 14.0

#: Severity multipliers for weakness rows (five-value domain, 1.2 冲突④).
_SEVERITY_FACTOR: Final[dict[str, float]] = {
    "错误": 1.0,
    "未作答": 1.0,
    "讲后仍未通过": 1.0,
    "含糊": 0.6,
    "部分正确": 0.4,
}

#: Pass gate: >= 2 distinct examination forms and >= 80% accuracy on them.
_GATE_MIN_FORMS: Final[int] = 2
_GATE_MIN_ACCURACY: Final[float] = 0.8

#: Mastered concepts keep this weight (occasional reinforcement, not exclusion).
_MASTERED_WEIGHT: Final[float] = 0.15

#: Weight floor for weak concepts that passed the gate (down-weighted, not zero).
_PASSED_WEIGHT: Final[float] = 0.3


@dataclass(frozen=True, slots=True)
class ConceptWeight:
    """One concept's quantified examination weight.

    Attributes:
        concept_name: aggregation key (same as mastery board).
        chapter: latest chapter the concept was examined in.
        weight: positive weight; higher means more examination attention.
        status: 🔴 weak / 🟡 half / 🟢 mastered (latest-event rule, same as board).
        attempts: total judgement count across all entry types.
        accuracy: (correct + 0.5 * half) / attempts, 0..1.
        passed: weak concept that cleared the transformed re-test gate.
        forms: distinct examination forms seen (quiz / feynman / widget).
    """

    concept_name: str
    chapter: str | None
    weight: float
    status: str
    attempts: int
    accuracy: float
    passed: bool
    forms: tuple[str, ...]


def passed_gate(forms: set[str], form_correct: int, form_attempts: int) -> bool:
    """Whether a weak concept has earned down-weighting (v1.7 需求5).

    Args:
        forms: distinct examination forms the concept was re-tested in.
        form_correct: correct (or half counted 0.5) outcomes among those forms.
        form_attempts: attempt count among those forms.

    Returns:
        bool: True only with >= 2 forms and >= 80% accuracy.
    """
    if len(forms) < _GATE_MIN_FORMS or form_attempts == 0:
        return False
    return form_correct / form_attempts >= _GATE_MIN_ACCURACY


async def build_concept_weights(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID,
    now: datetime | None = None,
) -> list[ConceptWeight]:
    """Aggregate ALL learning rows of one user in one book into weights.

    Args:
        session: database session.
        user_id: owner (C3 double key, first half).
        space_id: book (C3 double key, second half).
        now: reference time for decay (defaults to UTC now; injectable in tests).

    Returns:
        list[ConceptWeight]: sorted by weight desc, name asc (reproducible).
        Empty when the user has no records here.
    """
    reference = now or datetime.now(UTC)
    repo = UserScopedRepository(session, LearningEntry, user_id=user_id)
    rows = (
        await session.execute(
            repo.scope_select(
                select(
                    LearningEntry.concept_name,
                    LearningEntry.chapter,
                    LearningEntry.entry_type,
                    LearningEntry.severity,
                    LearningEntry.payload,
                    LearningEntry.created_at,
                )
                .where(LearningEntry.space_id == space_id)
                .where(LearningEntry.concept_name.is_not(None))
                .where(
                    LearningEntry.entry_type.in_(
                        (
                            EntryType.WEAKNESS,
                            EntryType.QUIZ,
                            EntryType.FEYNMAN_PASS,
                            EntryType.WIDGET_QUIZ,
                        )
                    )
                )
                .order_by(LearningEntry.created_at.asc(), LearningEntry.id.asc())
            )
        )
    ).all()

    buckets: dict[str, dict[str, Any]] = {}
    for name, chapter, entry_type, severity, payload, created_at in rows:
        if not name:
            continue
        key = str(name)
        bucket = buckets.setdefault(
            key,
            {
                "chapter": chapter,
                "attempts": 0,
                "correct": 0.0,
                "errors": 0.0,
                "last_outcome": "wrong",
                "last_at": created_at,
                "forms": set(),
                "form_attempts": 0,
                "form_correct": 0.0,
                "last_weak_at": None,
            },
        )
        bucket["attempts"] += 1
        bucket["chapter"] = chapter or bucket["chapter"]
        bucket["last_at"] = created_at
        age_days = max(0.0, (reference - created_at).total_seconds() / 86400.0)
        decay = 0.5 ** (age_days / _HALF_LIFE_DAYS)

        if entry_type == EntryType.WEAKNESS:
            factor = _SEVERITY_FACTOR.get(str(severity), 1.0)
            half = severity in ("部分正确", "含糊")
            bucket["last_outcome"] = "half" if half else "wrong"
            bucket["errors"] += factor * decay
            bucket["correct"] += 0.5 if half else 0.0
            # 弱点事件重置过关统计：门只认「最近一次弱点之后」的变换复测
            # （quiz/widget/feynman_pass），弱点行本身不算复测形式。
            bucket["last_weak_at"] = created_at
            bucket["forms"] = set()
            bucket["form_attempts"] = 0
            bucket["form_correct"] = 0.0
            bucket["weak_seen"] = True
        elif entry_type == EntryType.FEYNMAN_PASS:
            bucket["last_outcome"] = "correct"
            bucket["correct"] += 1.0
            if bucket["last_weak_at"] is not None:
                bucket["forms"].add("feynman")
                bucket["form_attempts"] += 1
                bucket["form_correct"] += 1.0
        else:  # QUIZ / WIDGET_QUIZ
            is_correct = bool(isinstance(payload, dict) and payload.get("is_correct"))
            bucket["last_outcome"] = "correct" if is_correct else "wrong"
            bucket["correct"] += 1.0 if is_correct else 0.0
            if not is_correct:
                bucket["errors"] += decay
            if bucket["last_weak_at"] is not None:
                form = "widget" if entry_type == EntryType.WIDGET_QUIZ else "quiz"
                bucket["forms"].add(form)
                bucket["form_attempts"] += 1
                bucket["form_correct"] += 1.0 if is_correct else 0.0

    items: list[ConceptWeight] = []
    for name, bucket in buckets.items():
        attempts = int(bucket["attempts"])
        accuracy = bucket["correct"] / attempts if attempts else 0.0
        outcome = bucket["last_outcome"]
        status = "🟢" if outcome == "correct" else ("🟡" if outcome == "half" else "🔴")
        forms = set(bucket["forms"])
        gate = passed_gate(forms, bucket["form_correct"], bucket["form_attempts"])
        if status == "🟢":
            weight = _MASTERED_WEIGHT
            passed = gate
        else:
            base = 1.0 + bucket["errors"]
            weight = _PASSED_WEIGHT if gate else base
            passed = gate
        items.append(
            ConceptWeight(
                concept_name=name,
                chapter=bucket["chapter"],
                weight=round(weight, 3),
                status=status,
                attempts=attempts,
                accuracy=round(accuracy, 3),
                passed=passed,
                forms=tuple(sorted(forms)),
            )
        )
    items.sort(key=lambda item: (-item.weight, item.concept_name))
    return items


def allocate_quota(weights: list[ConceptWeight], total: int) -> list[tuple[str, int]]:
    """Distribute ``total`` questions over concepts by largest-remainder weight.

    Strong (🟢) concepts keep a small weight so they can receive an occasional
    reinforcement question instead of being excluded outright.

    Args:
        weights: per-concept weights (any order; sorted internally by weight).
        total: question budget (e.g. 4 for a single-chapter quiz round).

    Returns:
        list[tuple[str, int]]: concepts with >= 1 question, weight desc.
    """
    if total <= 0 or not weights:
        return []
    ranked = sorted(weights, key=lambda item: (-item.weight, item.concept_name))
    pool = ranked[: max(total, 1)]
    weight_sum = sum(item.weight for item in pool) or 1.0
    exact = [total * item.weight / weight_sum for item in pool]
    seats = [int(value) for value in exact]
    remainder = total - sum(seats)
    order = sorted(range(len(pool)), key=lambda i: (-(exact[i] - seats[i]), i))
    for index in order[:remainder]:
        seats[index] += 1
    return [
        (item.concept_name, seats[index])
        for index, item in enumerate(pool)
        if seats[index] > 0
    ]


def format_weight_block(weights: list[ConceptWeight], limit: int = 8) -> str:
    """Render the quantified weight block injected into quiz / feynman prompts.

    Args:
        weights: per-concept weights, weight desc.
        limit: max concepts listed (budget guard).

    Returns:
        str: prompt block, or ``""`` when there are no records.
    """
    if not weights:
        return ""
    lines = [
        f"{item.concept_name}（{item.status} 权重{item.weight:.2f}"
        + ("，已过关降权" if item.passed and item.status != "🟢" else "")
        + ("，擅长偶尔巩固" if item.status == "🟢" else "")
        + "）"
        for item in weights[:limit]
    ]
    return (
        "【量化权重】按权重分配提问与题量：权重高者多考、换情境考；"
        "标「已过关降权」者少考；标「擅长偶尔巩固」者最多一题巩固。"
        + "、".join(lines)
    )
