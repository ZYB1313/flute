"""Feynman dialogue tree (v3.3.0): coverage, verdict alignment, branches, isolation.

真迁移库 + 假网关。钉死客户提的几件事：题数等于知识点数、主线不打转、判定落在正确的题上、
分叉可以再分叉、每一步都落库、账号之间互不可见。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api.deps import get_user_context
from app.api.v1 import ai as ai_api
from app.api.v1 import feynman_tree as tree_api
from app.core.deps import get_db
from app.models.ai_message import AiUserMessage
from app.models.enums import EntryType
from app.models.feynman_tree import FeynmanNode, FeynmanSession
from app.models.learning import LearningEntry
from app.services import feynman_tree as tree
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.feynman_tree_prompt import (
    ASK_PROMPT,
    BRANCH_FORMAT_GUARD,
    BRANCH_PROMPT,
    JUDGE_FORMAT_GUARD,
    JUDGE_PROMPT,
    OPENING_REQUESTS,
    VOICE_PROMPTS,
    stage_text,
)
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_stage_p1_4_rag import _make_node, _sse_events
from tests.test_stage_p2_1_quiz import (
    _WIPED_TABLES,
    _auth_context,
    _client,
    _grant_licence,
    _make_space,
    _make_user,
    _ScriptedGateway,
)

_BASE = "/api/v1/ai/spaces/book-a/feynman"
_BODY = """# 函数极限

## 夹逼准则
夹逼准则：两边极限相等，中间也收敛到同一个值。

## 两个重要极限
第一个重要极限描述 sin x / x。

