"""Student surface of the Micro PBL domain (V2.3.0).

闭环：检索 → 开微 → 入戏（预判）→ 理思路 → 落子 → 交付 → 复习。

* 每个响应都由 ``services/pbl`` 的白名单投影产出，本层不直接序列化内容行。
* 判定尽量确定性；需要模型的两处（一句话、公式复核）失败时自动降级，永不 500。
* 模型调用前先 ``commit`` 归还连接，判完再锁行写状态：单 worker 部署里，等上游的
  十几秒不能占着数据库连接和行锁。
* 收费只有两处（相似题示范、路径评审），都在 ``billing`` 里先扣后发。
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.api.v1.ai import Gateway
from app.core.deps import DbSession, parse_uuid_param
from app.core.errors import BadRequest, Conflict, NotFound, ServiceUnavailable, TooManyRequests
from app.core.ratelimit import check_rate
from app.models.enums import PblSessionStatus
from app.models.pbl import (
    PblEvent,
    PblL4Unlock,
    PblMastery,
    PblMicro,
    PblPath,
    PblPathReview,
    PblSession,
    PblTakedown,
)
from app.schemas.common import ok
from app.services.access_service import check_ai_rate
from app.services.ai_gateway.gateway import GatewayEventKind
from app.services.ai_gateway.routing import NoChannelAvailable, RoutingMode
from app.services.ai_guard import screen
from app.services.config_service import get_config
from app.services.mastery_service import add_to_review_queue
from app.services.pbl import billing, coach, library, links, sessions
from app.services.pbl import settings as pbl_settings
from app.services.pbl.schema import DIFFICULTIES, DIMENSIONS
from app.services.scope import scope_from_context

__all__ = ["pbl_enabled", "router"]

logger = logging.getLogger("kbsite.api.pbl")

router = APIRouter(prefix="/pbl", tags=["pbl"])

_SSE_HEADERS = {"X-Accel-Buffering": "no", "Cache-Control": "no-store"}
_DEFAULT_COACH_LIMIT = 30
_COACH_LOG_KEEP = 20


class _Body(BaseModel):
    """Strict request base: unknown fields are a client bug, not extra data."""

    model_config = ConfigDict(extra="forbid")


class StartBody(_Body):
    """Start or resume; ``restart`` archives the current run (重做)."""

    restart: bool = False


class PredictionBody(_Body):
    """Act one: the guess and the one-tap self ratings."""

    text: str = Field(min_length=1, max_length=300)
    ratings: dict[str, Literal["new", "vague", "known"]] = Field(default_factory=dict, max_length=4)


class ThreadBody(_Body):
    """Act two canvas: placed order plus the 「用不上」 tray."""

    placed: list[str] = Field(default_factory=list, max_length=20)
    excluded: list[str] = Field(default_factory=list, max_length=20)


class StepBody(_Body):
    """Act three answer; its shape depends on the step kind."""

    answer: Any = None


class DeliverBody(_Body):
    """The closing sentence."""

    text: str = Field(min_length=1, max_length=1000)


class CoachBody(_Body):
    """One free question to the coach."""

    question: str = Field(min_length=1, max_length=600)
    persona: Literal["modeling", "solving", "expression"] | None = None
    #: v3.9.0：互动实验步里学生此刻的参数。教练拿到的结果由服务器按这组参数复算。
    sim_values: dict[str, float] | None = Field(default=None, max_length=8)


class RateBody(_Body):
    """Self-rated recall."""

    rating: Literal["good", "fuzzy", "forgot"]


class ReportBody(_Body):
    """Copyright complaint."""

    reason: str = Field(min_length=5, max_length=2000)
    contact: str = Field(min_length=3, max_length=200)


def _truthy(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return default


async def pbl_enabled(session: AsyncSession) -> bool:
    """Feature switch; on unless an operator turned it off."""
    return _truthy(await get_config(session, "pbl_enabled", default=True), True)


async def _require_enabled(session: AsyncSession) -> None:
    """404 when off, indistinguishable from a route that does not exist."""
    if not await pbl_enabled(session):
        raise NotFound("功能未开放")


async def _require_access(session: AsyncSession, current: CurrentUser) -> None:
    """Apply the operator's trial allow switch to every PBL route."""
    await pbl_settings.ensure_module_access(session, current.user)


async def _require_feature(session: AsyncSession, current: CurrentUser, feature: str) -> None:
    """Apply the per-feature trial permission and usage cap."""
    await pbl_settings.ensure_feature_access(session, current.user, feature)


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def _micro_head(bundle: sessions.Bundle) -> dict[str, Any]:
    """Public description of one micro (no answers, no card list)."""
    micro = bundle.micro
    return {
        "code": micro.code,
        "title": micro.title,
        "hook": micro.hook,
        "question": micro.question,
        "scenario_md": micro.scenario_md,
        "subject": micro.subject,
        "dimension": micro.dimension,
        "dimension_label": DIMENSIONS.get(micro.dimension, micro.dimension),
        "difficulty": micro.difficulty,
        "difficulty_label": DIFFICULTIES.get(micro.difficulty, micro.difficulty),
        "lang": micro.lang,
        "minutes": micro.minutes,
        "tags": list(micro.tags or []),
        "knowledge": [{"name": k.name, "brief": k.brief} for k in bundle.knowledge],
        "step_count": len(bundle.steps),
        "source": library.source_view(bundle.source, micro.source_ref),
    }


