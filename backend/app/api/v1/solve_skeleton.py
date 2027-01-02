"""v4.6.0 学生端：「你写骨架，AI 补间隙」的作答接口，以及新计费（每日免费、通行证）.

* ``GET  /solve/attempts/{id}/skeleton`` -- 当前骨架状态。
* ``PUT  /solve/attempts/{id}/skeleton`` -- 交上整份解答（一行一项），只重批变了的行。
* ``POST /solve/attempts/{id}/skeleton/assist`` -- 补间隙 / 示范这一行 / 给个方向。
* ``POST /solve/attempts/{id}/skeleton/appeal`` -- 「我觉得我是对的」：复核，
  改判就退这道题的钱（每题一次）。
* ``POST /solve/attempts/{id}/skeleton/finish`` -- 交卷：整份解答批一次，
  关键步写回各步，进错题本与掌握度。
* ``GET  /solve/billing`` / ``POST /solve/pass`` -- 今天还剩几道免费、通行证与购买。

题内这些操作都含在题价里，不另扣钱；每道题有次数上限，题价按上限兜住最坏成本。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import CurrentUser
from app.api.v1 import solve as solve_api
from app.api.v1.ai import Gateway
from app.core.deps import DbSession, parse_uuid_param
from app.core.errors import BadRequest, Conflict, NotFound, ServiceUnavailable, TooManyRequests
from app.models.enums import SolveProblemStatus
from app.models.solve import SolveProblem
from app.schemas.common import ok
from app.services import credit_service
from app.services.solve import billing, earned, skeleton
from app.services.solve.page import judge_page
from app.services.solve.writing import StepTrace
from app.services.solve_service import attempt_is_active, load_owned_attempt, require_solve_enabled

__all__ = ["router"]

router = APIRouter(
    prefix="/solve", tags=["solve"], dependencies=[Depends(solve_api.attempt_cost_scope)]
)

_Line = Annotated[str, Field(max_length=skeleton.MAX_LINE_LEN)]


class SkeletonLinesRequest(BaseModel):
    """整份解答，一行一项（空行会被去掉）."""

    model_config = ConfigDict(extra="forbid")

    lines: list[_Line] = Field(default_factory=list, max_length=skeleton.MAX_LINES)


class SkeletonAssistRequest(BaseModel):
    """expand：补第 index 行之前省掉的过程；fix：示范第 index 行；direction：给个方向."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["expand", "fix", "direction"]
    index: int = Field(default=0, ge=0, le=skeleton.MAX_LINES)


class SkeletonAppealRequest(BaseModel):
    """申诉第 index 行的判定."""

    model_config = ConfigDict(extra="forbid")

    index: int = Field(ge=0, le=skeleton.MAX_LINES)
    reason: str = Field(default="", max_length=400)


class SkeletonFinishRequest(BaseModel):
    """交卷；trace 是整道题的书写过程（可缺省）."""

    model_config = ConfigDict(extra="forbid")

    trace: StepTrace | None = None


async def _load(
    session: Any, user_id: uuid.UUID, attempt_id: str, *, active: bool = True
) -> tuple[Any, SolveProblem]:
    aid = parse_uuid_param(attempt_id, what="attempt_id")
    attempt = await load_owned_attempt(session, user_id=user_id, attempt_id=aid)
    if active and not attempt_is_active(attempt):
        raise Conflict("这道题已经交卷了")
    problem = await session.get(SolveProblem, attempt.problem_id)
    if problem is None or problem.status != SolveProblemStatus.PUBLISHED:
        raise NotFound("题目不存在或未发布")
    return attempt, problem


async def _timeout(session: Any) -> float:
    _gen, hint = await solve_api._solve_timeouts(session)
    return float(max(hint, 30))


@router.get("/attempts/{attempt_id}/skeleton")
async def get_skeleton(attempt_id: str, current: CurrentUser, session: DbSession) -> dict[str, Any]:
    """当前骨架状态；没用过骨架作答时返回空解答."""
    await require_solve_enabled(session)
    attempt, problem = await _load(session, current.user.id, attempt_id, active=False)
    state = await skeleton.load_state(session, attempt.id) or skeleton.SkeletonState(lines=[])
    # v4.9.0：骨架作答只保留这一种方式后，参考答案放在页面最底部（默认折叠），给完整的步骤：
    # 「会了才省」的遮挡是挖空陪写的规则，骨架作答里没有解锁它的途径。
    refs = await solve_api._ref_steps(session, problem.id)
    answer = [{"ordinal": ref.ordinal, "kind": ref.kind, "step_md": ref.step_md} for ref in refs]
    return ok({**state.student_view(), "answer": answer})


