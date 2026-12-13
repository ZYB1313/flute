"""Feynman 1.10.0 verdict guard: unanswered tightening + closing reconciliation.

钉死（站主反馈修复）：
* 「未作答」仅限空回答/明确拒答——有实质解释哪怕很短也绝不冤枉成未作答；
* 收尾清单以逐轮判定记录为权威对账：模型漏判补齐、correct 补 passed；
* 模型收尾解析失败但有记录→确定性合成清单（不再 closing_failed）；
* 无记录（旧客户端）行为与从前完全一致；
* 提示词 1.10.0 冻结纪律与 0041 条件预填。

变异测试：映射/对账逻辑被故意破坏时本套件必须抓住（见对应用例注释）。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.api.deps import get_user_context
from app.api.v1 import ai as ai_api
from app.api.v1 import feynman as feynman_api
from app.core.deps import get_db
from app.models.ai_message import AiUserMessage
from app.models.enums import EntryType
from app.models.learning import LearningEntry
from app.models.prompt_template import PromptTemplate
from app.models.site_config import SiteConfig
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.feynman_service import (
    FEYNMAN_PROMPT_VERSION,
    FEYNMAN_SYSTEM_PROMPT,
    SEVERITY_VALUES,
    TREE_VERDICT_TO_SEVERITY,
    UNANSWERED_RE,
    parse_closing_payload,
    reconcile_closing,
)
from tests._migrated_db import (
    build_migrated_url,
    create_database,
    drop_database,
    migrate_blocking,
    run_alembic,
)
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

_TURN = "/api/v1/ai/spaces/{slug}/feynman/turn"


def _record(
    index: int,
    concept: str,
    verdict: str | None,
    *,
    answer: str = "",
    followup: bool = False,
    question: str = "",
) -> dict[str, object]:
    """One uploaded round-node record (frontend treeNodes projection)."""
    return {
        "index": index,
        "concept": concept,
        "verdict": verdict,
        "is_followup": followup,
        "parent_index": None,
        "related": [],
        "drift": False,
        "user_answer": answer,
        "question": question,
    }


# ---------------------------------------------------------------------------
# 单元：拒答话术 / 判定映射
# ---------------------------------------------------------------------------


def test_unanswered_regex_matches_refusals_only() -> None:
    """整句拒答命中；含拒答字样的实质解释绝不命中（v2.0.1 需求14 有意变更）。

    v2.0.1 起 UNANSWERED_RE 从无锚点子串改为**整句锚定**：旧版把「我不清楚
    边界，但核心是…」也判未作答（站主反馈的误判根因）。旧断言里的裸「直接
    告诉」「答案吧」不再是完整拒答句，按新语义有意移除（用户授权的行为变更）。
    """
    from app.services.feynman_service import _is_unanswered

    for refusal in (
        "不知道", "我不会", "不清楚", "没头绪", "直接告诉我",
        "跳过", "下一题", "下一个", "直接告诉我答案吧", "不知道。",
    ):
        assert UNANSWERED_RE.search(refusal), refusal
        assert _is_unanswered(refusal), refusal
    for substantive in (
        "密度计漂浮时浮力等于重力",
        "浮力等于重力，所以排开液体体积随密度变化",
        "我觉得是因为刻度上小下大",
        "极限是无限接近但不到达",
        # v2.0.1 误判根因回归：含拒答字样但附实质解释。
        "我不清楚边界，但核心是夹逼",
        "不知道严格定义，但极限就是无限接近",
    ):
        assert UNANSWERED_RE.search(substantive) is None, substantive
        assert not _is_unanswered(substantive), substantive


def test_verdict_to_severity_mapping_covers_non_correct_domain() -> None:
    """映射覆盖全部非 correct 判定档，且值都在 D7 五档值域内。

    变异靶：把 wrong 映射成「含糊」、或漏掉 unanswered，本用例抓住。
    """
    assert TREE_VERDICT_TO_SEVERITY == {
        "wrong": "错误",
        "unanswered": "未作答",
        "vague": "含糊",
        "partial": "部分正确",
    }
    for severity in TREE_VERDICT_TO_SEVERITY.values():
        assert severity in SEVERITY_VALUES
    assert "correct" not in TREE_VERDICT_TO_SEVERITY


# ---------------------------------------------------------------------------
# 单元：reconcile_closing 对账
# ---------------------------------------------------------------------------


def test_reconcile_empty_nodes_returns_parsed_unchanged() -> None:
    """旧客户端不传记录：原样返回（行为与从前完全一致，硬红线）。"""
    parsed, failure = parse_closing_payload('{"weaknesses":[],"passed":["极限"]}')
    assert failure is None and parsed is not None
    assert reconcile_closing(parsed, []) is parsed
    assert reconcile_closing(None, []) is None


def test_reconcile_fills_missing_non_correct_from_records() -> None:
    """模型收尾漏判：非 correct 记录补齐条目，severity 走确定性映射。

    变异靶：对账跳过 wrong 节点、或把 partial 补成「错误」，本用例抓住。
    """
    parsed, failure = parse_closing_payload('{"weaknesses":[],"passed":[]}')
    assert failure is None and parsed is not None
    nodes = [
        _record(1, "极限的定义", "correct", answer="无限接近"),
        _record(2, "极限的唯一性", "wrong", answer="极限可以不唯一", question="极限唯一吗？"),
        _record(3, "夹逼准则", "partial", answer="两边夹住就行"),
    ]
    result = reconcile_closing(parsed, nodes)
    assert result is not None
    by_concept = {item.concept_name: item for item in result.weaknesses}
    assert set(by_concept) == {"极限的唯一性", "夹逼准则"}
    assert by_concept["极限的唯一性"].severity == "错误"
    assert by_concept["夹逼准则"].severity == "部分正确"
    assert "极限唯一吗" in by_concept["极限的唯一性"].evidence
    assert "极限可以不唯一" in by_concept["极限的唯一性"].evidence
    assert by_concept["极限的唯一性"].suggestion
    # correct 节点补进 passed，不入 weaknesses。
    assert "极限的定义" in result.passed
    assert "极限的定义" not in by_concept


def test_reconcile_does_not_overwrite_model_items() -> None:
    """模型已给出的同概念条目不覆盖（模型措辞更具体），只补缺漏。"""
    payload = json.dumps(
        {
            "weaknesses": [
                {
                    "concept_name": "极限的唯一性",
                    "severity": "错误",
                    "evidence": "第 2 题：模型的具体证据",
                    "suggestion": "模型的复习建议",
                }
            ],
            "passed": [],
        },
        ensure_ascii=False,
    )
    parsed, failure = parse_closing_payload(payload)
    assert failure is None and parsed is not None
    nodes = [_record(2, "极限的唯一性", "wrong", answer="极限可以不唯一")]
    result = reconcile_closing(parsed, nodes)
    assert result is not None
    assert len(result.weaknesses) == 1
    assert result.weaknesses[0].evidence == "第 2 题：模型的具体证据"
    assert result.weaknesses[0].suggestion == "模型的复习建议"


def test_reconcile_null_verdict_substantive_answer_never_unanswered() -> None:
    """verdict=null 主干节点：有实质解释绝不补未作答（站主反馈的误判根因）。

    变异靶：把 null-verdict 一律补未作答，本用例抓住。
    """
    nodes = [
        _record(1, "密度计原理", None, answer="浮力等于重力，刻度上小下大"),
        _record(2, "密度计读数", None, answer="不知道"),
        _record(3, "密度计刻度", None, answer=""),
    ]
    result = reconcile_closing(None, nodes)
    assert result is not None
    by_concept = {item.concept_name: item for item in result.weaknesses}
    assert "密度计原理" not in by_concept, "有实质解释被冤枉成未作答"
    assert by_concept["密度计读数"].severity == "未作答"
    assert by_concept["密度计刻度"].severity == "未作答"


def test_reconcile_null_verdict_followup_not_counted() -> None:
    """追问节点 verdict=null 不补条目（追问未判定不是薄弱点）。"""
    nodes = [_record(4, "换元法", None, answer="", followup=True)]
    result = reconcile_closing(None, nodes)
    assert result is not None
    assert result.weaknesses == []


def test_reconcile_synthesizes_when_parse_failed() -> None:
    """模型解析失败但有记录：直接合成清单（不再 closing_failed）。"""
    nodes = [
        _record(1, "极限的定义", "correct", answer="无限接近"),
        _record(2, "介值定理", "vague", answer="就是中间有个值"),
    ]
    result = reconcile_closing(None, nodes)
    assert result is not None
    assert [item.concept_name for item in result.weaknesses] == ["介值定理"]
    assert result.weaknesses[0].severity == "含糊"
    assert result.passed == ["极限的定义"]
    # 记录派生的 tree 轨迹随合成结果产出（落库 feynman_tree 行不丢）。
    assert [node.index for node in result.tree] == [1, 2]
    assert result.tree[1].verdict == "vague"


def test_reconcile_sorts_by_severity_tier() -> None:
    """补齐条目与模型条目合流后仍按 D7 严重度分层稳定排序。"""
    payload = json.dumps(
        {
            "weaknesses": [
                {
                    "concept_name": "含糊概念",
                    "severity": "含糊",
                    "evidence": "第 3 题：堆术语",
                    "suggestion": "复述",
                }
            ],
            "passed": [],
        },
        ensure_ascii=False,
    )
    parsed, _ = parse_closing_payload(payload)
    nodes = [_record(2, "错误概念", "wrong", answer="答错了")]
    result = reconcile_closing(parsed, nodes)
    assert result is not None
    assert [item.severity for item in result.weaknesses] == ["错误", "含糊"]


def test_reconcile_skips_unusable_records() -> None:
    """坏记录（非对象/缺概念）静默跳过，不拖垮对账。"""
    nodes: list[dict[str, object]] = [
        {"concept": "", "verdict": "wrong"},
        {"verdict": "wrong"},
        _record(1, "有效概念", "wrong", answer="答错"),
    ]
    result = reconcile_closing(None, nodes)
    assert result is not None
    assert [item.concept_name for item in result.weaknesses] == ["有效概念"]


def test_reconcile_correct_already_in_weakness_not_double_listed() -> None:
    """同概念跨题既错又对：模型已列薄弱点时不再补 passed（最新判定语义不臆造）。"""
    payload = json.dumps(
        {
            "weaknesses": [
                {
                    "concept_name": "极限",
                    "severity": "错误",
                    "evidence": "第 1 题：答错",
                    "suggestion": "复述",
                }
            ],
            "passed": [],
        },
        ensure_ascii=False,
    )
    parsed, _ = parse_closing_payload(payload)
    nodes = [_record(2, "极限", "correct", answer="后来答对了")]
    result = reconcile_closing(parsed, nodes)
    assert result is not None
    assert result.passed == []
    assert len(result.weaknesses) == 1


# ---------------------------------------------------------------------------
# 提示词 1.10.0 / 冻结 / 迁移
# ---------------------------------------------------------------------------


def test_prompt_version_bumped_to_1_10_0() -> None:
    assert FEYNMAN_PROMPT_VERSION == "feynman-1.10.0"


def test_prompt_tightens_unanswered_and_bans_empty_closing() -> None:
    """1.10.0：未作答仅限空回答/明确拒答；有非正确档 weaknesses 禁空。"""
    assert "禁短答判未作答" in FEYNMAN_SYSTEM_PROMPT
    assert "有实质解释哪怕短按四档判" in FEYNMAN_SYSTEM_PROMPT
    assert "weaknesses禁空" in FEYNMAN_SYSTEM_PROMPT
    # 旧宽口径措辞已删（误判根因）。
    assert "不会/跳过/「直接告诉我」→记未作答" not in FEYNMAN_SYSTEM_PROMPT
    assert len(FEYNMAN_SYSTEM_PROMPT.encode("utf-8")) < 4000


def test_closing_instruction_injects_round_records() -> None:
    """收尾指令注入【本轮判定记录】块；空记录不注入（旧客户端兼容）。"""
    from app.api.v1.feynman import FeynmanTurnRequest, _turn_instruction

    body = FeynmanTurnRequest(
        chapter="05-不定积分",
        turn_index=6,
        closing=True,
        round_nodes=[_record(2, "换元法", "wrong", answer="凑微分", question="换元法怎么用？")],
    )
    instr = _turn_instruction(body, (3, 1, 1, 1))
    assert "【本轮判定记录】" in instr
    assert "换元法" in instr
    assert "凑微分" in instr
    assert "不得记未作答" in instr
    empty = _turn_instruction(FeynmanTurnRequest(chapter="05-不定积分", closing=True), (3, 1, 1, 1))
    assert "【本轮判定记录】" not in empty


def test_round_nodes_field_defaults_empty_and_bounded() -> None:
    """旧客户端不传 round_nodes 落空列表；超 24 条被 pydantic 拒绝。"""
    from pydantic import ValidationError

    from app.api.v1.feynman import FeynmanTurnRequest

    body = FeynmanTurnRequest(chapter="05-不定积分")
    assert body.round_nodes == []
    with pytest.raises(ValidationError):
        FeynmanTurnRequest(
            chapter="05-不定积分",
            round_nodes=[_record(i, f"概念{i}", "correct") for i in range(1, 26)],
        )


# ---------------------------------------------------------------------------
# 端点夹具（照 test_feynman_node_v18 先例：真迁移库 + 假网关）
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """Scratch database with ``alembic upgrade head`` (module-scoped)."""
    admin, name, url = build_migrated_url("kbsite_v110_guard")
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


@pytest.fixture(autouse=True)
def _bind_factory(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """端点流阶段的独立会话工厂必须绑到本测试的迁移库。"""
    import app.db.session as db_session

    monkeypatch.setattr(db_session, "_session_factory", session_factory)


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
        await cleanup.execute(delete(AiUserMessage))
        await cleanup.commit()


def _app(
    gateway: object,
    session_factory: async_sessionmaker[AsyncSession],
    auth: object,
) -> FastAPI:
    """App with the feynman router, real isolation, fake gateway."""
    from app.core.errors import register_exception_handlers

    application = FastAPI()
    register_exception_handlers(application)

    async def _override_user() -> object:
        return auth

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    application.dependency_overrides[get_user_context] = _override_user
    application.dependency_overrides[get_db] = _override_db
    application.dependency_overrides[ai_api.get_gateway] = lambda: gateway
    application.include_router(feynman_api.router, prefix="/api/v1")
    return application


async def _setup(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    scripts: list[list[GatewayEvent]] | None = None,
    email: str = "guard@example.com",
) -> tuple[object, _ScriptedGateway]:
    space = await _make_space(db, slug="book-a", name="书 A")
    await _make_node(
        db,
        space=space,
        path="concepts/05-不定积分.md",
        title="05-不定积分",
        body="# 不定积分\n\n不定积分是求导的逆运算，换元与分部是两大方法。\n",
    )
    user = await _make_user(db, email=email)
    await _grant_licence(db, user)
    gateway = _ScriptedGateway(scripts=scripts)
    client = _client(_app(gateway, session_factory, _auth_context(user)))
    await db.commit()
    return client, gateway


def _deltas(*texts: str) -> list[GatewayEvent]:
    return [GatewayEvent(GatewayEventKind.DELTA, text=t) for t in texts] + [
        GatewayEvent(GatewayEventKind.DONE)
    ]


# ---------------------------------------------------------------------------
# 端点：收尾对账 / 合成兜底 / 旧客户端兼容
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_closing_reconciles_model_empty_list_from_records(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """模型收尾空清单但记录有非正确档：补齐下发并落库（不再「本轮没有薄弱点」）。"""
    closing_json = '{"weaknesses":[],"passed":[]}'
    client, _gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas(closing_json)],
        email="reconcile@example.com",
    )
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-不定积分",
                "turn_index": 3,
                "question_count": 3,
                "closing": True,
                "round_id": "r-guard-reconcile",
                "round_nodes": [
                    _record(1, "不定积分", "correct", answer="求导的逆运算"),
                    _record(
                        2, "换元法", "wrong",
                        answer="换元就是随便换", question="换元法怎么用？",
                    ),
                ],
            },
        )
    assert resp.status_code == 200, resp.text
    events = _sse_events(resp.text)
    frames = [e for e in events if e["type"] == "weaknesses"]
    assert len(frames) == 1
    assert not [e for e in events if e["type"] == "closing_failed"]
    by_concept = {w["concept_name"]: w for w in frames[0]["weaknesses"]}
    assert by_concept["换元法"]["severity"] == "错误"
    assert "不定积分" in frames[0]["passed"]
    rows = (
        (
            await db.execute(
                select(LearningEntry).where(
                    LearningEntry.entry_type == EntryType.WEAKNESS,
                    LearningEntry.payload["round_id"].as_string() == "r-guard-reconcile",
                )
            )
        )
        .scalars()
        .all()
    )
    assert [row.concept_name for row in rows] == ["换元法"]
    assert rows[0].severity == "错误"


@pytest.mark.asyncio
async def test_closing_parse_failure_synthesizes_from_records(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """模型收尾坏输出（两次尝试都失败）但有记录：合成清单，不再 closing_failed。"""
    client, gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas("这不是 JSON"), _deltas("还不是 JSON")],
        email="synth@example.com",
    )
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-不定积分",
                "turn_index": 3,
                "question_count": 3,
                "closing": True,
                "round_id": "r-guard-synth",
                "round_nodes": [
                    _record(1, "不定积分", "correct", answer="求导的逆运算"),
                    _record(2, "分部积分", "partial", answer="uv 减积分 vdu"),
                ],
            },
        )
    assert resp.status_code == 200, resp.text
    events = _sse_events(resp.text)
    assert not [e for e in events if e["type"] == "closing_failed"]
    frames = [e for e in events if e["type"] == "weaknesses"]
    assert len(frames) == 1
    assert frames[0]["weaknesses"][0]["concept_name"] == "分部积分"
    assert frames[0]["weaknesses"][0]["severity"] == "部分正确"
    assert frames[0]["passed"] == ["不定积分"]
    assert len(gateway.calls) == 2, "合成兜底不得引入额外模型调用"
    snapshot = await db.scalar(
        select(LearningEntry).where(
            LearningEntry.entry_type == EntryType.FEYNMAN,
            LearningEntry.payload["round_id"].as_string() == "r-guard-synth",
        )
    )
    assert snapshot is not None
    assert snapshot.payload.get("parse_failed") is not True
    assert snapshot.payload["weakness_count"] == 1


@pytest.mark.asyncio
async def test_closing_parse_failure_without_records_keeps_failure(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """旧客户端无记录且解析失败：保留 closing_failed 与留痕（行为不变，硬红线）。"""
    client, _gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas("坏输出"), _deltas("还是坏")],
        email="legacy@example.com",
    )
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-不定积分",
                "turn_index": 3,
                "question_count": 3,
                "closing": True,
                "round_id": "r-guard-legacy",
            },
        )
    assert resp.status_code == 200
    events = _sse_events(resp.text)
    assert [e for e in events if e["type"] == "closing_failed"]
    assert not [e for e in events if e["type"] == "weaknesses"]
    snapshot = await db.scalar(
        select(LearningEntry).where(
            LearningEntry.entry_type == EntryType.FEYNMAN,
            LearningEntry.payload["round_id"].as_string() == "r-guard-legacy",
        )
    )
    assert snapshot is not None
    assert snapshot.payload["parse_failed"] is True


@pytest.mark.asyncio
async def test_substantive_answer_never_judged_unanswered_end_to_end(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """verdict=null 但有实质回答：收尾不得出现未作答（站主反馈的误判根因）。"""
    closing_json = '{"weaknesses":[],"passed":[]}'
    client, _gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas(closing_json)],
        email="noblame@example.com",
    )
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-不定积分",
                "turn_index": 3,
                "question_count": 3,
                "closing": True,
                "round_id": "r-guard-noblame",
                "round_nodes": [
                    _record(1, "不定积分", None, answer="求导的逆运算，结果加常数 C"),
                    _record(2, "换元法", None, answer="跳过"),
                ],
            },
        )
    assert resp.status_code == 200
    events = _sse_events(resp.text)
    frames = [e for e in events if e["type"] == "weaknesses"]
    assert len(frames) == 1
    items = frames[0]["weaknesses"]
    assert all(item["concept_name"] != "不定积分" for item in items), "实质回答被冤枉"
    assert any(
        item["concept_name"] == "换元法" and item["severity"] == "未作答" for item in items
    )


# ---------------------------------------------------------------------------
# 迁移 0041：审计行 / 条件预填 / 对称降级
# ---------------------------------------------------------------------------


async def _feynman_config(session: AsyncSession) -> str:
    row = (
        await session.execute(
            select(SiteConfig).where(SiteConfig.key == "ai_feynman_system_prompt")
        )
    ).scalar_one()
    return row.value


async def test_migration_seeds_1_10_audit_and_keeps_1_9_frozen(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """0041 播 feynman-1.10.0 审计行==活常量；1.9.0 行==冻结原文不漂移。"""
    from app.services.feynman_prompt_v1_9 import FEYNMAN_SYSTEM_PROMPT_V1_9

    async with session_factory() as session:
        rows = (
            (await session.execute(select(PromptTemplate).where(PromptTemplate.name == "feynman")))
            .scalars()
            .all()
        )
        by_version = {row.version: row for row in rows}
        assert "feynman-1.10.0" in by_version, "缺 feynman-1.10.0 审计行"
        assert by_version["feynman-1.10.0"].content == FEYNMAN_SYSTEM_PROMPT
        assert by_version["feynman-1.9.0"].content == FEYNMAN_SYSTEM_PROMPT_V1_9
        assert await _feynman_config(session) == FEYNMAN_SYSTEM_PROMPT


async def test_prefill_upgrade_updates_untouched_1_9_prompt(
    migrated_url: str,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """管理员未改过（值==冻结 1.9.0）：0041 条件 UPDATE 升到 1.10.0。"""
    from app.services.feynman_prompt_v1_9 import FEYNMAN_SYSTEM_PROMPT_V1_9

    async with session_factory() as session:
        row = (
            await session.execute(
                select(SiteConfig).where(SiteConfig.key == "ai_feynman_system_prompt")
            )
        ).scalar_one()
        row.value_json = SiteConfig.wrap(FEYNMAN_SYSTEM_PROMPT_V1_9)
        await session.commit()
    # 显式修订目标：相对步数会随链头新增迁移漂移（0042 之后 -1 只退到
    # 0041，重放不到 0041 的条件预填），钉 0040 才能重放 0041。
    code, out = run_alembic(migrated_url, "downgrade", "0040_feynman_dedup_v19")
    assert code == 0, out[-2000:]
    code, out = run_alembic(migrated_url, "upgrade", "head")
    assert code == 0, out[-2000:]
    async with session_factory() as session:
        assert await _feynman_config(session) == FEYNMAN_SYSTEM_PROMPT


async def test_prefill_upgrade_preserves_admin_edited_prompt(
    migrated_url: str,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """管理员改过（值!=冻结 1.9.0）：0041 条件 UPDATE 不覆盖。"""
    custom = "管理员自定义费曼正文，勿覆盖。"
    # 显式修订目标（同上：-N 随链头漂移，钉 0040 重放 0041）。
    code, out = run_alembic(migrated_url, "downgrade", "0040_feynman_dedup_v19")
    assert code == 0, out[-2000:]
    async with session_factory() as session:
        row = (
            await session.execute(
                select(SiteConfig).where(SiteConfig.key == "ai_feynman_system_prompt")
            )
        ).scalar_one()
        row.value_json = SiteConfig.wrap(custom)
        await session.commit()
    code, out = run_alembic(migrated_url, "upgrade", "head")
    assert code == 0, out[-2000:]
    async with session_factory() as session:
        assert await _feynman_config(session) == custom
        row = (
            await session.execute(
                select(SiteConfig).where(SiteConfig.key == "ai_feynman_system_prompt")
            )
        ).scalar_one()
        row.value_json = SiteConfig.wrap(FEYNMAN_SYSTEM_PROMPT)
        await session.commit()


async def test_downgrade_restores_1_9_prefill_and_removes_audit(
    migrated_url: str,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """对称降级：预填回退冻结 1.9.0，1.10.0 审计行删除；再升恢复。"""
    from app.services.feynman_prompt_v1_9 import FEYNMAN_SYSTEM_PROMPT_V1_9

    # 显式修订目标（同上：-N 随链头漂移，钉 0040 触发 0041 的 downgrade）。
    code, out = run_alembic(migrated_url, "downgrade", "0040_feynman_dedup_v19")
    assert code == 0, out[-2000:]
    async with session_factory() as session:
        assert await _feynman_config(session) == FEYNMAN_SYSTEM_PROMPT_V1_9
        gone = await db_scalar_version(session, "feynman-1.10.0")
        assert gone is None
    code, out = run_alembic(migrated_url, "upgrade", "head")
    assert code == 0, out[-2000:]
    async with session_factory() as session:
        assert await _feynman_config(session) == FEYNMAN_SYSTEM_PROMPT


async def db_scalar_version(session: AsyncSession, version: str) -> PromptTemplate | None:
    """Fetch one feynman audit row by version (helper for downgrade asserts)."""
    return await session.scalar(
        select(PromptTemplate).where(
            PromptTemplate.name == "feynman",
            PromptTemplate.version == version,
        )
    )