async def _run_payload(
    session: AsyncSession, current: CurrentUser, run: PblSession, bundle: sessions.Bundle
) -> dict[str, Any]:
    """The workspace payload shared by every session endpoint."""
    view = sessions.session_view(run, bundle)
    view["micro"] = await _micro_head(bundle)
    has_demo = bool(bundle.micro.demo_md)
    view["demo"] = (
        await billing.demo_offer(session, user_id=current.user.id, micro=bundle.micro)
        if has_demo
        else None
    )
    if run.status == PblSessionStatus.COMPLETED:
        cards = await library.load_cards(session, current.user.id)
        chapters = await links.find_chapters(
            session, scope_from_context(current), [k.name for k in bundle.knowledge]
        )
        mastery = {
            row.knowledge: row
            for row in (
                await session.execute(
                    select(PblMastery).where(
                        PblMastery.user_id == current.user.id,
                        PblMastery.knowledge.in_([k.name for k in bundle.knowledge]),
                    )
                )
            ).scalars()
        }
        view["summary"] = {
            "knowledge": [
                {
                    "name": k.name,
                    "brief": k.brief,
                    "before": mastery[k.name].baseline if k.name in mastery else None,
                    "after": mastery[k.name].state if k.name in mastery else None,
                    "next_review": (
                        due.isoformat()
                        if k.name in mastery and (due := mastery[k.name].due_at)
                        else None
                    ),
                    "chapters": links.public_chapters(chapters.get(k.name, [])),
                }
                for k in bundle.knowledge
            ],
            "sample": bundle.delivery["sample"],
            "next": library.related(cards, bundle.micro.id),
            "path": library.suggest_path(await library.published_paths(session), cards),
        }
    view["prices"] = await billing.prices(session)
    return view


# ---------------------------------------------------------------------------
# 检索
# ---------------------------------------------------------------------------