## Heine 定理
Heine 定理把函数极限和数列极限联系起来。
"""


# --------------------------------------------------------------------------- 纯函数


def _chapter(title: str, *keywords: str, body: str = "") -> tree.Chapter:
    return tree.Chapter(title=title, body=body, keywords=keywords)


def test_one_question_per_key_point() -> None:
    """题数 = 知识点数，且每个知识点都有自己的题。"""
    plan = tree.build_plan([_chapter("函数极限", "ε-δ", "夹逼准则", "Heine定理", "重要极限")])
    assert [s.points for s in plan.slots] == [
        ("ε-δ",),
        ("夹逼准则",),
        ("Heine定理",),
        ("重要极限",),
    ]
    assert plan.skipped == []


def test_overflow_merges_then_reports() -> None:
    """放不下时并题；再放不下就明说，绝不悄悄丢。"""
    merged = tree.build_plan([_chapter("甲", *[f"点{i}" for i in range(16)])])
    assert len(merged.slots) <= tree.MAX_QUESTIONS
    assert sorted(p for s in merged.slots for p in s.points) == sorted(
        f"点{i}" for i in range(16)
    )
    many = [_chapter(f"章{c}", *[f"{c}点{i}" for i in range(6)]) for c in range(9)]
    plan = tree.build_plan(many)
    asked = [p for s in plan.slots for p in s.points]
    assert len(plan.slots) == tree.MAX_QUESTIONS
    assert len(asked) + len(plan.skipped) == 54
    assert not set(asked) & set(plan.skipped)
    # 每一章都至少考到一题。
    assert {s.chapter for s in plan.slots} == {f"章{c}" for c in range(9)}


def test_keywords_drop_structural_words_and_fall_back_to_headings() -> None:
    """「练习」这类词不是知识点；没写 keywords 时从标题抽取，结构性标题不算。"""
    assert tree._read_keywords({"keywords": "练习, 极限, 连续, 极限"}) == ("极限", "连续")
    assert tree._read_keywords({"keywords": ["函数", "定义域"]}) == ("函数", "定义域")
    assert tree._read_keywords({}) == ()
    body = "# 章\n## 相关概念\n## 总览对比表\n## 夹逼准则\n## 单调有界准则\n"
    names = [p for s in tree.build_plan([_chapter("章", body=body)]).slots for p in s.points]
    assert "夹逼准则" in names
    assert "相关概念" not in names and "总览对比表" not in names


def test_section_is_about_the_point() -> None:
    """给模型的资料只含对应段落。"""
    text = tree.main_section(_BODY, ["Heine定理"])
    assert "联系起来" in text
    assert "两边极限相等" not in text
    # 知识点就是章名时，取开头的定义，不取后面顺带提到它的小节。
    body = (
        "# 函数极限\n自变量靠近某点。\n\n## 定义\n先给 ε。\n\n"
        "## Heine 定理\n函数极限函数极限函数极限。"
    )
    opening = tree.main_section(body, ["函数极限"])
    assert "先给 ε" in opening and "Heine" not in opening


@pytest.mark.parametrize("size", [1, 2, 5, 400])
def test_marker_stream_never_leaks_protocol(size: int) -> None:
    """标记被切在任何位置都不泄漏，事件顺序不变。"""
    raw = '@@JUDGE@@{"verdict":"partial","gap":"漏了{条件}"}\n说得不错。a@b'
    scanner = tree.MarkerStream()
    events = [e for i in range(0, len(raw), size) for e in scanner.feed(raw[i : i + size])]
    events += scanner.flush()
    assert [k for k, _ in events if k != "text"] == ["judge"]
    joined = "".join(v for k, v in events if k == "text")
    assert joined.strip() == "说得不错。a@b"


@pytest.mark.parametrize(
    "gap",
    [r"没提到 $\varepsilon$ 任意", r"漏了 $x\to 0$", r"$\frac{1}{n}$ 说反", r"$\\delta$ 没说"],
)
def test_latex_inside_the_judgement(gap: str) -> None:
    """数学书的判定里必有公式：不转义的反斜杠不能让整条判定作废，也不能变成制表符。"""
    raw = '@@JUDGE@@{"verdict":"部分正确","gap":"' + gap + '","fork":"ε"}\n点评'
    scanner = tree.MarkerStream()
    events = [e for ch in raw for e in scanner.feed(ch)] + scanner.flush()
    judged = tree.parse_judgement(next(v for k, v in events if k == "judge"))
    assert judged is not None and judged.verdict == "partial"
    assert judged.gap == gap.replace("\\\\", "\\")
    assert "".join(v for k, v in events if k == "text").strip() == "点评"


def test_marker_stream_survives_broken_json() -> None:
    """判定 JSON 写坏时丢掉那一行，正文照常给用户。"""
    scanner = tree.MarkerStream()
    events = scanner.feed("@@JUDGE@@ 部分正确\n点评在这里") + scanner.flush()
    assert "".join(v for k, v in events if k == "text").strip() == "点评在这里"


def test_questions_must_stay_on_their_own_point() -> None:
    """不提本题知识点、或扯到别的知识点的题都不放行；公式写法不影响比对。"""
    others = ["夹逼准则", "Heine定理"]
    check = tree.question_problem
    assert check("$\\varepsilon$-$\\delta$ 到底在说什么？", ["ε-δ"], others) == ""
    assert "Heine" in check("用 Heine 定理说明函数极限？", ["函数极限"], others)
    assert check("为什么会这样？", ["函数极限"], others)
    assert check("常量和变量怎么区分？", ["常量与变量"], others) == ""
    assert check("", ["函数极限"], others)
    # 自己的名字里含有别的点，不算跑题。
    assert check("讲讲两个重要极限？", ["两个重要极限"], ["极限"]) == ""


def test_echo_and_fork_names() -> None:
    """照抄原话不算点评；写成句子的分叉名不用。"""
    assert tree.is_echo("不会", "不会") and tree.is_echo("点评：用两边夹住。", "用两边夹住")
    assert not tree.is_echo("你抓住了夹住这个意思，还差两边极限相等。", "用两边夹住")
    raw = {"verdict": "partial", "fork": "需要说明 ε 和 δ 的具体关系是什么"}
    judged = tree.parse_judgement(raw)
    assert judged is not None and judged.fork == ""


def test_prompts_fit_the_gate() -> None:
    """沿用 4000 字节门禁；格式守卫独立于后台可改的正文。"""
    for prompt in (ASK_PROMPT, JUDGE_PROMPT, BRANCH_PROMPT, *VOICE_PROMPTS.values()):
        assert len(prompt.encode("utf-8")) < 4000
        assert "@@" not in prompt
    assert "@@JUDGE@@" in JUDGE_FORMAT_GUARD and "resolved" in BRANCH_FORMAT_GUARD


def test_voice_prompts_are_cut_to_the_stage() -> None:
    """四份人格 / 模式提示词都有三个场景，每次只交出当前那段。"""
    assert set(VOICE_PROMPTS) == {"student", "teacher", "exam", "explore"}
    for prompt in VOICE_PROMPTS.values():
        parts = {stage: stage_text(prompt, stage) for stage in ("ask", "judge", "branch")}
        assert len(set(parts.values())) == 3
        assert "【点评时】" not in parts["ask"] and "【出题时】" not in parts["branch"]
    # 管理员删掉小标题也能用；分段内允许换行。
    assert stage_text("只说一句话", "judge") == "只说一句话"
    assert stage_text("总则\n【出题时】甲\n乙\n【分叉里】丙", "ask") == "总则\n【出题时】甲\n乙"


# --------------------------------------------------------------------------- 端点夹具


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """Scratch database built by ``alembic upgrade head``."""
    admin, name, url = build_migrated_url("kbsite_v330_tree")
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def factory(
    migrated_url: str, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Session factory, also bound as the one the stream phase uses."""
    import app.db.session as db_session

    engine = create_async_engine(migrated_url, poolclass=NullPool)
    maker = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(db_session, "_session_factory", maker)
    try:
        yield maker
    finally:
        await engine.dispose()


