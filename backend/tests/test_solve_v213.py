"""V2.1.3 backend regression: continue panel SSE + judge tolerance.

What each case pins down (需求一/三/八):

* **Continue panel (需求一)** -- POST /attempts/{id}/continue streams SSE:
  the FIRST delta is the anchor step's reference correct content (zero
  model), then the SOLVE-mode fill streams up to the next key step; the
  stream ends with ``done``. Empty routine slots land as correct SolveStep
  rows; rows the student already wrote are NEVER touched.
* **Idempotent replay** -- a second continue on the same window replays the
  cached steps_revealed payload with zero model calls; the cache is shared
  with /reveal include_anchor=true (same window shape).
* **Degradation** -- no channel or a mid-stream ERROR falls back to the
  reference routine replay (never a 500), still persists + ledgers.
* **Judge tolerance (需求三/八)** -- the judge system prompt admits verbatim
  reference-prose restatements (no formula) and synonymous terms
  (逆函数=反函数); the fake judge turns such submissions into correct.

Runs against a REAL migrated database (alembic head).
"""

from __future__ import annotations

import asyncio
import json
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

import app.models  # noqa: F401 - registers every mapper on Base.metadata
from app.models.enums import SolveAttemptStatus, SolveVerdict
from app.models.solve import SolveAttempt, SolveEvent, SolveStep
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.ai_gateway.routing import NoChannelAvailable, RoutingMode
from app.services.solve import ai_problem
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_solve_v211 import (
    _WIPED_TABLES,
    _app,
    _client,
    _seed_problem,
    _trial_user,
)
from tests.test_stage_p1_4_rag import _auth_context, _grant_licence, _make_space

_PREFIX = "kbsite_solve_v213"

