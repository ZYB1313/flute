"""v1.6 需求12 门禁：概念性问句不再被跨词 bigram 稀释误杀。

真迁移库 + 真实 ts_rank：主检索（整句 OR）为空时走词内 OR 二次检索，
阈值不放宽——无关问句仍须拒答（正反对照）。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

import app.models  # noqa: F401
from app.services.rag_retrieval import normalize_question, retrieve_passages
from app.services.scope import scope_from_context
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_stage_p1_4_rag import (
    _auth_context,
    _grant_licence,
    _make_node,
    _make_space,
    _make_user,
)

_PREFIX = "kbsite_v16_rag"

_WIPED = ("node_contents", "nodes", "licenses", "spaces", "users")


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """Scratch database with alembic head applied."""
    admin, name, url = build_migrated_url(_PREFIX)
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def db(migrated_url: str) -> AsyncIterator[AsyncSession]:
    """Session that wipes created rows afterwards."""
    from app.db.base import Base

    engine: AsyncEngine = create_async_engine(migrated_url, poolclass=NullPool)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    async with factory() as cleanup:
        for name in _WIPED:
            await cleanup.execute(delete(Base.metadata.tables[name]))
        await cleanup.commit()
    await engine.dispose()


def test_normalize_strips_definition_suffix() -> None:
    """「极限的定义」剥掉尾缀后只剩术语，不再产生跨词 gram。"""
    assert normalize_question("极限的定义") == "极限"
    assert normalize_question("请问导数的几何意义是什么") .strip()
    assert "导数" in normalize_question("请问导数的几何意义是什么")


@pytest.mark.asyncio
async def test_token_or_search_rescues_diluted_query(db: AsyncSession) -> None:
    """二次检索（逐词 OR 并集）对稀释问句必须救回真命中。

    整句一次 OR 的分母含全部词 gram（实测「epsilon 是 什么 意思」0.0294，
    更长即跌破兜底 0.025）；逐词检索分母只含该词 gram（epsilon ≈0.083）。
    直接调用二次检索函数验证其救回能力，不依赖主路径是否恰好跌破阈值。
    """
    from app.services.rag_retrieval import _token_or_search

    space = await _make_space(db, slug="rag-a", name="书 A")
    await _make_node(
        db,
        space=space,
        path="数学/极限.md",
        title="极限与连续",
        body="# 极限\n\n数列极限的严格定义用 epsilon 语言刻画：对任意 epsilon 大于零，"
        "都存在正整数 N，使得当 n 大于 N 时，a_n 与 a 的距离小于 epsilon。"
        "极限的概念是微积分的基石，"
        "导数与定积分都由极限定义。收敛数列必有界，单调有界数列必收敛。\n",
    )
    user = await _make_user(db, email=f"v16-rag-{uuid.uuid4().hex[:6]}@example.com")
    await _grant_licence(db, user)
    scope = scope_from_context(_auth_context(user))

    hits = await _token_or_search(
        db, scope, "epsilon 是 什么 意思", space_id=space.id, limit=4
    )
    assert len(hits) >= 1
    assert max(h.score for h in hits) >= 0.05  # 逐词分母小，分数回到正常分布
    assert any("epsilon" in h.snippet for h in hits)


@pytest.mark.asyncio
async def test_unrelated_question_still_refused(db: AsyncSession) -> None:
    """正对照：完全无关的问句仍检索为空（C4 拒答不被放宽）。"""
    space = await _make_space(db, slug="rag-b", name="书 B")
    await _make_node(
        db,
        space=space,
        path="数学/极限.md",
        title="极限与连续",
        body="# 极限\n\n数列极限的 epsilon 定义：对任意 epsilon 都存在 N。\n",
    )
    user = await _make_user(db, email=f"v16-rag-{uuid.uuid4().hex[:6]}@example.com")
    await _grant_licence(db, user)
    scope = scope_from_context(_auth_context(user))

    hits = await retrieve_passages(
        db, scope, space_id=space.id, query="量子色动力学里的渐近自由是什么xyz"
    )
    assert hits == []
