"""v4.5.0 笔迹与删改：从「怎么写出来的」看掌握程度.

做对不等于会了。同样写对一步，一口气写完、停了半分钟才动笔、擦了又写七八遍，掌握程度不同。
前端在每一步记一份书写过程（``StepTrace``）：动笔前想了多久、写的过程中停顿几次、最长停多久、
擦改几次（手写的撤销 / 清空 / 识别后改字，键盘的退格删除）。提交时一起带上来，这里：

* ``fluency``：把一步的书写过程分成 流畅 / 有犹豫 / 很吃力 三档；
* ``mastery``：把最近的作答按「知识点」（题目出自哪一页）和「步骤类型」汇总成掌握度。

阈值是经验值，**没有用真实学生数据校准过**；拿到数据后应按实际分布调整。只用于给学生看、
以及「会了才省」里不把很吃力的那次算作学会，不参与对错判定、不扣分。
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.node import Node
from app.models.solve import SolveAttempt, SolveEvent, SolveProblem, SolveRefStep
from app.services.solve.earned import SKILLS, step_skill

__all__ = [
    "FLUENCY_LABELS",
    "StepTrace",
    "fluency",
    "mastery",
    "trace_note",
]

_HOUR_MS: Final[int] = 3_600_000


class StepTrace(BaseModel):
    """一步的书写过程（前端采集，全部可缺省）."""

    model_config = ConfigDict(extra="ignore")

    #: 从这一步可以写到第一次落笔 / 按键的毫秒数。
    think_ms: int = Field(default=0, ge=0, le=_HOUR_MS)
    #: 从第一次落笔到提交的毫秒数。
    active_ms: int = Field(default=0, ge=0, le=_HOUR_MS)
    #: 写的过程中超过 8 秒的停顿次数。
    pauses: int = Field(default=0, ge=0, le=1000)
    longest_pause_ms: int = Field(default=0, ge=0, le=_HOUR_MS)
    #: 擦改：手写撤销、清空时擦掉的笔画数，加上识别后改动的次数。
    erases: int = Field(default=0, ge=0, le=5000)
    strokes: int = Field(default=0, ge=0, le=5000)
    #: 键盘：按键数与删除键次数。
    keys: int = Field(default=0, ge=0, le=20000)
    deletes: int = Field(default=0, ge=0, le=20000)
    #: 整个框清空重写的次数。
    rewrites: int = Field(default=0, ge=0, le=500)
    source: Literal["ink", "keyboard", "mixed", "voice", "page", "none"] = "none"


Fluency = Literal["fluent", "hesitant", "struggled"]

FLUENCY_LABELS: Final[dict[str, str]] = {
    "fluent": "流畅",
    "hesitant": "有犹豫",
    "struggled": "很吃力",
}

#: 经验阈值（见模块说明）。
_THINK_HESITANT_MS: Final[int] = 25_000
_THINK_STRUGGLED_MS: Final[int] = 90_000
_PAUSE_STRUGGLED_MS: Final[int] = 45_000


def _erase_ratio(trace: StepTrace) -> float:
    """擦改占写下内容的比例：手写按笔画，键盘按按键."""
    written = trace.strokes + trace.keys
    removed = trace.erases + trace.deletes
    return removed / written if written else 0.0


def fluency(trace: StepTrace | dict[str, Any] | None) -> Fluency | None:
    """一步写得流不流畅；没有过程数据时为 None（不猜）."""
    if trace is None:
        return None
    if isinstance(trace, dict):
        try:
            trace = StepTrace.model_validate(trace)
        except ValueError:
            return None
    if trace.strokes + trace.keys == 0 and trace.think_ms == 0:
        return None
    ratio = _erase_ratio(trace)
    edits = trace.erases + trace.rewrites * 3
    if (
        trace.think_ms >= _THINK_STRUGGLED_MS
        or trace.longest_pause_ms >= _PAUSE_STRUGGLED_MS
        or trace.rewrites >= 2
        or (edits >= 8 and ratio >= 0.4)
    ):
        return "struggled"
    if (
        trace.think_ms >= _THINK_HESITANT_MS
        or trace.pauses >= 2
        or edits >= 3
        or (ratio >= 0.3 and trace.strokes + trace.keys >= 6)
    ):
        return "hesitant"
    return "fluent"


def trace_note(trace: StepTrace | dict[str, Any] | None) -> str:
    """给学生看的一句话：哪里看出了犹豫。流畅或没有数据时为空."""
    if trace is None:
        return ""
    if isinstance(trace, dict):
        try:
            trace = StepTrace.model_validate(trace)
        except ValueError:
            return ""
    level = fluency(trace)
    if level in (None, "fluent"):
        return ""
    parts: list[str] = []
    if trace.think_ms >= _THINK_HESITANT_MS:
        parts.append(f"动笔前想了 {round(trace.think_ms / 1000)} 秒")
    if trace.pauses:
        parts.append(f"中间停了 {trace.pauses} 次")
    erased = trace.erases + trace.deletes
    if trace.rewrites:
        parts.append(f"整步重写了 {trace.rewrites} 次")
    elif erased >= 3:
        parts.append(f"擦改了 {erased} 处")
    detail = "、".join(parts) or "写得断断续续"
    if level == "struggled":
        return f"这一步{detail}，看得出还很吃力，之后会多练几次。"
    return f"这一步{detail}，还不算熟。"


#: 每一步作答折成的掌握分。
_SCORE: Final[dict[str, float]] = {
    "fluent": 1.0,
    "hesitant": 0.6,
    "struggled": 0.35,
    "unknown": 0.8,
}
_HINTED_SCORE: Final[float] = 0.4
_LOOKBACK_DAYS: Final[int] = 90
#: 每个知识点 / 步骤类型只看最近几步。
_RECENT_PER_BUCKET: Final[int] = 8


def _level(score: float) -> str:
    if score >= 0.8:
        return "solid"
    if score >= 0.5:
        return "shaky"
    return "weak"


LEVEL_LABELS: Final[dict[str, str]] = {"solid": "熟练", "shaky": "会但不稳", "weak": "还没掌握"}


async def mastery(
    session: AsyncSession, *, user_id: uuid.UUID, space_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """按知识点和步骤类型汇总最近的作答，给出掌握度.

    每个 (作答, 步骤) 只取最后一次提交：写错 0 分；写对按书写过程折分，用过提示的封顶 0.4。
    知识点 = 题目出自的那一页（AI 题取出题时的主考点页，书内抽取题取它所在的页）；
    步骤类型 = 「会了才省」里的常规步类型，关键步记为「关键步」。
    """
    since = datetime.now(UTC) - timedelta(days=_LOOKBACK_DAYS)
    stmt = (
        select(SolveEvent, SolveAttempt)
        .join(SolveAttempt, SolveAttempt.id == SolveEvent.attempt_id)
        .where(
            SolveAttempt.user_id == user_id,
            SolveEvent.kind.in_(("step_submitted", "hint_given")),
            SolveEvent.created_at >= since,
        )
        .order_by(SolveEvent.created_at, SolveEvent.id)
    )
    if space_id is not None:
        stmt = stmt.where(SolveAttempt.space_id == space_id)
    rows = (await session.execute(stmt)).all()
    last: dict[tuple[uuid.UUID, int], dict[str, Any]] = {}
    hinted: set[tuple[uuid.UUID, int]] = set()
    when: dict[tuple[uuid.UUID, int], datetime] = {}
    problem_of: dict[uuid.UUID, uuid.UUID] = {}
    for event, attempt in rows:
        payload = event.payload if isinstance(event.payload, dict) else {}
        problem_of[attempt.id] = attempt.problem_id
        if event.kind == "hint_given":
            ordinal = payload.get("step_ordinal")
            if isinstance(ordinal, int):
                hinted.add((attempt.id, ordinal))
            continue
        ordinal = payload.get("ordinal")
        if isinstance(ordinal, int) and payload.get("verdict") in ("correct", "incorrect"):
            last[(attempt.id, ordinal)] = payload
            when[(attempt.id, ordinal)] = event.created_at
    if not last:
        return {"topics": [], "skills": [], "fluency": {}, "evidence": 0}
    problem_ids = set(problem_of.values())
    problems = {
        p.id: p
        for p in (
            await session.execute(select(SolveProblem).where(SolveProblem.id.in_(problem_ids)))
        )
        .scalars()
        .all()
    }
    refs = {
        (r.problem_id, r.ordinal): r
        for r in (
            await session.execute(
                select(SolveRefStep).where(SolveRefStep.problem_id.in_(problem_ids))
            )
        )
        .scalars()
        .all()
    }
    topic_node: dict[uuid.UUID, str] = {}
    for problem in problems.values():
        meta = problem.meta if isinstance(problem.meta, dict) else {}
        ids = meta.get("source_node_ids") or []
        if problem.node_id is not None:
            topic_node[problem.id] = str(problem.node_id)
        elif ids:
            topic_node[problem.id] = str(ids[0])
    titles: dict[str, str] = {}
    node_ids = [uuid.UUID(v) for v in set(topic_node.values()) if _is_uuid(v)]
    if node_ids:
        for node in (
            (await session.execute(select(Node).where(Node.id.in_(node_ids)))).scalars().all()
        ):
            titles[str(node.id)] = str(node.title)

    topic_scores: dict[str, list[tuple[datetime, float]]] = defaultdict(list)
    skill_scores: dict[str, list[tuple[datetime, float]]] = defaultdict(list)
    counts: dict[str, int] = defaultdict(int)
    for key, payload in last.items():
        attempt_id, ordinal = key
        problem_id = problem_of[attempt_id]
        level = fluency(payload.get("trace")) if isinstance(payload.get("trace"), dict) else None
        if payload.get("verdict") == "incorrect":
            score = 0.0
        else:
            score = _SCORE[level or "unknown"]
            if key in hinted:
                score = min(score, _HINTED_SCORE)
        if level is not None:
            counts[level] += 1
        stamp = when[key]
        node_key = topic_node.get(problem_id)
        if node_key is not None and node_key in titles:
            topic_scores[titles[node_key]].append((stamp, score))
        ref = refs.get((problem_id, ordinal))
        if ref is not None:
            skill = "key" if ref.kind == "key" else (step_skill(ref.step_md) or "other")
            skill_scores[skill].append((stamp, score))

    def summarise(
        buckets: dict[str, list[tuple[datetime, float]]], label: Any
    ) -> list[dict[str, Any]]:
        out = []
        for name, items in buckets.items():
            recent = [score for _stamp, score in sorted(items)[-_RECENT_PER_BUCKET:]]
            value = sum(recent) / len(recent)
            level = _level(value)
            out.append(
                {
                    "name": label(name),
                    "score": round(value, 2),
                    "level": level,
                    "level_label": LEVEL_LABELS[level],
                    "evidence": len(recent),
                }
            )
        out.sort(key=lambda row: (row["score"], -row["evidence"]))
        return out

    skill_names = {**SKILLS, "key": "关键步", "other": "其他常规步"}
    return {
        "topics": summarise(topic_scores, lambda name: name),
        "skills": summarise(skill_scores, lambda name: skill_names.get(name, name)),
        "fluency": {FLUENCY_LABELS[k]: v for k, v in counts.items()},
        "evidence": len(last),
    }


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True
