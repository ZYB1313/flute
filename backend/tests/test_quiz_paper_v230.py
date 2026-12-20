"""V2.3.0 命题改造门禁：单章可选 1-12 题、组卷题量由重点数决定、不重复、重应用."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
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

from app.models.learning import LearningEntry
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.ai_gateway.routing import RoutingMode
from app.services.quiz_paper import (
    LEVEL_LABELS,
    MAX_PAPER,
    MIN_PAPER,
    DuplicateGuard,
    build_plan,
    excerpt_for,
    rank_points,
    round_rules,
    shuffle_options,
)
from app.services.quiz_service import QuizParseFailure, QuizQuestion, _QuizStreamValidator
from app.services.rag_context import estimate_tokens
from tests.test_stage_p1_4_rag import _make_node
from tests.test_stage_p2_1_quiz import _QUIZ, _SUBMIT, _WIPED_TABLES, _setup, _sse_events

_BLUEPRINT = "/api/v1/ai/spaces/{slug}/quiz/blueprint"

_NOTE_A = """---
keywords: 导数, 可导与连续, 左右导数
---
# 导数的概念

## 总览对比表

| **不能** | **存在** |

## 几何意义与切线方程

切线斜率就是导数。**两者** 不同。

## 易错提醒
"""
_NOTE_B = """# 定积分

## 微元法

把量切成小段。

## 牛顿-莱布尼茨公式

## 相关笔记
"""

_SCENES = (
    "水箱排水记录显示水位逐渐变慢，怎么估计第三分钟的流速？",
    "骑行者爬坡时心率升高，哪种模型能说明滞后？",
    "面包店每天剩货不同，订货量该往哪个方向调？",
    "温室夜间降温，保温板加厚一倍后散热怎么变？",
    "电梯启动瞬间体重秤读数变大，根源在哪里？",
    "相机光圈缩小两档，曝光时间要怎么补偿？",
    "桥面铺装后固有频率下降，最先要复核哪项？",
    "药物每八小时服用一次，体内残留为什么会趋于稳定？",
    "地图缩放以后，公园边界长度为何算出来更长？",
    "仓库搬迁后配送里程减少，费用却上涨，漏看了什么？",
    "小麦密植过头反而减产，说明收益曲线有何特征？",
    "音叉靠近共鸣箱声音变响，能量从哪里来？",
    "滑雪者重心降低后转弯更稳，力矩怎么变化？",
    "两支队伍交替领先，用什么量能看出势头？",
    "自来水厂加氯量翻倍，余氯却没翻倍，怎么解释？",
    "电池冬天掉电快，内阻变化起了什么作用？",
    "海岸潮汐表推迟五十分钟，对应哪种周期？",
    "菜价连涨三周后回落，移动平均线会怎样？",
    "玻璃杯倒热水炸裂，内外温差带来什么应力？",
    "候鸟排成人字形飞行，后面的鸟省力靠什么？",
)


def _item(index: int, **over: Any) -> dict[str, Any]:
    """One legal question; every index is a genuinely different one."""
    stem = _SCENES[index % len(_SCENES)]
    return {
        "stem": stem,
        "options": [f"{stem[:4]}{tail}" for tail in ("增大", "减小", "先增后减", "不受影响")],
        "correct_index": 1,
        "explain": "按条件代入即可看出变化方向。",
        "concept_name": f"概念{index}",
        "difficulty": "medium",
        **over,
    }


def _script(*items: dict[str, Any]) -> list[GatewayEvent]:
    text = json.dumps({"questions": list(items)}, ensure_ascii=False)
    half = len(text) // 2
    return [
        GatewayEvent(GatewayEventKind.DELTA, text=text[:half]),
        GatewayEvent(GatewayEventKind.DELTA, text=text[half:]),
        GatewayEvent(GatewayEventKind.DONE),
    ]


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """Scratch database at head."""
    admin, name, url = build_migrated_url("kbsite_v230_quiz")
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def session_factory(migrated_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Factory bound to the scratch database."""
    engine: AsyncEngine = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        yield async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture
async def db(session_factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    """Session that wipes seeded rows afterwards."""
    from app.db.base import Base

    async with session_factory() as session:
        yield session
    async with session_factory() as cleanup:
        for name in _WIPED_TABLES:
            await cleanup.execute(delete(Base.metadata.tables[name]))
        await cleanup.commit()


# ---------------------------------------------------------------------------
# 重点提取与排题位
# ---------------------------------------------------------------------------


def test_points_come_from_keywords_and_headings_not_from_emphasis() -> None:
    names = [p.name for p in rank_points({"导数的概念": _NOTE_A})]
    assert names[0] == "导数"
    assert "可导与连续" in names and "几何意义与切线方程" in names
    # 结构性小标题与强调用的加粗都不是知识点。
    assert not {"总览对比表", "易错提醒", "不能", "存在", "两者"} & set(names)
    # 互相包含的只留一个（「左右导数」含「导数」）。
    assert "左右导数" not in names


def test_paper_size_follows_the_number_of_points() -> None:
    small = build_plan({"定积分": _NOTE_B}, session_type="diagnostic")
    assert (small.found, len(small.slots)) == (2, MIN_PAPER)
    note = "# 篇\n\n" + "\n\n".join(f"## {name}" for name in ("弹性", "摩擦", "惯性", "浮力", "压强"))
    middle = build_plan({"力学": note, "定积分": _NOTE_B}, session_type="diagnostic")
    assert len(middle.slots) == len(middle.points) == 7
    words = "弹性摩擦惯性浮力压强重力速度位移功率动能"
    big = {
        f"第{n}篇": "\n\n".join(f"## {chr(0x7532 + n)}{words[i:i + 2]}" for i in range(0, 14, 2))
        for n in range(6)
    }
    plan = build_plan(big, session_type="diagnostic")
    assert plan.found > MAX_PAPER and len(plan.slots) == MAX_PAPER
    # 超额时按笔记均衡取，每篇都考到。
    assert {s.chapter for s in plan.slots} == set(big)
    assert sum(s.score for s in plan.slots) == 100
    assert all(s.score > 0 for s in plan.slots)


@pytest.mark.parametrize("count", range(1, 13))
def test_every_slot_is_distinct_and_most_ask_for_application(count: int) -> None:
    for bodies in ({"导数的概念": _NOTE_A}, {"空白篇": "没有标题的一段话。"}):
        slots = build_plan(bodies, session_type="diagnostic", count=count).slots
        assert len(slots) == count
        assert [s.number for s in slots] == list(range(1, count + 1))
        keys = [(s.point, s.angle, s.level) for s in slots]
        assert len(set(keys)) == count, "两个题位在问同一件事"
        used = sum(1 for s in slots if s.level != "understand")
        assert used / count >= 0.6


def test_plan_is_deterministic_and_weak_points_take_at_most_half() -> None:
    bodies = {"导数的概念": _NOTE_A}
    first = build_plan(bodies, session_type="specialized", count=8, focus=["洛必达", "极值"])
    assert first == build_plan(
        bodies, session_type="specialized", count=8, focus=["洛必达", "极值"]
    )
    names = Counter(s.point for s in first.slots)
    assert names["洛必达"] and names["极值"]
    assert names["洛必达"] + names["极值"] <= 4
    assert not any(s.difficulty == "easy" for s in first.slots)


def test_excerpt_keeps_the_paragraph_that_explains_the_point() -> None:
    filler = "\n\n".join("无关内容" * 40 for _ in range(30))
    body = f"{filler}\n\n## 能斯特方程\n\n电极电势随浓度变化。\n\n{filler}"
    piece = excerpt_for(body, ["能斯特方程"], 200)
    assert "电极电势随浓度变化" in piece
    assert estimate_tokens(piece) <= 200


# ---------------------------------------------------------------------------
# 查重、换座、LaTeX 修补
# ---------------------------------------------------------------------------


def _question(stem: str, *options: str, correct: int = 0, explain: str = "理由") -> QuizQuestion:
    picked = options or ("增大", "减小", "不变", "先增后减")
    return QuizQuestion(stem, tuple(picked), correct, explain, "概念", "easy")  # type: ignore[arg-type]


def test_duplicate_guard_sees_through_changed_numbers() -> None:
    guard = DuplicateGuard(history=["小球从 20 米高处下落，落地速度是多少？"])
    first = _question("一辆车以 10 米每秒行驶，刹车距离是多少？")
    assert guard.clashes(first) == ""
    guard.add(first)
    assert guard.clashes(_question("一辆车以 25 米每秒行驶，刹车距离是多少？")) == "round"
    assert guard.clashes(_question("下列关于一辆车以 8 米每秒行驶的刹车距离，正确的是？")) == "round"
    assert guard.clashes(_question("水箱漏水时水位为什么越降越慢？")) == ""
    assert guard.clashes(_question("小球从 45 米高处下落，落地速度是多少？")) == "history"


def test_shuffle_moves_the_answer_but_keeps_it_right() -> None:
    seats = set()
    for index in range(len(_SCENES)):
        question = _question(_SCENES[index], "甲答案", "乙", "丙", "丁")
        moved = shuffle_options(question)
        assert moved.options[moved.correct_index] == "甲答案"
        assert sorted(moved.options) == sorted(question.options)
        seats.add(moved.correct_index)
    assert seats == {0, 1, 2, 3}
    # 讲解用位置指代时不换座，否则讲解会指错人。
    pinned = _question(_SCENES[0], explain="选项 A 正确，其余不对")
    assert shuffle_options(pinned) == pinned


def test_stream_validator_repairs_single_backslash_latex() -> None:
    raw = (
        '{"questions":[{"stem":"求 $\\frac{1}{2}\\theta$ 与 $\\sin x$ 的积","options":["$\\tan x$",'
        '"乙","丙","丁"],"correct_index":0,"explain":"第一行\\n第二行","concept_name":"三角",'
        '"difficulty":"easy"}]}'
    )
    (question,) = _QuizStreamValidator().feed(raw)
    assert not isinstance(question, QuizParseFailure)
    assert question.stem == "求 $\\frac{1}{2}\\theta$ 与 $\\sin x$ 的积"
    assert question.options[0] == "$\\tan x$"
    assert question.explain == "第一行\n第二行"


# ---------------------------------------------------------------------------
# 端点
# ---------------------------------------------------------------------------


async def _book(db: AsyncSession, space: Any) -> None:
    await _make_node(db, space=space, path="数学/导数.md", title="导数的概念", body=_NOTE_A)
    await _make_node(db, space=space, path="数学/积分.md", title="定积分", body=_NOTE_B)
    await db.commit()


@pytest.mark.asyncio
async def test_twelve_questions_in_batches_without_repeats(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    scripts = [_script(*[_item(i) for i in range(n, n + 4)]) for n in (0, 4, 8)]
    client, gateway, space, _b, user = await _setup(db, session_factory, scripts=scripts)
    await _book(db, space)
    response = await client.post(
        _QUIZ.format(slug="book-a"),
        json={"session_type": "diagnostic", "chapter": "导数的概念", "count": 12},
    )
    events = _sse_events(response.text)
    assert events[0]["type"] == "plan" and events[0]["total"] == 12
    frames = [e for e in events if e["type"] == "question"]
    assert [f["index"] for f in frames] == list(range(1, 13))
    assert len({f["question"]["stem"] for f in frames}) == 12
    assert {f["question"]["level"] for f in frames} <= set(LEVEL_LABELS)
    assert events[-2]["questions"] == [f["question"] for f in frames]
    assert [c[0] for c in gateway.calls] == [RoutingMode.QUIZ] * 3
    # 每批都点名考点并带上正文；后一批看得到前面出过的题。
    for _mode, messages in gateway.calls:
        assert round_rules(4) in messages[0]["content"]
        assert "【命题清单】" in messages[-1]["content"]
    assert "切线斜率就是导数" in gateway.calls[0][1][-1]["content"]
    assert _SCENES[0] not in gateway.calls[0][1][-1]["content"]
    assert _SCENES[0] in gateway.calls[2][1][-1]["content"]

    answers = [
        {
            "question_index": f["index"],
            "selected_index": f["question"]["correct_index"],
            **{k: f["question"][k] for k in ("stem", "concept_name", "difficulty", "correct_index")},
        }
        for f in frames
    ]
    saved = await client.post(
        _SUBMIT.format(slug="book-a"), json={"chapter": "导数的概念", "answers": answers}
    )
    assert len(saved.json()["data"]["entry_ids"]) == 12
    rows = (
        await db.execute(select(LearningEntry).where(LearningEntry.user_id == user.id))
    ).scalars()
    assert len(list(rows)) == 12


@pytest.mark.asyncio
async def test_repeated_and_broken_questions_are_replaced_not_shown(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    scripts = [
        # 第 2 题只是换了问法 → 去掉；第 4 题泄题 → 停下。
        _script(
            _item(0),
            _item(1, stem=_SCENES[0].replace("第三", "第 9 "), options=_item(0)["options"]),
            _item(2),
            _item(3, options=["桥（推荐）", "乙", "丙", "丁"]),
        ),
        _script(_item(4), _item(5)),
    ]
    client, gateway, space, _b, _user = await _setup(db, session_factory, scripts=scripts)
    await _book(db, space)
    response = await client.post(
        _QUIZ.format(slug="book-a"),
        json={"session_type": "diagnostic", "chapter": "导数的概念", "count": 4},
    )
    events = _sse_events(response.text)
    kinds = [e["type"] for e in events]
    # 已出的好题留着，不整轮作废。
    assert "reset" not in kinds and "notice" not in kinds and "degraded" not in kinds
    stems = [q["stem"] for q in events[-2]["questions"]]
    assert stems == [_SCENES[0], _SCENES[2], _SCENES[4], _SCENES[5]]
    assert "恰好出 2 道题" in gateway.calls[1][1][0]["content"]


@pytest.mark.asyncio
async def test_round_that_cannot_be_filled_says_so(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    same = [_item(0), _item(0), _item(0), _item(1)]
    client, _gateway, space, _b, _user = await _setup(
        db, session_factory, scripts=[_script(*same), _script(*same[:2]), _script(*same[:2])]
    )
    await _book(db, space)
    response = await client.post(
        _QUIZ.format(slug="book-a"),
        json={"session_type": "diagnostic", "chapter": "导数的概念", "count": 4},
    )
    events = _sse_events(response.text)
    (notice,) = [e for e in events if e["type"] == "notice"]
    assert "原定 4 题" in notice["text"] and "本轮共 2 题" in notice["text"]
    assert len(events[-2]["questions"]) == 2


@pytest.mark.asyncio
async def test_blueprint_announces_exactly_what_gets_generated(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    scripts = [_script(*[_item(i) for i in range(n, n + 4)]) for n in (0, 4, 8)]
    client, gateway, space, _b, _user = await _setup(db, session_factory, scripts=scripts)
    await _book(db, space)
    picked = ["导数的概念", "定积分"]
    shown = (
        await client.post(_BLUEPRINT.format(slug="book-a"), json={"chapters": picked})
    ).json()["data"]
    assert gateway.calls == []  # 预览不调模型
    assert shown["count"] == shown["used"] == sum(len(c["points"]) for c in shown["chapters"])
    assert sum(s["count"] for s in shown["sections"]) == shown["count"]
    assert sum(s["score"] for s in shown["sections"]) == 100
    assert "每个重点知识点命一题" in shown["rule"]

    response = await client.post(
        _QUIZ.format(slug="book-a"),
        # 组卷不采用客户端给的题量。
        json={
            "session_type": "diagnostic",
            "mode": "comprehensive",
            "chapters": picked,
            "count": 1,
        },
    )
    events = _sse_events(response.text)
    questions = events[-2]["questions"]
    assert events[0]["total"] == len(questions) == shown["count"]
    assert {q["chapter"] for q in questions} == set(picked)
    assert sum(q["score"] for q in questions) == 100


@pytest.mark.asyncio
async def test_blueprint_refuses_exercises_and_marks_missing_notes(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    client, _gateway, space, _b, _user = await _setup(db, session_factory)
    await _book(db, space)
    url = _BLUEPRINT.format(slug="book-a")
    assert (await client.post(url, json={"chapters": ["极限练习"]})).status_code == 400
    assert (await client.post(url, json={"chapters": [" "]})).status_code == 400
    data = (await client.post(url, json={"chapters": ["定积分", "查无此篇xyz"]})).json()["data"]
    assert [c["missing"] for c in data["chapters"]] == [False, True]


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 13])
async def test_count_is_bounded(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession], count: int
) -> None:
    client, gateway, _space, _b, _user = await _setup(db, session_factory)
    response = await client.post(
        _QUIZ.format(slug="book-a"),
        json={"session_type": "diagnostic", "chapter": "极限与连续", "count": count},
    )
    assert response.status_code == 400
    assert gateway.calls == []


@pytest.mark.asyncio
async def test_path_picks_the_right_one_of_two_notes_with_the_same_title(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    client, gateway, space, _b, _user = await _setup(
        db, session_factory, scripts=[_script(_item(0))]
    )
    for folder, word in (("a", "潮汐资料"), ("b", "冰川资料")):
        await _make_node(db, space=space, path=f"{folder}/综述.md", title="综述", body=f"讲{word}。")
    await db.commit()
    await client.post(
        _QUIZ.format(slug="book-a"),
        json={
            "session_type": "diagnostic",
            "chapter": "综述",
            "chapter_path": "b/综述.md",
            "count": 1,
        },
    )
    sent = gateway.calls[0][1][-1]["content"]
    assert "冰川资料" in sent and "潮汐资料" not in sent


def test_migration_0051_upgrades_only_the_untouched_prompt() -> None:
    """Round trip 0051: factory text moves with the version, an edited one stays."""
    from sqlalchemy import text

    from app.services.quiz_prompt_v4 import QUIZ_SYSTEM_PROMPT_V4
    from app.services.quiz_service import _SYSTEM_PROMPT_QUIZ
    from tests._migrated_db import run_alembic

    admin, name, url = build_migrated_url("kbsite_v230_m51")

    async def prompt(new: str | None = None) -> tuple[str, int]:
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                if new is not None:
                    await conn.execute(
                        text(
                            "UPDATE site_config SET value_json = jsonb_build_object('v', "
                            "CAST(:v AS text)) WHERE key = 'ai_quiz_system_prompt'"
                        ),
                        {"v": new},
                    )
                value = await conn.scalar(
                    text(
                        "SELECT value_json->>'v' FROM site_config "
                        "WHERE key = 'ai_quiz_system_prompt'"
                    )
                )
                seeded = await conn.scalar(
                    text("SELECT count(*) FROM prompt_templates WHERE name LIKE 'pbl_%'")
                )
                return str(value), int(seeded or 0)
        finally:
            await engine.dispose()

    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        assert asyncio.run(prompt()) == (_SYSTEM_PROMPT_QUIZ, 7)
        assert run_alembic(url, "downgrade", "0050_micro_pbl_core")[0] == 0
        assert asyncio.run(prompt()) == (QUIZ_SYSTEM_PROMPT_V4, 0)
        asyncio.run(prompt("站长自己写的提示词"))
        migrate_blocking(url)
        assert asyncio.run(prompt()) == ("站长自己写的提示词", 7)
    finally:
        asyncio.run(drop_database(admin, name))
