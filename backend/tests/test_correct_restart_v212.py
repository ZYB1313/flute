"""V2.1.2 backend regression: 改错题「再做一遍」restart endpoint.

What each case pins down (任务8):

* **Restart resets the ladder** -- POST /solve/error-items/{id}/restart on a
  ``corrected`` item returns the student projection with stage="none" and
  explanation_level=0; the DB row's explanation / corrected_latex /
  hint_history / explain_history are all wiped.
* **Preserved judgment basis** -- wrong_steps / first_error_idx /
  standard_reason survive the restart (the SAME error is re-drilled; the
  student projection still never carries the index or the reason).
* **Full re-drill** -- after restart, step1 can locate again (NONE→LOCATED)
  and step3 can pass again (EXPLAINED→CORRECTED).
* **Hint ladder resets** -- hint_history wiped ⇒ the next hint call returns
  level=1 (not a replay of the old level-3 cache).
* **Ownership** -- a foreign user's restart is 404 (H2).
* **Zero AI / no event** -- restart never calls the gateway and writes no
  SolveEvent (it is a deterministic user-state reset).

Runs against a REAL migrated database (alembic head, incl. 0048).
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
from app.models.enums import SolveErrorStage
from app.models.solve import SolveErrorItem, SolveEvent
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_solve_v211 import (
    _WIPED_TABLES,
    _app,
    _client,
    _FakeGateway,
    _seed_problem,
    _trial_user,
)
from tests.test_stage_p1_4_rag import _auth_context, _grant_licence, _make_space

_PREFIX = "kbsite_restart_v212"


class _RestartGateway(_FakeGateway):
    """v211 替身补「判分助教」分支（须先于「思路」匹配）。

    本文件订正式与参考严格符号等价（"1" vs "x=1" 的 x=1），确定性判定
    不应触发模型；此分支只作兜底，保证任何降级路径也回结构化 JSON。
    """

    async def stream(
        self,
        *,
        mode: Any,
        messages: Any,
        request_id: str | None = None,
        enable_thinking: bool | None = None,
    ) -> AsyncIterator[GatewayEvent]:
        system = messages[0]["content"] if messages else ""
        if "判分助教" in system:
            self.calls.append((mode, [dict(m) for m in messages]))
            payload = json.dumps(
                {"verdict": "correct", "reason": "与参考等价"}, ensure_ascii=False
            )
            for i in range(0, len(payload), 40):
                yield GatewayEvent(GatewayEventKind.DELTA, text=payload[i : i + 40])
            yield GatewayEvent(GatewayEventKind.DONE)
            return
        async for event in super().stream(
            mode=mode, messages=messages, request_id=request_id, enable_thinking=enable_thinking
        ):
            yield event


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


async def _seed_corrected_item(
    db: AsyncSession, *, slug: str, email: str
) -> tuple[Any, SolveErrorItem]:
    """One owned error item already at the CORRECTED terminal stage."""
    user = await _trial_user(db, email=email)
    await _grant_licence(db, user)
    space = await _make_space(db, slug=slug, name="书")
    # v3.1.3 起 AI 题严格按账号隔离，没有归属人的题对谁都不可见。
    problem = await _seed_problem(db, space=space, title="再做一遍题", created_by=user.id)
    item = SolveErrorItem(
        user_id=user.id,
        space_id=space.id,
        problem_id=problem.id,
        wrong_steps=[{"ordinal": 1, "latex": "x", "verdict": "incorrect"}],
        first_error_idx=0,
        standard_reason="把定义域条件写反了",
        stage=SolveErrorStage.CORRECTED,
        explanation="这道题的错因是把定义域条件写反了。",
        corrected_latex="x=1",
        hint_history=[
            {"level": 1, "hint_md": "一级"},
            {"level": 2, "hint_md": "二级"},
            {"level": 3, "hint_md": "三级"},
        ],
        explain_history=[
            {"level": 1, "explanation_md": "一层"},
            {"level": 2, "explanation_md": "二层"},
        ],
    )
    db.add(item)
    await db.commit()
    return user, item


@pytest.mark.asyncio
async def test_restart_resets_stage_and_histories(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user, item = await _seed_corrected_item(db, slug="rs-reset", email="rs-reset@example.com")
    gateway = _RestartGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        resp = await client.post(f"/api/v1/solve/error-items/{item.id}/restart")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["stage"] == "none"
    assert data["explanation_level"] == 0
    # V2.2.0：学生投影剥掉 verdict（V-F3），只留展示字段。
    assert data["steps"] == [{"ordinal": 1, "latex": "x"}]
    # V-F3：判定依据绝不出学生端。
    assert "first_error_idx" not in data
    assert "standard_reason" not in data
    # 落库核对：四个可刷字段全部清空，判定依据原样保留。
    await db.refresh(item)
    assert item.stage == SolveErrorStage.NONE
    assert item.explanation == ""
    assert item.corrected_latex == ""
    assert item.hint_history == []
    assert item.explain_history == []
    assert item.first_error_idx == 0
    assert item.standard_reason == "把定义域条件写反了"
    assert item.wrong_steps == [{"ordinal": 1, "latex": "x", "verdict": "incorrect"}]
    # 确定性重置：零 AI、零事件。
    assert gateway.calls == []
    events = (await db.execute(select(SolveEvent))).scalars().all()
    assert events == []


@pytest.mark.asyncio
async def test_restart_allows_full_redrill(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user, item = await _seed_corrected_item(db, slug="rs-drill", email="rs-drill@example.com")
    gateway = _RestartGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        r0 = await client.post(f"/api/v1/solve/error-items/{item.id}/restart")
        assert r0.status_code == 200, r0.text
        # 重新定位：NONE→LOCATED（重启前 CORRECTED 态下 step1 不会再推进）。
        r1 = await client.post(
            f"/api/v1/solve/error-items/{item.id}/step1", json={"first_error_idx": 0}
        )
        assert r1.status_code == 200, r1.text
        assert r1.json()["data"]["accepted"] is True
        await db.refresh(item)
        assert item.stage == SolveErrorStage.LOCATED
        # 推进到 explained 后重新订正：EXPLAINED→CORRECTED。
        await db.execute(
            SolveErrorItem.__table__.update()
            .where(SolveErrorItem.id == item.id)
            .values(stage=SolveErrorStage.EXPLAINED.value)
        )
        await db.commit()
        r3 = await client.post(
            f"/api/v1/solve/error-items/{item.id}/step3", json={"corrected_latex": "1"}
        )
        assert r3.status_code == 200, r3.text
        assert r3.json()["data"]["verdict"] == "correct"
        await db.refresh(item)
        assert item.stage == SolveErrorStage.CORRECTED
        assert item.corrected_latex == "1"


@pytest.mark.asyncio
async def test_restart_resets_hint_ladder_to_level_one(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user, item = await _seed_corrected_item(db, slug="rs-hint", email="rs-hint@example.com")
    gateway = _RestartGateway()
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        r0 = await client.post(f"/api/v1/solve/error-items/{item.id}/restart")
        assert r0.status_code == 200, r0.text
        # 历史清零 ⇒ 下一次提示从一级重新开始（而非回放旧三级缓存）。
        r1 = await client.post(f"/api/v1/solve/error-items/{item.id}/hint", json={})
        assert r1.status_code == 200, r1.text
        assert r1.json()["data"]["level"] == 1


@pytest.mark.asyncio
async def test_restart_foreign_item_is_404(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    _owner, item = await _seed_corrected_item(db, slug="rs-own", email="rs-own@example.com")
    intruder = await _trial_user(db, email="rs-int@example.com")
    await _grant_licence(db, intruder)
    await db.commit()
    gateway = _RestartGateway()
    app = _app(gateway, session_factory, _auth_context(intruder))
    async with _client(app) as client:
        resp = await client.post(f"/api/v1/solve/error-items/{item.id}/restart")
    assert resp.status_code == 404
    await db.refresh(item)
    assert item.stage == SolveErrorStage.CORRECTED, "他人不得重置我的错题进度"