@router.put("/attempts/{attempt_id}/skeleton")
async def put_skeleton(
    attempt_id: str,
    current: CurrentUser,
    body: SkeletonLinesRequest,
    gateway: Gateway,
    session: DbSession,
) -> dict[str, Any]:
    """交上整份解答：没变的行保留判定，变了的行（和它下面一行）重批."""
    await require_solve_enabled(session)
    attempt, problem = await _load(session, current.user.id, attempt_id)
    state = await skeleton.load_state(session, attempt.id) or skeleton.SkeletonState(lines=[])
    lines = [line for line in body.lines if line.strip()]
    dirty = skeleton.merge_lines(state, lines)
    if dirty:
        await skeleton.check_lines(
            gateway,
            session,
            problem=problem,
            state=state,
            dirty=dirty,
            request_id=uuid.uuid4().hex,
            timeout=await _timeout(session),
        )
    skeleton.save_state(session, attempt.id, state)
    await session.commit()
    return ok({**state.student_view(), "checked": dirty})


@router.post("/attempts/{attempt_id}/skeleton/assist")
async def skeleton_assist(
    attempt_id: str,
    current: CurrentUser,
    body: SkeletonAssistRequest,
    gateway: Gateway,
    session: DbSession,
) -> dict[str, Any]:
    """补间隙 / 示范这一行 / 给个方向（都含在题价里）."""
    await require_solve_enabled(session)
    attempt, problem = await _load(session, current.user.id, attempt_id)
    state = await skeleton.load_state(session, attempt.id) or skeleton.SkeletonState(lines=[])
    if state.assists >= skeleton.MAX_ASSISTS:
        raise TooManyRequests("这道题的 AI 帮忙次数用完了，可以交卷看整体批改")
    if body.action != "direction" and not 0 <= body.index < len(state.lines):
        raise BadRequest("没有这一行")
    if body.action == "fix" and state.lines[body.index].get("verdict") != "wrong":
        raise BadRequest("这一行没有判错，不用示范")
    result = await skeleton.assist(
        gateway,
        session,
        problem=problem,
        state=state,
        action=body.action,
        index=body.index,
        request_id=uuid.uuid4().hex,
        timeout=await _timeout(session),
    )
    if result is None:
        raise ServiceUnavailable("AI 暂时没有回应，请稍后再试")
    state.assists += 1
    skeleton.save_state(session, attempt.id, state)
    await session.commit()
    return ok({"action": body.action, **result, "state": state.student_view()})


@router.post("/attempts/{attempt_id}/skeleton/appeal")
async def skeleton_appeal(
    attempt_id: str,
    current: CurrentUser,
    body: SkeletonAppealRequest,
    gateway: Gateway,
    session: DbSession,
) -> dict[str, Any]:
    """我觉得我是对的：复核；改判时退回这道题的 Credits（每道题最多退一次）."""
    await require_solve_enabled(session)
    attempt, problem = await _load(session, current.user.id, attempt_id)
    state = await skeleton.load_state(session, attempt.id) or skeleton.SkeletonState(lines=[])
    if not 0 <= body.index < len(state.lines):
        raise BadRequest("没有这一行")
    if state.lines[body.index].get("verdict") not in ("wrong", "unsure"):
        raise BadRequest("这一行没有被判错")
    if state.appeals >= skeleton.MAX_APPEALS:
        raise TooManyRequests("这道题的申诉次数用完了")
    result = await skeleton.appeal_line(
        gateway,
        session,
        problem=problem,
        state=state,
        index=body.index,
        reason=body.reason,
        request_id=uuid.uuid4().hex,
        timeout=await _timeout(session),
    )
    if result is None:
        raise ServiceUnavailable("复核暂时没有回应，请稍后再试")
    state.appeals += 1
    refunded = 0
    if result["overturned"] and not state.refunded:
        meta = problem.meta if isinstance(problem.meta, dict) else {}
        raw_billing = meta.get("billing")
        paid: dict[str, Any] = raw_billing if isinstance(raw_billing, dict) else {}
        paid_credits = int(paid.get("credits") or 0)
        mine = problem.created_by == current.user.id
        if mine and paid.get("kind") == "paid" and paid_credits > 0:
            moved = await credit_service.grant(
                session,
                user_id=current.user.id,
                amount=paid_credits,
                reason="solve_appeal_refund",
                ref_key=f"solve_appeal_refund:{attempt.id}",
                detail={
                    "attempt_id": str(attempt.id),
                    "line": body.index + 1,
                    "credits": paid_credits,
                },
            )
            refunded = paid_credits if moved else 0
        state.refunded = True
    skeleton.save_state(session, attempt.id, state)
    await session.commit()
    return ok({**result, "refunded": refunded, "state": state.student_view()})


