"""v4.5.0：出题全面化、作业/试卷题源、两种改错串联与按时重做、书写过程与整页手写。

每条用例钉住的东西：

* **整本书轮着出** -- 旧版永远取路径前几页；现在主考点取本人用得最少的一页，6 页的书出 6 道
  覆盖 6 页；题型轮换、难度节奏、学生指定的题型 / 难度写进 meta 与请求。
* **题源** -- origin=original / variant + 一页作业或粘贴的题目，请求里带【题源】，不带书内资料；
  题源太短 400 且不扣费。
* **自己的错** -- 当场改对的那一步也进错题本（self_fixed，一天后复习）；能对上规则时记下错因。
* **复习节奏** -- 1/3/7 天；提前重做不算一轮；AI 填写那轮不算；三轮掌握。
* **同类找茬** -- target_rule 指定时优先造那一类错。
* **快照序号** -- 自己作答的快照只含写过的步骤，订正按快照里那一步的序号找参考步。
* **书写过程** -- 流畅 / 有犹豫 / 很吃力三档；提交时随事件留底；掌握度按知识点汇总。
* **整页手写** -- 模型逐行判 + 关键步写回各步。

Runs against a REAL migrated database (alembic head, incl. 0058).
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

import app.models  # noqa: F401 - registers every mapper on Base.metadata
from app.api.deps import get_user_context
from app.api.v1 import ai as ai_api
from app.api.v1 import solve as solve_api
from app.core.deps import get_db
from app.models.enums import (
    SolveAttemptStatus,
    SolveErrorSource,
    SolveErrorStage,
    SolveProblemStatus,
    SolveVerdict,
)
from app.models.solve import (
    SolveAttempt,
    SolveErrorItem,
    SolveEvent,
    SolveProblem,
    SolveRefStep,
    SolveStep,
)
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.ai_gateway.routing import RoutingMode
from app.services.solve import billing, review
from app.services.solve.concept_perturb import classify_own_error
from app.services.solve.writing import fluency, trace_note
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_solve_ai_v201 import _trial_user
from tests.test_stage_p1_4_rag import _auth_context, _grant_licence, _make_node, _make_space

_PREFIX = "kbsite_solve_v450"
_WIPED_TABLES = (
    "solve_events",
    "solve_steps",
    "solve_error_items",
    "solve_attempts",
    "solve_ref_steps",
    "solve_problems",
    "learning_entries",
    "ai_user_messages",
    "ai_daily_usage",
    "highlights",
    "node_tags",
    "links",
    "node_contents",
    "node_versions",
    "nodes",
    "licenses",
    "tags",
    "audit_logs",
    "spaces",
    "users",
)


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    admin, name, url = build_migrated_url(_PREFIX)
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def session_factory(migrated_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine: AsyncEngine = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        yield async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture
async def db(session_factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    from app.db.base import Base

    async with session_factory() as session:
        yield session
    async with session_factory() as cleanup:
        for name in _WIPED_TABLES:
            await cleanup.execute(delete(Base.metadata.tables[name]))
        await cleanup.commit()


@pytest.fixture(autouse=True)
def _bind_factory(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.db.session as db_session

    monkeypatch.setattr(db_session, "_session_factory", session_factory)

    async def _free(*_args: Any, **kwargs: Any) -> billing.Charge:
        return billing.Charge(kind="paid", credits=0, mode=str(kwargs.get("mode", "practice")))

    # 出题扣费另有用例覆盖；这里只看出题内容，免得余额不够打断轮换。
    monkeypatch.setattr(billing, "charge_problem", _free)


def _problem(title: str, *, key: str = "由公式得 $a \\leq b$") -> dict[str, Any]:
    return {
        "title": title,
        "statement_md": "已知条件，求结论。",
        "steps": [
            {"ordinal": 1, "kind": "routine", "step_md": "整理已知"},
            {"ordinal": 2, "kind": "key", "step_md": key},
            {"ordinal": 3, "kind": "routine", "step_md": "写出结论 $a = 1$"},
        ],
        "solution_md": "标准解答。",
        "alternative_hints": [],
    }


class _Gateway:
    """Replays a problem JSON for generation, a page verdict for page judging."""

    def __init__(
        self, *, page: dict[str, Any] | None = None, key: str = "由公式得 $a \\leq b$"
    ) -> None:
        self.calls: list[list[dict[str, str]]] = []
        self.page = page
        self.key = key
        self.count = 0

    async def ensure_available(self, mode: RoutingMode) -> None:
        return None

    async def stream(
        self,
        *,
        mode: RoutingMode,
        messages: Any,
        request_id: str | None = None,
        enable_thinking: bool | None = None,
    ) -> AsyncIterator[GatewayEvent]:
        self.calls.append([dict(m) for m in messages])
        system = messages[0]["content"] if messages else ""
        if "整道题的解答写在了一页上" in system and self.page is not None:
            payload = json.dumps(self.page, ensure_ascii=False)
        elif "命题助教" in system:
            self.count += 1
            payload = json.dumps(_problem(f"第{self.count}题", key=self.key), ensure_ascii=False)
        else:
            payload = "好的。"
        yield GatewayEvent(GatewayEventKind.DELTA, text=payload)
        yield GatewayEvent(GatewayEventKind.DONE)


def _app(gateway: object, factory: async_sessionmaker[AsyncSession], auth: Any) -> FastAPI:
    from app.core.errors import register_exception_handlers

    application = FastAPI()
    register_exception_handlers(application)

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    application.dependency_overrides[get_user_context] = lambda: auth
    application.dependency_overrides[get_db] = _override_db
    application.dependency_overrides[ai_api.get_gateway] = lambda: gateway
    application.include_router(solve_api.router, prefix="/api/v1")
    return application


def _client(application: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=application), base_url="http://test")


async def _user(db: AsyncSession, email: str) -> Any:
    user = await _trial_user(db, email=email)
    await _grant_licence(db, user)
    await db.commit()
    return user


async def _book(db: AsyncSession, slug: str, pages: int) -> tuple[Any, list[Any]]:
    space = await _make_space(db, slug=slug, name="书")
    nodes = []
    for i in range(1, pages + 1):
        nodes.append(
            await _make_node(
                db,
                space=space,
                path=f"concepts/{i:02d}-第{i}章.md",
                title=f"第{i}章",
                body=f"第{i}章的知识点正文。\n\n第{i}章的例子。",
            )
        )
    await db.commit()
    return space, nodes


def _user_message(call: list[dict[str, str]]) -> str:
    return call[-1]["content"]


# ---------------------------------------------------------------------------
# 整本书轮着出
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_generation_rotates_through_the_whole_book(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _user(db, "rotate@example.com")
    space, nodes = await _book(db, "rotate-book", pages=6)
    gateway = _Gateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        for _ in range(6):
            resp = await client.post(
                f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
            )
            assert resp.status_code == 200, resp.text
    async with session_factory() as check:
        rows = (
            (await check.execute(select(SolveProblem).where(SolveProblem.space_id == space.id)))
            .scalars()
            .all()
        )
    mains = {row.meta["source_node_ids"][0] for row in rows}
    assert mains == {str(n.id) for n in nodes}, "6 道题的主考点应覆盖全书 6 页"
    types = [row.meta["problem_type"] for row in rows]
    assert len(set(types[:4])) == 4, "前 4 道题型各不相同"
    assert {row.meta["difficulty"] for row in rows} <= {"basic", "medium", "hard"}
    last = _user_message(gateway.calls[-1])
    assert "【本次命题要求】" in last and "最近已经出过" in last


@pytest.mark.asyncio
async def test_student_chosen_type_and_difficulty_are_used(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _user(db, "chosen@example.com")
    space, _nodes = await _book(db, "chosen-book", pages=3)
    gateway = _Gateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate",
            json={"mode": "solve", "problem_type": "proof", "difficulty": "hard"},
        )
    assert resp.status_code == 200, resp.text
    message = _user_message(gateway.calls[-1])
    assert "证明题" in message and "提高题" in message
    async with session_factory() as check:
        problem = await check.get(SolveProblem, uuid.UUID(resp.json()["data"]["problem_id"]))
    assert problem is not None
    assert problem.meta["problem_type"] == "proof" and problem.meta["difficulty"] == "hard"


# ---------------------------------------------------------------------------
# 作业 / 试卷题源
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_original_problem_from_a_homework_page(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _user(db, "paper@example.com")
    space, _nodes = await _book(db, "paper-book", pages=2)
    paper = await _make_node(
        db,
        space=space,
        path="作业/第三周作业.md",
        title="第三周作业",
        body="1. 求 $\\lim_{x\\to 0} \\frac{\\sin 3x}{x}$。\n\n2. 证明 $e^x \\geq 1 + x$。",
    )
    await db.commit()
    gateway = _Gateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate",
            json={
                "mode": "solve",
                "origin": "original",
                "source_node_id": str(paper.id),
                "source_pick": "第 2 题",
            },
        )
    assert resp.status_code == 200, resp.text
    message = _user_message(gateway.calls[-1])
    assert "【题源】" in message and "e^x" in message and "第 2 题" in message
    assert "照原题完整转写" in message
    assert "【书内资料】" not in message
    async with session_factory() as check:
        problem = await check.get(SolveProblem, uuid.UUID(resp.json()["data"]["problem_id"]))
    assert problem is not None
    assert problem.meta["origin"] == "original"
    assert problem.meta["source_node_ids"] == [str(paper.id)]


@pytest.mark.asyncio
async def test_variant_from_pasted_text_and_short_paste_rejected(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _user(db, "paste@example.com")
    space, _nodes = await _book(db, "paste-book", pages=1)
    gateway = _Gateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        ok_resp = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate",
            json={
                "mode": "solve",
                "origin": "variant",
                "source_text": "设 $f(x)=x^3-3x$，求 $f$ 的单调区间与极值。",
            },
        )
        short = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate",
            json={"mode": "solve", "origin": "variant", "source_text": "求导"},
        )
    assert ok_resp.status_code == 200, ok_resp.text
    assert "条件或数据不同的新题" in _user_message(gateway.calls[-1])
    assert short.status_code == 400
    assert len(gateway.calls) == 1, "题源不合格时不应调用模型"


# ---------------------------------------------------------------------------
# 自己的错：当场改对也进错题本；错因归类
# ---------------------------------------------------------------------------


def test_classify_own_error_matches_rules_or_says_nothing() -> None:
    assert classify_own_error("a \\geq b", "得 $a \\leq b$") == "inequality_flip"
    assert classify_own_error("\\ln a + \\ln b", "$\\ln(a+b)$") == "log_sum_split"
    assert classify_own_error("a \\leq b", "得 $a \\leq b$") is None
    assert classify_own_error("x = 7", "$x = 3$") is None


async def _attempt_with_steps(
    db: AsyncSession, *, user: Any, space: Any
) -> tuple[SolveProblem, SolveAttempt]:
    problem = SolveProblem(
        space_id=space.id,
        node_id=None,
        source="ai",
        created_by=user.id,
        ordinal=1,
        title="自己的题",
        statement_md="题面",
        answer_md="解答",
        status=SolveProblemStatus.PUBLISHED,
        meta={},
    )
    db.add(problem)
    await db.flush()
    db.add_all(
        [
            SolveRefStep(problem_id=problem.id, ordinal=1, step_md="整理", kind="routine"),
            SolveRefStep(problem_id=problem.id, ordinal=2, step_md="得 $a \\leq b$", kind="key"),
            SolveRefStep(problem_id=problem.id, ordinal=3, step_md="整理", kind="routine"),
            SolveRefStep(problem_id=problem.id, ordinal=4, step_md="得 $x = 3$", kind="key"),
        ]
    )
    attempt = SolveAttempt(
        user_id=user.id,
        space_id=space.id,
        problem_id=problem.id,
        status=SolveAttemptStatus.IN_PROGRESS,
    )
    db.add(attempt)
    await db.flush()
    return problem, attempt


@pytest.mark.asyncio
async def test_self_fixed_step_enters_error_book_due_tomorrow(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    from app.services.solve_service import create_error_items_for_attempt

    user = await _user(db, "selffix@example.com")
    space, _nodes = await _book(db, "selffix-book", pages=1)
    _problem_row, attempt = await _attempt_with_steps(db, user=user, space=space)
    db.add_all(
        [
            SolveStep(
                attempt_id=attempt.id, ordinal=2, latex="a \\leq b", verdict=SolveVerdict.CORRECT
            ),
            SolveStep(
                attempt_id=attempt.id, ordinal=4, latex="x = 3", verdict=SolveVerdict.CORRECT
            ),
            SolveEvent(
                attempt_id=attempt.id,
                kind="step_submitted",
                payload={"ordinal": 2, "verdict": "incorrect", "latex": "a \\geq b"},
            ),
            SolveEvent(
                attempt_id=attempt.id,
                kind="step_submitted",
                payload={"ordinal": 2, "verdict": "correct"},
            ),
        ]
    )
    await db.flush()
    created = await create_error_items_for_attempt(db, user_id=user.id, attempt=attempt)
    await db.commit()
    assert created == 1
    item = (
        await db.execute(select(SolveErrorItem).where(SolveErrorItem.attempt_id == attempt.id))
    ).scalar_one()
    assert item.self_fixed is True
    assert item.error_rule == "inequality_flip"
    assert item.wrong_steps[0]["latex"] == "a \\geq b"
    assert item.first_error_idx == 0
    assert item.review_due_at is not None
    assert timedelta(hours=23) < item.review_due_at - datetime.now(UTC) < timedelta(hours=25)


@pytest.mark.asyncio
async def test_step3_uses_the_snapshot_ordinal_not_index_plus_one(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """快照只含第 2、4 步：错在下标 1 = 第 4 步，参考应取第 4 步（旧写法会取第 2 步）。"""
    user = await _user(db, "snapshot@example.com")
    space, _nodes = await _book(db, "snapshot-book", pages=1)
    problem, attempt = await _attempt_with_steps(db, user=user, space=space)
    item = SolveErrorItem(
        user_id=user.id,
        space_id=space.id,
        problem_id=problem.id,
        attempt_id=attempt.id,
        source=SolveErrorSource.ATTEMPT,
        wrong_steps=[
            {"ordinal": 2, "latex": "a \\leq b", "verdict": "correct", "lead_md": ""},
            {"ordinal": 4, "latex": "x = 7", "verdict": "incorrect", "lead_md": ""},
        ],
        first_error_idx=1,
        standard_reason="",
        stage=SolveErrorStage.LOCATED,
    )
    db.add(item)
    await db.commit()
    async with _client(_app(_Gateway(), session_factory, _auth_context(user))) as client:
        assist = await client.post(f"/api/v1/solve/error-items/{item.id}/correct-assist")
        # 守卫：要先解释或订正过；直接把 stage 推到 explained 再取。
        assert assist.status_code == 400
        async with session_factory() as s:
            row = await s.get(SolveErrorItem, item.id)
            assert row is not None
            row.stage = SolveErrorStage.EXPLAINED
            await s.commit()
        assist = await client.post(f"/api/v1/solve/error-items/{item.id}/correct-assist")
    assert assist.status_code == 200, assist.text
    assert assist.json()["data"]["corrected_latex"] == "x = 3"


# ---------------------------------------------------------------------------
# 复习节奏
# ---------------------------------------------------------------------------


def _item(**kw: Any) -> SolveErrorItem:
    base: dict[str, Any] = {
        "source": SolveErrorSource.ATTEMPT,
        "review_round": 0,
        "review_due_at": None,
    }
    base.update(kw)
    return SolveErrorItem(**base)


def test_review_schedule_1_3_7_then_mastered() -> None:
    now = datetime(2026, 12, 30, 9, tzinfo=UTC)
    item = _item()
    review.on_corrected(item, assisted=False, now=now)
    assert item.review_due_at == now + timedelta(days=1) and item.review_round == 0
    # 提前重做：不算一轮，日期不变。
    review.on_corrected(item, assisted=False, now=now + timedelta(hours=3))
    assert item.review_due_at == now + timedelta(days=1) and item.review_round == 0
    day1 = now + timedelta(days=1, hours=1)
    review.on_corrected(item, assisted=False, now=day1)
    assert item.review_round == 1 and item.review_due_at == day1 + timedelta(days=3)
    day4 = day1 + timedelta(days=3, hours=1)
    # AI 填写的那一轮不算。
    review.on_corrected(item, assisted=True, now=day4)
    assert item.review_round == 1 and item.review_due_at == day4 + timedelta(days=1)
    day5 = day4 + timedelta(days=1, hours=1)
    review.on_corrected(item, assisted=False, now=day5)
    assert item.review_round == 2 and item.review_due_at == day5 + timedelta(days=7)
    day12 = day5 + timedelta(days=7, hours=1)
    review.on_corrected(item, assisted=False, now=day12)
    assert item.review_round == 3 and item.review_due_at is None
    assert review.review_projection(item, now=day12)["mastered"] is True


def test_auto_items_are_not_scheduled() -> None:
    item = _item(source=SolveErrorSource.AUTO)
    review.on_corrected(item, assisted=False)
    assert item.review_due_at is None


# ---------------------------------------------------------------------------
# 同类找茬
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_targeted_correction_injects_the_requested_error_type(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _user(db, "target@example.com")
    space, _nodes = await _book(db, "target-book", pages=2)
    gateway = _Gateway(key="由公式得 $\\frac{a}{b} \\leq c$")
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        default = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/corrections/generate",
            json={"problem_type": "calc"},
        )
        targeted = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/corrections/generate",
            json={"problem_type": "calc", "target_rule": "fraction_swap"},
        )
    assert default.status_code == 200, default.text
    assert targeted.status_code == 200, targeted.text
    assert default.json()["data"]["item"]["error_rule"] == "inequality_flip"
    assert targeted.json()["data"]["item"]["error_rule"] == "fraction_swap"
    assert targeted.json()["data"]["item"]["error_label"] == "分子分母颠倒"


# ---------------------------------------------------------------------------
# 书写过程
# ---------------------------------------------------------------------------


def test_fluency_levels() -> None:
    assert fluency(None) is None
    assert fluency({"strokes": 0, "keys": 0}) is None
    assert fluency({"think_ms": 3000, "strokes": 12}) == "fluent"
    assert fluency({"think_ms": 30_000, "strokes": 12}) == "hesitant"
    assert fluency({"think_ms": 4000, "strokes": 12, "erases": 4}) == "hesitant"
    assert fluency({"think_ms": 4000, "strokes": 20, "erases": 10}) == "struggled"
    assert fluency({"think_ms": 4000, "strokes": 20, "longest_pause_ms": 60_000}) == "struggled"
    assert fluency({"think_ms": 4000, "keys": 30, "rewrites": 2}) == "struggled"
    assert "40 秒" in trace_note({"think_ms": 40_000, "strokes": 12})
    assert trace_note({"think_ms": 1000, "strokes": 12}) == ""


@pytest.mark.asyncio
async def test_page_submit_writes_key_verdicts_and_mastery_reads_them(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _user(db, "page@example.com")
    space, nodes = await _book(db, "page-book", pages=1)
    problem, attempt = await _attempt_with_steps(db, user=user, space=space)
    problem.meta = {"source_node_ids": [str(nodes[0].id)]}
    await db.commit()
    page = {
        "lines": [
            {"n": 1, "verdict": "correct"},
            {"n": 2, "verdict": "correct"},
            {"n": 3, "verdict": "incorrect"},
        ],
        "keys": [
            {"ordinal": 2, "verdict": "correct", "line": 2},
            {"ordinal": 4, "verdict": "incorrect", "line": 3},
        ],
        "first_error": 3,
        "comment": "第 3 行代入时符号错了。",
    }
    trace = {"think_ms": 50_000, "strokes": 30, "erases": 5, "source": "page"}
    async with _client(_app(_Gateway(page=page), session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/page",
            json={"lines": ["整理已知", "a \\leq b", "x = 7"], "trace": trace},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["first_error"] == 3
        assert [k["verdict"] for k in data["keys"]] == ["correct", "incorrect"]
        assert data["fluency"] == "hesitant"
        assert "50 秒" in data["trace_note"]
        mastery = await client.get("/api/v1/solve/mastery")
    async with session_factory() as check:
        steps = {
            s.ordinal: s
            for s in (
                await check.execute(select(SolveStep).where(SolveStep.attempt_id == attempt.id))
            ).scalars()
        }
    assert steps[2].verdict == SolveVerdict.CORRECT and steps[2].latex == "a \\leq b"
    assert steps[4].verdict == SolveVerdict.INCORRECT and steps[4].latex == "x = 7"
    body = mastery.json()["data"]
    assert body["evidence"] == 2
    assert body["topics"][0]["name"] == "第1章"
    # 一步写对但有犹豫（0.6）+ 一步写错（0）→ 0.3，还没掌握。
    assert body["topics"][0]["level"] == "weak"
    assert body["fluency"] == {"有犹豫": 2}


@pytest.mark.asyncio
async def test_page_submit_falls_back_cleanly_when_model_fails(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _user(db, "page-fail@example.com")
    space, _nodes = await _book(db, "page-fail-book", pages=1)
    _problem_row, attempt = await _attempt_with_steps(db, user=user, space=space)
    await db.commit()
    async with _client(_app(_Gateway(page=None), session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/page", json={"lines": ["a \\leq b"]}
        )
    assert resp.status_code == 503
    async with session_factory() as check:
        count = len(
            (await check.execute(select(SolveStep).where(SolveStep.attempt_id == attempt.id)))
            .scalars()
            .all()
        )
    assert count == 0