#: 流式补写 canned 输出：连贯 Markdown（不编号），供面板渲染。
_CONTINUE_TEXT = (
    "先把条件代入：由 $x=1$ 出发，两边加一得到 $x+1=2$。\n\n"
    "再整理：$2x = 2$，于是中间演算完成，等待下一个关键步。"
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
async def db(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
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


class _FakeGateway:
    """Canned replies keyed by system prompt; continue branch streams prose.

    「独立的只读面板」是 CONTINUE_SYSTEM 的独有标记，先于「演算助教」匹配
    （两者都含该词）。``fail_continue`` 让补写流发 ERROR（兜底证明）；
    ``no_channel`` 让 ensure_available 抛 NoChannelAvailable（降级证明）。
    """

    def __init__(
        self,
        *,
        continue_text: str = _CONTINUE_TEXT,
        fail_continue: bool = False,
        no_channel: bool = False,
    ) -> None:
        self.continue_text = continue_text
        self.fail_continue = fail_continue
        self.no_channel = no_channel
        self.calls: list[tuple[RoutingMode, list[dict[str, str]]]] = []

    async def ensure_available(self, mode: RoutingMode) -> None:
        if self.no_channel:
            raise NoChannelAvailable("无可用通道")
        return None

    async def stream(
        self,
        *,
        mode: RoutingMode,
        messages: Any,
        request_id: str | None = None,
        enable_thinking: bool | None = None,
        **extra: Any,
    ) -> AsyncIterator[GatewayEvent]:
        self.calls.append((mode, [dict(m) for m in messages]))
        system = messages[0]["content"] if messages else ""
        if "独立的只读面板" in system:
            if self.fail_continue:
                yield GatewayEvent(GatewayEventKind.ERROR, text="上游中断")
                return
            payload = self.continue_text
        elif "判分助教" in system:
            payload = json.dumps(
                {"verdict": "correct", "reason": "思路与参考一致"}, ensure_ascii=False
            )
        elif "演算助教" in system:
            payload = "1. 接着化简 $x+1$。\n2. 整理得到 $2x$。"
        elif "这道题的错因是" in system:
            payload = "这道题的错因是把条件写反了。"
        else:
            payload = json.dumps({"accept": True, "reason": "等价"}, ensure_ascii=False)
        for i in range(0, len(payload), 40):
            yield GatewayEvent(GatewayEventKind.DELTA, text=payload[i : i + 40])
        yield GatewayEvent(GatewayEventKind.DONE)


async def _seed_attempt(db: AsyncSession, *, slug: str, email: str) -> tuple[Any, SolveAttempt]:
    user = await _trial_user(db, email=email)
    await _grant_licence(db, user)
    space = await _make_space(db, slug=slug, name="书")
    problem = await _seed_problem(db, space=space, title="补写面板题", created_by=user.id)
    attempt = SolveAttempt(
        user_id=user.id,
        space_id=space.id,
        problem_id=problem.id,
        status=SolveAttemptStatus.IN_PROGRESS,
    )
    db.add(attempt)
    await db.commit()
    return user, attempt


def _frames(body: str) -> list[dict[str, Any]]:
    """Parse an SSE body into payload dicts (data: {json} frames)."""
    out: list[dict[str, Any]] = []
    for block in body.split("\n\n"):
        line = block.strip()
        if line.startswith("data: "):
            out.append(json.loads(line[len("data: ") :]))
    return out


# ---------------------------------------------------------------------------
# 需求一：独立只读面板流式补写
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_continue_streams_anchor_first_then_fill(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user, attempt = await _seed_attempt(db, slug="v213-cont", email="v213-cont@example.com")
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/continue", json={"from_ordinal": 1}
        )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/event-stream")
    frames = _frames(resp.text)
    deltas = [f["text"] for f in frames if f.get("type") == "delta"]
    assert deltas, frames
    # 第一帧：锚步参考正确内容（确定性，先填上一步应填的正确内容）。
    assert deltas[0].startswith("关键一 $x=1$")
    # 后续帧拼出流式补写全文，且不含下一关键步结论。
    assert "".join(deltas[1:]) == _CONTINUE_TEXT
    assert frames[-1] == {"type": "done"}
    # 走 SOLVE 路由 + CONTINUE_SYSTEM。
    cont_calls = [
        (mode, messages)
        for mode, messages in gateway.calls
        if "独立的只读面板" in messages[0]["content"]
    ]
    assert len(cont_calls) == 1
    assert cont_calls[0][0] is RoutingMode.SOLVE
    assert "不要提前写出下一个关键步的结论" in cont_calls[0][1][0]["content"]
    # 无编号成文：整段面板内容落第一个空槽位（correct）；锚步不落库覆盖。
    async with session_factory() as check:
        rows = (
            (
                await check.execute(
                    select(SolveStep).where(SolveStep.attempt_id == attempt.id)
                )
            )
            .scalars()
            .all()
        )
    by_ord = {row.ordinal: row for row in rows}
    assert set(by_ord) == {2}
    assert by_ord[2].verdict is SolveVerdict.CORRECT


@pytest.mark.asyncio
async def test_continue_never_overwrites_student_rows(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user, attempt = await _seed_attempt(db, slug="v213-keep", email="v213-keep@example.com")
    # 学生已写第2步（自己的内容）。
    db.add(
        SolveStep(
            attempt_id=attempt.id, ordinal=2, latex="x+1", verdict=SolveVerdict.CORRECT
        )
    )
    await db.commit()
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/continue", json={"from_ordinal": 1}
        )
    assert resp.status_code == 200, resp.text
    async with session_factory() as check:
        row2 = (
            await check.execute(
                select(SolveStep).where(
                    SolveStep.attempt_id == attempt.id, SolveStep.ordinal == 2
                )
            )
        ).scalar_one()
        rows = (
            (
                await check.execute(
                    select(SolveStep).where(SolveStep.attempt_id == attempt.id)
                )
            )
            .scalars()
            .all()
        )
    # 学生行原样保留；无编号成文时不新建其余槽位行。
    assert row2.latex == "x+1"
    assert {row.ordinal for row in rows} == {2}


@pytest.mark.asyncio
async def test_continue_idempotent_replay_zero_model(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user, attempt = await _seed_attempt(db, slug="v213-idem", email="v213-idem@example.com")
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        r1 = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/continue", json={"from_ordinal": 1}
        )
        calls_before = len(gateway.calls)
        r2 = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/continue", json={"from_ordinal": 1}
        )
    assert r1.status_code == 200 and r2.status_code == 200
    assert len(gateway.calls) == calls_before  # 第二次零模型
    f1, f2 = _frames(r1.text), _frames(r2.text)
    assert f1[-1] == f2[-1] == {"type": "done"}
    # 分块粒度可以不同，拼接全文必须一致。
    assert "".join(f["text"] for f in f2 if f.get("type") == "delta") == "".join(
        f["text"] for f in f1 if f.get("type") == "delta"
    )
    # /reveal include_anchor=true 命中同一缓存（无编号成文只含锚+整段），零模型。
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        r3 = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/reveal",
            json={"upto_ordinal": 1, "include_anchor": True},
        )
    assert r3.status_code == 200, r3.text
    assert [row["ordinal"] for row in r3.json()["data"]["steps"]] == [1, 2]
    assert len(gateway.calls) == calls_before