@pytest.fixture
async def db(factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    """Session that wipes seeded rows afterwards."""
    from app.db.base import Base

    async with factory() as session:
        yield session
    async with factory() as cleanup:
        await cleanup.execute(delete(FeynmanSession))
        await cleanup.execute(delete(AiUserMessage))
        for name in _WIPED_TABLES:
            await cleanup.execute(delete(Base.metadata.tables[name]))
        await cleanup.commit()


def _say(*texts: str) -> list[GatewayEvent]:
    return [GatewayEvent(GatewayEventKind.DELTA, text=t) for t in texts] + [
        GatewayEvent(GatewayEventKind.DONE)
    ]


def _judged(verdict: str, **extra: Any) -> list[GatewayEvent]:
    head = json.dumps({"verdict": verdict, **extra}, ensure_ascii=False)
    return _say(f"@@JUDGE@@{head}\n", f"点评：{verdict}。")


def _tutor(text: str, **mark: Any) -> list[GatewayEvent]:
    head = json.dumps({"verdict": None, "resolved": False, "fork": "", **mark}, ensure_ascii=False)
    return _say(f"@@JUDGE@@{head}\n{text}")


def _asks(messages: Any) -> bool:
    return any(m["content"].startswith("请就「") for m in messages)


class _OrderedGateway(_ScriptedGateway):
    """判定与出题现在同时发出；让出题等判定取完脚本，用例里的先后仍好读。"""

    busy = 0

    async def stream(self, *, messages: Any, max_tokens: int | None = None, **kw: Any) -> Any:
        assert max_tokens, "费曼的每次调用都要有输出上限"
        while _asks(messages) and self.busy:
            await asyncio.sleep(0.005)
        self.busy += 1
        try:
            async for event in super().stream(messages=messages, **kw):
                yield event
        finally:
            self.busy -= 1


async def _world(
    db: AsyncSession, factory: async_sessionmaker[AsyncSession], *scripts: list[GatewayEvent]
) -> tuple[AsyncClient, _ScriptedGateway, Any]:
    """One book with a keyworded note, one licensed reader, a scripted model."""
    from app.models.node import Frontmatter

    space = await _make_space(db, slug="book-a", name="书 A")
    node = await _make_node(db, space=space, path="c/函数极限.md", title="函数极限", body=_BODY)
    row = await db.get(Frontmatter, node.id)
    if row is None:
        row = Frontmatter(node_id=node.id, data={})
        db.add(row)
    row.data = {"keywords": "夹逼准则, 两个重要极限, Heine定理"}
    user = await _make_user(db, email="reader@example.com")
    await _grant_licence(db, user)
    await db.commit()
    gateway = _OrderedGateway(scripts=list(scripts))
    return _client(_app(gateway, factory, _auth_context(user))), gateway, (space, user)


def _app(gateway: object, factory: async_sessionmaker[AsyncSession], auth: object) -> FastAPI:
    from app.api.v1 import learning as learning_api
    from app.core.errors import register_exception_handlers

    app = FastAPI()
    register_exception_handlers(app)

    async def _db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    async def _user() -> object:
        return auth

    app.dependency_overrides[get_user_context] = _user
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[ai_api.get_gateway] = lambda: gateway
    app.include_router(tree_api.router, prefix="/api/v1")
    app.include_router(learning_api.router, prefix="/api/v1")
    return app


async def _begin(client: AsyncClient, **setup: Any) -> dict[str, Any]:
    body = {"chapters": ["函数极限"], **setup}
    resp = await client.post(f"{_BASE}/sessions", json=body)
    assert resp.status_code == 200, resp.text
    data: dict[str, Any] = resp.json()["data"]
    return data


async def _post(client: AsyncClient, path: str, body: Any = None) -> list[dict[str, Any]]:
    resp = await client.post(f"{_BASE}{path}", json=body)
    assert resp.status_code == 200, resp.text
    assert "@@" not in resp.text
    return _sse_events(resp.text)


async def _state(client: AsyncClient, sid: str) -> dict[str, Any]:
    data: dict[str, Any] = (await client.get(f"{_BASE}/sessions/{sid}")).json()["data"]
    return data


def _text(events: list[dict[str, Any]], part: str) -> str:
    return "".join(e["text"] for e in events if e["type"] == "delta" and e["part"] == part)


# --------------------------------------------------------------------------- 主线


@pytest.mark.asyncio
async def test_whole_round_covers_every_point_and_lands_on_the_dashboard(
    db: AsyncSession, factory: async_sessionmaker[AsyncSession]
) -> None:
    """三个知识点三道题；判定落在答的那道题上；答错长分叉但主线照走；看板同步。"""
    client, gateway, _ = await _world(
        db,
        factory,
        _say("夹逼准则怎么用？"),
        _judged("partial", gap="没说两边极限相等", fork="两边相等"),
        # 第一稿扯到别的知识点，被挡下重出。
        _say("用 Heine 定理怎么看两个重要极限？"),
        _say("两个重要极限各说了什么？"),
        _judged("correct", gap="", fork=""),
        _say("Heine 定理有什么用？"),
        # 分叉名撞上主线的另一个知识点：改用本题自己的名字。
        _judged("wrong", gap="说反了", fork="夹逼准则"),
    )
    async with client:
        plan = (await client.post(f"{_BASE}/plan", json={"chapters": ["函数极限"]})).json()["data"]
        assert plan["question_count"] == 3
        state = await _begin(client)
        sid = state["id"]
        mains = [n for n in state["nodes"] if n["kind"] == "main"]
        assert [n["concept"] for n in mains] == ["夹逼准则", "两个重要极限", "Heine定理"]

        await _post(client, f"/sessions/{sid}/question")
        assert (await _state(client, sid))["nodes"][0]["question"] == "夹逼准则怎么用？"

        events = await _post(
            client, f"/sessions/{sid}/nodes/{mains[0]['id']}/answer", {"text": "用两边夹住中间"}
        )
        kinds = [e["type"] for e in events]
        # 分叉在点评开始之前就出现。
        assert kinds.index("node") < kinds.index("delta")
        fork = next(e["node"] for e in events if e["type"] == "node" and e["node"]["parent_id"])
        assert (fork["concept"], fork["parent_id"]) == ("两边相等", mains[0]["id"])
        assert _text(events, "feedback") == "点评：partial。"
        nodes = (await _state(client, sid))["nodes"]
        assert nodes[1]["question"] == "两个重要极限各说了什么？"

        await _post(client, f"/sessions/{sid}/nodes/{mains[1]['id']}/answer", {"text": "讲对了"})
        events = await _post(
            client, f"/sessions/{sid}/nodes/{mains[2]['id']}/answer", {"text": "讲反了"}
        )
        state = await _state(client, sid)
        assert state["status"] == "completed" and state["current_node_id"] is None
        by_id = {n["id"]: n for n in state["nodes"]}
        assert [by_id[m["id"]]["verdict"] for m in mains] == ["partial", "correct", "wrong"]
        assert by_id[mains[0]["id"]]["answer"] == "用两边夹住中间"
        assert by_id[mains[0]["id"]]["feedback"] == "partial。"
        assert (state["total"], state["mastered"], state["branches"]) == (3, 1, 2)
        assert [n["concept"] for n in state["nodes"] if n["parent_id"]] == ["两边相等", "Heine定理"]

        board = (await client.get("/api/v1/learning/spaces/book-a/dashboard")).json()["data"]
        assert {w["concept_name"] for w in board["weaknesses"]} == {"夹逼准则", "Heine定理"}
        assert {w["session_id"] for w in board["weaknesses"]} == {sid}
        assert board["stats"]["feynman_rounds"] == 1
        assert board["feynman_tracks"] == []

    # 每次只给模型这一问需要的资料：不带历史对话，也不带别的知识点的段落。
    judge = gateway.calls[1][1]
    assert len(judge) == 2
    assert "两边极限相等" in judge[1]["content"]
    assert "Heine 定理把函数极限" not in judge[1]["content"]
    # 6 次必要调用 + 1 次重出，最后一题之后不再出题。
    assert len(gateway.calls) == 7


@pytest.mark.asyncio
async def test_confusion_forks_even_when_correct_and_refusal_is_unanswered(
    db: AsyncSession, factory: async_sessionmaker[AsyncSession]
) -> None:
    """答对但说没懂 → 仍长分叉、不算薄弱；整句「不会」由服务端定为未作答。"""
    client, gateway, _ = await _world(
        db,
        factory,
        _say("夹逼准则？"),
        # 模型漏报困惑，以用户自己说的「不懂」为准。
        _judged("correct", confused=False, gap="不明白为什么", fork="为什么成立"),
        _say("两个重要极限？"),
        # 「不会」不调用模型判定，直接出下一题。
        _say("Heine 定理？"),
        _judged("unanswered", gap="太短", fork="归结"),
    )
    async with client:
        state = await _begin(client)
        sid, ids = state["id"], [n["id"] for n in state["nodes"]]
        await _post(client, f"/sessions/{sid}/question")
        answers = ("对，但我不懂为什么", "不会", "把数列代进去看极限")
        for node, text in zip(ids, answers, strict=True):
            await _post(client, f"/sessions/{sid}/nodes/{node}/answer", {"text": text})
        nodes = {n["id"]: n for n in (await _state(client, sid))["nodes"]}
        assert [nodes[i]["verdict"] for i in ids] == ["correct", "unanswered", "vague"]
        assert sum(n["kind"] == "branch" for n in nodes.values()) == 3
        assert "没关系" in nodes[ids[1]]["feedback"]
        assert len(gateway.calls) == 5
        board = (await client.get("/api/v1/learning/spaces/book-a/dashboard")).json()["data"]
        assert "夹逼准则" not in {w["concept_name"] for w in board["weaknesses"]}


@pytest.mark.asyncio
async def test_missing_marker_is_judged_again_and_missing_question_is_filled(
    db: AsyncSession, factory: async_sessionmaker[AsyncSession]
) -> None:
    """模型漏写标记：补判一次；两稿都跑题：用保底问法，主线不停摆。"""
    client, gateway, _ = await _world(
        db,
        factory,
        _say("夹逼准则？"),
        _say("讲得不错，差一个条件。"),
        _say('{"verdict":"partial","gap":"漏条件","fork":"条件"}'),
        _say("随便聊聊？"),
        _say("还是没说到点上？"),
    )
    async with client:
        state = await _begin(client)
        sid, first = state["id"], state["nodes"][0]["id"]
        await _post(client, f"/sessions/{sid}/question")
        await _post(client, f"/sessions/{sid}/nodes/{first}/answer", {"text": "夹住就行"})
        nodes = (await _state(client, sid))["nodes"]
        assert nodes[0]["verdict"] == "partial"
        assert "两个重要极限" in nodes[1]["question"]
        assert len(gateway.calls) == 5


@pytest.mark.asyncio
async def test_broken_stream_keeps_the_answer_and_can_be_retried(
    db: AsyncSession, factory: async_sessionmaker[AsyncSession]
) -> None:
    """判定前断流：回答已存、题目未关，可重交；判定后断流：判定保留，下一题可补出。"""
    error = GatewayEvent(GatewayEventKind.ERROR)
    client, _, _ = await _world(
        db,
        factory,
        _say("夹逼准则？"),
        [error],
        [
            GatewayEvent(GatewayEventKind.DELTA, text='@@JUDGE@@{"verdict":"wrong"}\n说反'),
            error,
        ],
        [error],
        _say("两个重要极限？"),
    )
    async with client:
        state = await _begin(client)
        sid, first = state["id"], state["nodes"][0]["id"]
        await _post(client, f"/sessions/{sid}/question")
        path = f"/sessions/{sid}/nodes/{first}/answer"
        events = await _post(client, path, {"text": "我的讲解"})
        assert events[-1]["type"] == "error"
        node = (await _state(client, sid))["nodes"][0]
        assert (node["status"], node["answer"]) == ("asked", "我的讲解")

        events = await _post(client, path, {"text": "我的讲解"})
        assert events[-1]["type"] == "error"
        state = await _state(client, sid)
        assert state["nodes"][0]["verdict"] == "wrong"
        assert state["nodes"][1]["question"] == ""
        await _post(client, f"/sessions/{sid}/question")
        assert (await _state(client, sid))["nodes"][1]["question"] == "两个重要极限？"
        # 已判过的题不能再答。
        again = await client.post(f"{_BASE}{path}", json={"text": "再来"})
        assert again.status_code == 409


@pytest.mark.asyncio
async def test_persona_and_mode_reach_every_stage_and_are_editable(
    db: AsyncSession, factory: async_sessionmaker[AsyncSession]
) -> None:
    """选了教师 + 深度探索：三个场景都拿到对应那段；后台改过的以后台为准。"""
    from app.services.config_service import set_config

    client, gateway, _ = await _world(
        db,
        factory,
        _say("夹逼准则？"),
        _judged("wrong", gap="反了", fork="两边相等"),
        _say("两个重要极限？"),
        _tutor("先看两边。"),
    )
    original = VOICE_PROMPTS["explore"]
    await set_config(db, "ai_feynman_explore_prompt", "站长自己写的探索要求")
    await db.commit()
    try:
        async with client:
            state = await _begin(client, persona="teacher", guide="explore")
            sid, first = state["id"], state["nodes"][0]["id"]
            await _post(client, f"/sessions/{sid}/question")
            await _post(client, f"/sessions/{sid}/nodes/{first}/answer", {"text": "反着讲"})
            fork = next(n for n in (await _state(client, sid))["nodes"] if n["parent_id"])
            await _post(client, f"/sessions/{sid}/nodes/{fork['id']}/turn", {"text": ""})
    finally:
        await set_config(db, "ai_feynman_explore_prompt", original)
        await db.commit()
    systems = [call[1][0]["content"] for call in gateway.calls]
    for system, stage in zip(systems, ("ask", "judge", "ask", "branch"), strict=True):
        assert stage_text(VOICE_PROMPTS["teacher"], stage) in system
        assert "站长自己写的探索要求" in system
        assert "好奇的学生" not in system and "备考复习" not in system
    assert gateway.calls[3][1][-1]["content"] == OPENING_REQUESTS["teacher"]


@pytest.mark.asyncio
async def test_several_notes_are_analysed_together(
    db: AsyncSession, factory: async_sessionmaker[AsyncSession]
) -> None:
    """直接多选笔记：每篇各自的知识点都考到，重名的只考一次。"""
    client, _, (space, _) = await _world(db, factory)
    await _make_node(
        db,
        space=space,
        path="c/数列极限.md",
        title="数列极限",
        body="# 数列极限\n\n## 单调有界准则\n单调且有界必收敛。\n\n## 子列\n子列同极限。\n",
    )
    await db.commit()
    async with client:
        body = {"chapters": ["函数极限", "数列极限"]}
        plan = (await client.post(f"{_BASE}/plan", json=body)).json()["data"]
        state = await _begin(client, **body)
    points = [p for s in plan["slots"] for p in s["points"]]
    assert {"夹逼准则", "两个重要极限", "Heine定理", "单调有界准则"} <= set(points)
    assert len(points) == len(set(points)) and plan["skipped"] == []
    assert {n["chapter"] for n in state["nodes"]} == {"函数极限", "数列极限"}


# --------------------------------------------------------------------------- 分叉


@pytest.mark.asyncio
async def test_branches_nest_resolve_and_flip_mastery(
    db: AsyncSession, factory: async_sessionmaker[AsyncSession]
) -> None:
    """分叉里再分叉；弄懂后主线那个知识点翻绿；中途停止也不丢数据。"""
    client, _, _ = await _world(
        db,
        factory,
        _say("夹逼准则？"),
        _judged("wrong", gap="没懂收敛", fork="收敛"),
        _say("两个重要极限？"),
        _tutor("收敛就是越来越靠近。你来讲讲？"),
        # 用户在提问，模型却标成已弄懂：不算数。
        _tutor("这要先弄清数列。", fork="数列", resolved=True),
        _tutor("数列是排好队的数。"),
        # 用户在讲解而模型漏给判定：单独补判，讲对了才算弄懂。
        _tutor("对，就是这样。"),
        _say('{"verdict":"correct","confused":false,"gap":"","fork":""}'),
    )
    async with client:
        state = await _begin(client)
        sid, first = state["id"], state["nodes"][0]["id"]
        await _post(client, f"/sessions/{sid}/question")
        await _post(client, f"/sessions/{sid}/nodes/{first}/answer", {"text": "就是相等"})
        fork = next(n for n in (await _state(client, sid))["nodes"] if n["parent_id"] == first)

        # 主线没走完就可以先去弄懂。
        await _post(client, f"/sessions/{sid}/nodes/{fork['id']}/turn", {"text": ""})
        await _post(client, f"/sessions/{sid}/nodes/{fork['id']}/turn", {"text": "数列是什么？"})
        child = next(
            n for n in (await _state(client, sid))["nodes"] if n["parent_id"] == fork["id"]
        )
        assert child["concept"] == "数列"
        await _post(client, f"/sessions/{sid}/nodes/{child['id']}/turn", {"text": ""})

        stopped = (await client.post(f"{_BASE}/sessions/{sid}/stop")).json()["data"]
        assert stopped["status"] == "stopped"
        # 结束主线后分叉仍可继续。
        await _post(client, f"/sessions/{sid}/nodes/{fork['id']}/turn", {"text": "越来越靠近某数"})
        nodes = {n["id"]: n for n in (await _state(client, sid))["nodes"]}
        assert nodes[fork["id"]]["status"] == "resolved"
        assert [m["role"] for m in nodes[fork["id"]]["messages"]] == [
            "assistant",
            "user",
            "assistant",
            "user",
            "assistant",
        ]
        board = (await client.get("/api/v1/learning/spaces/book-a/dashboard")).json()["data"]
        concept = next(c for c in board["concepts"] if c["concept_name"] == "夹逼准则")
        assert concept["status"] == "mastered", concept

        # 用户可在讨论过的任意节点自己开分叉；没答的题不行。
        own = await client.post(
            f"{_BASE}/sessions/{sid}/nodes/{first}/branch", json={"concept": "生活里的例子"}
        )
        assert own.json()["data"]["by_user"] is True
        early = await client.post(
            f"{_BASE}/sessions/{sid}/nodes/{state['nodes'][1]['id']}/branch", json={}
        )
        assert early.status_code == 400


# --------------------------------------------------------------------------- 隔离与清理


@pytest.mark.asyncio
async def test_other_accounts_cannot_see_or_touch_a_tree(
    db: AsyncSession, factory: async_sessionmaker[AsyncSession]
) -> None:
    """别的账号：列表为空，按 id 读写一律 404。"""
    client, gateway, _ = await _world(db, factory, _say("夹逼准则？"))
    other = await _make_user(db, email="other@example.com")
    await _grant_licence(db, other)
    await db.commit()
    async with client:
        state = await _begin(client)
        await _post(client, f"/sessions/{state['id']}/question")
    sid, nid = state["id"], state["nodes"][0]["id"]
    async with _client(_app(gateway, factory, _auth_context(other))) as stranger:
        assert (await stranger.get(f"{_BASE}/sessions")).json()["data"]["items"] == []
        assert (await stranger.get(f"{_BASE}/sessions/{sid}")).status_code == 404
        for path, body in (
            ("stop", None),
            ("question", None),
            (f"nodes/{nid}/answer", {"text": "x"}),
            (f"nodes/{nid}/turn", {"text": "x"}),
            (f"nodes/{nid}/branch", {}),
        ):
            resp = await stranger.post(f"{_BASE}/sessions/{sid}/{path}", json=body)
            assert resp.status_code == 404, path


@pytest.mark.asyncio
async def test_export_and_purge_cover_the_tree(
    db: AsyncSession, factory: async_sessionmaker[AsyncSession]
) -> None:
    """导出带上整棵树；一键清空后两张表都没有残留。"""
    from app.services.mastery_service import export_learning_data, purge_learning_data

    client, _, (space, user) = await _world(
        db, factory, _say("夹逼准则？"), _judged("wrong", gap="错", fork="点")
    )
    async with client:
        state = await _begin(client)
        await _post(client, f"/sessions/{state['id']}/question")
        await _post(
            client,
            f"/sessions/{state['id']}/nodes/{state['nodes'][0]['id']}/answer",
            {"text": "答"},
        )
    async with factory() as s:
        chunks = [c async for c in export_learning_data(s, user_id=user.id, space_id=space.id)]
        dump = json.loads("".join(chunks))
        assert dump["feynman_sessions"][0]["nodes"][0]["answer"] == "答"
        removed = await purge_learning_data(s, user_id=user.id, space_id=space.id)
        await s.commit()
        assert removed["feynman_sessions"] == 1
        for model in (FeynmanSession, FeynmanNode, LearningEntry):
            assert await s.scalar(select(func.count()).select_from(model)) == 0


@pytest.mark.asyncio
async def test_exercise_and_unknown_notes_are_refused(
    db: AsyncSession, factory: async_sessionmaker[AsyncSession]
) -> None:
    """习题页、看板页和不存在的章节都不能开轮，也不产生记录。"""
    client, gateway, _ = await _world(db, factory)
    async with client:
        for title in ("02-极限练习", "学习路径图", "没有这一章"):
            resp = await client.post(f"{_BASE}/sessions", json={"chapters": [title]})
            assert resp.status_code == 400, title
        assert (await client.get(f"{_BASE}/sessions")).json()["data"]["items"] == []
    assert gateway.calls == []
    assert EntryType.FEYNMAN.value == "feynman"


class _TimedGateway:
    """Fixed latencies, with a log of what started and finished when."""

    def __init__(self, *, ask_seconds: float = 0.7) -> None:
        self.ask_seconds = ask_seconds
        self.log: list[str] = []

    async def ensure_available(self, mode: Any) -> None:
        return None

    async def stream(self, *, messages: Any, **_: Any) -> AsyncIterator[GatewayEvent]:
        if _asks(messages):
            self.log.append("开始出题")
            await asyncio.sleep(self.ask_seconds)
            own = messages[1]["content"].split("「")[1].split("」")[0]
            yield GatewayEvent(GatewayEventKind.DELTA, text=f"{own}说的是什么？")
        else:
            await asyncio.sleep(0.4)
            self.log.append("判定出来")
            yield GatewayEvent(GatewayEventKind.DELTA, text='@@JUDGE@@{"verdict":"correct"}\n对。')
            await asyncio.sleep(0.2)
            yield GatewayEvent(GatewayEventKind.DELTA, text="很清楚。")
        yield GatewayEvent(GatewayEventKind.DONE)


async def _answer_seconds(
    db: AsyncSession, factory: async_sessionmaker[AsyncSession], gateway: _TimedGateway
) -> tuple[float, str]:
    import time

    _, _, (_, user) = await _world(db, factory)
    async with _client(_app(gateway, factory, _auth_context(user))) as client:
        state = await _begin(client)
        sid, first = state["id"], state["nodes"][0]["id"]
        await _post(client, f"/sessions/{sid}/question")
        began = time.perf_counter()
        await _post(client, f"/sessions/{sid}/nodes/{first}/answer", {"text": "两边夹住"})
        spent = time.perf_counter() - began
        return spent, (await _state(client, sid))["nodes"][1]["question"]


@pytest.mark.asyncio
async def test_next_question_is_written_while_the_answer_is_judged(
    db: AsyncSession, factory: async_sessionmaker[AsyncSession]
) -> None:
    """收到回答就同时出题：省下的正好是「等判定出来」那一段。"""
    gateway = _TimedGateway()
    _, question = await _answer_seconds(db, factory, gateway)
    assert "两个重要极限" in question
    assert gateway.log == ["开始出题", "开始出题", "判定出来"]


@pytest.mark.asyncio
async def test_a_stuck_question_falls_back_within_the_budget(
    db: AsyncSession, factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """出题卡住：到预算就用保底问法，主线不停摆。"""
    monkeypatch.setattr(tree_api, "_ASK_BUDGET", 0.8)
    spent, question = await _answer_seconds(db, factory, _TimedGateway(ask_seconds=30))
    assert spent < 3
    assert "请用自己的话讲讲" in question
