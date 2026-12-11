"""Feynman 1.8.0 看板深化（费曼霓虹对话树 · 步5，先红后绿）。

钉死：

* **feynman_tree 落库**：persist_weaknesses 携带 tree 时追加一条
  ``entry_type=feynman_tree`` 行（round_id 幂等，整轮去重守卫复用）；
  无 tree / 空 tree 不写 tree 行，既有三类行一字不动（硬红线）。
* **看板四板块**：探究轨迹（有/无轨迹两态，旧轮次 has_trace=False）、
  追问热点（跨轮 is_followup 概念计数）、偏航统计（drift 计数 / Top 概念 /
  主线完成率）、概念网络（related 索引→概念名，无向去重、跨章聚合）。
* **掌握度探究深度**：concepts 每项叠加 depth（一次通过 / 追问后通过 /
  讲解后通过 / 仍未通过；无轨迹 None）。
* **收尾接线**：feynman.py 收尾调用把 closing.tree 传给 persist_weaknesses。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.models.enums import EntryType
from app.models.learning import LearningEntry
from app.services.feynman_service import TreeNode, WeaknessItem, persist_weaknesses
from app.services.mastery_service import compute_dashboard
from tests._migrated_db import (
    build_migrated_url,
    create_database,
    drop_database,
    migrate_blocking,
)
from tests.test_stage_p1_4_rag import _make_space, _make_user
from tests.test_stage_p2_1_quiz import _WIPED_TABLES


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    admin, name, url = build_migrated_url("kbsite_v18_board")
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


def _node(
    index: int,
    concept: str,
    verdict: str | None = "correct",
    *,
    followup: bool = False,
    parent: int | None = None,
    related: list[int] | None = None,
    drift: bool = False,
) -> TreeNode:
    return TreeNode(
        index=index,
        concept=concept,
        verdict=verdict,
        is_followup=followup,
        parent_index=parent,
        related=related if related is not None else [],
        drift=drift,
    )


def _weak(concept: str) -> WeaknessItem:
    return WeaknessItem(
        concept_name=concept,
        severity="部分正确",
        evidence=f"{concept} 的讲述证据",
        suggestion=f"重读 {concept} 一节",
    )


async def _count(db: AsyncSession, user_id: uuid.UUID, kind: EntryType) -> int:
    return int(
        await db.scalar(
            select(func.count())
            .select_from(LearningEntry)
            .where(LearningEntry.user_id == user_id)
            .where(LearningEntry.entry_type == kind)
        )
        or 0
    )


# ---------------------------------------------------------------------------
# 落库：tree 行 + 幂等 + 无 tree 兼容
# ---------------------------------------------------------------------------


async def test_persist_writes_tree_row_and_keeps_legacy_rows(db: AsyncSession) -> None:
    user = await _make_user(db, email=f"board-{uuid.uuid4().hex[:8]}@example.com")
    space = await _make_space(db, slug=f"board-{uuid.uuid4().hex[:6]}", name="看板书")
    tree = [
        _node(1, "极限", related=[2]),
        _node(2, "夹逼定理", "partial", followup=True, parent=1, drift=True),
    ]
    ok = await persist_weaknesses(
        db,
        user_id=user.id,
        space_id=space.id,
        chapter="01-极限",
        items=[_weak("夹逼定理")],
        round_id="board-r1",
        passed=["极限"],
        tree=tree,
    )
    assert ok is True
    assert await _count(db, user.id, EntryType.FEYNMAN_TREE) == 1
    # 既有三类行一字不动。
    assert await _count(db, user.id, EntryType.FEYNMAN) == 1
    assert await _count(db, user.id, EntryType.WEAKNESS) == 1
    assert await _count(db, user.id, EntryType.FEYNMAN_PASS) == 1
    row = (
        await db.execute(
            select(LearningEntry).where(
                LearningEntry.user_id == user.id,
                LearningEntry.entry_type == EntryType.FEYNMAN_TREE,
            )
        )
    ).scalar_one()
    assert row.chapter == "01-极限"
    assert row.payload["round_id"] == "board-r1"
    nodes = row.payload["tree"]
    assert nodes[0]["concept"] == "极限"
    assert nodes[0]["related"] == [2]
    assert nodes[1]["is_followup"] is True
    assert nodes[1]["parent_index"] == 1
    assert nodes[1]["drift"] is True


async def test_persist_tree_idempotent_per_round(db: AsyncSession) -> None:
    user = await _make_user(db, email=f"idem-{uuid.uuid4().hex[:8]}@example.com")
    space = await _make_space(db, slug=f"idem-{uuid.uuid4().hex[:6]}", name="幂等书")
    args: dict[str, Any] = {
        "user_id": user.id,
        "space_id": space.id,
        "chapter": "01-极限",
        "items": [_weak("夹逼定理")],
        "round_id": "board-idem",
        "passed": ["极限"],
        "tree": [_node(1, "极限")],
    }
    assert await persist_weaknesses(db, **args) is True
    assert await persist_weaknesses(db, **args) is False
    assert await _count(db, user.id, EntryType.FEYNMAN_TREE) == 1
    assert await _count(db, user.id, EntryType.FEYNMAN) == 1


async def test_persist_without_tree_writes_no_tree_row(db: AsyncSession) -> None:
    """旧调用方不传 tree / 传空 tree：不写 tree 行，三类行照常（硬红线）。"""
    user = await _make_user(db, email=f"notree-{uuid.uuid4().hex[:8]}@example.com")
    space = await _make_space(db, slug=f"notree-{uuid.uuid4().hex[:6]}", name="旧样书")
    assert (
        await persist_weaknesses(
            db,
            user_id=user.id,
            space_id=space.id,
            chapter="01-极限",
            items=[_weak("夹逼定理")],
            round_id="board-old",
            passed=["极限"],
        )
        is True
    )
    assert (
        await persist_weaknesses(
            db,
            user_id=user.id,
            space_id=space.id,
            chapter="01-极限",
            items=[],
            round_id="board-empty",
            passed=[],
            tree=[],
        )
        is True
    )
    assert await _count(db, user.id, EntryType.FEYNMAN_TREE) == 0
    assert await _count(db, user.id, EntryType.FEYNMAN) == 2
    assert await _count(db, user.id, EntryType.WEAKNESS) == 1
    assert await _count(db, user.id, EntryType.FEYNMAN_PASS) == 1


def test_closing_endpoint_passes_tree_to_persist() -> None:
    """收尾链路接线钉死：persist_weaknesses 调用必须携带 closing.tree。"""
    source = (Path(__file__).resolve().parents[1] / "app" / "api" / "v1" / "feynman.py").read_text(
        encoding="utf-8"
    )
    assert "tree=closing.tree" in source, "收尾落库未传 tree，轨迹将永远缺失"


# ---------------------------------------------------------------------------
# 看板四板块 + 探究深度
# ---------------------------------------------------------------------------


async def _seed_two_rounds(db: AsyncSession) -> tuple[uuid.UUID, uuid.UUID]:
    """r1（早，有轨迹）+ r2（晚，无轨迹旧样轮次），分事务提交保证时间序。"""
    user = await _make_user(db, email=f"track-{uuid.uuid4().hex[:8]}@example.com")
    space = await _make_space(db, slug=f"track-{uuid.uuid4().hex[:6]}", name="意见书")
    await persist_weaknesses(
        db,
        user_id=user.id,
        space_id=space.id,
        chapter="01-极限",
        items=[_weak("夹逼定理")],
        round_id="board-early",
        passed=["极限"],
        tree=[
            _node(1, "极限", related=[2]),
            _node(2, "夹逼定理", "partial", followup=True, parent=1, drift=True),
        ],
    )
    await db.commit()
    await persist_weaknesses(
        db,
        user_id=user.id,
        space_id=space.id,
        chapter="02-导数",
        items=[],
        round_id="board-later",
        passed=["导数"],
    )
    await db.commit()
    return user.id, space.id


async def test_dashboard_tracks_cover_both_trace_states(db: AsyncSession) -> None:
    user_id, space_id = await _seed_two_rounds(db)
    board = await compute_dashboard(db, user_id=user_id, space_id=space_id)
    tracks = board["feynman_tracks"]
    assert [t["round_id"] for t in tracks] == ["board-later", "board-early"]
    later, early = tracks
    assert later["has_trace"] is False and later["tree"] == []
    assert later["chapter"] == "02-导数"
    assert early["has_trace"] is True
    assert early["tree"][0]["concept"] == "极限"
    assert early["created_at"]


async def test_dashboard_followup_hotspots_rank_across_rounds(db: AsyncSession) -> None:
    user = await _make_user(db, email=f"hot-{uuid.uuid4().hex[:8]}@example.com")
    space = await _make_space(db, slug=f"hot-{uuid.uuid4().hex[:6]}", name="热点书")
    await persist_weaknesses(
        db,
        user_id=user.id,
        space_id=space.id,
        chapter="01-极限",
        items=[],
        round_id="hot-r1",
        passed=["极限"],
        tree=[
            _node(1, "极限"),
            _node(2, "夹逼定理", "partial", followup=True, parent=1),
        ],
    )
    await persist_weaknesses(
        db,
        user_id=user.id,
        space_id=space.id,
        chapter="02-导数",
        items=[],
        round_id="hot-r2",
        passed=["导数"],
        tree=[
            _node(1, "导数"),
            _node(2, "夹逼定理", followup=True, parent=1),
            _node(3, "连续", followup=True, parent=1),
        ],
    )
    board = await compute_dashboard(db, user_id=user.id, space_id=space.id)
    assert board["followup_hotspots"] == [
        {"concept": "夹逼定理", "count": 2},
        {"concept": "连续", "count": 1},
    ]


async def test_dashboard_drift_stats_counts_and_completion(db: AsyncSession) -> None:
    user = await _make_user(db, email=f"drift-{uuid.uuid4().hex[:8]}@example.com")
    space = await _make_space(db, slug=f"drift-{uuid.uuid4().hex[:6]}", name="偏航书")
    await persist_weaknesses(
        db,
        user_id=user.id,
        space_id=space.id,
        chapter="01-极限",
        items=[],
        round_id="drift-r1",
        passed=["极限"],
        tree=[
            _node(1, "极限"),
            _node(2, "夹逼定理", "partial", followup=True, parent=1, drift=True),
        ],
    )
    await persist_weaknesses(
        db,
        user_id=user.id,
        space_id=space.id,
        chapter="02-导数",
        items=[],
        round_id="drift-r2",
        passed=[],
        tree=[
            _node(1, "导数", None),  # 未判定主线
            _node(2, "连续", "wrong", drift=True),
            _node(3, "微分", followup=True, parent=2, drift=True),
        ],
    )
    board = await compute_dashboard(db, user_id=user.id, space_id=space.id)
    stats = board["drift_stats"]
    assert stats["total_drifts"] == 3
    assert stats["top_concepts"][0] == {"concept": "夹逼定理", "count": 1}
    per_round = {item["round_id"]: item["drift_count"] for item in stats["per_round"]}
    assert per_round == {"drift-r1": 1, "drift-r2": 2}
    # 主线完成率：3 个主线节点里 2 个已判定 → 66.7%。
    assert stats["mainline_completion_pct"] == 66.7


async def test_dashboard_concept_network_dedupes_undirected_edges(db: AsyncSession) -> None:
    user = await _make_user(db, email=f"net-{uuid.uuid4().hex[:8]}@example.com")
    space = await _make_space(db, slug=f"net-{uuid.uuid4().hex[:6]}", name="网络书")
    await persist_weaknesses(
        db,
        user_id=user.id,
        space_id=space.id,
        chapter="01-极限",
        items=[],
        round_id="net-r1",
        passed=["极限"],
        tree=[
            _node(1, "极限", related=[2, 1]),  # related[1] 是自环，须跳过
            _node(2, "夹逼定理", related=[1]),  # 与上一条同一无向边
        ],
    )
    await persist_weaknesses(
        db,
        user_id=user.id,
        space_id=space.id,
        chapter="02-导数",
        items=[],
        round_id="net-r2",
        passed=["导数"],
        tree=[
            _node(1, "导数", related=[2]),
            _node(2, "连续", related=[1]),
        ],
    )
    board = await compute_dashboard(db, user_id=user.id, space_id=space.id)
    network = board["concept_network"]
    pairs = {frozenset((edge["from"], edge["to"])) for edge in network["edges"]}
    assert pairs == {
        frozenset(("极限", "夹逼定理")),
        frozenset(("导数", "连续")),
    }
    by_concept = {node["concept"]: node["chapter"] for node in network["nodes"]}
    assert by_concept == {
        "极限": "01-极限",
        "夹逼定理": "01-极限",
        "导数": "02-导数",
        "连续": "02-导数",
    }


async def test_dashboard_concepts_carry_exploration_depth(db: AsyncSession) -> None:
    user = await _make_user(db, email=f"depth-{uuid.uuid4().hex[:8]}@example.com")
    space = await _make_space(db, slug=f"depth-{uuid.uuid4().hex[:6]}", name="深度书")
    await persist_weaknesses(
        db,
        user_id=user.id,
        space_id=space.id,
        chapter="01-极限",
        items=[_weak("连续")],
        round_id="depth-r1",
        passed=["极限", "夹逼定理", "ε-δ语言"],
        tree=[
            _node(1, "极限"),  # 一次通过：无追问、判对
            _node(2, "夹逼定理", followup=True, parent=1),  # 追问后通过
            _node(3, "连续", "wrong"),  # 仍未通过（在薄弱清单）
            _node(4, "ε-δ语言", "wrong"),  # 讲解后通过（判错但最终 passed）
        ],
    )
    # 无轨迹概念：只有 quiz 行，depth 必须是 None 而不是猜测。
    db.add(
        LearningEntry(
            user_id=user.id,
            space_id=space.id,
            chapter="01-极限",
            entry_type=EntryType.QUIZ,
            concept_name="单调性",
            severity=None,
            payload={"is_correct": True},
            tokens_used=None,
        )
    )
    await db.flush()
    board = await compute_dashboard(db, user_id=user.id, space_id=space.id)
    depth = {c["concept_name"]: c["depth"] for c in board["concepts"]}
    assert depth["极限"] == "一次通过"
    assert depth["夹逼定理"] == "追问后通过"
    assert depth["ε-δ语言"] == "讲解后通过"
    assert depth["连续"] == "仍未通过"
    assert depth["单调性"] is None


async def test_dashboard_empty_book_blocks_are_empty_not_errors(db: AsyncSession) -> None:
    """旧数据 / 空书：四板块给空态，绝不抛错（硬红线）。"""
    user = await _make_user(db, email=f"empty-{uuid.uuid4().hex[:8]}@example.com")
    space = await _make_space(db, slug=f"empty-{uuid.uuid4().hex[:6]}", name="空书")
    board = await compute_dashboard(db, user_id=user.id, space_id=space.id)
    assert board["feynman_tracks"] == []
    assert board["followup_hotspots"] == []
    assert board["drift_stats"]["total_drifts"] == 0
    assert board["drift_stats"]["mainline_completion_pct"] == 0.0
    assert board["concept_network"] == {"nodes": [], "edges": []}
    assert board["stats"]["feynman_rounds"] == 0