@pytest.mark.asyncio
async def test_continue_stream_error_falls_back_to_reference(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user, attempt = await _seed_attempt(db, slug="v213-fail", email="v213-fail@example.com")
    gateway = _FakeGateway(fail_continue=True)
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/continue", json={"from_ordinal": 1}
        )
    assert resp.status_code == 200, resp.text
    frames = _frames(resp.text)
    text = "".join(f["text"] for f in frames if f.get("type") == "delta")
    # 兜底回放参考 routine，绝不半途 500。
    assert "常规二 $x+1$" in text and "常规三 $2x$" in text
    assert frames[-1] == {"type": "done"}
    async with session_factory() as check:
        events = (
            (
                await check.execute(
                    select(SolveEvent).where(
                        SolveEvent.attempt_id == attempt.id,
                        SolveEvent.kind == "steps_revealed",
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(events) == 1
    payload = events[0].payload
    assert payload["ai_generated"] is False
    assert payload["include_anchor"] is True
    assert [row["ordinal"] for row in payload["steps"]] == [1, 2, 3]


@pytest.mark.asyncio
async def test_continue_no_channel_degrades_to_reference(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user, attempt = await _seed_attempt(db, slug="v213-noch", email="v213-noch@example.com")
    gateway = _FakeGateway(no_channel=True)
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/continue", json={"from_ordinal": 1}
        )
    assert resp.status_code == 200, resp.text
    frames = _frames(resp.text)
    text = "".join(f["text"] for f in frames if f.get("type") == "delta")
    assert text.startswith("关键一 $x=1$")
    assert "常规二 $x+1$" in text and "常规三 $2x$" in text
    assert frames[-1] == {"type": "done"}
    assert gateway.calls == []  # 无通道零模型


@pytest.mark.asyncio
async def test_continue_last_key_anchor_only_anchor(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user, attempt = await _seed_attempt(db, slug="v213-last", email="v213-last@example.com")
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/continue", json={"from_ordinal": 4}
        )
    assert resp.status_code == 200, resp.text
    frames = _frames(resp.text)
    deltas = [f["text"] for f in frames if f.get("type") == "delta"]
    assert deltas[0].startswith("关键四 $x=2$")
    assert frames[-1] == {"type": "done"}


@pytest.mark.asyncio
async def test_continue_unknown_ordinal_400(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user, attempt = await _seed_attempt(db, slug="v213-bad", email="v213-bad@example.com")
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/continue", json={"from_ordinal": 9}
        )
    assert resp.status_code == 400, resp.text


# ---------------------------------------------------------------------------
# 需求三/八：判定容忍原样复述思路与同义术语
# ---------------------------------------------------------------------------


def test_judge_prompt_admits_prose_and_synonyms() -> None:
    system = ai_problem._JUDGE_SYSTEM
    assert "原样复述" in system
    assert "不得以「缺少公式/表达式」为由判 uncertain" in system
    assert "逆函数与反函数" in system
    assert "同义术语一律等价承认" in system


@pytest.mark.asyncio
async def test_submit_verbatim_reference_prose_judged_correct(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user, attempt = await _seed_attempt(db, slug="v213-prose", email="v213-prose@example.com")
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/steps",
            json={"ordinal": 1, "latex": "由条件得 x=1，这就是关键一的思路"},
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["verdict"] == "correct"
    assert data["reason"] == "model_judged"


# ---------------------------------------------------------------------------
# v2.1.3 出题健壮性：模型单反斜杠 LaTeX 破坏 JSON 时的容错解析
# ---------------------------------------------------------------------------


def test_extract_json_repairs_single_backslash_latex() -> None:
    # 模型把 \frac/\mathrm 写成单反斜杠：JSON 非法转义，需双写后解析。
    raw = '{"title":"t","statement_md":"$\\frac{1}{2}$","x":"\\mathrm{Cu}"}'
    payload = ai_problem._extract_json(raw)
    assert payload["statement_md"] == "$\\frac{1}{2}$"
    assert payload["x"] == "\\mathrm{Cu}"


def test_extract_json_repairs_mixed_damage() -> None:
    # \mathrm 非法转义 + \frac 被吞成换页符同时出现：统一双写后保真。
    raw = '{"a":"$\\frac{1}{2}$","b":"\\mathrm{Cu}"}'
    payload = ai_problem._extract_json(raw)
    assert payload["a"] == "$\\frac{1}{2}$"
    assert payload["b"] == "\\mathrm{Cu}"


def test_extract_json_keeps_valid_escapes() -> None:
    # 合法 JSON（双反斜杠与 \n）不受容错影响。
    raw = '{"a":"\\\\frac{1}{2}","b":"line1\\nline2","c":"quote\\"ok"}'
    payload = ai_problem._extract_json(raw)
    assert payload["a"] == "\\frac{1}{2}"
    assert payload["b"] == "line1\nline2"
    assert payload["c"] == 'quote"ok'
