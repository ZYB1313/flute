"""v1.7 需求5：全量学习记录量化权重门禁.

钉死四件事：弱点随错误频次/严重度/新近度升权；变换考察（>=2 种形式且
正确率>=80%）才过关降权；擅长概念保留小权重偶尔巩固；双键隔离不串用户/书。
配额按权重最大余数分配，总和恒等于题量。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import EntryType, SpaceVisibility, UserRole, UserStatus
from app.models.learning import LearningEntry
from app.models.space import Space
from app.models.user import User
from app.services.mastery_weights import (
    ConceptWeight,
    allocate_quota,
    build_concept_weights,
    format_weight_block,
    passed_gate,
)

_NOW = datetime(2026, 11, 30, tzinfo=UTC)


async def _user(session: AsyncSession, email: str) -> User:
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    return user


async def _space(session: AsyncSession, slug: str) -> Space:
    space = Space(name=slug, slug=slug, visibility=SpaceVisibility.LICENSED)
    session.add(space)
    await session.flush()
    return space


async def _entry(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID,
    concept: str,
    entry_type: EntryType,
    severity: str | None = None,
    payload: dict[str, Any] | None = None,
    age_days: float = 0.0,
) -> None:
    entry = LearningEntry(
        user_id=user_id,
        space_id=space_id,
        entry_type=entry_type,
        concept_name=concept,
        severity=severity,
        payload=payload or {},
    )
    session.add(entry)
    await session.flush()
    # created_at 只有 server_default（now()），ORM 传值会被 INSERT 省略；
    # 显式 UPDATE 才能构造衰减/过关门的时间场景。
    entry.created_at = _NOW - timedelta(days=age_days)
    await session.commit()


async def test_weak_concept_gains_weight_with_errors(session: AsyncSession) -> None:
    user = await _user(session, "w-weak@example.com")
    space = await _space(session, "w-weak-book")
    await _entry(
        session, user_id=user.id, space_id=space.id, concept="极限",
        entry_type=EntryType.WEAKNESS, severity="错误",
    )
    await _entry(
        session, user_id=user.id, space_id=space.id, concept="极限",
        entry_type=EntryType.QUIZ, payload={"is_correct": False},
    )

    weights = await build_concept_weights(session, user_id=user.id, space_id=space.id, now=_NOW)
    assert len(weights) == 1
    item = weights[0]
    assert item.status == "🔴"
    assert item.weight > 1.0  # 1 + 错误频次×衰减
    assert item.passed is False


async def test_mastered_concept_keeps_small_weight(session: AsyncSession) -> None:
    user = await _user(session, "w-strong@example.com")
    space = await _space(session, "w-strong-book")
    await _entry(
        session, user_id=user.id, space_id=space.id, concept="导数",
        entry_type=EntryType.QUIZ, payload={"is_correct": True},
    )

    weights = await build_concept_weights(session, user_id=user.id, space_id=space.id, now=_NOW)
    assert weights[0].status == "🟢"
    assert weights[0].weight < 0.5  # 擅长降权但非剔除


async def test_pass_gate_downweights_only_after_transformed_retest(session: AsyncSession) -> None:
    user = await _user(session, "w-gate@example.com")
    space = await _space(session, "w-gate-book")
    await _entry(
        session, user_id=user.id, space_id=space.id, concept="连续",
        entry_type=EntryType.WEAKNESS, severity="错误", age_days=3,
    )
    # 单一形式（仅 quiz）复测：对两次又错一次 → 最新仍 🔴，单形式不过关，权重高。
    await _entry(
        session, user_id=user.id, space_id=space.id, concept="连续",
        entry_type=EntryType.QUIZ, payload={"is_correct": True}, age_days=2,
    )
    await _entry(
        session, user_id=user.id, space_id=space.id, concept="连续",
        entry_type=EntryType.QUIZ, payload={"is_correct": True}, age_days=1,
    )
    await _entry(
        session, user_id=user.id, space_id=space.id, concept="连续",
        entry_type=EntryType.QUIZ, payload={"is_correct": False}, age_days=0.5,
    )
    weights = await build_concept_weights(session, user_id=user.id, space_id=space.id, now=_NOW)
    assert weights[0].status == "🔴"
    assert weights[0].passed is False
    assert weights[0].weight > 1.0

    # 变换形式（feynman_pass）复测两次守住：4/5=80% 过关降权。
    await _entry(
        session, user_id=user.id, space_id=space.id, concept="连续",
        entry_type=EntryType.FEYNMAN_PASS, age_days=0,
    )
    await _entry(
        session, user_id=user.id, space_id=space.id, concept="连续",
        entry_type=EntryType.FEYNMAN_PASS, age_days=0,
    )
    weights = await build_concept_weights(session, user_id=user.id, space_id=space.id, now=_NOW)
    assert weights[0].passed is True
    assert weights[0].weight < 1.0


async def test_forgetting_decay_fades_old_errors(session: AsyncSession) -> None:
    user = await _user(session, "w-decay@example.com")
    space = await _space(session, "w-decay-book")
    await _entry(
        session, user_id=user.id, space_id=space.id, concept="旧错",
        entry_type=EntryType.WEAKNESS, severity="错误", age_days=60,
    )
    await _entry(
        session, user_id=user.id, space_id=space.id, concept="新错",
        entry_type=EntryType.WEAKNESS, severity="错误", age_days=0,
    )
    weights = await build_concept_weights(session, user_id=user.id, space_id=space.id, now=_NOW)
    by_name = {w.concept_name: w for w in weights}
    assert by_name["新错"].weight > by_name["旧错"].weight


async def test_double_key_isolation(session: AsyncSession) -> None:
    user_a = await _user(session, "w-a@example.com")
    user_b = await _user(session, "w-b@example.com")
    space_a = await _space(session, "w-book-a")
    space_b = await _space(session, "w-book-b")
    await _entry(session, user_id=user_a.id, space_id=space_a.id, concept="A概念",
                 entry_type=EntryType.WEAKNESS, severity="错误")
    await _entry(session, user_id=user_b.id, space_id=space_a.id, concept="B概念",
                 entry_type=EntryType.WEAKNESS, severity="错误")
    await _entry(session, user_id=user_a.id, space_id=space_b.id, concept="他书概念",
                 entry_type=EntryType.WEAKNESS, severity="错误")

    weights = await build_concept_weights(session, user_id=user_a.id, space_id=space_a.id, now=_NOW)
    names = {w.concept_name for w in weights}
    assert names == {"A概念"}


def test_passed_gate_requires_two_forms_and_accuracy() -> None:
    assert passed_gate({"quiz"}, 3, 3) is False  # 单一形式不算变换考察
    assert passed_gate({"quiz", "feynman"}, 1, 3) is False  # 正确率不足
    assert passed_gate({"quiz", "feynman"}, 3, 3) is True
    assert passed_gate(set(), 0, 0) is False


def test_allocate_quota_sums_to_total_and_favours_weight() -> None:
    weights = [
        ConceptWeight("弱", None, 3.0, "🔴", 3, 0.0, False, ("quiz",)),
        ConceptWeight("中", None, 1.0, "🟡", 2, 0.5, False, ("quiz",)),
        ConceptWeight("强", None, 0.15, "🟢", 1, 1.0, True, ("quiz",)),
    ]
    quota = allocate_quota(weights, 4)
    assert sum(seats for _name, seats in quota) == 4
    by_name = dict(quota)
    assert by_name["弱"] >= by_name.get("中", 0)
    assert allocate_quota([], 4) == []
    assert allocate_quota(weights, 0) == []


def test_format_weight_block_marks_passed_and_mastered() -> None:
    weights = [
        ConceptWeight("弱", None, 2.0, "🔴", 2, 0.0, False, ("quiz",)),
        ConceptWeight("过关", None, 0.3, "🔴", 4, 0.9, True, ("quiz", "feynman")),
        ConceptWeight("强", None, 0.15, "🟢", 1, 1.0, True, ("quiz",)),
    ]
    block = format_weight_block(weights)
    assert "【量化权重】" in block
    assert "已过关降权" in block
    assert "擅长偶尔巩固" in block
    assert format_weight_block([]) == ""
