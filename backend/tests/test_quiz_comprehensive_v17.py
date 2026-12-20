"""v1.7 需求6：综合测试模式门禁（命题）.

钉死：schema 校验（>=2 不同章、<=20）、每题 chapter 白名单与覆盖数、
question 帧带 chapter、按题章节落库（幂等键不变）、单章资料不足拒答不调上游、
single 模式零回归（旧契约逐字不变）。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_stage_p2_1_quiz import _WIPED_TABLES

from app.api.v1.quiz import QuizStartRequest
from app.models.learning import LearningEntry
from app.services.quiz_service import parse_quiz_payload
from tests.test_stage_p2_1_quiz import (
    _SUBMIT,
    _QUIZ,
    _delta_events,
    _setup,
    _sse_events,
)
from tests.test_stage_p1_4_rag import _make_node

_CH_A = "极限与连续"
_CH_B = "导数与微分"


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """Scratch database with ``alembic upgrade head`` (module-scoped)."""
    admin, name, url = build_migrated_url("kbsite_v17_comp")
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def session_factory(migrated_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Session factory bound to the migrated scratch database."""
    engine: AsyncEngine = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        yield async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture
async def db(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """Session that wipes seeded rows afterwards."""
    from app.db.base import Base

    async with session_factory() as session:
        yield session
    async with session_factory() as cleanup:
        for name in _WIPED_TABLES:
            await cleanup.execute(delete(Base.metadata.tables[name]))
        await cleanup.commit()


def _comp_json(chapters: list[str], *, missing_chapter: bool = False) -> str:
    stems = (
        "水位上涨的瞬时速度怎么从平均速度得到？",
        "函数在断点处能否求导？",
        "用切线近似平方根，误差来自哪里？",
        "两侧逼近的值不同，说明什么？",
    )
    questions = []
    for index in range(4):
        item: dict[str, Any] = {
            "stem": stems[index],
            "options": [f"甲{index}", f"乙{index}", f"丙{index}", f"丁{index}"],
            "correct_index": index % 4,
            "explain": "跨章联系概念。",
            "concept_name": f"概念{index}",
            "difficulty": "medium",
        }
        if not missing_chapter:
            item["chapter"] = chapters[index % len(chapters)]
        questions.append(item)
    return json.dumps({"questions": questions}, ensure_ascii=False)


def test_schema_comprehensive_requires_two_distinct_chapters() -> None:
    with pytest.raises(ValueError):
        QuizStartRequest(session_type="diagnostic", mode="comprehensive", chapters=[_CH_A])
    with pytest.raises(ValueError):
        QuizStartRequest(session_type="diagnostic", mode="comprehensive", chapters=[_CH_A, _CH_A])
    req = QuizStartRequest(
        session_type="diagnostic", mode="comprehensive", chapters=[_CH_B, _CH_A, _CH_B]
    )
    assert req.chapters == [_CH_B, _CH_A]
    assert req.chapter == _CH_B
    with pytest.raises(ValueError):
        QuizStartRequest(session_type="diagnostic", mode="single", chapter="")


def test_parse_rejects_out_of_whitelist_chapter() -> None:
    text = _comp_json([_CH_A, "不存在的章"])
    questions, reason = parse_quiz_payload(text, chapters=[_CH_A, _CH_B])
    assert questions is None
    assert "chapter" in reason


def test_parse_rejects_missing_chapter() -> None:
    text = _comp_json([_CH_A, _CH_B], missing_chapter=True)
    questions, reason = parse_quiz_payload(text, chapters=[_CH_A, _CH_B])
    assert questions is None
    assert "chapter" in reason


def test_parse_rejects_insufficient_coverage() -> None:
    text = _comp_json([_CH_A])  # 4 题全在同一章
    questions, reason = parse_quiz_payload(text, chapters=[_CH_A, _CH_B])
    assert questions is None
    assert "覆盖" in reason


def test_parse_accepts_valid_comprehensive() -> None:
    text = _comp_json([_CH_A, _CH_B])
    questions, reason = parse_quiz_payload(text, chapters=[_CH_A, _CH_B])
    assert reason is None
    assert questions is not None
    assert {q.chapter for q in questions} == {_CH_A, _CH_B}


def test_single_mode_parse_unchanged() -> None:
    # 旧契约：无 chapter 字段、无白名单 → 仍通过（零回归）。
    from tests.test_stage_p2_1_quiz import _quiz_json

    questions, reason = parse_quiz_payload(_quiz_json())
    assert reason is None
    assert questions is not None
    assert all(q.chapter is None for q in questions)


@pytest.mark.asyncio
async def test_comprehensive_frames_carry_chapter_and_submit_lands_per_question(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    client, gateway, space_a, _space_b, user = await _setup(
        db, session_factory, scripts=[_delta_events(_comp_json([_CH_A, _CH_B]))]
    )
    await _make_node(
        db,
        space=space_a,
        path="数学/导数.md",
        title=_CH_B,
        body="# 导数与微分\n\n导数与微分研究变化率，epsilon 语言同样适用。\n",
    )
    await db.commit()
    async with client:
        resp = await client.post(
            _QUIZ.format(slug="book-a"),
            json={"session_type": "diagnostic", "mode": "comprehensive", "chapters": [_CH_A, _CH_B]},
        )
        assert resp.status_code == 200
        events = _sse_events(resp.text)
        frames = [e for e in events if e.get("type") == "question"]
        assert len(frames) == 4
        assert all(f["question"].get("chapter") in (_CH_A, _CH_B) for f in frames)
        # 组装上下文带综合规则与章节列表。
        _mode, messages = gateway.calls[0]
        assert "【综合测试模式】" in messages[0]["content"]
        assert "【综合章节】" in messages[-1]["content"]

        # 提交：按题章节落库。
        answers = [
            {
                "question_index": i + 1,
                "stem": f["question"]["stem"],
                "concept_name": f["question"]["concept_name"],
                "difficulty": f["question"]["difficulty"],
                "selected_index": f["question"]["correct_index"],
                "correct_index": f["question"]["correct_index"],
                "chapter": f["question"]["chapter"],
            }
            for i, f in enumerate(frames)
        ]
        sub = await client.post(
            _SUBMIT.format(slug="book-a"),
            json={
                "chapter": _CH_A,
                "session_type": "diagnostic",
                "answers": answers,
                "submission_id": uuid.uuid4().hex,
            },
        )
        assert sub.status_code == 200
    rows = (
        await db.execute(
            select(LearningEntry.chapter, LearningEntry.payload).where(
                LearningEntry.user_id == user.id
            )
        )
    ).all()
    assert len(rows) == 4
    assert {r[0] for r in rows} == {_CH_A, _CH_B}


@pytest.mark.asyncio
async def test_comprehensive_refuses_when_a_chapter_lacks_material(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    client, gateway, _a, _b, _user = await _setup(db, session_factory, scripts=[])
    async with client:
        resp = await client.post(
            _QUIZ.format(slug="book-a"),
            json={
                "session_type": "diagnostic",
                "mode": "comprehensive",
                "chapters": [_CH_A, "完全不存在章"],
            },
        )
        assert resp.status_code == 200
        events = _sse_events(resp.text)
        assert any("本书未收录" in e.get("text", "") for e in events if e.get("type") == "delta")
    assert gateway.calls == []  # 拒答不调上游
