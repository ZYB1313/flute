"""会了才省：同一类常规步骤，学生独立做对过几次，AI 才替他补写（v3.8.0）.

规则
----
* 只管**常规步**（``kind=routine``），而且只管第一个关键步之后的：之前的内容本来就由
  开头引导给出。关键步一直由学生写。
* 分不出类型的、难输入的（极限、多层分式、矩阵、长式子）不拦，AI 照旧补写。公式难输入
  是平台最大的痛点，出题时也特意把这类式子放进常规步，不能反过来要学生手输。
* 「独立」指这一步没看过提示、没让 AI 写过、也没用「说动作」代算。
* 卡住了不会走不下去：先试写、点提示或跳过之后，AI 仍会示范这一步，只是不计入次数。

台账是 ``solve_events`` 里两种只追加的事件：``step_earned``（独立做对）与 ``step_shown``
（看过这一步的写法）。它们不随「从头重做」清除：看过答案再抄一遍不算独立做对。
"""

from __future__ import annotations

import re
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.solve import SolveAttempt, SolveEvent, SolveRefStep, SolveStep
from app.services.config_service import get_config

__all__ = [
    "DEFAULT_TIMES",
    "SKILLS",
    "EarnState",
    "load_state",
    "note_shown",
    "record_correct",
    "result_latex",
    "step_skill",
    "was_tried",
]

DEFAULT_TIMES: Final[int] = 2
MAX_TIMES: Final[int] = 5
EARNED: Final[str] = "step_earned"
SHOWN: Final[str] = "step_shown"

SKILLS: Final[dict[str, str]] = {
    "unit": "单位换算",
    "derivative": "求导计算",
    "integral": "积分计算",
    "probability": "概率计算",
    "equation": "解方程",
    "substitute": "代入求值",
    "simplify": "化简整理",
}

#: 先看这一步说自己在做什么，说不清再看式子里的记号。顺序即优先级。
_BY_WORDS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("unit", re.compile(r"单位换算|换算成|换算为|统一单位")),
    ("derivative", re.compile(r"求导|导数|求微分|偏导")),
    ("integral", re.compile(r"积分|原函数|牛顿.{0,2}莱布尼[茨兹]")),
    ("probability", re.compile(r"概率|期望|方差|分布列")),
    ("equation", re.compile(r"解得|解方程|解出|联立|移项")),
    ("substitute", re.compile(r"代入|代回|代值")),
    ("simplify", re.compile(r"化简|整理|通分|约分|合并同类项|展开|因式分解|配方")),
)
_BY_SIGNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("integral", re.compile(r"\\int(?![a-zA-Z])")),
    ("derivative", re.compile(r"\\frac\{\\?(?:mathrm\{)?d\}?|[a-zA-Z]'\s*(?:\(|=)|\\partial")),
)
_FORMULA: Final[re.Pattern[str]] = re.compile(r"\$\$([\s\S]+?)\$\$|\$([^$\n]+)\$")
_HARD: Final[re.Pattern[str]] = re.compile(
    r"\\lim(?![a-zA-Z])|\\begin\{|\\sum(?![a-zA-Z])|\\ce\{|\\chemfig|\\[dt]?frac\{[^{}]*\\[dt]?frac"
    r"|\\[dt]?frac\{(?:[^{}]|\{[^{}]*\})*\}\{[^{}]*\\[dt]?frac|半角|倍角"
)
#: 一个式子超过这个长度就不要求学生输入。
_MAX_FORMULA: Final[int] = 90


def step_skill(step_md: str) -> str | None:
    """Which kind of routine work a step is; None when it should not be gated.

    Args:
        step_md: the reference step.

    Returns:
        str | None: a key of :data:`SKILLS`, or None for prose, steps that are
        hard to type, and steps whose kind is unclear.
    """
    formulas = [(a or b).strip() for a, b in _FORMULA.findall(step_md)]
    if not any("=" in f or r"\approx" in f for f in formulas):
        return None
    if _HARD.search(step_md) or max(len(f) for f in formulas) > _MAX_FORMULA:
        return None
    words = _FORMULA.sub(" ", step_md)
    for skill, pattern in _BY_WORDS:
        if pattern.search(words):
            return skill
    for skill, pattern in _BY_SIGNS:
        if any(pattern.search(f) for f in formulas):
            return skill
    return None


def result_latex(step_md: str) -> str:
    """The formula a practised step ends on.

    「代入 $x=2$ 得 $y=5$」要写出的是 ``y=5``；拿第一个式子核对，抄一句条件就算对了。
    """
    formulas = [(a or b).strip() for a, b in _FORMULA.findall(step_md)]
    return next((f for f in reversed(formulas) if "=" in f or r"\approx" in f), "")


