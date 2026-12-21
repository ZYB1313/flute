"""V2.1.2 backend regression: reveal include_anchor + natural-language submit.

What each case pins down (任务7「AI 把步骤写到下一步」):

* **include_anchor (需求e-2)** -- POST /attempts/{id}/reveal with
  ``include_anchor=true`` returns the anchor key step itself (kind="key",
  the AI's complete correct solution of that step) followed by the routine
  window up to the next key step; ``generated`` reflects the fill call.
* **Cache isolation** -- the same upto_ordinal with different include_anchor
  flags must NOT replay each other's cached window; each variant replays
  idempotently on its own.
* **Last-key anchor (「没效果」根因)** -- when the anchor is the final key
  step (no routine after it), the legacy open-interval window is empty;
  include_anchor=true still returns the anchor's complete solution.
* **Legacy compatibility** -- bodies without include_anchor behave exactly
  like include_anchor=false (open interval, routine rows only).
* **Natural-language submit (需求e-1)** -- a step written as plain Chinese
  reasoning degrades symbolically to uncertain, then the model judge
  (which understands 中文口述) turns it into correct; the student can hand
  their thinking to the AI through 提交本步 without any formula syntax.

Runs against a REAL migrated database (alembic head, incl. 0048).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

import app.models  # noqa: F401 - registers every mapper on Base.metadata
from app.models.enums import SolveAttemptStatus
from app.models.solve import SolveAttempt
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.ai_gateway.routing import RoutingMode
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_solve_v211 import (
    _WIPED_TABLES,
    _app,
    _client,
    _seed_problem,
    _trial_user,
)
from tests.test_stage_p1_4_rag import _auth_context, _grant_licence, _make_space

_PREFIX = "kbsite_solve_v212"

_FILL_TEXT_3 = "1. 关键一的完整正确解答：由条件得 $x=1$。\n2. 接着化简 $x+1$。\n3. 整理得到 $2x$。"
_FILL_TEXT_1 = "1. 关键四的完整正确解答：代入整理得 $x=2$。"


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
    """Canned replies keyed by system prompt; judge understood 中文思路.

    「判分助教」必须先于「思路」匹配：_JUDGE_SYSTEM 自身含「思路」字样，
    若按 v211 的关键词顺序会把判分请求误路由成思路引导文本。
    """

    def __init__(self, *, fill_text: str = _FILL_TEXT_3) -> None:
        self.fill_text = fill_text
        self.calls: list[tuple[RoutingMode, list[dict[str, str]]]] = []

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
        self.calls.append((mode, [dict(m) for m in messages]))
        system = messages[0]["content"] if messages else ""
        if "判分助教" in system:
            payload = json.dumps(
                {"verdict": "correct", "reason": "思路与参考一致"}, ensure_ascii=False
            )
        elif "演算助教" in system:
            payload = self.fill_text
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
    problem = await _seed_problem(db, space=space, title="任务七题", created_by=user.id)
    attempt = SolveAttempt(
        user_id=user.id,
        space_id=space.id,
        problem_id=problem.id,
        status=SolveAttemptStatus.IN_PROGRESS,
    )
    db.add(attempt)
    await db.commit()
    return user, attempt


# ---------------------------------------------------------------------------
# include_anchor: 锚步完整解答 + 到下一关键步前的全部中间步骤
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reveal_include_anchor_returns_key_then_routines(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user, attempt = await _seed_attempt(db, slug="v212-anchor", email="v212-anchor@example.com")
    gateway = _FakeGateway(fill_text=_FILL_TEXT_3)
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/reveal",
            json={"upto_ordinal": 1, "include_anchor": True},
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert [row["ordinal"] for row in data["steps"]] == [1, 2, 3]
    assert [row["kind"] for row in data["steps"]] == ["key", "routine", "routine"]
    assert data["generated"] is True
    # 第1步是该关键步的完整正确解答（AI 生成，而非学生原文）。
    assert "完整正确解答" in data["steps"][0]["step_md"]
    # 提示词要求先给出锚步完整解答。
    fill_calls = [
        messages
        for _mode, messages in gateway.calls
        if "演算助教" in messages[0]["content"]
    ]
    assert len(fill_calls) == 1
    assert "完整正确解答" in fill_calls[0][1]["content"]


@pytest.mark.asyncio
async def test_reveal_cache_isolated_by_include_anchor(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user, attempt = await _seed_attempt(db, slug="v212-cache", email="v212-cache@example.com")
    gateway = _FakeGateway(fill_text="1. 接着化简。\n2. 整理结果。")
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        # 旧口径（开区间）：只补 routine。
        r1 = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/reveal", json={"upto_ordinal": 1}
        )
        assert r1.status_code == 200, r1.text
        assert [row["ordinal"] for row in r1.json()["data"]["steps"]] == [2, 3]
        # 同 upto 换 include_anchor=true：不得回放旧缓存，须含锚步。
        gateway.fill_text = _FILL_TEXT_3
        r2 = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/reveal",
            json={"upto_ordinal": 1, "include_anchor": True},
        )
        assert r2.status_code == 200, r2.text
        assert [row["ordinal"] for row in r2.json()["data"]["steps"]] == [1, 2, 3]
        # 各自幂等回放：不再调模型。
        calls_before = len(gateway.calls)
        r3 = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/reveal",
            json={"upto_ordinal": 1, "include_anchor": True},
        )
        assert [row["ordinal"] for row in r3.json()["data"]["steps"]] == [1, 2, 3]
        r4 = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/reveal", json={"upto_ordinal": 1}
        )
        assert [row["ordinal"] for row in r4.json()["data"]["steps"]] == [2, 3]
        assert len(gateway.calls) == calls_before


@pytest.mark.asyncio
async def test_reveal_last_key_anchor_no_longer_empty(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """「点了没效果」根因：锚是最后一个关键步时开区间为空。"""
    user, attempt = await _seed_attempt(db, slug="v212-last", email="v212-last@example.com")
    gateway = _FakeGateway(fill_text=_FILL_TEXT_1)
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        # 旧口径复现空窗（行为保持不变，兼容旧客户端）。
        r0 = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/reveal", json={"upto_ordinal": 4}
        )
        assert r0.status_code == 200, r0.text
        assert r0.json()["data"]["steps"] == []
        # include_anchor=true：至少给出该关键步的完整解答。
        r1 = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/reveal",
            json={"upto_ordinal": 4, "include_anchor": True},
        )
    assert r1.status_code == 200, r1.text
    data = r1.json()["data"]
    assert [row["ordinal"] for row in data["steps"]] == [4]
    assert data["steps"][0]["kind"] == "key"
    assert data["generated"] is True


@pytest.mark.asyncio
async def test_reveal_legacy_body_unchanged(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user, attempt = await _seed_attempt(db, slug="v212-legacy", email="v212-legacy@example.com")
    gateway = _FakeGateway(fill_text="1. 接着化简。")
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/reveal", json={"upto_ordinal": 2}
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert [row["ordinal"] for row in data["steps"]] == [3]
    assert data["steps"][0]["kind"] == "routine"
    assert data["generated"] is True


# ---------------------------------------------------------------------------
# 自然语言提交本步：不会写公式就写思路，AI 理解并判定
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_submit_natural_language_reasoning_judged_correct(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user, attempt = await _seed_attempt(db, slug="v212-nl", email="v212-nl@example.com")
    gateway = _FakeGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/attempts/{attempt.id}/steps",
            json={"ordinal": 1, "latex": "先把分子分母同除以x，再用重要极限"},
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    # 符号判定降级 uncertain → 模型理解中文思路 → correct。
    assert data["verdict"] == "correct"
    assert data["reason"] == "model_judged"
    judge_calls = [
        messages
        for _mode, messages in gateway.calls
        if "判分助教" in messages[0]["content"]
    ]
    assert len(judge_calls) == 1
    assert "先把分子分母同除以x" in judge_calls[0][1]["content"]
