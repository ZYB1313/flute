"""V2.3.0 Micro PBL: content contract, three-act loop, money, operator console.

跑在真迁移库上：部分唯一索引、CHECK 约束、JSONB 默认值都只有迁移建得出来。
「首批内容能不能走通」由 :func:`answer_of` 用内容自己的参考答案逐步作答验证，
内容写错（数值、选项、公式超出可判定范围）会在这里先红，而不是在学生面前。
"""

from __future__ import annotations

import asyncio
import copy
import json
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api.deps import get_admin_context, get_user_context
from app.api.v1 import ai as ai_api
from app.api.v1 import pbl as pbl_api
from app.api.v1.admin import pbl as admin_api
from app.core.deps import get_db
from app.models.credit import CreditTransaction
from app.models.enums import UserRole
from app.models.pbl import PblEvent, PblMastery, PblMicro, PblSession
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.ai_gateway.routing import NoChannelAvailable, RoutingMode
from app.services.pbl import admin_ops, judge
from app.services.pbl.projection import public_id
from app.services.pbl.schema import parse_number, split_products, validate_micro
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_stage_p1_4_rag import (
    _auth_context,
    _grant_licence,
    _make_node,
    _make_space,
    _make_user,
    _sse_events,
)

PACK = admin_ops.starter_pack()
BY_CODE = {m["code"]: m for m in PACK["micros"]}