@router.post("/attempts/{attempt_id}/skeleton/finish")
async def skeleton_finish(
    attempt_id: str,
    current: CurrentUser,
    body: SkeletonFinishRequest,
    gateway: Gateway,
    session: DbSession,
) -> dict[str, Any]:
    """交卷：整份解答批一次，关键步结论写回各步（错题本、掌握度、会了才省照旧），再结束作答."""
    await require_solve_enabled(session)
    attempt, problem = await _load(session, current.user.id, attempt_id)
    state = await skeleton.load_state(session, attempt.id)
    if state is None or not state.lines:
        raise BadRequest("还没有写任何一行")
    lines = [str(line.get("latex", "")) for line in state.lines]
    refs = await solve_api._ref_steps(session, problem.id)
    earn_state = await earned.load_state(session, current.user.id)
    targets = sorted(
        {ref.ordinal for ref in refs if ref.kind == "key"} | set(earn_state.gated(refs))
    )
    result = await judge_page(
        gateway,
        session,
        problem=problem,
        refs=refs,
        targets=targets,
        lines=lines[:30],
        request_id=uuid.uuid4().hex,
        timeout=await _timeout(session) + 15,
    )
    keys_out: list[dict[str, Any]] = []
    if result is not None:
        keys_out, _level = await solve_api.apply_page_result(
            session,
            attempt=attempt,
            user_id=current.user.id,
            refs=refs,
            targets=targets,
            lines=lines[:30],
            result=result,
            trace=body.trace,
            state=earn_state,
        )
    own = [line for line in state.lines if not line.get("ai")]
    summary = {
        "own_lines": len(own),
        "ai_lines": len(state.lines) - len(own),
        "self_fixed": sum(
            1
            for line in own
            if line.get("was_wrong") and line.get("verdict") == "ok" and not line.get("shown")
        ),
        "wrong_left": sum(1 for line in own if line.get("verdict") == "wrong"),
        "exam_notes": [
            {"line": i + 1, "note": line.get("note", ""), "points": line.get("points", 0)}
            for i, line in enumerate(state.lines)
            if line.get("exam_required")
        ],
        "keys": keys_out,
        "comment_md": result.comment if result is not None else "",
        "graded": result is not None,
    }
    state.finished = True
    skeleton.save_state(session, attempt.id, state)
    await solve_api._append_event(
        session, attempt_id=attempt.id, kind="skeleton_finished", payload=summary
    )
    completed = await solve_api.complete_attempt(attempt_id, current, session)
    return ok({"summary": summary, "complete": completed.get("data", completed)})


@router.get("/billing")
async def billing_info(current: CurrentUser, session: DbSession) -> dict[str, Any]:
    """今天还剩几道免费、通行证状态与价格、题价."""
    await require_solve_enabled(session)
    data = await billing.billing_summary(session, current.user)
    await session.commit()
    return ok(data)


@router.post("/pass")
async def buy_pass(current: CurrentUser, session: DbSession) -> dict[str, Any]:
    """用 Credits 买一张考试季通行证（已有就顺延）."""
    await require_solve_enabled(session)
    bought = await billing.buy_pass(session, user=current.user)
    data = await billing.billing_summary(session, current.user)
    await session.commit()
    return ok({"bought": bought, "billing": data})