@router.get("/micros")
async def list_micros(
    current: CurrentUser,
    session: DbSession,
    q: str = Query(default="", max_length=60),
    subject: str | None = Query(default=None, max_length=32),
    dimension: str | None = Query(default=None, max_length=32),
    difficulty: str | None = Query(default=None, max_length=16),
    knowledge: str | None = Query(default=None, max_length=80),
    lang: str | None = Query(default=None, max_length=16),
    progress: Literal["new", "active", "done"] | None = None,
    max_minutes: int | None = Query(default=None, ge=5, le=60),
    sort: Literal["recommend", "new", "easy", "short"] = "recommend",
    page: int = Query(default=1, ge=1, le=200),
    size: int = Query(default=24, ge=1, le=60),
) -> dict[str, Any]:
    """Search the published library, ranked for this learner."""
    await _require_enabled(session)
    await _require_access(session, current)
    cards = await library.load_cards(session, current.user.id)
    hits = library.search(
        cards,
        q=q,
        subject=subject,
        dimension=dimension,
        difficulty=difficulty,
        knowledge=knowledge,
        lang=lang,
        progress=progress,
        max_minutes=max_minutes,
        sort=sort,
    )
    if page == 1:
        await library.record_browse(session, current.user.id, q=q)
        await session.commit()
    return ok(
        {
            "items": [c.as_dict() for c in hits[(page - 1) * size : page * size]],
            "meta": {
                "page": page,
                "size": size,
                "total": len(hits),
                "pages": max(1, -(-len(hits) // size)),
            },
        }
    )


@router.get("/facets")
async def get_facets(current: CurrentUser, session: DbSession) -> dict[str, Any]:
    """Filter counts over the whole library."""
    await _require_enabled(session)
    await _require_access(session, current)
    return ok(library.facets(await library.load_cards(session, current.user.id)))


@router.get("/micros/{code}")
async def get_micro(code: str, current: CurrentUser, session: DbSession) -> dict[str, Any]:
    """One micro before starting it, with this learner's history."""
    await _require_enabled(session)
    await _require_access(session, current)
    bundle = await sessions.load_bundle(session, code=code)
    runs = (
        await session.execute(
            select(PblSession.id, PblSession.status, PblSession.act, PblSession.completed_at)
            .where(
                PblSession.user_id == current.user.id,
                PblSession.micro_id == bundle.micro.id,
                PblSession.deleted_at.is_(None),
            )
            .order_by(PblSession.created_at.desc())
        )
    ).all()
    active = next((r for r in runs if r.status == PblSessionStatus.ACTIVE), None)
    done = [r for r in runs if r.status == PblSessionStatus.COMPLETED]
    cards = await library.load_cards(session, current.user.id)
    return ok(
        {
            **await _micro_head(bundle),
            "active": {"id": str(active.id), "act": active.act} if active else None,
            "last_completed": str(done[0].id) if done else None,
            "completed_count": len(done),
            "related": library.related(cards, bundle.micro.id),
            "copyright_contact": await get_config(session, "copyright_contact", default="") or "",
        }
    )


@router.post("/micros/{code}/report")
async def report_micro(
    code: str, body: ReportBody, current: CurrentUser, request: Request, session: DbSession
) -> dict[str, Any]:
    """File a copyright complaint against one micro."""
    await _require_enabled(session)
    await _require_access(session, current)
    await check_rate("pbl_report", request, "rate_limit_send_code", identifier=str(current.user.id))
    bundle = await sessions.load_bundle(session, code=code)
    case = PblTakedown(
        micro_id=bundle.micro.id,
        micro_title=f"{bundle.micro.title}（{bundle.micro.code}）",
        reporter_id=current.user.id,
        contact=body.contact.strip(),
        reason=body.reason.strip(),
    )
    session.add(case)
    await session.flush()
    await session.commit()
    return ok({"id": str(case.id)})


# ---------------------------------------------------------------------------
# 学习会话
# ---------------------------------------------------------------------------


@router.post("/micros/{code}/sessions")
async def start(
    code: str, body: StartBody, current: CurrentUser, session: DbSession
) -> dict[str, Any]:
    """Resume the active run or open a new one."""
    await _require_enabled(session)
    await _require_access(session, current)
    bundle = await sessions.load_bundle(session, code=code)
    active_id = None
    if not body.restart:
        active_id = await session.scalar(
            select(PblSession.id).where(
                PblSession.user_id == current.user.id,
                PblSession.micro_id == bundle.micro.id,
                PblSession.status == PblSessionStatus.ACTIVE,
                PblSession.deleted_at.is_(None),
            )
        )
    fresh = active_id is None
    if fresh:
        await _require_feature(session, current, "start")
    run = await sessions.start_session(
        session, user_id=current.user.id, bundle=bundle, restart=body.restart
    )
    if fresh:
        await billing.charge_feature(
            session,
            user_id=current.user.id,
            feature="start",
            ref_key=f"pbl:{current.user.id}:start:{run.id}",
            detail={"micro": bundle.micro.code, "title": bundle.micro.title},
            what="开始这个微项目",
        )
    await session.commit()
    return ok(await _run_payload(session, current, run, bundle))


async def _open(
    session: AsyncSession, current: CurrentUser, session_id: str, *, lock: bool
) -> tuple[PblSession, sessions.Bundle]:
    """Resolve ``(run, micro)``; a taken-down micro becomes 404 mid-run."""
    await _require_enabled(session)
    await _require_access(session, current)
    run = await sessions.load_session(
        session, current.user.id, parse_uuid_param(session_id, what="session_id"), lock=lock
    )
    return run, await sessions.load_bundle(session, micro_id=run.micro_id)


@router.get("/sessions/{session_id}")
async def get_session(session_id: str, current: CurrentUser, session: DbSession) -> dict[str, Any]:
    """Reload one run."""
    run, bundle = await _open(session, current, session_id, lock=False)
    return ok(await _run_payload(session, current, run, bundle))


@router.post("/sessions/{session_id}/prediction")
async def predict(
    session_id: str, body: PredictionBody, current: CurrentUser, session: DbSession
) -> dict[str, Any]:
    """Close act one."""
    run, bundle = await _open(session, current, session_id, lock=True)
    await _require_feature(session, current, "predict")
    await sessions.set_prediction(session, run, bundle, text=body.text, ratings=dict(body.ratings))
    await billing.charge_feature(
        session,
        user_id=current.user.id,
        feature="predict",
        ref_key=f"pbl:{current.user.id}:{run.id}:predict",
        detail={"step": "predict"},
        what="提交预判",
    )
    await session.commit()
    return ok(await _run_payload(session, current, run, bundle))


@router.put("/sessions/{session_id}/thread")
async def save_thread(
    session_id: str, body: ThreadBody, current: CurrentUser, session: DbSession
) -> dict[str, Any]:
    """Autosave the canvas without judging it."""
    run, bundle = await _open(session, current, session_id, lock=True)
    sessions.save_thread(run, bundle, placed=body.placed, excluded=body.excluded)
    await session.commit()
    return ok({"saved": True})


@router.post("/sessions/{session_id}/thread/check")
async def check_thread(
    session_id: str, body: ThreadBody, current: CurrentUser, session: DbSession
) -> dict[str, Any]:
    """Judge the line of reasoning; returns the refreshed run when it passes."""
    run, bundle = await _open(session, current, session_id, lock=True)
    await _require_feature(session, current, "thread_check")
    result = sessions.check_thread(session, run, bundle, placed=body.placed, excluded=body.excluded)
    checks = int((run.thread_state or {}).get("checks", 0))
    await billing.charge_feature(
        session,
        user_id=current.user.id,
        feature="thread_check",
        ref_key=f"pbl:{current.user.id}:{run.id}:thread_check:{checks}",
        detail={"code": result.get("code", "")},
        what="检查思路",
    )
    await session.commit()
    if result["passed"]:
        result["session"] = await _run_payload(session, current, run, bundle)
    return ok(result)


@router.post("/sessions/{session_id}/steps/{step_id}/check")
async def check_step(
    session_id: str,
    step_id: str,
    body: StepBody,
    current: CurrentUser,
    gateway: Gateway,
    session: DbSession,
) -> dict[str, Any]:
    """Judge one step: evaluate first (no lock held), then apply under the lock."""
    run, bundle = await _open(session, current, session_id, lock=False)
    step = sessions.current_step(run, bundle)
    if run.act < 3 or step is None or step["id"] != step_id:
        raise Conflict("这一步已经完成，进度已更新")
    step = sessions.resolve_step(run, step)
    await _require_feature(session, current, "step_check")
    use_model = sessions.judge_allowed(run)
    await session.commit()
    outcome = await sessions.evaluate_step(
        session, gateway, bundle=bundle, step=step, answer=body.answer, use_model=use_model
    )
    run = await sessions.load_session(session, current.user.id, run.id, lock=True)
    if outcome["verdict"] != "unreadable":
        attempts = int(((run.steps_state or {}).get(step_id) or {}).get("attempts", 0)) + 1
        await billing.charge_feature(
            session,
            user_id=current.user.id,
            feature="step_check",
            ref_key=f"pbl:{current.user.id}:{run.id}:step_check:{step_id}:{attempts}",
            detail={"step": step_id, "attempt": attempts},
            what="检查这一步",
        )
    result = sessions.submit_step(
        session, run, bundle, step=step, answer=body.answer, outcome=outcome
    )
    await session.commit()
    if result["passed"]:
        result["session"] = await _run_payload(session, current, run, bundle)
    return ok(result)


@router.post("/sessions/{session_id}/steps/{step_id}/defer")
async def defer_step(
    session_id: str, step_id: str, current: CurrentUser, session: DbSession
) -> dict[str, Any]:
    """Carry an unsolved step forward."""
    run, bundle = await _open(session, current, session_id, lock=True)
    sessions.defer_step(session, run, bundle, step_id)
    await session.commit()
    return ok(await _run_payload(session, current, run, bundle))


@router.post("/sessions/{session_id}/steps/{step_id}/skip")
async def skip_step(
    session_id: str, step_id: str, current: CurrentUser, session: DbSession
) -> dict[str, Any]:
    """Skip an optional challenge step (v4.0.0); never lowers the mastery grade."""
    run, bundle = await _open(session, current, session_id, lock=True)
    sessions.skip_step(session, run, bundle, step_id)
    await session.commit()
    return ok(await _run_payload(session, current, run, bundle))


@router.post("/sessions/{session_id}/steps/{step_id}/answer")
async def reveal_step_answer(
    session_id: str,
    step_id: str,
    current: CurrentUser,
    session: DbSession,
) -> dict[str, Any]:
    """Reveal one unlocked step's reference answer; never advances the run."""
    run, bundle = await _open(session, current, session_id, lock=True)
    step = next((item for item in bundle.steps if item["id"] == step_id), None)
    if step is None:
        raise NotFound("这一步不存在")
    visible = False
    for prior in bundle.steps:
        if prior["id"] == step_id:
            visible = True
            break
        state = (run.steps_state or {}).get(prior["id"]) or {}
        if state.get("status", "open") == "open":
            break
    if run.act < 3 or not visible:
        raise Conflict("这一步还没有解锁")
    state = dict((run.steps_state or {}).get(step_id) or {})
    already_viewed = bool(state.get("answer_viewed"))
    if not already_viewed:
        await _require_feature(session, current, "step_answer")
    state["answer_viewed"] = True
    run.steps_state = {**(run.steps_state or {}), step_id: state}
    if not already_viewed:
        sessions.add_event(session, current.user.id, "step_answer_viewed", run=run, step=step_id)
    charged = await billing.charge_feature(
        session,
        user_id=current.user.id,
        feature="step_answer",
        ref_key=f"pbl:{current.user.id}:{run.id}:step_answer:{step_id}",
        detail={"step": step_id, "title": step["title"]},
        what="查看这一步的答案",
    )
    view = await _run_payload(session, current, run, bundle)
    await session.commit()
    return ok(
        {
            "answer_md": sessions.answer_view(bundle.micro.code, step),
            "credits": charged,
            "session": view,
        }
    )


@router.post("/sessions/{session_id}/help")
async def ask_hint(session_id: str, current: CurrentUser, session: DbSession) -> dict[str, Any]:
    """Next rung of the authored hint ladder; free, works without any model."""
    run, bundle = await _open(session, current, session_id, lock=True)
    await _require_feature(session, current, "hint")
    result = sessions.give_help(session, run, bundle)
    await billing.charge_feature(
        session,
        user_id=current.user.id,
        feature="hint",
        ref_key=f"pbl:{current.user.id}:{run.id}:help:{run.help_count}",
        detail={"step": result.get("step"), "level": result.get("level")},
        what="查看提示",
    )
    result["demo_ready"] = bool(bundle.micro.demo_md) and run.help_count >= sessions.DEMO_MIN_HELPS
    await session.commit()
    return ok(result)


@router.post("/sessions/{session_id}/demo")
async def open_demo(session_id: str, current: CurrentUser, session: DbSession) -> dict[str, Any]:
    """Unlock (or reopen) the walkthrough of a similar problem."""
    run, bundle = await _open(session, current, session_id, lock=True)
    await _require_feature(session, current, "l4_demo")
    if not bundle.micro.demo_md:
        raise NotFound("这个微项目没有配相似题示范")
    owned = await session.scalar(
        select(PblL4Unlock.id).where(
            PblL4Unlock.user_id == current.user.id, PblL4Unlock.micro_id == bundle.micro.id
        )
    )
    if owned is None and run.help_count < sessions.DEMO_MIN_HELPS:
        raise BadRequest(
            f"先自己试试：看过 {sessions.DEMO_MIN_HELPS} 次提示之后，示范才会打开。"
            "例子在你卡过之后才真正有用。"
        )
    unlock = await billing.unlock_demo(session, user=current.user, micro=bundle.micro)
    if owned is None:
        sessions.add_event(
            session, current.user.id, "demo", run=run, free=unlock.free, credits=unlock.credits
        )
    demo_md = bundle.micro.demo_md
    paid = {"free": unlock.free, "credits": 0 if owned is not None else unlock.credits}
    # 提交成功之后才把内容交出去：扣费与下发要么都发生，要么都不发生。
    await session.commit()
    return ok({"demo_md": demo_md, **paid})


@router.post("/sessions/{session_id}/deliver")
async def deliver(
    session_id: str, body: DeliverBody, current: CurrentUser, gateway: Gateway, session: DbSession
) -> dict[str, Any]:
    """Judge the closing sentence and, when it holds, finish the run."""
    run, bundle = await _open(session, current, session_id, lock=False)
    if run.status != PblSessionStatus.ACTIVE:
        raise Conflict("这一轮已经交付过了")
    if run.act < 3 or sessions.current_step(run, bundle) is not None:
        raise Conflict("还有步骤没走完，走完再来写这句话")
    await _require_feature(session, current, "delivery")
    use_model = sessions.judge_allowed(run)
    spec = bundle.delivery
    question = f"{bundle.micro.question}\n{spec['prompt']}"
    await session.commit()
    outcome = await coach.judge_text(
        session,
        gateway,
        question=question,
        text=body.text,
        keywords=spec["keywords"],
        sample=spec["sample"],
        use_model=use_model,
    )
    await billing.charge_feature(
        session,
        user_id=current.user.id,
        feature="delivery",
        ref_key=f"pbl:{current.user.id}:{run.id}:delivery:{uuid.uuid4().hex}",
        detail={"text_length": len(body.text)},
        what="提交交付",
    )
    run = await sessions.load_session(session, current.user.id, run.id, lock=True)
    result = await sessions.deliver(session, run, bundle, text=body.text, outcome=outcome)
    if result["completed"] and result["grade"] != "green":
        await _queue_in_books(session, current, bundle)
    await session.commit()
    if result["completed"]:
        result["session"] = await _run_payload(session, current, run, bundle)
    return ok(result)


async def _queue_in_books(
    session: AsyncSession, current: CurrentUser, bundle: sessions.Bundle
) -> None:
    """Feed shaky knowledge into the review queue of the book that teaches it.

    这是微项目与「我的学习」之间唯一的接缝：下一次在那本书里做专项训练，这个概念
    会被优先出题。没有对应的书就什么也不做。
    """
    chapters = await links.find_chapters(
        session, scope_from_context(current), [k.name for k in bundle.knowledge]
    )
    for name, hits in chapters.items():
        await add_to_review_queue(
            session,
            user_id=current.user.id,
            space_id=hits[0]["space_id"],
            concept_name=name,
            chapter=hits[0]["title"],
        )


# ---------------------------------------------------------------------------
# 教练
# ---------------------------------------------------------------------------


async def _coach_limit(session: AsyncSession) -> int:
    raw = await get_config(session, "pbl_coach_limit", default=_DEFAULT_COACH_LIMIT)
    try:
        return max(1, min(200, int(raw)))
    except (TypeError, ValueError):
        return _DEFAULT_COACH_LIMIT


def _sim_facts(step: dict[str, Any], chosen: dict[str, float] | None) -> str:
    """An experiment in words: what can be tuned, the goals, and the learner's current result.

    结果由服务器按学生发来的参数复算；能达标的参考参数不进上下文。
    """
    from app.services.pbl.judge import format_metric, sim_values
    from app.services.pbl.sim import evaluate, model_for

    model = model_for(step)
    knobs = "、".join(
        f"{p['label']}（{format_metric(p['min'])}~{format_metric(p['max'])}{p['unit']}）"
        for p in step["params"]
    )
    goals = "；".join(g["label"] for g in step["goals"])
    lines = [f"可调：{knobs}", f"达标条件：{goals}"]
    values = sim_values(step, {"values": chosen}) if chosen else None
    if values is not None:
        metrics, missed = evaluate(step, values)
        mine = "、".join(
            f"{p['label']}={format_metric(values[p['id']])}{p['unit']}" for p in step["params"]
        )
        shown = "、".join(
            f"{m.label}={format_metric(metrics[m.id])}{m.unit}" for m in model.metrics
        )
        left = "、".join(g["label"] for g in step["goals"] if g["id"] in missed) or "（全部达标）"
        lines += [f"他现在的参数：{mine}", f"服务器算出的结果：{shown}", f"还没达标：{left}"]
    return "\n".join(lines)


def _stage_facts(
    run: PblSession, bundle: sessions.Bundle, sim_values: dict[str, float] | None = None
) -> dict[str, str]:
    """What the coach may know: the learner's side of the table, no answers."""
    if run.act <= 1:
        stage, current, hints = "第一幕：读情境、写预判", bundle.micro.question, ""
    elif run.act == 2:
        titles = {c["id"]: c["title"] for c in [*bundle.thread["blocks"], *bundle.thread["decoys"]]}
        state = run.thread_state or {}
        placed = " → ".join(titles[c] for c in state.get("placed", []) if c in titles)
        aside = "、".join(titles[c] for c in state.get("excluded", []) if c in titles)
        stage = "第二幕：把思路卡片排成一条能走通的路"
        current = (
            f"要回答的问题：{bundle.micro.question}\n全部卡片：{'、'.join(titles.values())}\n"
            f"他现在的顺序：{placed or '（还没放）'}\n他觉得用不上：{aside or '（还没放）'}"
        )
        hints = "倒着问：要得到最后的结果，前一步必须先有什么？"
    else:
        step = sessions.current_step(run, bundle)
        if step is None:
            stage, current = "第三幕收尾：写一句交付", bundle.delivery["prompt"]
            hints = "用了什么、凭什么能用、结论在什么条件下成立"
        else:
            step = sessions.resolve_step(run, step)
            stage = f"第三幕：落子，正在做「{step['title']}」"
            current = step["prompt_md"]
            if step["kind"] in ("explain", "calc_verify", "diagnose", "predict", "formula_sim", "fit"):
                from app.services.pbl import kinds_v4

                current = f"{kinds_v4.facts(step)}\n题目：{current}"
            if step["kind"] == "sim":
                # 实验数据放前面：教练上下文按字数截断，题面可以少，学生的结果不能丢。
                current = f"{_sim_facts(step, sim_values)}\n题目：{current}"
            hints = "；".join(step["hints"][:3])
    return {
        "scenario": bundle.micro.scenario_md,
        "stage": stage,
        "current": current,
        "hints": hints,
        "prediction": run.prediction,
    }


@router.post("/sessions/{session_id}/coach")
async def ask_coach(
    session_id: str, body: CoachBody, current: CurrentUser, gateway: Gateway, session: DbSession
) -> StreamingResponse:
    """Free-form question, streamed (SSE). Degrades to honest fixed text."""
    run, bundle = await _open(session, current, session_id, lock=True)
    await _require_feature(session, current, "coach")
    if not _truthy(await get_config(session, "pbl_coach_enabled", default=True), True):
        raise ServiceUnavailable("教练提问暂时关闭，可以继续使用分级提示")
    limit = await _coach_limit(session)
    if run.coach_count >= limit:
        raise TooManyRequests(f"这个微项目里已经问了 {limit} 次，先用提示把这一步走完吧")
    persona = coach.pick_persona(run.act, body.persona)
    question = body.question.strip()
    blocked = screen(question)
    if blocked is not None:
        # 不调模型、不扣 Credits，也不占这个微项目的提问次数。
        await session.rollback()
        await check_ai_rate(current.user)
        return StreamingResponse(
            _fixed_reply(blocked),
            media_type="text/event-stream; charset=utf-8",
            headers=_SSE_HEADERS,
        )
    run_id, user_id = run.id, current.user.id
    channel_id = await pbl_settings.ai_channel_id(session)
    prefs: dict[str, Any] = {"preferred_channel_id": channel_id} if channel_id else {}

    try:
        await gateway.ensure_available(RoutingMode.CHAT, **prefs)
    except NoChannelAvailable:
        await session.rollback()
        return StreamingResponse(
            _fixed_reply(coach.COACH_FALLBACK),
            media_type="text/event-stream; charset=utf-8",
            headers=_SSE_HEADERS,
        )

    from app.services.access_service import bump_ai_usage
    from app.services.ai_content_service import record_user_input

    await bump_ai_usage(session, current.user)
    await billing.charge_feature(
        session,
        user_id=user_id,
        feature="coach",
        ref_key=f"pbl:{user_id}:{run_id}:coach:{run.coach_count + 1}",
        detail={"act": run.act, "persona": persona},
        what="问教练",
    )
    messages = await coach.build_coach_messages(
        session,
        persona=persona,
        facts=_stage_facts(run, bundle, body.sim_values),
        history=list(run.coach_log or []),
        question=question,
        subject=bundle.micro.subject,
    )
    run.coach_count += 1
    sessions.add_event(session, user_id, "coach", run=run, act=run.act, persona=persona)
    message_id = await record_user_input(
        session,
        user_id=user_id,
        space_id=None,
        mode="pbl",
        content=question,
        chapter=bundle.micro.title,
        round_id=str(run_id),
    )
    await session.commit()

    async def _body() -> AsyncIterator[str]:
        parts: list[str] = []
        failed = False
        try:
            async for event in gateway.stream(
                mode=RoutingMode.CHAT,
                messages=messages,
                request_id=uuid.uuid4().hex,
                enable_thinking=False,
                **prefs,
            ):
                if event.kind is GatewayEventKind.DELTA:
                    parts.append(event.text)
                    yield _sse({"type": "delta", "text": event.text})
                elif event.kind is GatewayEventKind.QUEUED:
                    yield _sse({"type": "queued"})
                elif event.kind is GatewayEventKind.ERROR:
                    failed = True
        except Exception:
            logger.exception("pbl 教练流异常 user=%s", user_id)
            failed = True
        if failed or not "".join(parts).strip():
            tail = coach.COACH_FALLBACK if not parts else "\n\n（连接中断了，可以再问一次）"
            parts.append(tail)
            yield _sse({"type": "delta", "text": tail})
        await _store_reply(run_id, message_id, persona, question, "".join(parts))
        yield _sse({"type": "done"})

    return StreamingResponse(
        _body(), media_type="text/event-stream; charset=utf-8", headers=_SSE_HEADERS
    )


async def _fixed_reply(text: str) -> AsyncIterator[str]:
    yield _sse({"type": "delta", "text": text})
    yield _sse({"type": "done"})


async def _store_reply(
    run_id: uuid.UUID, message_id: uuid.UUID | None, persona: str, question: str, reply: str
) -> None:
    """Persist one turn on an independent session (the request's is closed)."""
    from app.db.session import get_session_factory
    from app.services.ai_content_service import record_ai_reply

    try:
        async with get_session_factory()() as own:
            row = (
                await own.execute(
                    select(PblSession).where(PblSession.id == run_id).with_for_update()
                )
            ).scalar_one_or_none()
            if row is not None:
                turn = {"q": question, "a": reply[:2000], "persona": persona}
                row.coach_log = [*list(row.coach_log or []), turn][-_COACH_LOG_KEEP:]
            await record_ai_reply(own, message_id=message_id, reply=reply)
            await own.commit()
    except Exception:
        logger.warning("pbl 教练回复落库失败 run=%s", run_id, exc_info=True)


# ---------------------------------------------------------------------------
# 我的进度、复习、错步回练
# ---------------------------------------------------------------------------


@router.get("/me")
async def my_progress(current: CurrentUser, session: DbSession) -> dict[str, Any]:
    """Everything the personal corner needs in one call."""
    await _require_enabled(session)
    await _require_access(session, current)
    uid = current.user.id
    active = (
        await session.execute(
            select(PblSession, PblMicro)
            .join(PblMicro, PblMicro.id == PblSession.micro_id)
            .where(
                PblSession.user_id == uid,
                PblSession.status == PblSessionStatus.ACTIVE,
                PblSession.deleted_at.is_(None),
                PblMicro.status == "published",
            )
            .order_by(PblSession.updated_at.desc())
            .limit(6)
        )
    ).all()
    mastery = (
        (
            await session.execute(
                select(PblMastery)
                .where(PblMastery.user_id == uid, PblMastery.deleted_at.is_(None))
                .order_by(PblMastery.updated_at.desc())
                .limit(100)
            )
        )
        .scalars()
        .all()
    )
    completed = int(
        await session.scalar(
            select(func.count(func.distinct(PblSession.micro_id))).where(
                PblSession.user_id == uid,
                PblSession.status == PblSessionStatus.COMPLETED,
                PblSession.deleted_at.is_(None),
            )
        )
        or 0
    )
    due = await sessions.due_cards(session, uid)
    retries = await sessions.retry_items(session, uid)
    return ok(
        {
            "active": [
                {
                    "session_id": str(run.id),
                    "code": micro.code,
                    "title": micro.title,
                    "question": micro.question,
                    "act": run.act,
                    "steps_done": sum(
                        1
                        for key, state in (run.steps_state or {}).items()
                        if not key.startswith("_") and state.get("status") != "open"
                    ),
                    "step_count": len(micro.content.get("steps", [])),
                    "updated_at": run.updated_at.isoformat(),
                }
                for run, micro in active
            ],
            "mastery": [
                {
                    "knowledge": row.knowledge,
                    "before": row.baseline,
                    "state": row.state,
                    "due_at": row.due_at.isoformat() if row.due_at else None,
                }
                for row in mastery
            ],
            "completed": completed,
            "due_count": len(due),
            "retry_count": len(retries),
        }
    )


@router.get("/reviews")
async def list_reviews(current: CurrentUser, session: DbSession) -> dict[str, Any]:
    """Due recall cards and the steps worth doing again."""
    await _require_enabled(session)
    await _require_access(session, current)
    upcoming = (
        await session.execute(
            select(PblMastery.knowledge, PblMastery.due_at, PblMastery.state)
            .where(
                PblMastery.user_id == current.user.id,
                PblMastery.deleted_at.is_(None),
                PblMastery.due_at > func.now(),
            )
            .order_by(PblMastery.due_at)
            .limit(20)
        )
    ).all()
    return ok(
        {
            "cards": await sessions.due_cards(session, current.user.id),
            "retries": await sessions.retry_items(session, current.user.id),
            "upcoming": [
                {"knowledge": k, "due_at": due.isoformat(), "state": state}
                for k, due, state in upcoming
            ],
        }
    )


@router.post("/reviews/{card_id}/rate")
async def rate_review(
    card_id: str, body: RateBody, current: CurrentUser, session: DbSession
) -> dict[str, Any]:
    """Reschedule one card."""
    await _require_enabled(session)
    await _require_access(session, current)
    result = await sessions.rate_card(
        session, current.user.id, parse_uuid_param(card_id, what="card_id"), body.rating
    )
    await session.commit()
    return ok(result)


@router.post("/sessions/{session_id}/retries/{step_id}")
async def retry_step(
    session_id: str,
    step_id: str,
    body: StepBody,
    current: CurrentUser,
    gateway: Gateway,
    session: DbSession,
) -> dict[str, Any]:
    """Judge a re-practised step of a finished run."""
    run, bundle = await _open(session, current, session_id, lock=False)
    step = next((s for s in bundle.steps if s["id"] == step_id), None)
    if step is None or run.status != PblSessionStatus.COMPLETED:
        raise NotFound("没有找到这道回练")
    await _require_feature(session, current, "retry")
    use_model = sessions.judge_allowed(run)
    await session.commit()
    outcome = await sessions.evaluate_step(
        session, gateway, bundle=bundle, step=step, answer=body.answer, use_model=use_model
    )
    run = await sessions.load_session(session, current.user.id, run.id, lock=True)
    if outcome["verdict"] != "unreadable":
        await billing.charge_feature(
            session,
            user_id=current.user.id,
            feature="retry",
            ref_key=f"pbl:{current.user.id}:{run.id}:retry:{step_id}:{uuid.uuid4().hex}",
            detail={"step": step_id},
            what="错步回练",
        )
    result = sessions.submit_retry(session, run, step=step, outcome=outcome)
    await session.commit()
    return ok(result)


# ---------------------------------------------------------------------------
# 路径
# ---------------------------------------------------------------------------


async def _load_path(session: AsyncSession, code: str) -> PblPath:
    path = (
        await session.execute(
            select(PblPath).where(PblPath.code == code, PblPath.published.is_(True))
        )
    ).scalar_one_or_none()
    if path is None:
        raise NotFound("这条路径不存在，或者已经下线")
    return path


@router.get("/paths")
async def list_paths(current: CurrentUser, session: DbSession) -> dict[str, Any]:
    """Published paths with this learner's progress."""
    await _require_enabled(session)
    await _require_access(session, current)
    cards = await library.load_cards(session, current.user.id)
    views = [library.path_view(p, cards) for p in await library.published_paths(session)]
    return ok({"items": [v for v in views if v["total"] >= 2]})


@router.get("/paths/{code}")
async def get_path(code: str, current: CurrentUser, session: DbSession) -> dict[str, Any]:
    """One path; a finished one also maps its knowledge back to the reader's books."""
    await _require_enabled(session)
    await _require_access(session, current)
    path = await _load_path(session, code)
    view = library.path_view(path, await library.load_cards(session, current.user.id))
    reviews = (
        (
            await session.execute(
                select(PblPathReview)
                .where(
                    PblPathReview.user_id == current.user.id,
                    PblPathReview.path_id == path.id,
                    PblPathReview.status == "done",
                )
                .order_by(PblPathReview.seq.desc())
            )
        )
        .scalars()
        .all()
    )
    states = dict(
        (
            await session.execute(
                select(PblMastery.knowledge, PblMastery.state).where(
                    PblMastery.user_id == current.user.id,
                    PblMastery.deleted_at.is_(None),
                    PblMastery.knowledge.in_(view["knowledge"]),
                )
            )
        )
        .tuples()
        .all()
    )
    chapters = await links.find_chapters(session, scope_from_context(current), view["knowledge"])
    view["checklist"] = [
        {
            "knowledge": name,
            "state": states.get(name),
            "chapters": links.public_chapters(chapters.get(name, [])),
        }
        for name in view["knowledge"]
    ]
    view["reviews"] = [
        {"seq": r.seq, "content_md": r.content_md, "at": r.created_at.isoformat()} for r in reviews
    ]
    view["review_price"] = (await billing.prices(session))["path_review"]
    view["review_left"] = max(0, billing.REVIEW_CAP - len(reviews))
    return ok(view)


async def _review_material(
    session: AsyncSession, user_id: uuid.UUID, path: PblPath, codes: list[str]
) -> str:
    """The learner's own words, which are all the reviewer may comment on."""
    rows = (
        await session.execute(
            select(PblMicro, PblSession)
            .join(PblSession, PblSession.micro_id == PblMicro.id)
            .where(
                PblMicro.code.in_(codes),
                PblSession.user_id == user_id,
                PblSession.status == PblSessionStatus.COMPLETED,
                PblSession.deleted_at.is_(None),
            )
            .order_by(PblSession.completed_at.desc())
        )
    ).all()
    parts = [f"路径：{path.title}"]
    seen: set[uuid.UUID] = set()
    for micro, run in rows:
        if micro.id in seen:
            continue
        seen.add(micro.id)
        titles = {s["id"]: s["title"] for s in micro.content.get("steps", [])}
        stuck = [
            titles[key]
            for key, state in (run.steps_state or {}).items()
            if key in titles and (state.get("status") == "deferred" or state.get("attempts", 0) > 2)
        ]
        parts.append(
            f"\n## {micro.title}\n问题：{micro.question}\n他的预判：{run.prediction}\n"
            f"他的交付句：{run.delivery}\n求助 {run.help_count} 次；"
            f"反复试过的步骤：{'、'.join(stuck) or '无'}"
        )
    return "\n".join(parts)


@router.post("/paths/{code}/review")
async def review_path(
    code: str, current: CurrentUser, gateway: Gateway, session: DbSession
) -> dict[str, Any]:
    """Paid long-form review of a finished path: charge, write, refund on failure."""
    await _require_enabled(session)
    await _require_access(session, current)
    await _require_feature(session, current, "path_review")
    path = await _load_path(session, code)
    view = library.path_view(path, await library.load_cards(session, current.user.id))
    if not view["completed"]:
        raise BadRequest("走完这条路径上的全部微项目，就可以做结项评审了")
    try:
        await gateway.ensure_available(RoutingMode.SOLVE)
    except NoChannelAvailable as exc:
        raise ServiceUnavailable("评审暂时不可用，没有扣除 Credits，请稍后再试") from exc
    material = await _review_material(
        session, current.user.id, path, [i["code"] for i in view["items"]]
    )
    review = await billing.open_review(session, user=current.user, path=path)
    session.add(PblEvent(user_id=current.user.id, kind="path_review", payload={"path": path.code}))
    review_id = review.id
    await session.commit()

    text = await coach.write_path_review(session, gateway, material=material)
    stored = await session.get(PblPathReview, review_id, with_for_update=True)
    if stored is None or stored.status != "pending":
        raise ServiceUnavailable("评审没有生成成功，Credits 已退回，请稍后再试")
    done = await billing.finish_review(session, stored, text)
    await session.commit()
    if not done:
        raise ServiceUnavailable("评审没有生成成功，Credits 已退回，请稍后再试")
    return ok(
        {"seq": stored.seq, "content_md": stored.content_md, "at": stored.created_at.isoformat()}
    )