@dataclass(slots=True)
class EarnState:
    """What one student has earned so far.

    Attributes:
        times: correct independent steps needed per skill; 0 switches the rule off.
        counts: independent correct steps per skill.
        settled: ``(problem_id, ordinal)`` already earned or shown.
    """

    times: int
    counts: Counter[str] = field(default_factory=Counter)
    settled: set[tuple[str, int]] = field(default_factory=set)

    def left(self, skill: str) -> int:
        """How many more independent correct steps this skill needs."""
        return max(0, self.times - self.counts[skill])

    def gated(self, refs: Sequence[SolveRefStep]) -> dict[int, str]:
        """Steps of one problem the student still writes: ordinal → skill."""
        first_key = next((r.ordinal for r in refs if r.kind == "key"), None)
        if not self.times or first_key is None:
            return {}
        out: dict[int, str] = {}
        for ref in refs:
            if ref.kind != "routine" or ref.ordinal < first_key:
                continue
            if (str(ref.problem_id), ref.ordinal) in self.settled:
                continue
            skill = step_skill(ref.step_md)
            if skill and self.left(skill):
                out[ref.ordinal] = skill
        return out

    def project(self, refs: Sequence[SolveRefStep]) -> list[dict[str, Any]]:
        """Reference steps for the student; gated ones come without their answer."""
        gated = self.gated(refs)
        rows: list[dict[str, Any]] = []
        for ref in refs:
            row: dict[str, Any] = {
                "ordinal": ref.ordinal,
                "kind": ref.kind,
                "step_md": ref.step_md,
            }
            skill = gated.get(ref.ordinal)
            if skill:
                row.update(step_md="", practice=self.practice(skill))
            rows.append(row)
        return rows

    def practice(self, skill: str) -> dict[str, Any]:
        """Progress of one skill as the page shows it."""
        return {
            "skill": skill,
            "label": SKILLS[skill],
            "done": min(self.counts[skill], self.times),
            "need": self.times,
        }

    def cut(self, refs: Sequence[SolveRefStep], window: list[SolveRefStep]) -> list[SolveRefStep]:
        """The part of a fill window AI may write: up to the first gated step."""
        gated = self.gated(refs)
        for index, ref in enumerate(window):
            if ref.ordinal in gated:
                return window[:index]
        return window


async def load_state(session: AsyncSession, user_id: uuid.UUID) -> EarnState:
    """Read the rule's settings and the student's ledger."""
    if not await get_config(session, "solve_earn_enabled", default=True):
        return EarnState(times=0)
    raw = await get_config(session, "solve_earn_times", default=DEFAULT_TIMES)
    try:
        times = max(1, min(MAX_TIMES, int(raw)))
    except (TypeError, ValueError):
        times = DEFAULT_TIMES
    state = EarnState(times=times)
    rows = (
        await session.execute(
            select(SolveEvent.kind, SolveEvent.payload)
            .join(SolveAttempt, SolveAttempt.id == SolveEvent.attempt_id)
            .where(
                SolveAttempt.user_id == user_id,
                SolveAttempt.deleted_at.is_(None),
                SolveEvent.kind.in_((EARNED, SHOWN)),
            )
        )
    ).all()
    for kind, payload in rows:
        spot = (str(payload.get("problem_id")), int(payload.get("ordinal", 0)))
        if kind == EARNED and spot not in state.settled:
            state.counts[str(payload.get("skill"))] += 1
        state.settled.add(spot)
    return state


async def _events_at(session: AsyncSession, attempt_id: uuid.UUID, ordinal: int) -> set[str]:
    rows = (
        await session.execute(
            select(SolveEvent.kind, SolveEvent.payload).where(
                SolveEvent.attempt_id == attempt_id,
                SolveEvent.kind.in_(("hint_given", "move_written")),
            )
        )
    ).all()
    return {
        kind
        for kind, payload in rows
        if ordinal in (payload.get("step_ordinal"), (payload.get("key") or {}).get("step_ordinal"))
    }


async def was_tried(session: AsyncSession, attempt_id: uuid.UUID, ordinal: int) -> bool:
    """Whether the student has at least attempted, skipped or asked for a hint here."""
    row = await session.scalar(
        select(SolveStep.id).where(
            SolveStep.attempt_id == attempt_id, SolveStep.ordinal == ordinal
        )
    )
    return row is not None or "hint_given" in await _events_at(session, attempt_id, ordinal)


def _add(
    session: AsyncSession, attempt: SolveAttempt, kind: str, ref: SolveRefStep, skill: str
) -> None:
    session.add(
        SolveEvent(
            attempt_id=attempt.id,
            kind=kind,
            payload={
                "skill": skill,
                "problem_id": str(ref.problem_id),
                "ordinal": ref.ordinal,
            },
        )
    )


async def record_correct(
    session: AsyncSession,
    state: EarnState,
    *,
    attempt: SolveAttempt,
    refs: Sequence[SolveRefStep],
    ref: SolveRefStep,
    steady: bool = True,
) -> dict[str, Any] | None:
    """Settle a gated step the student just got right.

    v4.5.0：``steady`` 为 False（书写过程显示「很吃力」）时，这次写对不算学会。

    Returns:
        dict[str, Any] | None: the skill's progress plus whether this one counted;
        None when the step was not gated.
    """
    skill = state.gated(refs).get(ref.ordinal)
    if skill is None:
        return None
    alone = steady and not await _events_at(session, attempt.id, ref.ordinal)
    _add(session, attempt, EARNED if alone else SHOWN, ref, skill)
    state.settled.add((str(ref.problem_id), ref.ordinal))
    if alone:
        state.counts[skill] += 1
    await session.flush()
    return {**state.practice(skill), "counted": alone}


async def note_shown(
    session: AsyncSession,
    state: EarnState,
    *,
    attempt: SolveAttempt,
    refs: Sequence[SolveRefStep],
    ordinal: int,
) -> None:
    """Remember that the student has now seen how a gated step is written."""
    skill = state.gated(refs).get(ordinal)
    ref = next((r for r in refs if r.ordinal == ordinal), None)
    if skill is None or ref is None:
        return
    _add(session, attempt, SHOWN, ref, skill)
    state.settled.add((str(ref.problem_id), ordinal))
    await session.flush()

