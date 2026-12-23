r"""V3.5.0「说动作」与「当场改」：代笔不泄题、不暗改、核对不过要明说。"""

from __future__ import annotations

import inspect
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.enums import SolveErrorStage
from app.models.solve import SolveErrorItem, SolveProblem, SolveRefStep
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.solve import moves
from tests.test_solve_core_v2 import (  # noqa: F401 - fixtures used by name
    _app,
    _bind_factory,
    _client,
    _RecordingGateway,
    db,
    migrated_url,
    session_factory,
)
from tests.test_solve_v221 import _auth_context, _grant_licence, _make_space, _make_user

_SECRET = "SECRET-REFERENCE-ANSWER"


class _Scripted(_RecordingGateway):
    """Replies with the given JSON objects in order."""

    def __init__(self, *replies: Any) -> None:
        super().__init__()
        self.replies = list(replies)

    async def stream(self, *, mode: Any, messages: Any, **_: Any) -> AsyncIterator[GatewayEvent]:
        self.calls.append((mode, [dict(m) for m in messages]))
        reply = self.replies.pop(0) if self.replies else None
        if reply is None:
            yield GatewayEvent(GatewayEventKind.ERROR)
            return
        text = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
        yield GatewayEvent(GatewayEventKind.DELTA, text=text)
        yield GatewayEvent(GatewayEventKind.DONE)


def _move(latex: str, relation: str = "equal", **extra: Any) -> dict[str, Any]:
    return {"kind": "move", "latex": latex, "relation": relation, "var": "x", **extra}


async def _run(gateway: Any, base: str, text: str = "化简") -> moves.MoveResult:
    return await moves.interpret_move(
        gateway, None, statement_md="题", previous=[], base_latex=base, text=text, timeout=20
    )


def test_the_writer_cannot_be_given_the_reference() -> None:
    names = set(inspect.signature(moves.interpret_move).parameters)
    assert not {n for n in names if "ref" in n.replace("preferred", "") or "answer" in n}


async def test_verified_move() -> None:
    out = await _run(_Scripted(_move("2x+2yy'=0", "derivative")), "x^2+y^2=1", "两边对x求导")
    assert (out.kind, out.latex, out.check) == ("move", "2x+2yy'=0", "verified")


async def test_wrong_line_gets_one_rewrite_then_is_flagged() -> None:
    fixed = _Scripted(_move("x^2+x+1"), _move("x^2+2x+1"))
    assert (await _run(fixed, "(x+1)^2", "展开")).check == "verified"
    assert len(fixed.calls) == 2
    # 学生坚持的错误动作：照写，但明确标出对不上；改口 other 也藏不住。
    stubborn = _Scripted(_move("x^2+1"), _move("x^2+1", "other"))
    out = await _run(stubborn, "(x+1)^2", "平方直接分配进去")
    assert (out.latex, out.check) == ("x^2+1", "mismatch")


async def test_unprovable_relation_is_reported_as_unverified() -> None:
    out = await _run(_Scripted(_move("f(1)=0", "other")), "f(x)=x-1", "令 x=1")
    assert out.check == "unverified"


async def test_vague_words_come_back_as_a_question() -> None:
    options = ["洛必达", "等价无穷小", "a", "b"]
    reply = {"kind": "ask", "question": "用什么方法？", "options": options}
    out = await _run(_Scripted(reply), "x", "求极限")
    assert (out.kind, out.latex, len(out.options)) == ("ask", "", 3)


@pytest.mark.parametrize(
    "reply",
    [
        None,
        "不是 JSON",
        {"kind": "move", "latex": ""},
        {"kind": "formula", "latex": r"\href{javascript:alert(1)}{x}"},
        {"kind": "formula", "latex": r"\frac{1}{"},
        {"kind": "answer", "latex": "x"},
    ],
)
async def test_unusable_output_degrades(reply: Any) -> None:
    assert (await _run(_Scripted(reply), "x")).kind == "unavailable"


