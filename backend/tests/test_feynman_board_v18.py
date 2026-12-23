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


async def test_dashboard_empty_book_blocks_are_empty_not_errors(db: AsyncSession) -> None:
    """旧数据 / 空书：四板块给空态，绝不抛错（硬红线）。"""
    user = await _make_user(db, email=f"empty-{uuid.uuid4().hex[:8]}@example.com")
    space = await _make_space(db, slug=f"empty-{uuid.uuid4().hex[:6]}", name="空书")
    board = await compute_dashboard(db, user_id=user.id, space_id=space.id)
    assert board["feynman_tracks"] == []
    # v3.3.0：三个板块与探究深度已按客户要求下线，接口不再计算。
    for gone in ("followup_hotspots", "drift_stats", "concept_network"):
        assert gone not in board
    assert board["stats"]["feynman_rounds"] == 0
