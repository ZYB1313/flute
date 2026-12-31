"""v4.6.0：「你写骨架，AI 补间隙」与新计费（每日免费、考试季通行证、按利润率自动定价）。

每条用例钉住的东西：

* **自动定价** -- 题价 = 成本 ÷ 每 Credit 收入 ÷ (1 − 目标利润率)；
  利润率默认 30%，后台可调并钳在 10%–80%；
  手动价低于成本拒绝出题（不亏本）。
* **每日免费** -- 每天前 N 道陪写题 0 Credits，流水记 ``solve_free_use``（delta 0）；用完照价扣；
  出题失败时免费次数一起回滚；试用账号的每日免费不受终身额度限制。
* **通行证** -- 买了之后每天上限内出题不扣费；试用账号不能买。
* **成本** -- 题目 meta 记下怎么付的与出题成本；题内调用记成 ``ai_cost`` 事件。
* **骨架合并** -- 没变的行保留判定；变了的行和它下面一行重批；学生不能把自己的行冒充 AI 行。
* **逐行校验** -- 符号确认等价的行不调模型；其余一次批完；错行带三级提示；考场标准随行返回。
* **补间隙 / 示范 / 方向**、**申诉退款（每题一次）**、**交卷写回关键步并结束作答**。
* **手写识别** -- 每道题前几次含在题价里，超出才扣。

Runs against a REAL migrated database (alembic head).
"""

from __future__ import annotations

import asyncio
import base64
import json
import uuid
from collections.abc import AsyncIterator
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
from app.api.v1 import ai as ai_api
from app.api.v1 import solve as solve_api
from app.api.v1 import solve_skeleton as skeleton_api
from app.core.deps import get_db
from app.models.credit import CreditTransaction
from app.models.enums import SolveAttemptStatus
from app.models.site_config import SiteConfig
from app.models.solve import SolveAttempt, SolveEvent, SolveProblem, SolveStep
from app.services import access_service, credit_service
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.ai_gateway.routing import RoutingMode
from app.services.config_service import set_config
from app.services.solve import billing, ink_billing, skeleton
from app.services.solve.ink import InkResult
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_solve_ai_v201 import _trial_user
from tests.test_stage_p1_4_rag import _auth_context, _grant_licence, _make_node, _make_space