async def _problem(db: AsyncSession, email: str) -> tuple[Any, Any, SolveProblem]:  # noqa: F811
    user = await _make_user(db, email=email)
    await _grant_licence(db, user)
    space = await _make_space(db, slug=f"mv-{email.split('@')[0]}", name="书")
    problem = SolveProblem(
        space_id=space.id, source="ai", created_by=user.id, ordinal=1, title="t",
        statement_md="求导", answer_md=_SECRET, status="published",
    )
    db.add(problem)
    await db.flush()
    db.add(SolveRefStep(problem_id=problem.id, ordinal=1, step_md=f"{_SECRET} $2x$", kind="key"))
    await db.commit()
    return user, space, problem


async def test_endpoint_never_sends_the_reference_and_replays(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]  # noqa: F811
) -> None:
    user, space, problem = await _problem(db, "move-a@example.com")
    gateway = _Scripted(_move("2x", "derivative"))
    app = _app(gateway, session_factory, _auth_context(user))
    async with _client(app) as client:
        made = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/attempts", json={"problem_id": str(problem.id)}
        )
        url = f"/api/v1/solve/attempts/{made.json()['data']['attempt_id']}/move"
        body = {"step_ordinal": 1, "text": "对x求导", "base_latex": "x^2"}
        first = await client.post(url, json=body)
        again = await client.post(url, json=body)
        blank = await client.post(url, json={**body, "text": "  "})
    assert first.status_code == 200, first.text
    assert first.json()["data"]["check"] == "verified"
    assert again.json()["data"] == first.json()["data"]
    assert len(gateway.calls) == 1, "同一句话不得重复付费"
    assert blank.status_code == 400
    assert _SECRET not in json.dumps(gateway.calls, ensure_ascii=False, default=str)


async def test_foreign_attempt_is_404(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]  # noqa: F811
) -> None:
    user, space, problem = await _problem(db, "move-b@example.com")
    other = await _make_user(db, email="move-c@example.com")
    await _grant_licence(db, other)
    await db.commit()
    gateway = _Scripted(_move("2x"))
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        made = await client.post(
            f"/api/v1/solve/spaces/{space.slug}/attempts", json={"problem_id": str(problem.id)}
        )
    async with _client(_app(gateway, session_factory, _auth_context(other))) as client:
        resp = await client.post(
            f"/api/v1/solve/attempts/{made.json()['data']['attempt_id']}/move",
            json={"step_ordinal": 1, "text": "求导"},
        )
    assert resp.status_code == 404
    assert gateway.calls == []


async def test_correcting_right_after_locating(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]  # noqa: F811
) -> None:
    """找对错行即可当场改；没找对之前，错行位置不下发、也不能订正。"""
    user, space, problem = await _problem(db, "move-d@example.com")
    item = SolveErrorItem(
        user_id=user.id, space_id=space.id, problem_id=problem.id,
        wrong_steps=[{"ordinal": 1, "latex": "x", "verdict": "incorrect"}],
        first_error_idx=0, stage=SolveErrorStage.NONE,
    )
    db.add(item)
    await db.commit()
    app = _app(_Scripted(), session_factory, _auth_context(user))
    listing = f"/api/v1/solve/spaces/{space.slug}/error-items"
    base = f"/api/v1/solve/error-items/{item.id}"
    async with _client(app) as client:
        hidden = (await client.get(listing)).json()["data"]["items"][0]
        early = await client.post(f"{base}/step3", json={"corrected_latex": "2x"})
        await client.post(f"{base}/step1", json={"first_error_idx": 0})
        shown = (await client.get(listing)).json()["data"]["items"][0]
        assist = await client.post(f"{base}/correct-assist")
        fixed = await client.post(f"{base}/step3", json={"corrected_latex": "2x"})
    assert "located_idx" not in hidden
    assert early.status_code == 400
    assert shown["located_idx"] == 0
    assert assist.status_code == 400, "没看解释前不直接给答案"
    assert fixed.json()["data"]["verdict"] == "correct", fixed.text
