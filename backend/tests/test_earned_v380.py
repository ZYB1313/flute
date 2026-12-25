"""v3.8.0 会了才省：同类常规步独立做对两次之前，AI 不替学生写。"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.enums import SolveProblemStatus
from app.models.solve import SolveProblem, SolveRefStep, SolveStep
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.solve.earned import step_skill
from tests.test_solve_channel_v203 import (
    _app,
    _auth_context,
    _client,
    _seed_book,
    _trial_user,
)
from tests.test_solve_pool_v204 import db, migrated_url, session_factory  # noqa: F401

_STEPS = [
    ("key", "由题意列式 $y = x^2 + 1$"),
    ("routine", "代入 $x=2$ 得 $y = 5$"),
    ("routine", "于是 $\\lim_{x\\to 0} y = 1$"),
    ("key", "结论 $z = y + 1$"),
    ("routine", "代入 $y=5$ 得 $z = 6$"),
]


class _Gateway:
    """Counts model calls; answers every fill with plain prose."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def ensure_available(self, mode: Any, **kwargs: Any) -> None:
        return None

    async def stream(self, *, messages: Any, **kwargs: Any) -> AsyncIterator[GatewayEvent]:
        self.prompts.append(messages[-1]["content"])
        yield GatewayEvent(GatewayEventKind.DELTA, text="补写内容")
        yield GatewayEvent(GatewayEventKind.DONE)


@pytest.mark.parametrize(
    ("step", "skill"),
    [
        ("代入数据得 $E = 1.1$", "substitute"),
        ("两边求导得 $y' = 2x$", "derivative"),
        ("$\\int_0^1 x\\,dx = \\frac{1}{2}$", "integral"),
        ("联立解得 $x = 3$", "equation"),
        ("因为函数连续，所以可以这样做", None),
        ("由此 $a = b$", None),
        ("代入得 $\\lim_{x\\to 0} f(x) = 1$", None),
        ("化简得 $\\frac{\\frac{a}{b}}{c} = d$", None),
        ("代入得 $y = " + "x + " * 40 + "1$", None),
    ],
)
def test_only_clear_and_typeable_steps_are_practised(step: str, skill: str | None) -> None:
    assert step_skill(step) == skill


class _World:
    def __init__(self, db: AsyncSession, http: AsyncClient, space: Any, user: Any, gw: _Gateway):  # noqa: F811
        self.db, self.http, self.space, self.user, self.gw = db, http, space, user, gw

    async def problem(self) -> tuple[str, str]:
        row = SolveProblem(
            space_id=self.space.id, source="ai", created_by=self.user.id,
            ordinal=uuid.uuid4().int % 10**6, title="题", statement_md="题面",
            status=SolveProblemStatus.PUBLISHED, meta={"quota_mode": "practice"},
        )
        self.db.add(row)
        await self.db.flush()
        for i, (kind, md) in enumerate(_STEPS, 1):
            self.db.add(SolveRefStep(problem_id=row.id, ordinal=i, kind=kind, step_md=md))
        await self.db.commit()
        made = await self.http.post(
            f"/api/v1/solve/spaces/{self.space.slug}/attempts", json={"problem_id": str(row.id)}
        )
        return str(row.id), made.json()["data"]["attempt_id"]

    async def refs(self, pid: str) -> dict[int, dict[str, Any]]:
        got = await self.http.get(f"/api/v1/solve/spaces/{self.space.slug}/problems")
        rows = next(p for p in got.json()["data"]["problems"] if p["id"] == pid)["ref_steps"]
        return {r["ordinal"]: r for r in rows}

    async def post(self, aid: str, what: str, **body: Any) -> Any:
        return await self.http.post(f"/api/v1/solve/attempts/{aid}/{what}", json=body)

    async def right(self, aid: str, ordinal: int, latex: str) -> dict[str, Any]:
        resp = await self.post(aid, "steps", ordinal=ordinal, latex=latex)
        data: dict[str, Any] = resp.json()["data"]
        assert data["verdict"] == "correct", data
        return data