_PREFIX = "kbsite_solve_v460"
_WIPED_TABLES = (
    "solve_events",
    "solve_steps",
    "solve_error_items",
    "solve_attempts",
    "solve_ref_steps",
    "solve_problems",
    "learning_entries",
    "ai_user_messages",
    "ai_daily_usage",
    "credit_transactions",
    "credit_accounts",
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
_CONFIG_KEYS = (
    "solve_pricing_mode",
    "solve_target_margin",
    "solve_daily_free",
    "solve_daily_free_global_cap",
    "solve_pass_daily_cap",
    "solve_pass_days",
    "solve_practice_price_credits",
    "solve_ink_included",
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
async def db(session_factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    from app.db.base import Base

    async with session_factory() as session:
        yield session
    async with session_factory() as cleanup:
        for name in _WIPED_TABLES:
            await cleanup.execute(delete(Base.metadata.tables[name]))
        await cleanup.execute(delete(SiteConfig).where(SiteConfig.key.in_(_CONFIG_KEYS)))
        await cleanup.commit()


@pytest.fixture(autouse=True)
def _bind_factory(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.db.session as db_session

    monkeypatch.setattr(db_session, "_session_factory", session_factory)

    async def _never(prev: str, cur: str) -> bool:
        return False

    # 本机测试容器里起 sympy 子进程会卡住（v4.5.0 交接）；符号判定另有专门用例。
    monkeypatch.setattr(skeleton, "symbolic_follows", _never)


def _problem_json(title: str) -> dict[str, Any]:
    return {
        "title": title,
        "statement_md": "求 $\\lim_{x\\to 0} \\frac{\\sin 3x}{x}$。",
        "steps": [
            {"ordinal": 1, "kind": "routine", "step_md": "整理"},
            {"ordinal": 2, "kind": "key", "step_md": "由洛必达得 $3\\cos 3x$"},
            {"ordinal": 3, "kind": "routine", "step_md": "极限为 $3$"},
        ],
        "solution_md": "用洛必达法则，极限为 3。",
        "alternative_hints": [],
    }


class _Gateway:
    """按系统提示词分支回放：出题、骨架批改、补间隙、示范、方向、申诉、整页批改。"""

    def __init__(self) -> None:
        self.calls: list[list[dict[str, str]]] = []
        self.fail_generation = False
        self.check: dict[str, Any] = {"lines": []}
        self.appeal: dict[str, Any] = {"verdict": "ok", "reason": "你是对的。"}
        self.page: dict[str, Any] = {
            "lines": [],
            "keys": [{"ordinal": 2, "verdict": "correct", "line": 2}],
            "first_error": None,
            "comment": "写得好。",
        }
        self.count = 0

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
        self.calls.append([dict(m) for m in messages])
        system = messages[0]["content"] if messages else ""
        if "命题助教" in system:
            if self.fail_generation:
                yield GatewayEvent(GatewayEventKind.DELTA, text="不是 JSON")
                yield GatewayEvent(GatewayEventKind.DONE)
                return
            self.count += 1
            payload: Any = _problem_json(f"第{self.count}题")
        elif "期末考试的批卷老师" in system:
            payload = self.check
        elif "省掉的过程" in system:
            payload = {"lines": ["\\frac{d}{dx}\\sin 3x = 3\\cos 3x", "\\frac{d}{dx}x = 1"]}
        elif "已经看过三级引导" in system:
            payload = {"latex": "3\\cos 3x", "why": "链式法则漏了系数 3。"}
        elif "点拨" in system:
            payload = {"text": "分子分母都趋于 0，你想到什么？"}
        elif "复核老师" in system:
            payload = self.appeal
        elif "整道题的解答写在了一页上" in system:
            payload = self.page
        else:
            payload = "好的。"
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        yield GatewayEvent(GatewayEventKind.DELTA, text=text)
        yield GatewayEvent(GatewayEventKind.DONE)


def _app(gateway: object, factory: async_sessionmaker[AsyncSession], auth: Any) -> FastAPI:
    from app.core.errors import register_exception_handlers

    application = FastAPI()
    register_exception_handlers(application)

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    application.dependency_overrides[get_user_context] = lambda: auth
    application.dependency_overrides[get_db] = _override_db
    application.dependency_overrides[ai_api.get_gateway] = lambda: gateway
    application.include_router(solve_api.router, prefix="/api/v1")
    application.include_router(skeleton_api.router, prefix="/api/v1")
    return application


def _client(application: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=application), base_url="http://test")


async def _licensed(db: AsyncSession, email: str) -> Any:
    user = await _trial_user(db, email=email)
    await _grant_licence(db, user)
    await credit_service.get_or_create_account(db, user_id=user.id)
    await db.commit()
    return user


async def _book(db: AsyncSession, slug: str) -> Any:
    space = await _make_space(db, slug=slug, name="高等数学")
    await _make_node(
        db,
        space=space,
        path="concepts/01-极限.md",
        title="极限",
        body="洛必达法则：0/0 型极限可对分子分母分别求导。\n\n重要极限 sin x / x → 1。",
    )
    await db.commit()
    return space


async def _configure(db: AsyncSession, **values: Any) -> None:
    for key, value in values.items():
        await set_config(db, f"solve_{key}", value)
    await db.commit()


async def _balance(factory: async_sessionmaker[AsyncSession], user: Any) -> int:
    async with factory() as session:
        return (await credit_service.credit_view(session, user_id=user.id)).balance


async def _reasons(factory: async_sessionmaker[AsyncSession], user: Any) -> list[tuple[str, int]]:
    async with factory() as session:
        rows = (
            await session.execute(
                select(CreditTransaction.reason, CreditTransaction.delta)
                .where(CreditTransaction.user_id == user.id)
                .order_by(CreditTransaction.created_at, CreditTransaction.id)
            )
        ).all()
    return [(r, int(d)) for r, d in rows if r.startswith("solve_")]


async def _start(client: AsyncClient, slug: str) -> tuple[str, str]:
    gen = await client.post(f"/api/v1/solve/spaces/{slug}/generate", json={"mode": "solve"})
    assert gen.status_code == 200, gen.text
    problem_id = gen.json()["data"]["problem_id"]
    att = await client.post(
        f"/api/v1/solve/spaces/{slug}/attempts", json={"problem_id": problem_id}
    )
    assert att.status_code == 200, att.text
    return problem_id, att.json()["data"]["attempt_id"]


# ---------------------------------------------------------------------------
# 定价
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_auto_price_hits_target_margin_and_is_adjustable(db: AsyncSession) -> None:
    pricing = await billing.generation_pricing(db, "practice")
    assert pricing.pricing_mode == "auto"
    assert pricing.target_margin == pytest.approx(0.30)
    assert pricing.price == pricing.break_even_credits
    assert pricing.below_cost is False
    assert 0.30 <= pricing.margin < 0.31, "自动价应刚好达到 30% 利润率"
    await _configure(db, target_margin=0.5)
    higher = await billing.generation_pricing(db, "practice")
    assert higher.price > pricing.price and higher.margin >= 0.5
    await _configure(db, target_margin=0.01)
    clamped = await billing.generation_pricing(db, "practice")
    assert clamped.target_margin == pytest.approx(0.10), "利润率最低钳到 10%，保证不亏本"


@pytest.mark.asyncio
async def test_manual_price_below_cost_refuses_to_generate(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _licensed(db, "manual@example.com")
    space = await _book(db, "manual-book")
    await _configure(db, pricing_mode="manual", practice_price_credits=1, daily_free=0)
    pricing = await billing.generation_pricing(db, "practice")
    assert pricing.price == 1 and pricing.below_cost is True
    gateway = _Gateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
        )
    assert resp.status_code == 503, resp.text
    assert await _reasons(session_factory, user) == []


# ---------------------------------------------------------------------------
# 每日免费
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_daily_free_then_paid(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _licensed(db, "free@example.com")
    space = await _book(db, "free-book")
    await _configure(db, daily_free=2)
    price = (await billing.generation_pricing(db, "practice")).price
    before = await _balance(session_factory, user)
    gateway = _Gateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        info = (await client.get("/api/v1/solve/billing")).json()["data"]
        assert info["free_left"] == 2 and info["prices"]["practice"] == price
        paid_by = []
        for _ in range(3):
            resp = await client.post(
                f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
            )
            assert resp.status_code == 200, resp.text
            data = resp.json()["data"]
            paid_by.append((data["paid_by"], data["credits_charged"]))
        info = (await client.get("/api/v1/solve/billing")).json()["data"]
    assert paid_by == [("free", 0), ("free", 0), ("paid", price)]
    assert info["free_left"] == 0
    assert await _balance(session_factory, user) == before - price
    assert await _reasons(session_factory, user) == [
        ("solve_free_use", 0),
        ("solve_free_use", 0),
        ("solve_practice_spend", -price),
    ]
    async with session_factory() as check:
        metas = [
            row.meta
            for row in (await check.execute(select(SolveProblem).order_by(SolveProblem.created_at)))
            .scalars()
            .all()
        ]
    assert [m["billing"]["kind"] for m in metas] == ["free", "free", "paid"]
    assert all(m["cost"]["calls"] >= 1 and m["cost"]["cost_cny"] > 0 for m in metas)


@pytest.mark.asyncio
async def test_failed_generation_gives_the_free_slot_back(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _licensed(db, "free-fail@example.com")
    space = await _book(db, "free-fail-book")
    await _configure(db, daily_free=1)
    gateway = _Gateway()
    gateway.fail_generation = True
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
        )
        assert resp.status_code == 503
        info = (await client.get("/api/v1/solve/billing")).json()["data"]
    assert info["free_left"] == 1
    assert await _reasons(session_factory, user) == []


@pytest.mark.asyncio
async def test_trial_daily_free_is_not_capped_by_lifetime_quota(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _trial_user(db, email="trial-free@example.com")
    await db.commit()
    space = await _book(db, "trial-free-book")
    await _configure(db, daily_free=3)
    gateway = _Gateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        for _ in range(3):
            resp = await client.post(
                f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
            )
            assert resp.status_code == 200, resp.text
            assert resp.json()["data"]["paid_by"] == "free"
        # 每日免费用完后回到试用终身额度：已经用过 3 道（≥2），第 4 道 40313。
        fourth = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
        )
        assert fourth.status_code == 403
        assert fourth.json()["code"] == 40313
        refused = await client.post("/api/v1/solve/pass")
        assert refused.status_code == 400, "试用账号不能买通行证"


# ---------------------------------------------------------------------------
# 通行证
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pass_covers_daily_cap_then_pays(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _licensed(db, "pass@example.com")
    space = await _book(db, "pass-book")
    await _configure(db, daily_free=0, pass_daily_cap=1, pass_days=7)
    offer = await billing.pass_offer(db)
    assert offer.price > 0 and offer.margin >= 0.30
    await credit_service.grant(
        db, user_id=user.id, amount=offer.price + 5000, reason="admin_grant", ref_key="topup"
    )
    await db.commit()
    gateway = _Gateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        bought = await client.post("/api/v1/solve/pass")
        assert bought.status_code == 200, bought.text
        info = bought.json()["data"]["billing"]
        assert info["pass"]["daily_cap"] == 1 and info["pass"]["left_today"] == 1
        first = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
        )
        second = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/generate", json={"mode": "solve"}
        )
    assert first.json()["data"]["paid_by"] == "pass"
    assert first.json()["data"]["credits_charged"] == 0
    assert second.json()["data"]["paid_by"] == "paid"
    reasons = [r for r, _d in await _reasons(session_factory, user)]
    assert reasons == ["solve_pass_spend", "solve_pass_use", "solve_practice_spend"]


# ---------------------------------------------------------------------------
# 骨架：合并
# ---------------------------------------------------------------------------


def test_merge_marks_changed_line_and_the_one_below() -> None:
    state = skeleton.SkeletonState(lines=[])
    assert skeleton.merge_lines(state, ["a", "b", "c"]) == [0, 1, 2]
    for line in state.lines:
        line["verdict"] = "ok"
    state.lines[1]["verdict"] = "wrong"
    assert skeleton.merge_lines(state, ["a", "b2", "c"]) == [1, 2]
    assert state.lines[0]["verdict"] == "ok", "没变的行保留判定"
    assert state.lines[1]["was_wrong"] is True, "改过的错行记得自己错过"
    assert state.lines[1]["edited_from_wrong"] is True


def test_student_cannot_fake_an_ai_line() -> None:
    state = skeleton.SkeletonState(lines=[])
    skeleton.merge_lines(state, ["a", "c"])
    state.lines.insert(1, {**state.lines[0], "latex": "b", "ai": True, "verdict": "ok", "by": "ai"})
    dirty = skeleton.merge_lines(state, ["a", "b", "c"])
    assert state.lines[1]["ai"] is True and 1 not in dirty
    dirty = skeleton.merge_lines(state, ["a", "b", "c", "zzz"])
    assert state.lines[3]["ai"] is False and 3 in dirty


# ---------------------------------------------------------------------------
# 骨架：逐行校验、补间隙、申诉、交卷
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_skeleton_check_assist_appeal_and_finish(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _second_follows(prev: str, cur: str) -> bool:
        return cur == "= 3"

    monkeypatch.setattr(skeleton, "symbolic_follows", _second_follows)
    user = await _licensed(db, "skeleton@example.com")
    space = await _book(db, "skeleton-book")
    await _configure(db, daily_free=0)
    price = (await billing.generation_pricing(db, "practice")).price
    gateway = _Gateway()
    gateway.check = {
        "lines": [
            {"n": 1, "verdict": "ok", "skipped": False, "exam_required": False},
            {
                "n": 2,
                "verdict": "wrong",
                "hints": ["问题在求导这部分", "公式用错条件", "代 x=0 进去两边对不上"],
            },
        ]
    }
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, attempt_id = await _start(client, space.slug)
        base = f"/api/v1/solve/attempts/{attempt_id}/skeleton"
        empty = (await client.get(base)).json()["data"]
        assert empty["lines"] == [] and empty["checks_left"] == skeleton.MAX_MODEL_CHECKS
        calls_before = len(gateway.calls)
        put = await client.put(
            base, json={"lines": ["\\lim \\frac{\\sin 3x}{x}", "\\lim \\cos 3x", "= 3"]}
        )
        assert put.status_code == 200, put.text
        state = put.json()["data"]
        assert len(gateway.calls) == calls_before + 1, "两行一次批完，符号确认的那行不调模型"
        assert [line["verdict"] for line in state["lines"]] == ["ok", "wrong", "ok"]
        assert state["lines"][2]["by"] == "symbolic"
        assert state["lines"][1]["hints"][0] == "问题在求导这部分"
        assert "第 1 行、第 2 行" in gateway.calls[-1][-1]["content"]

        # 没变就不重批。
        again = await client.put(
            base, json={"lines": ["\\lim \\frac{\\sin 3x}{x}", "\\lim \\cos 3x", "= 3"]}
        )
        assert again.json()["data"]["checked"] == [] and len(gateway.calls) == calls_before + 1

        fix = await client.post(base + "/assist", json={"action": "fix", "index": 1})
        assert fix.status_code == 200, fix.text
        assert fix.json()["data"]["latex"] == "3\\cos 3x"
        not_wrong = await client.post(base + "/assist", json={"action": "fix", "index": 0})
        assert not_wrong.status_code == 400
        direction = await client.post(base + "/assist", json={"action": "direction"})
        assert "趋于 0" in direction.json()["data"]["text"]

        appeal = await client.post(
            base + "/appeal", json={"index": 1, "reason": "我用了等价无穷小"}
        )
        assert appeal.status_code == 200, appeal.text
        body = appeal.json()["data"]
        assert body["overturned"] is True and body["refunded"] == price
        assert body["state"]["lines"][1]["verdict"] == "ok"
        assert body["state"]["refunded"] is True
        assert body["state"]["lines"][1]["was_wrong"] is False, "改判的行本来就对，不算自己改对"

        expand = await client.post(base + "/assist", json={"action": "expand", "index": 1})
        assert expand.status_code == 200, expand.text
        lines = expand.json()["data"]["state"]["lines"]
        assert expand.json()["data"]["inserted"] == 2
        assert [line["ai"] for line in lines] == [False, True, True, False, False]

        finish = await client.post(base + "/finish", json={})
        assert finish.status_code == 200, finish.text
        summary = finish.json()["data"]["summary"]
    assert summary["own_lines"] == 3 and summary["ai_lines"] == 2
    assert summary["self_fixed"] == 0
    assert summary["graded"] is True
    assert summary["keys"][0]["ordinal"] == 2 and summary["keys"][0]["verdict"] == "correct"
    reasons = await _reasons(session_factory, user)
    assert ("solve_appeal_refund", price) in reasons
    async with session_factory() as check:
        attempt = await check.get(SolveAttempt, uuid.UUID(attempt_id))
        assert attempt is not None and attempt.status == SolveAttemptStatus.COMPLETED
        step = await check.scalar(select(SolveStep).where(SolveStep.attempt_id == attempt.id))
        assert step is not None and step.ordinal == 2
        costs = (
            (
                await check.execute(
                    select(SolveEvent.payload).where(
                        SolveEvent.attempt_id == attempt.id, SolveEvent.kind == "ai_cost"
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(costs) >= 5, "批改、示范、方向、申诉、补间隙、交卷各记一笔题内成本"
    assert all(c["cost_cny"] > 0 for c in costs)
    data = await billing.economics(db)
    assert data["last_30_days"]["paid_problems"] == 1
    assert data["last_30_days"]["cost_cny"] > 0
    assert data["practice"]["target_margin"] == pytest.approx(0.30)


@pytest.mark.asyncio
async def test_model_failure_marks_lines_unsure_not_wrong(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _licensed(db, "unsure@example.com")
    space = await _book(db, "unsure-book")
    gateway = _Gateway()
    gateway.check = {"lines": []}
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, attempt_id = await _start(client, space.slug)
        put = await client.put(
            f"/api/v1/solve/attempts/{attempt_id}/skeleton", json={"lines": ["写不清的一行"]}
        )
    assert put.json()["data"]["lines"][0]["verdict"] == "unsure"


# ---------------------------------------------------------------------------
# 手写识别含在题价里
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ink_included_per_problem_then_charged(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _recognize(*_: Any) -> InkResult:
        return InkResult(latex="x^2", confidence=0.9, doubtful=False)

    async def _yes(*_: Any, **__: Any) -> bool:
        return True

    async def _no_rate(*_: Any, **__: Any) -> None:
        return None

    async def _on(*_: Any) -> dict[str, bool]:
        return {"switched_on": True, "has_credentials": True}

    monkeypatch.setattr(solve_api, "recognize_ink", _recognize)
    monkeypatch.setattr(solve_api, "check_rate", _no_rate)
    monkeypatch.setattr(solve_api, "ink_status", _on)
    monkeypatch.setattr(access_service, "bump_daily_count", _yes)
    monkeypatch.setattr(ink_billing, "_enabled", _yes)
    user = await _licensed(db, "ink@example.com")
    space = await _book(db, "ink-book")
    await _configure(db, ink_included=2)
    from tests.test_solve_ink_v350 import _png

    image = base64.b64encode(_png()).decode()
    gateway = _Gateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        _pid, attempt_id = await _start(client, space.slug)
        charged = []
        for _ in range(3):
            resp = await client.post(
                "/api/v1/solve/ink", json={"image": image, "attempt_id": attempt_id}
            )
            assert resp.status_code == 200, resp.text
            charged.append(resp.json()["data"]["charged"])
        loose = await client.post("/api/v1/solve/ink", json={"image": image})
    extra = await billing.ink_extra_price(db)
    assert charged == [0, 0, extra]
    assert loose.json()["data"]["charged"] == extra, "不带题目的识别照旧按次收"
