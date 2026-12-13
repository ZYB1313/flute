"""Feynman 1.8.0 对话树契约（费曼霓虹对话树 · 步1，先红后绿）。

钉死：

* **额度规则**：主题目覆盖选定章节全范围知识点；追问不占题数额度、
  用户主动追问不限；「同一概念追问最多一次」限定为模型主动追问。
* **收尾契约扩展**：tree 数组宽容解析——缺失不判失败、坏条目跳过；
  受保护守卫同步携带 tree 契约（独立常量，不撑爆基础常量 4000 字节门禁）。
* **冻结纪律**：1.7.0 原文逐字冻结进 feynman_prompt_v1_7；0039 播 1.8.0
  审计行；ai_feynman 预填「值==旧常量才更新」，管理员改过则保留。
* **落库枚举**：EntryType.FEYNMAN_TREE，真迁移库 CHECK 接受插入，
  且不污染看板 feynman_rounds 统计（只数 FEYNMAN 快照行）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.api.v1.feynman import FeynmanTurnRequest, _turn_instruction
from app.models.enums import EntryType
from app.models.learning import LearningEntry
from app.models.prompt_template import PromptTemplate
from app.models.site_config import SiteConfig
from app.services.feynman_service import (
    CLOSING_CONTRACT_GUARD,
    FEYNMAN_PROMPT_VERSION,
    FEYNMAN_SYSTEM_PROMPT,
    parse_closing_payload,
)
from tests._migrated_db import (
    build_migrated_url,
    create_database,
    drop_database,
    migrate_blocking,
    run_alembic,
)
from tests.test_stage_p1_4_rag import _make_space, _make_user
from tests.test_stage_p2_1_quiz import _WIPED_TABLES

_V17_SHA = "a0adec79507eb68de58c6af8041a7615e1acde90239893c52a2fc91bccead6ed"
_V18_SHA = "89597e586f339195a998e38022d1c8b074eac138b4adacf7953cb45fdcf84311"
_V19_SHA = "09b0edd589845f9a0d58f11cce4a4564946584d7ab07f76836b8a423301e1ce0"


# ---------------------------------------------------------------------------
# 提示词：版本 / 额度 / 守卫
# ---------------------------------------------------------------------------


def test_prompt_version_bumped_to_1_9_0() -> None:
    """版本门禁随升版前移（1.10.0 判定守卫）；函数名保留历史命名。"""
    assert FEYNMAN_PROMPT_VERSION == "feynman-1.10.0"


def test_prompt_requires_history_dedup_self_check() -> None:
    """1.9.0：出题前自查历史语义重复即换概念（治下一题与上一题同义反复）。"""
    assert "语义重复" in FEYNMAN_SYSTEM_PROMPT
    assert "未考概念" in FEYNMAN_SYSTEM_PROMPT


def test_prompt_requires_honest_verdict_no_inflation() -> None:
    """1.9.0：判定如实，部分正确/含糊不得放宽为正确（让分叉自然产生）。"""
    assert "不得放宽为正确" in FEYNMAN_SYSTEM_PROMPT


def test_prompt_requires_full_chapter_coverage() -> None:
    """主题目须完整覆盖选定章节全范围知识点，不得只盯单一概念反复考。"""
    assert "覆盖" in FEYNMAN_SYSTEM_PROMPT
    assert "全范围" in FEYNMAN_SYSTEM_PROMPT
    assert "只盯单一概念" in FEYNMAN_SYSTEM_PROMPT


def test_prompt_followups_do_not_consume_question_quota() -> None:
    """追问不占主题目额度；用户主动追问无限。"""
    assert "追问不占题数额度" in FEYNMAN_SYSTEM_PROMPT
    assert "用户主动追问不限" in FEYNMAN_SYSTEM_PROMPT


def test_prompt_caps_model_initiated_followups_only() -> None:
    """「同一概念追问最多一次」保留，但限定为模型主动；防连环追问纪律不丢。"""
    assert "模型主动追问最多一次" in FEYNMAN_SYSTEM_PROMPT
    assert "模型主动" in FEYNMAN_SYSTEM_PROMPT
    assert "禁连环追问" in FEYNMAN_SYSTEM_PROMPT


def test_base_prompt_still_under_4000_bytes() -> None:
    assert len(FEYNMAN_SYSTEM_PROMPT.encode("utf-8")) < 4000


def test_closing_guard_carries_tree_contract() -> None:
    """守卫扩展 tree 契约（独立常量），既有 weaknesses/passed 字段不丢。"""
    for needle in ("weaknesses", "concept_name", "severity", "passed"):
        assert needle in CLOSING_CONTRACT_GUARD
    for needle in (
        "tree",
        "is_followup",
        "parent_index",
        "related",
        "drift",
        "verdict",
        "缺失",
    ):
        assert needle in CLOSING_CONTRACT_GUARD, f"守卫缺 tree 契约要素：{needle}"


def test_later_turn_instruction_states_followup_quota_rule() -> None:
    """后续轮指令重申：追问不占题数额度（限深措辞仍在）。"""
    body = FeynmanTurnRequest(chapter="05-不定积分", turn_index=4, user_text="我的讲述")
    instr = _turn_instruction(body, (3, 1, 1, 1))
    assert "追问不占题数额度" in instr
    assert "同一概念最多追问一次" in instr
    assert "不得越出上述章节" in instr


def test_frozen_v1_7_prompt_matches_pre_bump_constant() -> None:
    """1.7.0 原文逐字冻结，哈希钉死（0038 播种时的生产常量）。"""
    from app.services.feynman_prompt_v1_7 import FEYNMAN_SYSTEM_PROMPT_V1_7

    assert hashlib.sha256(FEYNMAN_SYSTEM_PROMPT_V1_7.encode("utf-8")).hexdigest() == _V17_SHA
    # 1.7.0 尚无全范围覆盖与额度条款；活常量已有。
    assert "全范围" not in FEYNMAN_SYSTEM_PROMPT_V1_7
    assert "追问不占题数额度" not in FEYNMAN_SYSTEM_PROMPT_V1_7
    assert "全范围" in FEYNMAN_SYSTEM_PROMPT


def test_frozen_v1_8_prompt_matches_pre_bump_constant() -> None:
    """1.8.0 原文逐字冻结，哈希钉死（0039 播种时的生产常量）。"""
    from app.services.feynman_prompt_v1_8 import FEYNMAN_SYSTEM_PROMPT_V1_8

    assert hashlib.sha256(FEYNMAN_SYSTEM_PROMPT_V1_8.encode("utf-8")).hexdigest() == _V18_SHA
    # 1.8.0 尚无判重自查与如实判定条款；活常量已有。
    assert "语义重复" not in FEYNMAN_SYSTEM_PROMPT_V1_8
    assert "不得放宽为正确" not in FEYNMAN_SYSTEM_PROMPT_V1_8
    assert "语义重复" in FEYNMAN_SYSTEM_PROMPT
    # 1.8.0 的额度纪律原文在场（冻结不是空壳）。
    assert "全范围" in FEYNMAN_SYSTEM_PROMPT_V1_8
    assert "追问不占题数额度" in FEYNMAN_SYSTEM_PROMPT_V1_8


def test_frozen_v1_9_prompt_matches_pre_bump_constant() -> None:
    """1.9.0 原文逐字冻结，哈希钉死（0040 播种时的生产常量）。"""
    from app.services.feynman_prompt_v1_9 import FEYNMAN_SYSTEM_PROMPT_V1_9

    assert hashlib.sha256(FEYNMAN_SYSTEM_PROMPT_V1_9.encode("utf-8")).hexdigest() == _V19_SHA
    # 1.9.0 尚无判定守卫条款；活常量已有。
    assert "禁短答判未作答" not in FEYNMAN_SYSTEM_PROMPT_V1_9
    assert "weaknesses禁空" not in FEYNMAN_SYSTEM_PROMPT_V1_9
    assert "禁短答判未作答" in FEYNMAN_SYSTEM_PROMPT
    assert "weaknesses禁空" in FEYNMAN_SYSTEM_PROMPT
    # 1.9.0 的判重自查原文在场（冻结不是空壳）。
    assert "语义重复" in FEYNMAN_SYSTEM_PROMPT_V1_9
    assert "不得放宽为正确" in FEYNMAN_SYSTEM_PROMPT_V1_9


# ---------------------------------------------------------------------------
# 收尾契约：tree 宽容解析
# ---------------------------------------------------------------------------


def _closing_payload(tree: object = "__absent__") -> str:
    payload: dict[str, object] = {"weaknesses": [], "passed": ["极限"]}
    if tree != "__absent__":
        payload["tree"] = tree
    return json.dumps(payload, ensure_ascii=False)


def test_parse_closing_payload_reads_tree_nodes() -> None:
    tree = [
        {
            "index": 1,
            "concept": "极限",
            "verdict": "correct",
            "is_followup": False,
            "parent_index": None,
            "related": [2],
            "drift": False,
        },
        {
            "index": 2,
            "concept": "夹逼定理",
            "verdict": "partial",
            "is_followup": True,
            "parent_index": 1,
            "related": [],
            "drift": True,
        },
    ]
    result, failure = parse_closing_payload(_closing_payload(tree))
    assert failure is None and result is not None
    assert len(result.tree) == 2
    assert result.tree[0].concept == "极限"
    assert result.tree[0].verdict == "correct"
    assert result.tree[0].related == [2]
    assert result.tree[1].is_followup is True
    assert result.tree[1].parent_index == 1
    assert result.tree[1].drift is True


def test_parse_closing_payload_without_tree_is_not_failure() -> None:
    """缺 tree 字段不判失败（旧提示词/旧客户端兼容红线）。"""
    result, failure = parse_closing_payload(_closing_payload())
    assert failure is None and result is not None
    assert result.tree == []
    assert result.passed == ["极限"]


def test_parse_closing_payload_skips_bad_tree_entries() -> None:
    """坏条目跳过不失败：非对象/缺概念/verdict 非法/非数组。"""
    tree = [
        "不是对象",
        {"index": 1, "verdict": "correct"},  # 缺 concept
        {"index": 2, "concept": "导数", "verdict": "离谱"},  # verdict 非法
        {"index": 3, "concept": "夹逼", "verdict": "wrong", "drift": "不是布尔"},
    ]
    result, failure = parse_closing_payload(_closing_payload(tree))
    assert failure is None and result is not None
    assert len(result.tree) == 1
    assert result.tree[0].concept == "夹逼"
    assert result.tree[0].drift is False  # 非布尔回退 False，不猜 True
    result2, failure2 = parse_closing_payload(_closing_payload("不是数组"))
    assert failure2 is None and result2 is not None
    assert result2.tree == []


# ---------------------------------------------------------------------------
# 真迁移库：0039 审计行 / 条件预填 / CHECK / 统计口径
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    admin, name, url = build_migrated_url("kbsite_v18_tree")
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


async def _feynman_config(session: AsyncSession) -> str:
    row = (
        await session.execute(
            select(SiteConfig).where(SiteConfig.key == "ai_feynman_system_prompt")
        )
    ).scalar_one()
    return row.value


async def test_migration_seeds_1_8_audit_and_keeps_1_7_frozen(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """0039 播 feynman-1.8.0 审计行==冻结原文；1.7.0 行==冻结原文不漂移。

    1.10.0 升版后审计行改读冻结模块（0038 冻结纪律先例）：历史行不随活常量
    漂移；预填值仍==活常量（0041 条件预填升到 1.10.0）。
    """
    from app.services.feynman_prompt_v1_7 import FEYNMAN_SYSTEM_PROMPT_V1_7
    from app.services.feynman_prompt_v1_8 import FEYNMAN_SYSTEM_PROMPT_V1_8

    async with session_factory() as session:
        rows = (
            (await session.execute(select(PromptTemplate).where(PromptTemplate.name == "feynman")))
            .scalars()
            .all()
        )
        by_version = {row.version: row for row in rows}
        assert "feynman-1.8.0" in by_version, "缺 feynman-1.8.0 审计行"
        assert by_version["feynman-1.8.0"].content == FEYNMAN_SYSTEM_PROMPT_V1_8
        assert by_version["feynman-1.7.0"].content == FEYNMAN_SYSTEM_PROMPT_V1_7
        assert await _feynman_config(session) == FEYNMAN_SYSTEM_PROMPT


async def test_prefill_upgrade_updates_untouched_prompt(
    migrated_url: str,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """管理员未改过（值==旧常量）：0040 条件 UPDATE 升到新常量。"""
    from app.services.feynman_prompt_v1_8 import FEYNMAN_SYSTEM_PROMPT_V1_8

    async with session_factory() as session:
        row = (
            await session.execute(
                select(SiteConfig).where(SiteConfig.key == "ai_feynman_system_prompt")
            )
        ).scalar_one()
        row.value_json = SiteConfig.wrap(FEYNMAN_SYSTEM_PROMPT_V1_8)
        await session.commit()
    # 已在 head 时 upgrade head 是空操作：先降到 0039 再升，重放 0040+0041。
    # 目标钉显式修订号：相对步数（-N）会随链头新增迁移整体漂移
    # （0041/0042 先后加两级，-2 已从 0039 漂到 0040），显式目标不随链头变。
    code, out = run_alembic(migrated_url, "downgrade", "0039_feynman_tree_v18")
    assert code == 0, out[-2000:]
    code, out = run_alembic(migrated_url, "upgrade", "head")
    assert code == 0, out[-2000:]
    async with session_factory() as session:
        assert await _feynman_config(session) == FEYNMAN_SYSTEM_PROMPT


async def test_prefill_upgrade_preserves_admin_edited_prompt(
    migrated_url: str,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """管理员改过（值!=旧常量）：条件 UPDATE 不覆盖，改后原文保留。"""
    custom = "管理员自定义费曼正文，勿覆盖。"
    # 显式修订目标（同 test_prefill_upgrade_updates_untouched_prompt 注释）。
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
        # 复位到迁移终态，避免污染后续用例。
        row = (
            await session.execute(
                select(SiteConfig).where(SiteConfig.key == "ai_feynman_system_prompt")
            )
        ).scalar_one()
        row.value_json = SiteConfig.wrap(FEYNMAN_SYSTEM_PROMPT)
        await session.commit()


async def test_entry_type_check_accepts_feynman_tree(db: AsyncSession) -> None:
    """真迁移库 CHECK 接受 feynman_tree 插入（0021 先例的坑不再踩）。"""
    user = await _make_user(db, email=f"tree-{uuid.uuid4().hex[:8]}@example.com")
    space = await _make_space(db, slug=f"tree-book-{uuid.uuid4().hex[:6]}", name="树书")
    db.add(
        LearningEntry(
            user_id=user.id,
            space_id=space.id,
            chapter="01-极限",
            entry_type=EntryType.FEYNMAN_TREE,
            concept_name=None,
            severity=None,
            payload={"round_id": "tree-r1", "tree": []},
            tokens_used=None,
        )
    )
    await db.flush()


async def test_tree_row_does_not_inflate_feynman_rounds(db: AsyncSession) -> None:
    """看板 feynman_rounds 只数 FEYNMAN 快照行，tree 行不污染。"""
    from app.services.mastery_service import compute_dashboard

    user = await _make_user(db, email=f"rounds-{uuid.uuid4().hex[:8]}@example.com")
    space = await _make_space(db, slug=f"rounds-book-{uuid.uuid4().hex[:6]}", name="统计书")
    for kind in (EntryType.FEYNMAN, EntryType.FEYNMAN_TREE):
        db.add(
            LearningEntry(
                user_id=user.id,
                space_id=space.id,
                chapter="01-极限",
                entry_type=kind,
                concept_name=None,
                severity=None,
                payload={"round_id": "stat-r1"},
                tokens_used=None,
            )
        )
    await db.flush()
    board = await compute_dashboard(db, user_id=user.id, space_id=space.id)
    assert board["stats"]["feynman_rounds"] == 1
