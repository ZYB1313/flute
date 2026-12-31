"""V2.0.0 supplementary: solve trial quota + auto-composed corrections.

What each case pins down:

* **Quota (lifetime, per mode)** -- a trial account gets 2 practice problems
  and 2 auto corrections; the 3rd of either answers 40313. Resuming an
  in-progress attempt never consumes a second slot. Soft-deleted rows still
  count (deleting data must not refund quota). Non-trial accounts unlimited.
* **Auto composition (V-D4)** -- zero model calls: a KEY step is mutated by
  a deterministic conceptual rule (never a low-level arithmetic slip); the
  item has attempt_id=None, source='auto', and step1 works on it.
* **V-F3** -- the generate/list projections never carry first_error_idx or
  standard_reason, but DO carry source.
* **Auto-publish heuristic** -- extraction publishes only records with a
  non-empty answer AND >=2 key steps; weaker records stay needs_review and
  re-extraction never overwrites an admin-visible decision.

Runs against a REAL migrated database (alembic head, incl. 0043).
"""

from __future__ import annotations

import asyncio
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
from app.api.v1 import solve as solve_api
from app.core.deps import get_db
from app.core.errors import ErrorCode
from app.models.enums import SolveProblemStatus, UserRole, UserStatus
from app.models.solve import SolveAttempt, SolveErrorItem, SolveProblem, SolveRefStep
from app.models.user import User
from app.services.solve.concept_perturb import perturb_step
from app.services.solve_service import SOLVE_TRIAL_LIMIT
from app.tasks.solve_tasks import extract_space_problems_async
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_stage_p1_4_rag import _auth_context, _grant_licence, _make_node, _make_space

_PREFIX = "kbsite_solve_quota"

_WIPED_TABLES = (
    "solve_events",
    "solve_steps",
    "solve_error_items",
    "solve_attempts",
    "solve_ref_steps",
    "solve_problems",
    "learning_entries",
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



@pytest.fixture(autouse=True)
async def _legacy_billing(session_factory: async_sessionmaker[AsyncSession]) -> None:
    """v4.6.0：本文件钉的是手动定价下的旧扣费路径（见 tests/_legacy_billing.py）."""
    from tests._legacy_billing import use_legacy_billing

    await use_legacy_billing(session_factory)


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


def _app(session_factory: async_sessionmaker[AsyncSession], auth: Any) -> FastAPI:
    from app.core.errors import register_exception_handlers

    application = FastAPI()
    register_exception_handlers(application)

    async def _override_user() -> Any:
        return auth

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    application.dependency_overrides[get_user_context] = _override_user
    application.dependency_overrides[get_db] = _override_db
    application.include_router(solve_api.router, prefix="/api/v1")
    return application


def _client(application: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=application), base_url="http://test")


async def _trial_user(db: AsyncSession, *, email: str) -> User:
    now = datetime.now(UTC)
    user = User(
        email=email,
        role=UserRole.USER,
        status=UserStatus.ACTIVE,
        trial_started_at=now,
        trial_end=now + timedelta(days=7),
    )
    db.add(user)
    await db.flush()
    # scope 依赖会读 user.entitlement：预加载，避免请求期懒加载触发同步 IO。
    await db.refresh(user, ["entitlement"])
    return user


async def _seed_concept_problem(
    db: AsyncSession, *, space: Any, ordinal: int, expr: str = "a \\leq b"
) -> SolveProblem:
    """One published problem whose KEY step admits a conceptual mutation."""
    node = await _make_node(
        db,
        space=space,
        path=f"练习/第{ordinal}章练习.md",
        title=f"第{ordinal}章练习",
        body="# 练习\n",
    )
    problem = SolveProblem(
        space_id=space.id,
        node_id=node.id,
        ordinal=1,
        title=f"概念大题{ordinal}",
        statement_md=f"判断 ${expr}$ 的关系。",
        answer_md=f"关键：由公式得 ${expr}$",
        status=SolveProblemStatus.PUBLISHED,
    )
    db.add(problem)
    await db.flush()
    db.add(
        SolveRefStep(
            problem_id=problem.id, ordinal=1, step_md=f"关键：由公式得 ${expr}$", kind="key"
        )
    )
    db.add(SolveRefStep(problem_id=problem.id, ordinal=2, step_md="整理结论", kind="routine"))
    await db.commit()
    return problem


