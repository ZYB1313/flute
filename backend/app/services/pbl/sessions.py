"""The three-act state machine, the help ladder, mastery and spaced review.

状态只由服务端推进：前端交「我摆成了这样」「我写了这个」，服务端回「通过 / 一句
追问」，并决定下一步解锁什么。因此刷新、换设备、两个标签页看到的是同一份进度，
求助层级与示范解锁条件也不可能被前端伪造。

几条不变量：

* **不死胡同**。每一步连错三次或看到第三层提示后，都可以「先带着走」；交付句连续
  三次被判空泛也能收尾。代价如实体现在掌握度上，而不是把人关在门外。
* **后面的步骤不提前下发**。第三步的题面常常写着第二步的结果。
* **判不了就放行**。符号判定没把握、模型不在线，都不能算学生错。
* 会话行的修改都先 ``FOR UPDATE``；模型调用在取锁之前完成，不占着锁等上游。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, Conflict, NotFound
from app.models.enums import PblMicroStatus, PblSessionStatus
from app.models.pbl import (
    ContentSource,
    PblEvent,
    PblMastery,
    PblMicro,
    PblMicroKnowledge,
    PblSession,
)
from app.services.pbl import coach, judge
from app.services.pbl.projection import answer_view, private_ids, public_id, step_view, thread_view

__all__ = [
    "DEMO_MIN_HELPS",
    "INTERVAL_DAYS",
    "Bundle",
    "add_event",
    "answer_view",
    "check_thread",
    "current_step",
    "defer_step",
    "deliver",
    "due_cards",
    "evaluate_step",
    "give_help",
    "judge_allowed",
    "load_bundle",
    "load_session",
    "rate_card",
    "retry_items",
    "save_thread",
    "session_view",
    "set_prediction",
    "start_session",
    "submit_retry",
    "submit_step",
]

#: 间隔复习（天）。规划 §8.1「按遗忘曲线提醒，不按日历事件」。
INTERVAL_DAYS: Final[tuple[int, ...]] = (1, 3, 7, 16, 35)
#: 示范在求助满这么多次后才出现（样例效应：先试过，例子才有用）。
DEMO_MIN_HELPS: Final[int] = 3
#: 连错这么多次，允许「先带着走」。
_DEFER_ATTEMPTS: Final[int] = 3
#: 每会话的模型判定预算；用完改走关键词档位，不拦学生。
_JUDGE_BUDGET: Final[int] = 20
_MAX_SESSIONS_PER_MICRO: Final[int] = 30
_MAX_ANSWER_BYTES: Final[int] = 6000
_FINISHED: Final[frozenset[str]] = frozenset({"done", "waived", "deferred", "skipped"})
#: steps_state 里的保留键（以下划线开头，不是步骤）：开课时解析好的跨课传值。
_CARRY_KEY: Final[str] = "_carry"
_RATING_STATE: Final[dict[str, str]] = {"new": "red", "vague": "yellow", "known": "green"}
_DELIVERY_KEY: Final[str] = "_delivery"


@dataclass(slots=True)
class Bundle:
    """One micro with the rows every endpoint needs next to it."""

    micro: PblMicro
    knowledge: list[PblMicroKnowledge]
    source: ContentSource | None

    @property
    def thread(self) -> dict[str, Any]:
        """The authored thread act."""
        return dict(self.micro.content["thread"])

    @property
    def steps(self) -> list[dict[str, Any]]:
        """The authored act-three steps."""
        return list(self.micro.content["steps"])

    @property
    def delivery(self) -> dict[str, Any]:
        """The authored closing sentence spec."""
        return dict(self.micro.content["delivery"])


def add_event(
    session: AsyncSession,
    user_id: uuid.UUID,
    kind: str,
    *,
    run: PblSession | None = None,
    micro_id: uuid.UUID | None = None,
    **payload: Any,
) -> None:
    """Append one learning event (joins the caller's transaction)."""
    session.add(
        PblEvent(
            user_id=user_id,
            session_id=run.id if run is not None else None,
            micro_id=run.micro_id if run is not None else micro_id,
            kind=kind,
            payload=payload,
        )
    )


async def load_bundle(
    session: AsyncSession,
    *,
    code: str | None = None,
    micro_id: uuid.UUID | None = None,
    published_only: bool = True,
) -> Bundle:
    """Load a micro by code or id.

    Raises:
        NotFound: missing, or not published while ``published_only`` -- the two are
            indistinguishable on purpose.
    """
    stmt = select(PblMicro)
    stmt = stmt.where(PblMicro.code == code) if code else stmt.where(PblMicro.id == micro_id)
    micro = (await session.execute(stmt)).scalar_one_or_none()
    if micro is None or (published_only and micro.status != PblMicroStatus.PUBLISHED):
        raise NotFound("这个微项目不存在，或者已经下架")
    knowledge = (
        (
            await session.execute(
                select(PblMicroKnowledge)
                .where(PblMicroKnowledge.micro_id == micro.id)
                .order_by(PblMicroKnowledge.ordinal)
            )
        )
        .scalars()
        .all()
    )
    source = await session.get(ContentSource, micro.source_id) if micro.source_id else None
    return Bundle(micro, list(knowledge), source)


async def load_session(
    session: AsyncSession, user_id: uuid.UUID, session_id: uuid.UUID, *, lock: bool = False
) -> PblSession:
    """Load one run owned by the caller; foreign ids look exactly like missing ones."""
    stmt = select(PblSession).where(
        PblSession.id == session_id,
        PblSession.user_id == user_id,
        PblSession.deleted_at.is_(None),
    )
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    run = (await session.execute(stmt)).scalar_one_or_none()
    if run is None:
        raise NotFound("没有找到这次学习记录")
    return run


def _require_active(run: PblSession) -> None:
    if run.status != PblSessionStatus.ACTIVE:
        raise Conflict("这一轮已经结束，想再练一遍可以点「重做」")


async def _active_run(
    session: AsyncSession, user_id: uuid.UUID, micro_id: uuid.UUID
) -> PblSession | None:
    return (
        await session.execute(
            select(PblSession)
            .where(
                PblSession.user_id == user_id,
                PblSession.micro_id == micro_id,
                PblSession.status == PblSessionStatus.ACTIVE,
                PblSession.deleted_at.is_(None),
            )
            .with_for_update()
        )
    ).scalar_one_or_none()


async def start_session(
    session: AsyncSession, *, user_id: uuid.UUID, bundle: Bundle, restart: bool
) -> PblSession:
    """Resume the active run, or open a new one (重做永远免费，旧记录留档)."""
    active = await _active_run(session, user_id, bundle.micro.id)
    if active is not None and not restart:
        return active
    total = int(
        await session.scalar(
            select(func.count())
            .select_from(PblSession)
            .where(PblSession.user_id == user_id, PblSession.micro_id == bundle.micro.id)
        )
        or 0
    )
    if total >= _MAX_SESSIONS_PER_MICRO:
        raise BadRequest("这个微项目已经重做很多遍了，换一个相近的试试吧")
    if active is not None:
        active.status = PblSessionStatus.ABANDONED
        await session.flush()
    run = PblSession(
        user_id=user_id,
        micro_id=bundle.micro.id,
        content_version=bundle.micro.version,
        thread_state={},
        steps_state={},
        self_ratings={},
        coach_log=[],
    )
    try:
        async with session.begin_nested():
            session.add(run)
    except IntegrityError:
        # 双击「开始」：另一个请求先建好了，用它的。
        other = await _active_run(session, user_id, bundle.micro.id)
        if other is None:
            raise Conflict("请再点一次开始") from None
        return other
    carry = await _resolve_carry_in(session, user_id, bundle)
    if carry:
        run.steps_state = {_CARRY_KEY: carry}
    add_event(session, user_id, "redo" if total else "start", run=run)
    return run


async def _resolve_carry_in(
    session: AsyncSession, user_id: uuid.UUID, bundle: Bundle
) -> dict[str, dict[str, Any]]:
    """跨课传值：从学习者在前一课最近一次完成的运行里取 save_as 存下的值（没做过用典型值）."""
    wanted = (bundle.micro.content or {}).get("carry_in") or {}
    if not wanted:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for key, spec in wanted.items():
        value: float | None = None
        source = await session.scalar(select(PblMicro).where(PblMicro.code == spec["from_micro"]))
        if source is not None:
            rows = await session.scalars(
                select(PblSession)
                .where(
                    PblSession.user_id == user_id,
                    PblSession.micro_id == source.id,
                    PblSession.completed_at.is_not(None),
                )
                .order_by(PblSession.completed_at.desc())
                .limit(3)
            )
            for row in rows:
                for item_key, item in (row.steps_state or {}).items():
                    if item_key.startswith("_") or not isinstance(item, dict):
                        continue
                    saved = (item.get("saved") or {}).get(spec["from_key"])
                    if isinstance(saved, (int, float)):
                        value = float(saved)
                if value is not None:
                    break
        out[key] = {
            "value": value if value is not None else float(spec["default"]),
            "from_default": value is None,
            "label": spec.get("label", ""),
            "from_micro": spec["from_micro"],
        }
    return out


async def set_prediction(
    session: AsyncSession, run: PblSession, bundle: Bundle, *, text: str, ratings: dict[str, str]
) -> None:
    """Close act one: the learner's guess plus a one-tap self rating."""
    _require_active(run)
    text = text.strip()
    if len(text) < 2:
        raise BadRequest("先写一句你的预判——猜错也没关系，结束时会和实际放在一起看")
    names = {k.name for k in bundle.knowledge}
    run.prediction = text[:300]
    run.self_ratings = {k: v for k, v in ratings.items() if k in names and v in _RATING_STATE}
    run.act = max(run.act, 2)
    for item in bundle.knowledge:
        existing = await _mastery_row(session, run.user_id, item.name)
        if existing is not None:
            continue
        state = _RATING_STATE.get(run.self_ratings.get(item.name, "new"), "red")
        session.add(
            PblMastery(
                user_id=run.user_id,
                knowledge=item.name,
                micro_id=bundle.micro.id,
                baseline=state,
                state=state,
            )
        )
    add_event(session, run.user_id, "predict", run=run)


async def _mastery_row(
    session: AsyncSession, user_id: uuid.UUID, knowledge: str
) -> PblMastery | None:
    return (
        await session.execute(
            select(PblMastery).where(
                PblMastery.user_id == user_id, PblMastery.knowledge == knowledge
            )
        )
    ).scalar_one_or_none()


# ---------------------------------------------------------------------------
# 第二幕：理思路
# ---------------------------------------------------------------------------


def _card_ids(bundle: Bundle) -> list[str]:
    thread = bundle.thread
    return [c["id"] for c in [*thread["blocks"], *thread["decoys"]]]


def _thread_state(run: PblSession, bundle: Bundle) -> dict[str, Any]:
    """Saved thread state, reconciled with the current content version.

    内容在学生暂停期间被运营改过时，已经不存在的卡片直接丢弃，其余保留。
    """
    known = set(_card_ids(bundle))
    state = dict(run.thread_state or {})
    return {
        "placed": [c for c in state.get("placed", []) if c in known],
        "excluded": [c for c in state.get("excluded", []) if c in known],
        "pinned": [c for c in state.get("pinned", []) if c in known],
        "checks": int(state.get("checks", 0)),
        "hint": int(state.get("hint", 0)),
        "passed": bool(state.get("passed", False)),
    }


def save_thread(
    run: PblSession, bundle: Bundle, *, placed: list[str], excluded: list[str]
) -> dict[str, Any]:
    """Store the canvas (public ids in, authored ids stored)."""
    _require_active(run)
    if run.act < 2:
        raise BadRequest("先写下你的预判，再来理思路")
    state = _thread_state(run, bundle)
    if state["passed"]:
        raise Conflict("思路已经理通了，继续往下落子吧")
    table = private_ids(bundle.micro.code, "thread", _card_ids(bundle))
    order = list(dict.fromkeys(table[c] for c in placed if c in table))
    aside = [c for c in dict.fromkeys(table[c] for c in excluded if c in table) if c not in order]
    state["placed"], state["excluded"] = order, aside
    run.thread_state = state
    return state


def check_thread(
    session: AsyncSession,
    run: PblSession,
    bundle: Bundle,
    *,
    placed: list[str],
    excluded: list[str],
) -> dict[str, Any]:
    """Judge the line of reasoning; passing unlocks act three."""
    state = save_thread(run, bundle, placed=placed, excluded=excluded)
    result = judge.check_thread(bundle.thread, state["placed"], state["excluded"])
    state["checks"] += 1
    state["passed"] = result["passed"]
    run.thread_state = dict(state)
    add_event(
        session,
        run.user_id,
        "thread_check",
        run=run,
        passed=result["passed"],
        code=result["code"],
        n=state["checks"],
    )
    if result["passed"]:
        run.act = max(run.act, 3)
    card = result["card"]
    return {
        "passed": result["passed"],
        "code": result["code"],
        "ask": result["ask"],
        "at": result["at"],
        "card": public_id(bundle.micro.code, "thread", card) if card else None,
    }


# ---------------------------------------------------------------------------
# 第三幕：落子
# ---------------------------------------------------------------------------


def _step_state(run: PblSession, step_id: str) -> dict[str, Any]:
    raw = (run.steps_state or {}).get(step_id) or {}
    return {
        "status": raw.get("status", "open"),
        "attempts": int(raw.get("attempts", 0)),
        "hint": int(raw.get("hint", 0)),
        "answer": raw.get("answer"),
        "tier": raw.get("tier", ""),
        "retried": bool(raw.get("retried", False)),
        "answer_viewed": bool(raw.get("answer_viewed", False)),
        "prediction": raw.get("prediction"),
        "prediction_ok": raw.get("prediction_ok"),
        "saved": dict(raw.get("saved") or {}),
    }


def carry_values(run: PblSession) -> dict[str, float]:
    """Values later steps may use: brought in from earlier lessons, then saved in this run."""
    state = run.steps_state or {}
    out: dict[str, float] = {
        key: float(item["value"])
        for key, item in (state.get(_CARRY_KEY) or {}).items()
        if isinstance(item, dict) and isinstance(item.get("value"), (int, float))
    }
    for key, item in state.items():
        if key.startswith("_") or not isinstance(item, dict):
            continue
        for name, value in (item.get("saved") or {}).items():
            if isinstance(value, (int, float)):
                out[name] = float(value)
    return out


def resolve_step(run: PblSession, step: dict[str, Any]) -> dict[str, Any]:
    """The step with ``{"from": key}`` constants replaced by this learner's own values."""
    from app.services.pbl.sim import resolve_carry

    if not step.get("fixed_from"):
        return step
    return resolve_carry(step, carry_values(run))


def _store_step(run: PblSession, step_id: str, state: dict[str, Any]) -> None:
    run.steps_state = {**(run.steps_state or {}), step_id: state}


def current_step(run: PblSession, bundle: Bundle) -> dict[str, Any] | None:
    """The first unfinished step, or None when only the delivery is left."""
    for step in bundle.steps:
        if _step_state(run, step["id"])["status"] not in _FINISHED:
            return step
    return None


def _private_answer(code: str, step: dict[str, Any], answer: Any) -> Any:
    """Translate public option ids back to the authored ones."""
    from app.services.pbl import kinds_v4

    scopes = kinds_v4.public_choice_scopes(step)
    if scopes and isinstance(answer, dict):
        out = dict(answer)
        for key, ids in scopes.items():
            table = private_ids(code, f"{step['id']}.{key}", ids)
            raw_value = answer.get(key)
            picked = raw_value if isinstance(raw_value, list) else [raw_value]
            out[key] = [table[a] for a in picked if isinstance(a, str) and a in table]
        return out
    if step["kind"] != "choice":
        return answer
    table = private_ids(code, step["id"], [o["id"] for o in step["options"]])
    raw = answer if isinstance(answer, list) else [answer]
    return [table[a] for a in raw if isinstance(a, str) and a in table]


async def evaluate_step(
    session: AsyncSession,
    gateway: Any,
    *,
    bundle: Bundle,
    step: dict[str, Any],
    answer: Any,
    use_model: bool,
) -> dict[str, Any]:
    """Judge one answer without touching any state.

    Returns:
        dict[str, Any]: ``{verdict, ask, wrong, tier, by}`` with public ids.
    """
    if len(json.dumps(answer, ensure_ascii=False, default=str).encode("utf-8")) > _MAX_ANSWER_BYTES:
        raise BadRequest("写得太长了，留下最关键的部分就好")
    kind = step["kind"]
    if kind == "predict":
        return await _evaluate_predict(
            session, gateway, step=step, answer=_private_answer(bundle.micro.code, step, answer),
            use_model=use_model,
        )
    if kind == "text":
        text = answer if isinstance(answer, str) else ""
        if not text.strip():
            return {
                "verdict": judge.UNREADABLE,
                "ask": "先写一句你的想法",
                "wrong": [],
                "tier": "",
                "by": "rule",
            }
        tiered = await coach.judge_text(
            session,
            gateway,
            question=step["prompt_md"],
            text=text,
            keywords=step["keywords"],
            sample=step["sample"],
            use_model=use_model,
        )
        passed = tiered["tier"] != judge.TIER_VAGUE
        return {
            "verdict": judge.CORRECT if passed else judge.INCORRECT,
            "ask": tiered["ask"],
            "wrong": [],
            "tier": tiered["tier"],
            "by": tiered["by"],
        }
    if kind == "formula":
        latex = answer.strip() if isinstance(answer, str) else ""
        if not latex:
            return {
                "verdict": judge.UNREADABLE,
                "ask": "先写出你的式子",
                "wrong": [],
                "tier": "",
                "by": "rule",
            }
        result = await coach.judge_formula(
            session, gateway, step=step, latex=latex, use_model=use_model
        )
        return {**result, "wrong": [], "tier": ""}
    outcome = judge.check_step(step, _private_answer(bundle.micro.code, step, answer))
    if kind == "choice":
        outcome["wrong"] = [public_id(bundle.micro.code, step["id"], w) for w in outcome["wrong"]]
    return {**outcome, "tier": "", "by": "rule"}


async def _evaluate_predict(
    session: AsyncSession, gateway: Any, *, step: dict[str, Any], answer: Any, use_model: bool
) -> dict[str, Any]:
    """先猜再验：第一次只交预测 → 返回真实结果；第二次交解释句 → 像 ``text`` 一样分档."""
    from app.services.pbl import kinds_v4

    prediction = answer.get("prediction") if isinstance(answer, dict) else None
    reveal = kinds_v4.predict_reveal(step, prediction)
    if reveal is None:
        return {"verdict": judge.UNREADABLE, "ask": "先给出你的预测。", "wrong": [], "tier": "",
                "by": "rule"}
    text = answer.get("explain") if isinstance(answer.get("explain"), str) else ""
    if not text.strip():
        same = "和你预测的一样" if reveal["prediction_ok"] else "和你预测的不太一样"
        return {
            "verdict": judge.UNREADABLE,
            "ask": f"这是真实结果，{same}。用一句话解释：为什么会这样？",
            "wrong": [],
            "tier": "",
            "by": "rule",
            "reveal": reveal,
        }
    tiered = await coach.judge_text(
        session,
        gateway,
        question=step["prompt_md"],
        text=text,
        keywords=step["keywords"],
        sample=step["sample"],
        use_model=use_model,
    )
    passed = tiered["tier"] != judge.TIER_VAGUE
    return {
        "verdict": judge.CORRECT if passed else judge.INCORRECT,
        "ask": tiered["ask"],
        "wrong": [],
        "tier": tiered["tier"],
        "by": tiered["by"],
        "reveal": reveal,
    }


def submit_step(
    session: AsyncSession,
    run: PblSession,
    bundle: Bundle,
    *,
    step: dict[str, Any],
    answer: Any,
    outcome: dict[str, Any],
) -> dict[str, Any]:
    """Apply a judged answer to a locked run."""
    _require_active(run)
    expected = current_step(run, bundle)
    if expected is None or expected["id"] != step["id"]:
        raise Conflict("这一步已经完成，进度已更新")
    state = _step_state(run, step["id"])
    verdict = outcome["verdict"]
    reveal = outcome.get("reveal")
    if reveal is not None and state["prediction"] is None:
        # 预测只记第一次：看过真实结果再改就不算预测了。
        state["prediction"] = reveal.get("prediction")
        state["prediction_ok"] = reveal.get("prediction_ok")
        _store_step(run, step["id"], state)
        add_event(session, run.user_id, "step_predict", run=run, step=step["id"],
                  ok=bool(reveal.get("prediction_ok")))
    if verdict != judge.UNREADABLE:
        state["attempts"] += 1
        state["answer"] = answer
        state["tier"] = outcome["tier"]
        if verdict == judge.CORRECT:
            state["status"] = "done"
            if outcome.get("save"):
                state["saved"] = {k: float(v) for k, v in outcome["save"].items()}
        elif verdict == judge.UNCERTAIN:
            state["status"] = "waived"
        _store_step(run, step["id"], state)
        if outcome["by"] == "model":
            run.judge_count += 1
        add_event(
            session,
            run.user_id,
            "step_check",
            run=run,
            step=step["id"],
            verdict=verdict,
            n=state["attempts"],
            by=outcome["by"],
        )
    passed = state["status"] in _FINISHED
    return {
        "verdict": verdict,
        "passed": passed,
        "ask": outcome["ask"],
        "wrong": outcome["wrong"],
        "tier": outcome["tier"],
        "success_md": step["success_md"] if passed else "",
        "can_defer": _can_defer(state),
        **({"replay": outcome["replay"]} if outcome.get("replay") is not None else {}),
        **({"reveal": reveal} if reveal is not None else {}),
        **({"prediction_locked": state["prediction"]} if state["prediction"] is not None else {}),
    }


def skip_step(session: AsyncSession, run: PblSession, bundle: Bundle, step_id: str) -> None:
    """「跳过挑战」：挑战步可以不做，不影响掌握度（v4.0.0）."""
    _require_active(run)
    step = current_step(run, bundle)
    if step is None or step["id"] != step_id:
        raise Conflict("这一步已经完成，进度已更新")
    if not step.get("optional"):
        raise BadRequest("这一步不是挑战步，不能跳过")
    state = _step_state(run, step_id)
    state["status"] = "skipped"
    _store_step(run, step_id, state)
    add_event(session, run.user_id, "step_skip", run=run, step=step_id)


def _can_defer(state: dict[str, Any]) -> bool:
    return state["status"] == "open" and bool(
        state["attempts"] >= _DEFER_ATTEMPTS or state["hint"] >= _DEFER_ATTEMPTS
    )


def defer_step(session: AsyncSession, run: PblSession, bundle: Bundle, step_id: str) -> None:
    """「先带着走」：记下没过的这一步，继续往前."""
    _require_active(run)
    step = current_step(run, bundle)
    if step is None or step["id"] != step_id:
        raise Conflict("这一步已经完成，进度已更新")
    state = _step_state(run, step_id)
    if not _can_defer(state):
        raise BadRequest("再试一次，或者先看看提示——连着卡三次再跳过也不迟")
    state["status"] = "deferred"
    _store_step(run, step_id, state)
    add_event(session, run.user_id, "step_defer", run=run, step=step_id)


# ---------------------------------------------------------------------------
# 求助阶梯（L0 提问 → L1 定位 → L2 类比/点名 → L3 拆解/落定一张）
# ---------------------------------------------------------------------------


def give_help(session: AsyncSession, run: PblSession, bundle: Bundle) -> dict[str, Any]:
    """Reveal the next hint for wherever the learner stands right now."""
    _require_active(run)
    if run.act < 2:
        raise BadRequest("这一幕没有对错：读完情境，写下你的第一反应就好")
    result = _thread_help(run, bundle) if run.act == 2 else _step_help(run, bundle)
    run.help_count += 1
    add_event(
        session,
        run.user_id,
        "help",
        run=run,
        act=run.act,
        level=result["level"],
        step=result.get("step"),
    )
    result["help_count"] = run.help_count
    return result


def _step_help(run: PblSession, bundle: Bundle) -> dict[str, Any]:
    step = current_step(run, bundle)
    if step is None:
        hint = "用一句话说清三件事就够了：用了什么、凭什么能用、结论在什么条件下成立。"
        return {"level": 0, "text": hint, "step": None, "exhausted": True, "card": None}
    hints = step["hints"]
    if not hints:
        raise BadRequest("这一步没有预设提示，可以直接问教练")
    state = _step_state(run, step["id"])
    level = min(state["hint"], len(hints) - 1)
    state["hint"] = min(state["hint"] + 1, len(hints))
    _store_step(run, step["id"], state)
    return {
        "level": level,
        "text": hints[level],
        "step": step["id"],
        "exhausted": state["hint"] >= len(hints),
        "card": None,
    }


def _thread_help(run: PblSession, bundle: Bundle) -> dict[str, Any]:
    """Thread-act ladder, computed from the learner's current canvas."""
    thread = bundle.thread
    code = bundle.micro.code
    state = _thread_state(run, bundle)
    level = min(state["hint"], 3)
    state["hint"] += 1
    result = judge.check_thread(thread, state["placed"], state["excluded"])
    text, at, card = "", None, None
    if result["passed"] or result["code"] == "undecided":
        text = (
            "思路已经连通了。剩下的卡片，问自己：少了它，哪一步会做不下去？"
            "都不会，就放进「用不上」。"
        )
    elif level == 0:
        text = "先别管顺序。题目最后要的是什么？倒着问一遍：要得到它，前一步必须先有什么？"
    elif level == 1:
        text, at = result["ask"], result["at"]
    elif level == 2:
        text, at, card = _name_card(bundle, state, result)
    else:
        pinned = judge.next_pin(thread, state["placed"])
        if pinned is None:
            # 顺序已经全对，问题只剩混进来的干扰卡片。
            text, at, card = _name_card(bundle, state, result)
        else:
            state["placed"], card = pinned
            state["excluded"] = [c for c in state["excluded"] if c != card]
            state["pinned"] = list(dict.fromkeys([*state["pinned"], card]))
            at = state["placed"].index(card)
            text = "帮你落定了一张。看看它前后各是什么，想想为什么它得在这里。"
    run.thread_state = state
    return {
        "level": level,
        "text": text,
        "step": None,
        "exhausted": False,
        "at": at,
        "card": public_id(code, "thread", card) if card else None,
        "thread": _thread_public(code, state),
    }


def _name_card(
    bundle: Bundle, state: dict[str, Any], result: dict[str, Any]
) -> tuple[str, int | None, str | None]:
    """L2: point at one card (it will glow), without saying where it goes."""
    thread = bundle.thread
    if result["card"]:
        if result["code"] == "decoy":
            return (
                "看看亮起来的这张：把它拿掉，后面哪一步会做不下去？",
                result["at"],
                result["card"],
            )
        return (
            "亮起来的这张来早了。它要用的东西，是哪张卡片算出来的？",
            result["at"],
            result["card"],
        )
    missing = next((b for b in thread["blocks"] if b["id"] not in state["placed"]), None)
    if missing is None:
        return result["ask"], result["at"], None
    return "亮起来的这张还没用上。它需要什么、又能给谁用？", result["at"], missing["id"]


# ---------------------------------------------------------------------------
# 交付与掌握度
# ---------------------------------------------------------------------------


def _grade(run: PblSession, bundle: Bundle, tier: str) -> str:
    """Three-state mastery for this run.

    绿：独立走完，最多看过类比级提示。黄：看过拆解级提示、反复试才过、或者交付句
    没说清。红：有步骤是带着疑问跳过的。
    """
    pairs = [(s, _step_state(run, s["id"])) for s in bundle.steps]
    # 挑战步：跳过不扣分；做了算加分（v4.0.0）。
    states = [st for s, st in pairs if not (s.get("optional") and st["status"] == "skipped")]
    if any(s["status"] == "deferred" for s in states):
        return "red"
    core = [st for s, st in pairs if not s.get("optional")]
    strained = any(s["hint"] >= 4 or s["attempts"] > 3 for s in core)
    challenge_done = any(
        s.get("optional") and st["status"] == "done" and st["hint"] < 4 for s, st in pairs
    )
    vague = tier == judge.TIER_VAGUE
    if vague or (run.thread_state or {}).get("pinned"):
        return "yellow"
    if strained:
        # 核心步吃力，但独立做完了挑战步：说明后来掌握了。
        return "green" if challenge_done else "yellow"
    return "green"


async def deliver(
    session: AsyncSession, run: PblSession, bundle: Bundle, *, text: str, outcome: dict[str, str]
) -> dict[str, Any]:
    """Close the run when the sentence says something, or after three tries."""
    _require_active(run)
    if run.act < 3 or current_step(run, bundle) is not None:
        raise Conflict("还有步骤没走完，走完再来写这句话")
    state = _step_state(run, _DELIVERY_KEY)
    state["attempts"] += 1
    if outcome["by"] == "model":
        run.judge_count += 1
    tier = outcome["tier"]
    run.delivery, run.delivery_tier = text.strip()[:1000], tier
    add_event(session, run.user_id, "deliver", run=run, tier=tier, n=state["attempts"])
    if tier == judge.TIER_VAGUE and state["attempts"] < _DEFER_ATTEMPTS:
        _store_step(run, _DELIVERY_KEY, state)
        return {"completed": False, "tier": tier, "ask": outcome["ask"]}
    state["status"] = "done"
    _store_step(run, _DELIVERY_KEY, state)
    now = datetime.now(UTC)
    grade = _grade(run, bundle, tier)
    run.status = PblSessionStatus.COMPLETED
    run.act = 4
    run.completed_at = now
    for item in bundle.knowledge:
        row = await _mastery_row(session, run.user_id, item.name)
        if row is None:
            row = PblMastery(
                user_id=run.user_id, knowledge=item.name, baseline="red", state="red", stage=0
            )
            session.add(row)
        row.deleted_at = None
        row.micro_id = bundle.micro.id
        row.state = grade
        if grade != "green":
            row.stage = 0
        row.due_at = now + timedelta(days=INTERVAL_DAYS[min(row.stage or 0, 4)])
    add_event(session, run.user_id, "complete", run=run, grade=grade)
    return {"completed": True, "tier": tier, "ask": outcome["ask"], "grade": grade}


# ---------------------------------------------------------------------------
# 视图
# ---------------------------------------------------------------------------


def _thread_public(code: str, state: dict[str, Any]) -> dict[str, Any]:
    def out(ids: list[str]) -> list[str]:
        return [public_id(code, "thread", c) for c in ids]

    return {
        "placed": out(state["placed"]),
        "excluded": out(state["excluded"]),
        "pinned": out(state["pinned"]),
        "checks": state["checks"],
        "passed": state["passed"],
    }


def _prediction_public(code: str, step: dict[str, Any], own: dict[str, Any]) -> dict[str, Any]:
    """A locked prediction, with option ids made public again (先猜再验刷新后仍能看到)."""
    if step["kind"] != "predict" or own["prediction"] is None:
        return {}
    value = own["prediction"]
    if step["mode"] == "choice" and isinstance(value, list):
        value = [public_id(code, f"{step['id']}.prediction", v) for v in value if isinstance(v, str)]
    return {"prediction": value, "prediction_ok": own["prediction_ok"]}


def session_view(run: PblSession, bundle: Bundle) -> dict[str, Any]:
    """Everything the workspace needs, and nothing it must not see yet."""
    code = bundle.micro.code
    thread = bundle.thread
    titles = {b["id"]: b["title"] for b in thread["blocks"]}
    state = _thread_state(run, bundle)
    if run.act >= 3:
        state["passed"] = True
    thread_out: dict[str, Any] = {
        **thread_view(code, thread),
        **_thread_public(code, state),
        "whys": (
            [
                {"id": public_id(code, "thread", d["id"]), "why": d["why"]}
                for d in thread["decoys"]
                if d["why"]
            ]
            if state["passed"]
            else []
        ),
    }
    steps: list[dict[str, Any]] = []
    active_seen = False
    for step in bundle.steps:
        if run.act < 3:
            break
        own = _step_state(run, step["id"])
        finished = own["status"] in _FINISHED
        if not finished and active_seen:
            # 后面的步骤只给标题：题面里常常写着前一步的答案。
            steps.append(
                {
                    "id": step["id"],
                    "title": step["title"],
                    "locked": True,
                    "block_title": titles.get(step["block"], ""),
                }
            )
            continue
        active_seen = active_seen or not finished
        step = resolve_step(run, step)
        steps.append(
            {
                **step_view(code, step, block_title=titles.get(step["block"], "")),
                "locked": False,
                "status": own["status"],
                "attempts": own["attempts"],
                "answer": own["answer"],
                **_prediction_public(code, step, own),
                "hints": step["hints"][: own["hint"]],
                "can_defer": _can_defer(own),
                "success_md": step["success_md"] if finished else "",
                "answer_viewed": own["answer_viewed"],
                "answer_md": answer_view(code, step) if own["answer_viewed"] else "",
            }
        )
    delivery = bundle.delivery
    return {
        "id": str(run.id),
        "status": run.status.value,
        "act": run.act,
        "prediction": run.prediction,
        "self_ratings": run.self_ratings or {},
        "thread": thread_out if run.act >= 2 else None,
        "steps": steps,
        "ready_to_deliver": run.act >= 3 and current_step(run, bundle) is None,
        "delivery_prompt": delivery["prompt"],
        "delivery": run.delivery,
        "delivery_tier": run.delivery_tier,
        "help_count": run.help_count,
        "demo_ready": bool(bundle.micro.demo_md) and run.help_count >= DEMO_MIN_HELPS,
        "demo_after": DEMO_MIN_HELPS,
        "coach_log": list(run.coach_log or []),
        "completed_at": run.completed_at.isoformat() if run.completed_at else None,
        "carry": {
            key: {"value": item["value"], "from_default": item["from_default"], "label": item.get("label", "")}
            for key, item in ((run.steps_state or {}).get(_CARRY_KEY) or {}).items()
        },
    }


def judge_allowed(run: PblSession) -> bool:
    """Whether this run still has model-judging budget."""
    return run.judge_count < _JUDGE_BUDGET


# ---------------------------------------------------------------------------
# 间隔复习与错步回练
# ---------------------------------------------------------------------------


async def due_cards(
    session: AsyncSession, user_id: uuid.UUID, *, limit: int = 20
) -> list[dict[str, Any]]:
    """Recall cards that are due now, oldest first."""
    now = datetime.now(UTC)
    rows = (
        (
            await session.execute(
                select(PblMastery)
                .where(
                    PblMastery.user_id == user_id,
                    PblMastery.deleted_at.is_(None),
                    PblMastery.due_at.is_not(None),
                    PblMastery.due_at <= now,
                )
                .order_by(PblMastery.due_at)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        card = (
            await session.execute(
                select(PblMicroKnowledge, PblMicro)
                .join(PblMicro, PblMicro.id == PblMicroKnowledge.micro_id)
                .where(
                    PblMicroKnowledge.name == row.knowledge,
                    PblMicro.status == PblMicroStatus.PUBLISHED,
                    PblMicroKnowledge.recall_q != "",
                )
                # 优先用他做过的那个微项目的卡，情境是熟的。
                .order_by((PblMicro.id == row.micro_id).desc())
                .limit(1)
            )
        ).first()
        if card is None:
            continue
        knowledge, micro = card
        out.append(
            {
                "id": str(row.id),
                "knowledge": row.knowledge,
                "state": row.state,
                "stage": row.stage,
                "question": knowledge.recall_q,
                "answer": knowledge.recall_a,
                "micro": {"code": micro.code, "title": micro.title},
            }
        )
    return out


async def rate_card(
    session: AsyncSession, user_id: uuid.UUID, card_id: uuid.UUID, rating: str
) -> dict[str, Any]:
    """Reschedule one card after the learner rated their own recall.

    Raises:
        NotFound: no such card for this user.
        Conflict: the card is not due (already rated in another tab).
    """
    row = (
        await session.execute(
            select(PblMastery)
            .where(
                PblMastery.id == card_id,
                PblMastery.user_id == user_id,
                PblMastery.deleted_at.is_(None),
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFound("没有找到这张复习卡")
    now = datetime.now(UTC)
    if row.due_at is None or row.due_at > now:
        raise Conflict("这张卡已经复习过了")
    if rating == "good":
        row.stage = min(row.stage + 1, len(INTERVAL_DAYS) - 1)
        row.state = "green"
        days = INTERVAL_DAYS[row.stage]
    elif rating == "fuzzy":
        row.state = "yellow"
        days = INTERVAL_DAYS[0]
    else:
        row.stage = 0
        row.state = "red"
        days = INTERVAL_DAYS[0]
    row.last_reviewed_at = now
    row.due_at = now + timedelta(days=days)
    add_event(
        session, user_id, "review", micro_id=row.micro_id, rating=rating, knowledge=row.knowledge
    )
    return {"state": row.state, "stage": row.stage, "next_days": days}


def _needs_retry(state: dict[str, Any]) -> bool:
    if state["retried"] or state["status"] not in _FINISHED:
        return False
    return bool(state["status"] == "deferred" or state["attempts"] >= 3 or state["hint"] >= 4)


async def retry_items(
    session: AsyncSession, user_id: uuid.UUID, *, limit: int = 10
) -> list[dict[str, Any]]:
    """Steps the learner struggled with, offered again (错步回练，自动生成)."""
    runs = (
        (
            await session.execute(
                select(PblSession)
                .where(
                    PblSession.user_id == user_id,
                    PblSession.status == PblSessionStatus.COMPLETED,
                    PblSession.deleted_at.is_(None),
                )
                .order_by(PblSession.completed_at.desc())
                .limit(30)
            )
        )
        .scalars()
        .all()
    )
    out: list[dict[str, Any]] = []
    seen: set[uuid.UUID] = set()
    for run in runs:
        if run.micro_id in seen:
            continue
        # 只看每个微项目最近完成的一轮：重做过的就不再翻旧账。
        seen.add(run.micro_id)
        try:
            bundle = await load_bundle(session, micro_id=run.micro_id)
        except NotFound:
            continue
        for step in bundle.steps:
            if not _needs_retry(_step_state(run, step["id"])):
                continue
            out.append(
                {
                    "session_id": str(run.id),
                    "micro": {"code": bundle.micro.code, "title": bundle.micro.title},
                    "question": bundle.micro.question,
                    "step": step_view(bundle.micro.code, step, block_title=""),
                }
            )
            if len(out) >= limit:
                return out
    return out


def submit_retry(
    session: AsyncSession, run: PblSession, *, step: dict[str, Any], outcome: dict[str, Any]
) -> dict[str, Any]:
    """Apply a retried step: passing removes it from the practice list."""
    state = _step_state(run, step["id"])
    passed = outcome["verdict"] in (judge.CORRECT, judge.UNCERTAIN)
    if passed:
        state["retried"] = True
        _store_step(run, step["id"], state)
    if outcome["verdict"] != judge.UNREADABLE:
        add_event(session, run.user_id, "retry", run=run, step=step["id"], passed=passed)
    return {
        "verdict": outcome["verdict"],
        "passed": passed,
        "ask": outcome["ask"],
        "wrong": outcome["wrong"],
        "tier": outcome["tier"],
        "success_md": step["success_md"] if passed else "",
        "can_defer": False,
    }