@pytest.fixture
async def world(
    db: AsyncSession,  # noqa: F811
    session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[_World]:
    monkeypatch.setattr("app.db.session._session_factory", session_factory)
    user = await _trial_user(db, email=f"earn-{uuid.uuid4().hex[:8]}@example.com")
    space = await _seed_book(db, slug=f"earn-{uuid.uuid4().hex[:8]}")
    gateway = _Gateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as http:
        yield _World(db, http, space, user, gateway)


def _text(resp: Any) -> str:
    frames = [json.loads(x[6:]) for x in resp.text.splitlines() if x.startswith("data: ")]
    return "".join(f.get("text", "") for f in frames)


async def test_ai_takes_over_only_after_two_independent_correct_steps(world: _World) -> None:
    pid, aid = await world.problem()
    refs = await world.refs(pid)
    assert refs[2]["step_md"] == "" and refs[2]["practice"]["label"] == "代入求值"
    assert refs[3]["step_md"] and refs[1]["step_md"], "难输入的步骤和关键步照旧可见"

    await world.right(aid, 1, "y=x^2+1")
    # 下一步该学生自己写：不补写、不泄露答案、不花模型钱。
    calls = len(world.gw.prompts)
    shown = _text(await world.post(aid, "continue", from_ordinal=1))
    assert "y = 5" not in shown and len(world.gw.prompts) == calls
    # 没动手就想让 AI 写：拦下来。
    assert (await world.post(aid, "continue", from_ordinal=2)).status_code == 409
    assert (
        await world.post(aid, "reveal", upto_ordinal=2, include_anchor=True)
    ).status_code == 409

    copied = (await world.post(aid, "steps", ordinal=2, latex="x=2")).json()["data"]
    assert copied["verdict"] != "correct", "抄一句条件不算做对"
    first = await world.right(aid, 2, "y=5")
    assert first["practice"] | {"skill": ""} == {
        "skill": "", "label": "代入求值", "done": 1, "need": 2, "counted": True
    }
    assert "y = 5" in first["step_md"]
    # 之后的难步骤仍由 AI 补写。
    assert "补写内容" in _text(await world.post(aid, "continue", from_ordinal=2))

    second = await world.right(aid, 5, "z=6")
    assert second["practice"]["done"] == 2

    pid2, aid2 = await world.problem()
    assert "practice" not in (await world.refs(pid2))[2], "学会之后不再要求"
    await world.right(aid2, 1, "y=x^2+1")
    assert "补写内容" in _text(await world.post(aid2, "continue", from_ordinal=1))
    assert "代入 $x=2$" in world.gw.prompts[-1]


async def test_hints_skips_and_redo_do_not_count(world: _World) -> None:
    pid, aid = await world.problem()
    for _ in range(2):
        assert (await world.post(aid, "hint", step_ordinal=2)).status_code == 200
    demo = (await world.post(aid, "hint", step_ordinal=2)).json()["data"]
    assert demo["revealed"] and demo["steps"][0]["ordinal"] == 2
    mine = await world.db.scalar(
        select(SolveStep).where(SolveStep.attempt_id == uuid.UUID(aid), SolveStep.ordinal == 2)
    )
    assert mine is None, "示范不能算学生写对"

    skipped = await world.post(aid, "skip", step_ordinal=5)
    assert "z = 6" in skipped.json()["data"]["step_md"]
    await world.post(aid, "restart")
    # 两步都看过写法了，重做抄一遍不算。
    again = await world.right(aid, 2, "y=5")
    assert "practice" not in again and "y = 5" in again["step_md"]
    assert "practice" not in await world.right(aid, 5, "z=6")
    pid2, _aid2 = await world.problem()
    assert (await world.refs(pid2))[2]["practice"]["done"] == 0

    # 同一道题的同一步只算一次。
    _pid3, aid3 = await world.problem()
    await world.right(aid3, 2, "y=5")
    await world.post(aid3, "restart")
    await world.right(aid3, 2, "y=5")
    assert (await world.refs(pid2))[2]["practice"]["done"] == 1


async def test_the_rule_can_be_switched_off(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def off(_session: Any, key: str, default: Any = None) -> Any:
        return False if key == "solve_earn_enabled" else default

    monkeypatch.setattr("app.services.solve.earned.get_config", off)
    pid, _aid = await world.problem()
    assert "practice" not in (await world.refs(pid))[2]