@pytest.fixture(scope="module")
def migrated_url() -> Iterator[str]:
    """One migrated scratch database for the module."""
    admin, name, url = build_migrated_url("kbsite_pbl230")
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def factory(migrated_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Session factory over an emptied content/user state."""
    engine = create_async_engine(migrated_url, poolclass=NullPool)
    maker = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as session:
        await session.execute(
            text(
                "TRUNCATE content_sources, pbl_micros, pbl_micro_knowledge, pbl_paths, "
                "pbl_sessions, pbl_events, pbl_mastery, pbl_l4_unlocks, pbl_path_reviews, "
                "pbl_takedowns, users, spaces CASCADE"
            )
        )
        await session.execute(
            text("DELETE FROM site_config WHERE key LIKE 'pbl%'")
        )
        await session.commit()
    try:
        yield maker
    finally:
        await engine.dispose()


class Gateway:
    """Scripted gateway: each call pops one reply; ``None`` means upstream error."""

    def __init__(self, *replies: str | None, available: bool = True) -> None:
        self.replies = list(replies)
        self.available = available
        self.calls: list[list[dict[str, str]]] = []

    async def ensure_available(self, mode: RoutingMode) -> None:
        """Mirror the pre-stream check."""
        if not self.available:
            raise NoChannelAvailable

    async def stream(self, *, messages: Any, **_: Any) -> AsyncIterator[GatewayEvent]:
        """Play one reply."""
        if not self.available:
            raise NoChannelAvailable
        self.calls.append(list(messages))
        reply = self.replies.pop(0) if self.replies else None
        if reply is None:
            yield GatewayEvent(kind=GatewayEventKind.ERROR, text="upstream")
            return
        yield GatewayEvent(kind=GatewayEventKind.DELTA, text=reply)
        yield GatewayEvent(kind=GatewayEventKind.DONE)


def client_for(
    factory: async_sessionmaker[AsyncSession], user: Any, gateway: Any = None
) -> AsyncClient:
    """An ASGI client acting as ``user`` on both surfaces."""
    from app.core.errors import register_exception_handlers

    app = FastAPI()
    register_exception_handlers(app)
    auth = _auth_context(user)

    async def _db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_user_context] = lambda: auth
    app.dependency_overrides[get_admin_context] = lambda: auth
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[ai_api.get_gateway] = lambda: gateway or Gateway(available=False)
    app.include_router(pbl_api.router, prefix="/api/v1")
    app.include_router(admin_api.router, prefix="/api/v1/admin")
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def new_user(factory: async_sessionmaker[AsyncSession], *, admin: bool = False) -> Any:
    """A persisted, licensed account."""
    async with factory() as session:
        user = await _make_user(session, email=f"u-{uuid.uuid4().hex[:10]}@example.com")
        if admin:
            user.role = UserRole.ADMIN
        await _grant_licence(session, user)
        await session.commit()
        await session.refresh(user, ["entitlement"])
        # 与真实鉴权一致：激活码随 licence 一起预加载（auth._ENTITLEMENT_LOAD）。
        await session.refresh(user.entitlement, ["code"])
        return user


async def install(client: AsyncClient) -> None:
    """Load the starter pack and publish all of it through the real endpoints."""
    report = (await client.post("/api/v1/admin/pbl/starter-pack")).json()["data"]
    assert report["summary"]["invalid"] == 0, report
    for source in (await client.get("/api/v1/admin/pbl/sources")).json()["data"]["items"]:
        done = await client.post(
            f"/api/v1/admin/pbl/sources/{source['id']}/review", json={"action": "approve"}
        )
        assert done.status_code == 200, done.text
    rows = (await client.get("/api/v1/admin/pbl/micros?size=100")).json()["data"]["items"]
    result = await client.post(
        "/api/v1/admin/pbl/micros/review",
        json={"ids": [r["id"] for r in rows], "action": "publish"},
    )
    assert result.json()["data"]["blocked"] == 0, result.text


@pytest.fixture
async def ready(factory: async_sessionmaker[AsyncSession]) -> Any:
    """Published library plus one learner."""
    admin = await new_user(factory, admin=True)
    async with client_for(factory, admin) as console:
        await install(console)
    return await new_user(factory)


def answer_of(code: str, step: dict[str, Any]) -> Any:
    """The authored correct answer, in the shape the browser would send."""
    kind = step["kind"]
    if kind == "choice":
        return [public_id(code, step["id"], o["id"]) for o in step["options"] if o["correct"]]
    if kind == "numeric":
        return {f["id"]: str(f["answer"]) for f in step["fields"]}
    if kind == "formula":
        return step["answer"]
    if kind == "table":
        return {
            f"{r}-{c}": str(cell["answer"])
            for r, row in enumerate(step["rows"])
            for c, cell in enumerate(row["cells"])
            if "answer" in cell
        }
    if kind == "plot":
        return {h["id"]: h["answer"] for h in step["handles"]}
    return step["sample"]


def normal(code: str) -> dict[str, Any]:
    """Normalised content of one starter micro."""
    draft, report = validate_micro(BY_CODE[code])
    assert draft is not None and report.ok, report.errors
    return draft.content


async def open_run(client: AsyncClient, code: str) -> dict[str, Any]:
    """Start a run and pass act one."""
    run = (await client.post(f"/api/v1/pbl/micros/{code}/sessions", json={})).json()["data"]
    names = [k["name"] for k in run["micro"]["knowledge"]]
    reply = await client.post(
        f"/api/v1/pbl/sessions/{run['id']}/prediction",
        json={"text": "我猜会变少", "ratings": {names[0]: "new"}},
    )
    assert reply.status_code == 200, reply.text
    return dict(reply.json()["data"])


async def pass_thread(client: AsyncClient, run_id: str, code: str) -> dict[str, Any]:
    """Lay out the authored order and pass act two."""
    thread = normal(code)["thread"]
    body = {
        "placed": [public_id(code, "thread", b["id"]) for b in thread["blocks"]],
        "excluded": [public_id(code, "thread", d["id"]) for d in thread["decoys"]],
    }
    reply = await client.post(f"/api/v1/pbl/sessions/{run_id}/thread/check", json=body)
    data = reply.json()["data"]
    assert data["passed"], data
    return dict(data["session"])


async def solve_steps(client: AsyncClient, run_id: str, code: str, *, skip: int = 0) -> None:
    """Answer every remaining step with the authored answer."""
    for step in normal(code)["steps"][skip:]:
        reply = await client.post(
            f"/api/v1/pbl/sessions/{run_id}/steps/{step['id']}/check",
            json={"answer": answer_of(code, step)},
        )
        data = reply.json()["data"]
        assert data["passed"] and data["verdict"] == "correct", (code, step["id"], data)


async def finish(client: AsyncClient, code: str) -> dict[str, Any]:
    """Walk one micro from start to delivery with the authored answers."""
    run = await open_run(client, code)
    await pass_thread(client, run["id"], code)
    await solve_steps(client, run["id"], code)
    reply = await client.post(
        f"/api/v1/pbl/sessions/{run['id']}/deliver",
        json={"text": normal(code)["delivery"]["sample"]},
    )
    data = reply.json()["data"]
    assert data["completed"], (code, data)
    return dict(data)


# ---------------------------------------------------------------------------
# 内容契约
# ---------------------------------------------------------------------------


def test_starter_pack_is_valid_and_covers_the_step_kinds() -> None:
    """Every built-in micro validates clean and exercises the platform."""
    kinds: set[str] = set()
    for raw in PACK["micros"]:
        draft, report = validate_micro(raw)
        assert draft is not None and report.ok, (raw["code"], report.errors)
        assert not report.warnings, (raw["code"], report.warnings)
        assert draft.demo_md and draft.source_ref
        assert all(len(s["hints"]) == 4 for s in draft.content["steps"])
        kinds |= {s["kind"] for s in draft.content["steps"]}
    assert kinds >= {"choice", "numeric", "formula", "table", "plot"}
    codes = set(BY_CODE)
    assert all(set(p["items"]) <= codes for p in PACK["paths"])


@pytest.mark.parametrize("code", sorted(BY_CODE))
def test_traps_fire_only_for_wrong_answers(code: str) -> None:
    """A trap value inside the accepted range would call a right answer wrong."""
    for step in normal(code)["steps"]:
        if step["kind"] != "numeric":
            continue
        right = {f["id"]: str(f["answer"]) for f in step["fields"]}
        for field in step["fields"]:
            for trap in field["traps"]:
                result = judge.check_step(step, {**right, field["id"]: str(trap["value"])})
                assert result["verdict"] == judge.INCORRECT, (step["id"], trap)
                assert result["ask"].endswith(trap["ask"]), (step["id"], trap, result)


def test_hints_never_quote_the_correct_option() -> None:
    """Hints nudge; the correct option text must not appear verbatim."""
    for code in BY_CODE:
        for step in normal(code)["steps"]:
            for option in step.get("options", []):
                if option["correct"]:
                    assert all(option["text"] not in h for h in step["hints"]), (code, step["id"])


def test_validator_names_every_problem_at_once() -> None:
    """Operators fix a pack from one report, not from a chain of exceptions."""
    raw = copy.deepcopy(BY_CODE["price-elasticity"])
    raw["minutes"] = 45
    raw["dimension"] = "nope"
    raw["hook"] = "考前冲刺必做"
    raw["thread"]["blocks"][1]["requires"] = ["predict"]
    raw["steps"][0]["options"] = [{"text": "只有一个"}]
    raw["steps"][3]["fields"][0]["traps"] = [{"value": 212.5, "ask": "？"}]
    _draft, report = validate_micro(raw)
    joined = "\n".join(report.errors)
    for needle in ("minutes", "dimension", "冲刺", "环", "options", "容差里"):
        assert needle in joined, report.errors


def test_numbers_and_products_are_read_the_way_students_type() -> None:
    """Full-width digits, percent, fractions, and ``kt`` as a product."""
    assert parse_number("２５％") == 0.25
    assert parse_number("1/4") == 0.25
    assert parse_number("−1.2×10^3") == -1200
    assert parse_number("abc") is None
    assert split_products("180-160e^{-kt}") == "180-160e^{-k t}"
    assert split_products("\\tan(\\theta)+\\sin(ab)") == "\\tan(\\theta)+\\sin(a b)"


# ---------------------------------------------------------------------------
# 三幕闭环
# ---------------------------------------------------------------------------


async def test_every_starter_micro_can_be_completed_without_any_model(
    factory: Any, ready: Any
) -> None:
    """The whole library works with the AI down."""
    async with client_for(factory, ready) as client:
        for code in BY_CODE:
            done = await finish(client, code)
            assert done["grade"] == "green", (code, done)
            assert done["session"]["summary"]["knowledge"][0]["after"] == "green"
        paths = (await client.get("/api/v1/pbl/paths")).json()["data"]["items"]
        assert len(paths) == 4 and all(p["completed"] for p in paths)


async def test_student_payload_never_leaks_answers(factory: Any, ready: Any) -> None:
    """Act two and three responses hide decoys, dependencies and later steps."""
    code = "best-markup"
    async with client_for(factory, ready) as client:
        detail = (await client.get(f"/api/v1/pbl/micros/{code}")).text
        run = await open_run(client, code)
        stage2 = json.dumps(run, ensure_ascii=False)
        stage3 = await pass_thread(client, run["id"], code)
    for blob in (detail, stage2):
        for word in ("requires", "decoy", "maxq", "correct", "feedback", "traps", "sample"):
            assert word not in blob, word
    assert run["steps"] == []
    text3 = json.dumps(stage3["steps"], ensure_ascii=False)
    assert "(p-20)(300-5p)" not in text3 and "tol" not in text3
    assert [s["locked"] for s in stage3["steps"]] == [False, True, True, True]
    assert all("prompt_md" not in s for s in stage3["steps"][1:])
    assert stage3["thread"]["whys"], "通过之后才解释干扰卡片"


async def test_steps_unlock_in_order_and_defer_needs_three_tries(factory: Any, ready: Any) -> None:
    """No skipping ahead, and no dead end either."""
    code = "price-elasticity"
    steps = normal(code)["steps"]
    async with client_for(factory, ready) as client:
        run = await open_run(client, code)
        base = f"/api/v1/pbl/sessions/{run['id']}"
        early = await client.post(f"{base}/steps/s1/check", json={"answer": []})
        assert early.status_code == 409
        await pass_thread(client, run["id"], code)
        ahead = await client.post(f"{base}/steps/s2/check", json={"answer": {}})
        assert ahead.status_code == 409
        wrong = [public_id(code, "s1", steps[0]["options"][0]["id"])]
        assert (await client.post(f"{base}/steps/s1/defer")).status_code == 400
        for n in range(3):
            reply = await client.post(f"{base}/steps/s1/check", json={"answer": wrong})
            data = reply.json()["data"]
            assert not data["passed"] and data["wrong"] == wrong and data["ask"]
            assert data["can_defer"] is (n == 2)
        assert (await client.post(f"{base}/steps/s1/defer")).status_code == 200
        await solve_steps(client, run["id"], code, skip=1)
        sample = normal(code)["delivery"]["sample"]
        done = (await client.post(f"{base}/deliver", json={"text": sample})).json()["data"]
        assert done["grade"] == "red"
        reviews = (await client.get("/api/v1/pbl/reviews")).json()["data"]
        assert [r["step"]["id"] for r in reviews["retries"]] == ["s1"]
        again = await client.post(f"{base}/retries/s1", json={"answer": answer_of(code, steps[0])})
        assert again.json()["data"]["passed"]
        assert not (await client.get("/api/v1/pbl/reviews")).json()["data"]["retries"]


async def test_help_ladder_ends_by_placing_one_card_at_a_time(factory: Any, ready: Any) -> None:
    """Act two help always converges: repeated help alone completes the thread."""
    code = "newsvendor-restock"
    thread = normal(code)["thread"]
    async with client_for(factory, ready) as client:
        run = await open_run(client, code)
        base = f"/api/v1/pbl/sessions/{run['id']}"
        levels = []
        state: dict[str, Any] = {"placed": []}
        for _ in range(12):
            data = (await client.post(f"{base}/help")).json()["data"]
            levels.append(data["level"])
            state = data["thread"]
            if len(state["placed"]) == len(thread["blocks"]):
                break
        assert levels[:4] == [0, 1, 2, 3]
        aside = [public_id(code, "thread", d["id"]) for d in thread["decoys"]]
        done = await client.post(
            f"{base}/thread/check", json={"placed": state["placed"], "excluded": aside}
        )
        assert done.json()["data"]["passed"], done.text


async def test_refresh_restart_and_double_start(factory: Any, ready: Any) -> None:
    """Progress survives reloads; redo is free and archives the old run."""
    url = "/api/v1/pbl/micros/risk-flag/sessions"
    async with client_for(factory, ready) as client:
        first, second = await asyncio.gather(client.post(url, json={}), client.post(url, json={}))
        assert first.json()["data"]["id"] == second.json()["data"]["id"]
        run = await open_run(client, "risk-flag")
        again = (await client.post(url, json={})).json()["data"]
        assert again["id"] == run["id"] and again["act"] == 2
        fresh = (await client.post(url, json={"restart": True})).json()["data"]
        assert fresh["id"] != run["id"] and fresh["act"] == 1
    async with factory() as session:
        rows = (await session.execute(select(PblSession.status))).scalars().all()
        assert sorted(r.value for r in rows) == ["abandoned", "active"]


async def test_another_user_cannot_see_or_touch_a_run(factory: Any, ready: Any) -> None:
    """Foreign session ids look exactly like missing ones."""
    async with client_for(factory, ready) as client:
        run = await open_run(client, "risk-flag")
    other = await new_user(factory)
    async with client_for(factory, other) as client:
        base = f"/api/v1/pbl/sessions/{run['id']}"
        for reply in (
            await client.get(base),
            await client.post(f"{base}/help"),
            await client.post(f"{base}/demo"),
            await client.put(f"{base}/thread", json={"placed": [], "excluded": []}),
        ):
            assert reply.status_code == 404


async def test_vague_delivery_is_questioned_then_let_through(factory: Any, ready: Any) -> None:
    """Three vague tries still finish the run, at yellow."""
    code = "inspect-or-not"
    async with client_for(factory, ready) as client:
        run = await open_run(client, code)
        base = f"/api/v1/pbl/sessions/{run['id']}"
        early = await client.post(f"{base}/deliver", json={"text": "随便"})
        assert early.status_code == 409
        await pass_thread(client, run["id"], code)
        await solve_steps(client, run["id"], code)
        data: dict[str, Any] = {}
        for n in range(3):
            reply = await client.post(f"{base}/deliver", json={"text": "我觉得挺好的"})
            data = reply.json()["data"]
            assert data["tier"] == "vague" and data["ask"]
            assert data["completed"] is (n == 2)
        assert data["grade"] == "yellow"


async def test_model_judges_words_but_not_numbers(factory: Any, ready: Any) -> None:
    """Deterministic steps never call the model; the closing sentence does, once."""
    code = "inspect-or-not"
    gateway = Gateway('{"tier":"excellent","ask":""}')
    async with client_for(factory, ready, gateway) as client:
        run = await open_run(client, code)
        await pass_thread(client, run["id"], code)
        await solve_steps(client, run["id"], code)
        assert gateway.calls == [], "确定性题型不该调用模型"
        reply = await client.post(
            f"/api/v1/pbl/sessions/{run['id']}/deliver",
            json={"text": "平均成本低的就选，分界看次品率"},
        )
        data = reply.json()["data"]
    assert data["completed"] and data["tier"] == "excellent"
    assert len(gateway.calls) == 1


# ---------------------------------------------------------------------------
# 教练
# ---------------------------------------------------------------------------


async def test_coach_streams_records_and_never_sees_answers(
    factory: Any, ready: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The prompt carries hints, not answers; the turn is stored."""
    monkeypatch.setattr("app.db.session.get_session_factory", lambda: factory)
    code = "best-markup"
    gateway = Gateway("先说说每个包赚多少？")
    async with client_for(factory, ready, gateway) as client:
        run = await open_run(client, code)
        await pass_thread(client, run["id"], code)
        reply = await client.post(
            f"/api/v1/pbl/sessions/{run['id']}/coach", json={"question": "我不会写利润"}
        )
        events = _sse_events(reply.text)
        assert [e["type"] for e in events] == ["delta", "done"]
        again = (await client.get(f"/api/v1/pbl/sessions/{run['id']}")).json()["data"]
    prompt = "\n".join(m["content"] for m in gateway.calls[0])
    assert "(p-20)(300-5p)" not in prompt and "守则" in prompt
    assert again["coach_log"][0]["a"] == "先说说每个包赚多少？"


async def test_coach_offline_is_honest_and_free(factory: Any, ready: Any) -> None:
    """No channel: fixed text, no counters moved."""
    async with client_for(factory, ready, Gateway(available=False)) as client:
        run = await open_run(client, "best-markup")
        reply = await client.post(
            f"/api/v1/pbl/sessions/{run['id']}/coach", json={"question": "在吗"}
        )
        assert "提示" in reply.text
    async with factory() as session:
        assert await session.scalar(select(PblSession.coach_count)) == 0


# ---------------------------------------------------------------------------
# 收费
# ---------------------------------------------------------------------------


async def _three_helps(client: AsyncClient, code: str) -> str:
    run = await open_run(client, code)
    for _ in range(3):
        await client.post(f"/api/v1/pbl/sessions/{run['id']}/help")
    return str(run["id"])


async def _topup(factory: Any, user: Any, amount: int) -> int:
    """Grant Credits and return the resulting balance."""
    from app.models.credit import CreditAccount
    from app.services import credit_service

    async with factory() as session:
        await credit_service.grant(
            session, user_id=user.id, amount=amount, reason="admin_grant", ref_key=f"t:{amount}"
        )
        await session.commit()
        balance = await session.scalar(
            select(CreditAccount.balance).where(CreditAccount.user_id == user.id)
        )
        return int(balance or 0)


async def _balance(factory: Any, user: Any) -> int:
    from app.models.credit import CreditAccount

    async with factory() as session:
        return int(
            await session.scalar(
                select(CreditAccount.balance).where(CreditAccount.user_id == user.id)
            )
            or 0
        )


async def test_demo_is_gated_free_twice_then_charged_once(factory: Any, ready: Any) -> None:
    """Two free unlocks, then 3 Credits, never twice for the same micro."""
    async with client_for(factory, ready) as client:
        run = await open_run(client, "price-elasticity")
        locked = await client.post(f"/api/v1/pbl/sessions/{run['id']}/demo")
        assert locked.status_code == 400
        for code in ("price-elasticity", "best-markup"):
            run_id = await _three_helps(client, code)
            data = (await client.post(f"/api/v1/pbl/sessions/{run_id}/demo")).json()["data"]
            assert data["free"] and data["credits"] == 0 and "相似题" in data["demo_md"]
        run_id = await _three_helps(client, "risk-flag")
        async with factory() as session:
            await session.execute(text("UPDATE credit_accounts SET balance = 2"))
            await session.commit()
        poor = await client.post(f"/api/v1/pbl/sessions/{run_id}/demo")
        assert poor.status_code == 403 and poor.json()["code"] == 40314, poor.text
        assert "demo_md" not in poor.text
        assert await _topup(factory, ready, 10) == 12
        many = await asyncio.gather(
            *[client.post(f"/api/v1/pbl/sessions/{run_id}/demo") for _ in range(3)]
        )
        assert all(r.status_code == 200 for r in many), [r.text for r in many]
    assert await _balance(factory, ready) == 9
    async with factory() as session:
        rows = (
            (
                await session.execute(
                    select(CreditTransaction).where(CreditTransaction.reason == "pbl_l4_demo")
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 1


async def test_path_review_refunds_when_generation_fails(factory: Any, ready: Any) -> None:
    """Charge first, refund on failure, succeed next time, keep the text."""
    code = "path-limited-resources"
    before = await _topup(factory, ready, 500)
    gateway = Gateway()
    async with client_for(factory, ready, gateway) as client:
        early = await client.post(f"/api/v1/pbl/paths/{code}/review")
        assert early.status_code == 400
        for item in next(p for p in PACK["paths"] if p["code"] == code)["items"]:
            await finish(client, item)
        gateway.replies = [None, None, None]
        failed = await client.post(f"/api/v1/pbl/paths/{code}/review")
        assert failed.status_code == 503, failed.text
        assert await _balance(factory, ready) == before, "失败必须原路退回"
        gateway.replies = ["## 你真正学会了什么\n" + "你把限制写成了不等式。" * 40]
        good = await client.post(f"/api/v1/pbl/paths/{code}/review")
        assert good.status_code == 200, good.text
        view = (await client.get(f"/api/v1/pbl/paths/{code}")).json()["data"]
        assert len(view["reviews"]) == 1 and view["review_left"] == 2
    assert await _balance(factory, ready) == before - 12


# ---------------------------------------------------------------------------
# 复习与书内接缝
# ---------------------------------------------------------------------------


async def test_spaced_review_schedule(factory: Any, ready: Any) -> None:
    """good climbs 1-3-7 days, forgot falls back, one card cannot be rated twice."""
    async with client_for(factory, ready) as client:
        await finish(client, "risk-flag")
        assert not (await client.get("/api/v1/pbl/reviews")).json()["data"]["cards"]
        for rating, days in [("good", 3), ("good", 7), ("forgot", 1), ("fuzzy", 1)]:
            async with factory() as session:
                await session.execute(
                    update(PblMastery).values(due_at=datetime.now(UTC) - timedelta(hours=1))
                )
                await session.commit()
            cards = (await client.get("/api/v1/pbl/reviews")).json()["data"]["cards"]
            assert len(cards) == 1 and cards[0]["answer"]
            url = f"/api/v1/pbl/reviews/{cards[0]['id']}/rate"
            data = (await client.post(url, json={"rating": rating})).json()["data"]
            assert data["next_days"] == days
            assert (await client.post(url, json={"rating": "good"})).status_code == 409


async def test_weak_knowledge_enters_the_book_review_queue(factory: Any, ready: Any) -> None:
    """A yellow finish is queued in the visible book that teaches it."""
    from app.models.learning import LearningEntry

    code = "risk-flag"
    async with factory() as session:
        space = await _make_space(session, slug="prob", name="概率论")
        chapter = await _make_node(
            session, space=space, path="1/贝叶斯公式.md", title="贝叶斯公式", body="贝叶斯公式正文"
        )
        await session.commit()
    async with client_for(factory, ready) as client:
        run = await open_run(client, code)
        base = f"/api/v1/pbl/sessions/{run['id']}"
        await pass_thread(client, run["id"], code)
        for _ in range(4):
            await client.post(f"{base}/help")
        await solve_steps(client, run["id"], code)
        sample = normal(code)["delivery"]["sample"]
        data = (await client.post(f"{base}/deliver", json={"text": sample})).json()["data"]
        assert data["grade"] == "yellow"
        chapters = data["session"]["summary"]["knowledge"][0]["chapters"]
        assert chapters and chapters[0]["title"] == "贝叶斯公式"
        assert chapters[0]["node_id"] == str(chapter.id)
        assert chapters[0]["slug"] == "prob"
        assert "space_id" not in chapters[0]
    async with factory() as session:
        count = await session.scalar(
            select(func.count()).select_from(LearningEntry).where(LearningEntry.user_id == ready.id)
        )
        assert count == 1


# ---------------------------------------------------------------------------
# 后台
# ---------------------------------------------------------------------------


async def test_nothing_is_visible_before_review(factory: Any) -> None:
    """Import is not publish; a source must be approved first."""
    admin = await new_user(factory, admin=True)
    async with client_for(factory, admin) as console:
        await console.post("/api/v1/admin/pbl/starter-pack")
        assert (await console.get("/api/v1/pbl/micros")).json()["data"]["meta"]["total"] == 0
        assert (await console.get("/api/v1/pbl/micros/risk-flag")).status_code == 404
        rows = (await console.get("/api/v1/admin/pbl/micros?size=100")).json()["data"]["items"]
        reply = await console.post(
            "/api/v1/admin/pbl/micros/review",
            json={"ids": [rows[0]["id"]], "action": "publish"},
        )
        blocked = reply.json()["data"]
        assert blocked["done"] == 0 and "内容源" in blocked["results"][0]["reasons"][0]


async def test_import_is_itemised_and_round_trips(factory: Any) -> None:
    """Dry run writes nothing; one bad item does not sink the rest; export re-imports."""
    admin = await new_user(factory, admin=True)
    pack = copy.deepcopy(PACK)
    pack["micros"] = pack["micros"][:3]
    pack["paths"] = []
    pack["micros"][1]["steps"] = []
    url = "/api/v1/admin/pbl/import"
    async with client_for(factory, admin) as console:
        dry = (await console.post(url, json={"payload": pack})).json()["data"]
        assert dry["dry_run"] and dry["summary"]["invalid"] == 1
        async with factory() as session:
            assert await session.scalar(select(func.count()).select_from(PblMicro)) == 0
        real = (await console.post(url, json={"payload": pack, "dry_run": False})).json()["data"]
        assert real["summary"]["created"] == 4 and real["summary"]["invalid"] == 1
        exported = (await console.get("/api/v1/admin/pbl/export")).json()["data"]
        body = {"payload": exported, "dry_run": False, "update": True}
        again = (await console.post(url, json=body)).json()["data"]
        assert again["summary"]["unchanged"] == 4, again
        bad = await console.post(url, json={"payload": {"format": "x/9", "micros": []}})
        assert bad.status_code == 400


async def test_live_content_changed_by_import_goes_back_to_review(factory: Any, ready: Any) -> None:
    """Changed content may not bypass a human."""
    admin = await new_user(factory, admin=True)
    changed = copy.deepcopy(BY_CODE["risk-flag"])
    changed["hook"] = "换一句钩子"
    async with client_for(factory, admin) as console:
        body = {"payload": [changed], "dry_run": False, "update": True}
        report = (await console.post("/api/v1/admin/pbl/import", json=body)).json()["data"]
        assert report["items"][0]["result"] == "updated" and report["items"][0]["warnings"]
        assert (await console.get("/api/v1/pbl/micros/risk-flag")).status_code == 404


async def test_takedown_hides_immediately_and_cannot_be_bypassed(factory: Any, ready: Any) -> None:
    """投诉 → 下架 → 复核 → 恢复, with the publish gate closed in between."""
    admin = await new_user(factory, admin=True)
    async with client_for(factory, ready) as client, client_for(factory, admin) as console:
        run = await open_run(client, "risk-flag")
        filed = await client.post(
            "/api/v1/pbl/micros/risk-flag/report",
            json={"reason": "与我的文章高度相似", "contact": "a@example.com"},
        )
        assert filed.status_code == 200, filed.text
        case = f"/api/v1/admin/pbl/takedowns/{filed.json()['data']['id']}"
        assert (await console.post(case, json={"status": "removed"})).status_code == 409
        assert (await console.post(case, json={"status": "suspended"})).status_code == 200
        assert (await client.get(f"/api/v1/pbl/sessions/{run['id']}")).status_code == 404
        async with factory() as session:
            micro_id = await session.scalar(select(PblMicro.id).where(PblMicro.code == "risk-flag"))
        publish = {"ids": [str(micro_id)], "action": "publish"}
        url = "/api/v1/admin/pbl/micros/review"
        assert (await console.post(url, json=publish)).json()["data"]["blocked"] == 1
        for status in ("reviewing", "restored"):
            assert (await console.post(case, json={"status": status})).status_code == 200
        assert (await console.post(url, json=publish)).json()["data"]["done"] == 1
        assert (await client.get(f"/api/v1/pbl/sessions/{run['id']}")).status_code == 200


async def test_prompt_versions_switch_and_roll_back(factory: Any, ready: Any) -> None:
    """A new version goes live without a deploy and keeps the guard."""
    from app.services.pbl.prompts import load_prompt

    admin = await new_user(factory, admin=True)
    async with client_for(factory, admin) as console:
        url = "/api/v1/admin/pbl/prompts/pbl_coach_solving"
        body = {"version": "1.1.0", "content": "新的求解教练说明，先问学生单位对不对，再问量级。"}
        assert (await console.post(url, json=body)).status_code == 200
        assert (await console.post(url, json=body)).status_code == 409
        async with factory() as session:
            content, version = await load_prompt(session, "pbl_coach_solving")
            assert version == "1.1.0" and content.startswith("新的求解教练") and "守则" in content
        back = await console.post(f"{url}/activate", json={"version": "1.0.0"})
        assert back.status_code == 200
        async with factory() as session:
            assert (await load_prompt(session, "pbl_coach_solving"))[1] == "1.0.0"
        items = (await console.get("/api/v1/admin/pbl/prompts")).json()["data"]["items"]
        assert len(items) == 7


async def test_delete_is_refused_once_someone_studied_it(factory: Any, ready: Any) -> None:
    """Learning records outlive content."""
    admin = await new_user(factory, admin=True)
    async with client_for(factory, ready) as client:
        await open_run(client, "risk-flag")
    async with factory() as session:
        ids = dict((await session.execute(select(PblMicro.code, PblMicro.id))).tuples().all())
    url = "/api/v1/admin/pbl/micros"
    async with client_for(factory, admin) as console:
        for code in ("risk-flag", "trend-decay"):
            assert (await console.delete(f"{url}/{ids[code]}")).status_code == 409
            body = {"ids": [str(ids[code])], "action": "archive"}
            await console.post(f"{url}/review", json=body)
        assert (await console.delete(f"{url}/{ids['risk-flag']}")).status_code == 409
        assert (await console.delete(f"{url}/{ids['trend-decay']}")).status_code == 200


async def test_stats_and_switch(factory: Any, ready: Any) -> None:
    """The dashboard aggregates real runs; the switch hides the whole surface."""
    from app.services.config_service import set_config

    admin = await new_user(factory, admin=True)
    async with client_for(factory, ready) as client, client_for(factory, admin) as console:
        await client.get("/api/v1/pbl/micros")
        await client.get("/api/v1/pbl/micros")
        await finish(client, "risk-flag")
        await open_run(client, "trend-decay")
        data = (await console.get("/api/v1/admin/pbl/stats")).json()["data"]
        funnel = {f["key"]: f["value"] for f in data["funnel"]}
        assert funnel == {"browse": 1, "start": 2, "predict": 2, "thread": 1, "complete": 1}
        assert data["metrics"][0]["value"] == 0.5 and data["cases"]
        async with factory() as session:
            browse = await session.scalar(
                select(func.count()).select_from(PblEvent).where(PblEvent.kind == "browse")
            )
            assert browse == 1, "半小时内只记一次"
            await set_config(session, "pbl_enabled", False)
            await session.commit()
        assert (await client.get("/api/v1/pbl/micros")).status_code == 404
        assert (await console.get("/api/v1/admin/pbl/meta")).status_code == 200


async def test_drafts_are_validated_but_never_stored(factory: Any) -> None:
    """AI output is a proposal for a human, not content."""
    admin = await new_user(factory, admin=True)
    good = copy.deepcopy(BY_CODE["risk-flag"])
    good["code"] = "draft-one"
    gateway = Gateway(json.dumps({"items": [good]}, ensure_ascii=False))
    body = {"brief": "一个关于检测误报的真实问题。" * 4, "count": 1}
    async with client_for(factory, admin, gateway) as console:
        data = (await console.post("/api/v1/admin/pbl/drafts", json=body)).json()["data"]
        assert len(data["items"]) == 1 and not data["items"][0]["errors"], data
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(PblMicro)) == 0


async def test_review_mail_is_off_by_default_and_weekly(
    factory: Any, ready: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No switch, no mail; with it, one mail per person per week."""
    from app.services.config_service import set_config
    from app.tasks import pbl_tasks

    queued: list[tuple[Any, ...]] = []
    monkeypatch.setattr(pbl_tasks.send_review_mail, "delay", lambda *a: queued.append(a))

    class _Cache:
        async def consume_nonce(self, *_: Any, **__: Any) -> bool:
            return True

    monkeypatch.setattr(pbl_tasks, "get_cache", lambda: _Cache())
    async with client_for(factory, ready) as client:
        await finish(client, "risk-flag")
    async with factory() as session:
        await session.execute(update(PblMastery).values(due_at=datetime.now(UTC)))
        await session.commit()
        assert await pbl_tasks._send_review_reminders_async(session) == {"skipped": "disabled"}
        await set_config(session, "pbl_review_mail_enabled", True)
        await session.commit()
        assert await pbl_tasks._send_review_reminders_async(session) == {"queued": 1}
        assert await pbl_tasks._send_review_reminders_async(session) == {"queued": 0}
    assert queued[0][0] == ready.email and "贝叶斯公式" in queued[0][2]


# ---------------------------------------------------------------------------
# 步骤看答案、计费、试用权限与 PBL 模型通道
# ---------------------------------------------------------------------------


async def test_step_answer_needs_unlocked_step_and_reopens_without_extra_charge(
    factory: Any, ready: Any
) -> None:
    """Reveal is explicit, persisted, never advances, and is idempotent."""
    from app.services.config_service import set_config

    code = "price-elasticity"
    async with factory() as session:
        await set_config(session, "pbl_credit_prices", {"step_answer": 2})
        await session.commit()
    await _topup(factory, ready, 20)
    before = await _balance(factory, ready)
    async with client_for(factory, ready) as client:
        run = await open_run(client, code)
        base = f"/api/v1/pbl/sessions/{run['id']}/steps"
        # Act two isn't finished: no step answer may be requested yet.
        early = await client.post(f"{base}/s1/answer")
        assert early.status_code == 409, early.text
        await pass_thread(client, run["id"], code)
        # A later locked step is still unavailable.
        locked = await client.post(f"{base}/s2/answer")
        assert locked.status_code == 409, locked.text
        first = await client.post(f"{base}/s1/answer")
        assert first.status_code == 200, first.text
        data = first.json()["data"]
        assert data["credits"] == 2 and "答案" in data["answer_md"]
        step = next(item for item in data["session"]["steps"] if item["id"] == "s1")
        assert step["answer_viewed"] and step["status"] == "open" and step["answer_md"]
        # The next step remains locked because viewing an answer never advances.
        assert data["session"]["steps"][1]["locked"] is True
        again = await client.post(f"{base}/s1/answer")
        assert again.status_code == 200 and again.json()["data"]["credits"] == 0
        reloaded = (await client.get(f"/api/v1/pbl/sessions/{run['id']}")).json()["data"]
        step_after = next(item for item in reloaded["steps"] if item["id"] == "s1")
        assert step_after["answer_viewed"] and step_after["answer_md"] == data["answer_md"]
    assert await _balance(factory, ready) == before - 2
    async with factory() as session:
        charged = (
            await session.execute(
                select(CreditTransaction).where(CreditTransaction.reason == "pbl_step_answer")
            )
        ).scalars().all()
        assert len(charged) == 1
        viewed = await session.scalar(
            select(func.count())
            .select_from(PblEvent)
            .where(PblEvent.kind == "step_answer_viewed")
        )
        assert viewed == 1


async def test_trial_permissions_limits_and_credit_prices(factory: Any, ready: Any) -> None:
    """Operator switches block/allows by feature and each paid check moves Credits."""
    from app.services.config_service import set_config

    trial = await new_user(factory)
    async with factory() as session:
        trial = await session.get(type(trial), trial.id)
        assert trial is not None
        trial.trial_started_at = datetime.now(UTC) - timedelta(hours=1)
        trial.trial_end = datetime.now(UTC) + timedelta(days=3)
        await session.execute(
            text(
                "DELETE FROM licenses WHERE user_id = :uid"
            ),
            {"uid": trial.id},
        )
        await set_config(session, "pbl_trial_enabled", False)
        await session.commit()
    async with client_for(factory, trial) as client:
        denied = await client.get("/api/v1/pbl/micros")
        assert denied.status_code == 403 and denied.json()["code"] == 40314, denied.text
        async with factory() as session:
            await set_config(session, "pbl_trial_enabled", True)
            await set_config(
                session,
                "pbl_access_rules",
                {
                    "start": {"trial_allowed": True, "trial_limit": 1},
                    "step_answer": {"trial_allowed": True, "trial_limit": 1},
                    "hint": {"trial_allowed": False, "trial_limit": -1},
                },
            )
            await set_config(session, "pbl_credit_prices", {"step_answer": 1, "step_check": 2})
            await session.commit()
        await _topup(factory, trial, 20)
        before = await _balance(factory, trial)
        first = await client.post("/api/v1/pbl/micros/price-elasticity/sessions", json={})
        assert first.status_code == 200, first.text
        same = await client.post("/api/v1/pbl/micros/price-elasticity/sessions", json={})
        assert same.status_code == 200 and same.json()["data"]["id"] == first.json()["data"]["id"]
        second = await client.post("/api/v1/pbl/micros/risk-flag/sessions", json={})
        assert second.status_code == 403 and "可用 1 次" in second.json()["msg"], second.text
        run = first.json()["data"]
        names = [k["name"] for k in run["micro"]["knowledge"]]
        await client.post(
            f"/api/v1/pbl/sessions/{run['id']}/prediction",
            json={"text": "我猜会下降", "ratings": {names[0]: "new"}},
        )
        await pass_thread(client, run["id"], "price-elasticity")
        hint = await client.post(f"/api/v1/pbl/sessions/{run['id']}/help")
        assert hint.status_code == 403 and "试用期内暂不可用" in hint.json()["msg"], hint.text
        reveal = await client.post(f"/api/v1/pbl/sessions/{run['id']}/steps/s1/answer")
        assert reveal.status_code == 200, reveal.text
        assert await _balance(factory, trial) == before - 1
        # A second reveal of the same step stays available after the trial cap is spent.
        reopened = await client.post(f"/api/v1/pbl/sessions/{run['id']}/steps/s1/answer")
        assert reopened.status_code == 200, reopened.text
        step = normal("price-elasticity")["steps"][0]
        checked = await client.post(
            f"/api/v1/pbl/sessions/{run['id']}/steps/s1/check",
            json={"answer": answer_of("price-elasticity", step)},
        )
        assert checked.status_code == 200, checked.text
        assert await _balance(factory, trial) == before - 3


async def test_pbl_channel_is_passed_to_model_calls(factory: Any, ready: Any) -> None:
    """The selected PBL channel is used for both preflight and stream."""
    from app.services.config_service import set_config

    seen: list[tuple[str, str | None]] = []

    class ChannelGateway(Gateway):
        async def ensure_available(self, mode: RoutingMode, **kwargs: Any) -> None:
            seen.append(("ensure", kwargs.get("only_channel_ids")))
            await super().ensure_available(mode)

        async def stream(self, *, messages: Any, **kwargs: Any) -> AsyncIterator[GatewayEvent]:
            seen.append(("stream", kwargs.get("only_channel_ids")))
            async for event in super().stream(messages=messages, **kwargs):
                yield event

    async with factory() as session:
        await set_config(session, "pbl_ai_channel_id", "pbl-channel-123")
        await session.commit()
    gateway = ChannelGateway("先说说你卡在哪里？")
    async with client_for(factory, ready, gateway) as client:
        run = await open_run(client, "risk-flag")
        reply = await client.post(
            f"/api/v1/pbl/sessions/{run['id']}/coach", json={"question": "我不知道怎么开始"}
        )
        assert reply.status_code == 200, reply.text
    # v4.9.0：旧的单条通道并入专属通道池，且是独占的（only_channel_ids），不再只是「优先」。
    assert seen == [("ensure", ("pbl-channel-123",)), ("stream", ("pbl-channel-123",))]

    seen.clear()
    async with factory() as session:
        await set_config(session, "pbl_model_pool", ["pool-a", "pool-b"])
        await session.commit()
    async with client_for(factory, ready, gateway) as client:
        run = await open_run(client, "risk-flag")
        reply = await client.post(
            f"/api/v1/pbl/sessions/{run['id']}/coach", json={"question": "再问一次"}
        )
        assert reply.status_code == 200, reply.text
    assert seen[:2] == [("ensure", ("pool-a", "pool-b")), ("stream", ("pool-a", "pool-b"))]