# ---------------------------------------------------------------------------
# Concept perturbation rules (pure, zero DB)
# ---------------------------------------------------------------------------


def test_perturb_rules_are_conceptual_and_deterministic() -> None:
    cases = [
        ("关键：$a \\leq b$", "inequality_flip"),
        ("核心：$\\frac{a}{b}$", "fraction_swap"),
        ("注意：$x^{-2}$", "exponent_sign_flip"),
        ("要点：$\\sqrt{x}$", "sqrt_drop"),
        ("公式：$\\sin x$", "trig_swap"),
        ("定理：$x + 3 = 5 + 2$", "move_term_no_sign_flip"),
    ]
    for step_md, expected_rule in cases:
        first = perturb_step(step_md, kind="key")
        second = perturb_step(step_md, kind="key")
        assert first is not None, step_md
        assert first.rule == expected_rule, step_md
        assert first.wrong_latex != step_md
        assert second is not None and second.wrong_latex == first.wrong_latex
        assert first.reason  # conceptual explanation present


def test_perturb_refuses_routine_and_arithmetic_steps() -> None:
    # routine 步不参与命制；纯数值演算步属于低级计算错误，严禁。
    assert perturb_step("关键：$a \\leq b$", kind="routine") is None
    assert perturb_step("关键：$2 + 3 = 5$", kind="key") is None
    assert perturb_step("普通文字步骤", kind="key") is None


# ---------------------------------------------------------------------------
# Quota view + practice gate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_quota_view_trial_vs_activated(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    trial = await _trial_user(db, email="quota-trial@example.com")
    activated = await _trial_user(db, email="quota-paid@example.com")
    await _grant_licence(db, activated)
    await db.commit()
    async with _client(_app(session_factory, _auth_context(trial))) as client:
        body = (await client.get("/api/v1/solve/trial-quota")).json()["data"]
    assert body == {
        "trial": True,
        "limit": SOLVE_TRIAL_LIMIT,
        "practice_used": 0,
        "correction_used": 0,
        "pricing": {"practice": 170, "correction": 130, "ink": 45},
    }
    async with _client(_app(session_factory, _auth_context(activated))) as client:
        body = (await client.get("/api/v1/solve/trial-quota")).json()["data"]
    assert body["trial"] is False
    assert body["pricing"] == {"practice": 170, "correction": 130, "ink": 45}


@pytest.mark.asyncio
async def test_practice_third_problem_is_40313_and_resume_is_free(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="practice-cap@example.com")
    space = await _make_space(db, slug="practice-cap", name="书")
    problems = [
        await _seed_concept_problem(db, space=space, ordinal=i)
        for i in range(1, SOLVE_TRIAL_LIMIT + 2)
    ]
    await db.commit()
    app = _app(session_factory, _auth_context(user))
    async with _client(app) as client:
        for problem in problems[:SOLVE_TRIAL_LIMIT]:
            resp = await client.post(
                f"/api/v1/solve/spaces/{space.slug}/attempts",
                json={"problem_id": str(problem.id)},
            )
            assert resp.status_code == 200, resp.text
        third = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/attempts",
            json={"problem_id": str(problems[SOLVE_TRIAL_LIMIT].id)},
        )
        assert third.status_code == 403
        assert third.json()["code"] == ErrorCode.SOLVE_TRIAL_LIMIT
        # 续用既有作答不扣额：额度用尽后仍可回到第一题继续写。
        resumed = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/attempts",
            json={"problem_id": str(problems[0].id)},
        )
        assert resumed.status_code == 200
        assert resumed.json()["data"]["resumed"] is True
        quota = (await client.get("/api/v1/solve/trial-quota")).json()["data"]
        assert quota["practice_used"] == SOLVE_TRIAL_LIMIT


@pytest.mark.asyncio
async def test_activated_account_is_unlimited(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="practice-paid@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="practice-paid", name="书")
    problems = [await _seed_concept_problem(db, space=space, ordinal=i) for i in range(1, 8)]
    await db.commit()
    async with _client(_app(session_factory, _auth_context(user))) as client:
        for problem in problems:
            resp = await client.post(
                f"/api/v1/solve/spaces/{space.slug}/attempts",
                json={"problem_id": str(problem.id)},
            )
            assert resp.status_code == 200, resp.text


@pytest.mark.asyncio
async def test_soft_deleted_attempts_still_count(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="practice-softdel@example.com")
    space = await _make_space(db, slug="practice-softdel", name="书")
    problems = [
        await _seed_concept_problem(db, space=space, ordinal=i)
        for i in range(1, SOLVE_TRIAL_LIMIT + 2)
    ]
    await db.commit()
    async with _client(_app(session_factory, _auth_context(user))) as client:
        for problem in problems[:SOLVE_TRIAL_LIMIT]:
            await client.post(
                f"/api/v1/solve/spaces/{space.slug}/attempts",
                json={"problem_id": str(problem.id)},
            )
    # 软删全部作答：额度不退（防删数据刷额度）。
    result = await db.execute(select(SolveAttempt).where(SolveAttempt.user_id == user.id))
    rows = result.scalars().all()
    for row in rows:
        row.deleted_at = datetime.now(UTC)
    await db.commit()
    async with _client(_app(session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/attempts",
            json={"problem_id": str(problems[SOLVE_TRIAL_LIMIT].id)},
        )
        assert resp.status_code == 403
        assert resp.json()["code"] == ErrorCode.SOLVE_TRIAL_LIMIT


# ---------------------------------------------------------------------------
# Auto-composed corrections
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_generate_correction_shape_and_idempotency(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="corr-shape@example.com")
    space = await _make_space(db, slug="corr-shape", name="书")
    problem = await _seed_concept_problem(db, space=space, ordinal=1)
    await db.commit()
    async with _client(_app(session_factory, _auth_context(user))) as client:
        first = await client.post(f"/api/v1/solve/spaces/{space.slug}/corrections/generate")
        assert first.status_code == 200, first.text
        item = first.json()["data"]["item"]
        assert item["source"] == "auto"
        assert "first_error_idx" not in item
        assert "standard_reason" not in item
        # V2.2.0：学生投影不再携带 verdict（V-F3），判定只在服务端快照。
        assert all("verdict" not in s for s in item["steps"])
        # 幂等：同题再命制返回同一项，不重复扣额。
        second = await client.post(f"/api/v1/solve/spaces/{space.slug}/corrections/generate")
        assert second.status_code == 200
        assert second.json()["data"]["item"]["id"] == item["id"]
        quota = (await client.get("/api/v1/solve/trial-quota")).json()["data"]
        assert quota["correction_used"] == 1
        # 列表投影带 source，且三台阶 step1 对自动项可用。
        listed = (await client.get(f"/api/v1/solve/spaces/{space.slug}/error-items")).json()["data"]
        assert listed["items"][0]["source"] == "auto"
        step1 = await client.post(
            f"/api/v1/solve/error-items/{item['id']}/step1", json={"first_error_idx": 0}
        )
        assert step1.status_code == 200
        assert step1.json()["data"]["accepted"] is True
    row = await db.get(SolveErrorItem, uuid.UUID(item["id"]))
    assert row is not None and row.attempt_id is None
    assert row.first_error_idx == 0
    assert row.standard_reason  # 概念错因存服务端
    assert row.source.value == "auto"
    assert problem.id == row.problem_id


@pytest.mark.asyncio
async def test_correction_third_generate_is_40313(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="corr-cap@example.com")
    space = await _make_space(db, slug="corr-cap", name="书")
    for i in range(1, SOLVE_TRIAL_LIMIT + 2):
        await _seed_concept_problem(db, space=space, ordinal=i)
    await db.commit()
    async with _client(_app(session_factory, _auth_context(user))) as client:
        seen: set[str] = set()
        for _ in range(SOLVE_TRIAL_LIMIT):
            resp = await client.post(f"/api/v1/solve/spaces/{space.slug}/corrections/generate")
            assert resp.status_code == 200, resp.text
            seen.add(resp.json()["data"]["item"]["problem_id"])
        assert len(seen) == SOLVE_TRIAL_LIMIT  # 每题只命制一次
        third = await client.post(f"/api/v1/solve/spaces/{space.slug}/corrections/generate")
        assert third.status_code == 403
        assert third.json()["code"] == ErrorCode.SOLVE_TRIAL_LIMIT


@pytest.mark.asyncio
async def test_modes_are_independent_and_attempt_items_do_not_count(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="corr-independent@example.com")
    space = await _make_space(db, slug="corr-independent", name="书")
    for i in range(1, SOLVE_TRIAL_LIMIT + 2):
        await _seed_concept_problem(db, space=space, ordinal=i)
    await db.commit()
    async with _client(_app(session_factory, _auth_context(user))) as client:
        for _ in range(SOLVE_TRIAL_LIMIT):
            resp = await client.post(f"/api/v1/solve/spaces/{space.slug}/corrections/generate")
            assert resp.status_code == 200, resp.text
        # 改错额度用尽不影响陪写：仍可新开作答。
        problems = (await client.get(f"/api/v1/solve/spaces/{space.slug}/problems")).json()["data"]
        attempt = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/attempts",
            json={"problem_id": problems["problems"][0]["id"]},
        )
        assert attempt.status_code == 200
        quota = (await client.get("/api/v1/solve/trial-quota")).json()["data"]
        assert quota["practice_used"] == 1
        assert quota["correction_used"] == SOLVE_TRIAL_LIMIT


@pytest.mark.asyncio
async def test_generate_without_problems_is_404(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="corr-empty@example.com")
    space = await _make_space(db, slug="corr-empty", name="书")
    await db.commit()
    async with _client(_app(session_factory, _auth_context(user))) as client:
        resp = await client.post(f"/api/v1/solve/spaces/{space.slug}/corrections/generate")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Auto-publish heuristic in extraction
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_extraction_auto_publishes_only_strong_records(db: AsyncSession) -> None:
    space = await _make_space(db, slug="auto-publish", name="书")
    body = (
        "## 第 1 题 概念强题\n"
        "判断 $a \\leq b$。\n"
        "> [!answer]-\n"
        "1. 关键：由公式得 $a \\leq b$\n"
        "2. 核心：注意 $\\frac{a}{b}$ 的结构\n"
        "\n"
        "## 第 2 题 弱题\n"
        "直接计算。\n"
        "> [!answer]-\n"
        "1. 得结果 $2$\n"
    )
    await _make_node(db, space=space, path="练习/第一章练习.md", title="第一章练习", body=body)
    await db.commit()
    counters = await extract_space_problems_async(db, space_id=space.id)
    assert counters["created"] == 2
    rows = (
        (await db.execute(select(SolveProblem).where(SolveProblem.space_id == space.id)))
        .scalars()
        .all()
    )
    by_ordinal = {row.ordinal: row for row in rows}
    strong = by_ordinal[1]
    weak = by_ordinal[2]
    assert strong.status == SolveProblemStatus.PUBLISHED
    assert strong.meta.get("auto") is True
    assert weak.status == SolveProblemStatus.NEEDS_REVIEW
    # 重跑幂等：已发布行不被覆盖，弱题仍待审。
    again = await extract_space_problems_async(db, space_id=space.id)
    assert again["created"] == 0
    await db.refresh(strong)
    await db.refresh(weak)
    assert strong.status == SolveProblemStatus.PUBLISHED
    assert weak.status == SolveProblemStatus.NEEDS_REVIEW
