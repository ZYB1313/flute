"""V2.0.0 solve shared service: switch gate, projections, error-item creation.

Kept out of the API module so the Celery side and tests can reuse the same
projection rules. Two disciplines are load-bearing here:

* **V-F3 projection** -- student-facing payloads are built by explicit field
  lists. ``first_error_idx`` / ``standard_reason`` / reference answers never
  appear in a student projection; the only place they exist is the admin
  review surface and the server-side judgement itself.
* **V-C1 scoping** -- user rows are read through ``UserScopedRepository``;
  content rows (problems) are filtered by publication AND node visibility.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Final, cast

from sqlalchemy import cast as sql_cast
from sqlalchemy import func, or_, select, union
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import NotFound, SolveTrialLimit
from app.models.enums import (
    SolveAttemptStatus,
    SolveErrorSource,
    SolveErrorStage,
    SolveProblemStatus,
    SolveVerdict,
)
from app.models.node import Node
from app.models.solve import (
    SolveAttempt,
    SolveErrorItem,
    SolveEvent,
    SolveProblem,
    SolveRefStep,
    SolveStep,
)
from app.services.config_service import get_config
from app.services.isolation import UserScopedRepository
from app.services.scope import ContentScope, apply_node_scope, node_visible_to_user
from app.services.solve.earned import EarnState
from app.services.solve.review import review_projection

__all__ = [
    "SOLVE_TRIAL_LIMIT",
    "attempt_is_active",
    "combine_part_verdicts",
    "create_auto_correction",
    "create_error_items_for_attempt",
    "enforce_solve_trial_quota",
    "error_item_student_projection",
    "load_owned_attempt",
    "load_owned_error_item",
    "opening_lead_for_steps",
    "problem_student_projection",
    "problem_visible_to_user",
    "require_solve_enabled",
    "solve_problem_account_clause",
    "solve_trial_usage",
    "step_latex_from_md",
    "visible_published_problems",
]

#: Step text ceiling handed to the symbolic checker (mirrors whitelist cap).
_STEP_LATEX_MAX = 2000

#: Trial quota per solve mode, LIFETIME total (not daily): 2 problems each.
SOLVE_TRIAL_LIMIT: Final[int] = 2

#: V2.2.1（需求②）：每道改错题恰好注入一个典型错误步（典型可解释，绝不乱改）。
_MAX_ERROR_STEPS: Final[int] = 1


def solve_problem_account_clause(user_id: uuid.UUID) -> Any:
    """Strict SQL visibility rule for account-generated solve problems.

    Extracted problems belong to the book. Every ``source='ai'`` row belongs
    exclusively to its composer; a NULL creator (legacy/deleted account) is
    never treated as public.
    """
    return or_(SolveProblem.source != "ai", SolveProblem.created_by == user_id)


def problem_visible_to_user(problem: SolveProblem, user_id: uuid.UUID) -> bool:
    """Pure Python twin of :func:`solve_problem_account_clause`."""
    return problem.source != "ai" or problem.created_by == user_id


async def require_solve_enabled(session: AsyncSession) -> None:
    """Raise 404 when the solve feature switch is off (DB config over env).

    Args:
        session: database session.

    Raises:
        NotFound: the feature is disabled -- indistinguishable from a missing
            route, so a disabled feature cannot be probed.
    """
    raw = await get_config(session, "solve_enabled", default=None)
    if raw is None:
        enabled = get_settings().solve_enabled
    elif isinstance(raw, bool):
        enabled = raw
    elif isinstance(raw, str):
        enabled = raw.strip().lower() in {"1", "true", "yes", "on"}
    else:
        enabled = get_settings().solve_enabled
    if not enabled:
        raise NotFound("功能未开放")


def combine_part_verdicts(
    checks: list[str], judged: tuple[list[str], bool] | None
) -> tuple[list[str], str]:
    """Merge the symbolic and model verdicts of several formulas in one step.

    Args:
        checks: symbolic verdict of each formula against the reference.
        judged: the model's per-formula verdicts and whether the step's result
            was reached; None when no model answered (or none was needed).

    Returns:
        tuple[list[str], str]: verdict per formula, and the verdict of the step.
        One wrong formula makes the step wrong; the step is only correct once its
        result was reached. Without a model, anything unproven stays uncertain.
    """
    model, reached = judged if judged is not None else (["uncertain"] * len(checks), False)
    parts = ["correct" if c == "correct" else m for c, m in zip(checks, model, strict=True)]
    if "incorrect" in parts:
        return parts, "incorrect"
    if judged is None:
        return parts, "correct" if all(p == "correct" for p in parts) else "uncertain"
    return parts, "correct" if reached or "correct" in checks else "uncertain"


def step_latex_from_md(step_md: str) -> str:
    """Extract the first math expression from a reference step's markdown.

    The symbolic checker compares expressions, not prose. A step written as
    ``由公式得 $x^2$`` yields ``x^2``; a step with no math delimiters is used
    verbatim (the whitelist will degrade it to uncertain if it is prose).

    Args:
        step_md: reference step markdown.

    Returns:
        str: the candidate expression, capped at the whitelist input ceiling.
    """
    text = step_md.strip()
    for opener, closer in (("$$", "$$"), ("\\(", "\\)"), ("\\[", "\\]"), ("$", "$")):
        start = text.find(opener)
        if start == -1:
            continue
        end = text.find(closer, start + len(opener))
        if end > start:
            return text[start + len(opener) : end].strip()[:_STEP_LATEX_MAX]
    return text[:_STEP_LATEX_MAX]


def step_prose_from_md(step_md: str) -> str:
    r"""V2.2.0: prose of a reference step with all math segments removed.

    Used as the read-only reasoning lead shown between key steps of a
    correction item. Math delimiters (``$$…$$``, ``$…$``, ``\\(…\\)``,
    ``\\[…\\]``) are stripped; the remaining prose is returned trimmed and
    capped. Pure-math steps yield an empty string (no lead rendered).
    """
    text = step_md.strip()
    for opener, closer in (("$$", "$$"), ("\\(", "\\)"), ("\\[", "\\]"), ("$", "$")):
        out: list[str] = []
        rest = text
        while True:
            start = rest.find(opener)
            if start == -1:
                out.append(rest)
                break
            end = rest.find(closer, start + len(opener))
            if end <= start:
                out.append(rest)
                break
            out.append(rest[:start])
            rest = rest[end + len(closer) :]
        text = "".join(out)
    return " ".join(text.split())[:300]


#: V2.2.1 开头引导上限：保留数学段后比纯散文放宽到 400。
_OPENING_MAX = 400

#: 无解答散文时的静态审题引导（generate 与题目投影同文案）。
OPENING_FALLBACK = "先审题：把已知条件与所求写清楚，再决定第一步的方向。"


def opening_lead_from_md(answer_md: str, limit: int = _OPENING_MAX) -> str:
    r"""V2.2.1: opening lead of a solution WITH math/markdown preserved.

    缺陷①根因修复：旧 ``step_prose_from_md`` 把数学段整段剥掉，引导里所有
    公式位置全是空洞。这里按完整片段（散文段 + 完整数学段）顺序截取到
    ``limit``：绝不产出半个 ``$`` 的残缺定界符；未闭合定界符原样保留
    （前端 KaTeX 兜底），不猜补。空输入返回空串，调用方给静态引导。
    """
    text = answer_md.strip()
    if not text:
        return ""
    segments: list[str] = []
    rest = text
    while rest:
        # 找最先出现的数学定界符（$$ 先于 $，避免把展示式拆成两个行内式）。
        best_start = -1
        best_opener = ""
        best_closer = ""
        for opener, closer in (("$$", "$$"), ("\\(", "\\)"), ("\\[", "\\]"), ("$", "$")):
            start = rest.find(opener)
            if start != -1 and (best_start == -1 or start < best_start):
                best_start, best_opener, best_closer = start, opener, closer
        if best_start == -1:
            segments.append(rest)
            break
        if best_start > 0:
            segments.append(rest[:best_start])
        end = rest.find(best_closer, best_start + len(best_opener))
        if end <= best_start:
            # 未闭合：剩余原样作一段，不猜补定界符。
            segments.append(rest[best_start:])
            break
        segments.append(rest[best_start : end + len(best_closer)])
        rest = rest[end + len(best_closer) :]
    out: list[str] = []
    used = 0
    for seg in segments:
        if used + len(seg) > limit:
            break
        out.append(seg)
        used += len(seg)
    return "".join(out).strip()


def _normalised_with_positions(text: str) -> tuple[str, list[int]]:
    """Strip markdown/math noise while keeping each kept char's source index."""
    chars: list[str] = []
    positions: list[int] = []
    for index, char in enumerate(text):
        if char.isspace() or char in "$*`>#":
            continue
        chars.append(char)
        positions.append(index)
    return "".join(chars), positions


def opening_lead_for_steps(
    answer_md: str, steps: list[dict[str, Any]], *, limit: int = 240
) -> str:
    """Opening of the answer up to (not including) the first key step.

    Generated problems carry the key step's markdown in ``steps``. Locating it
    in the full solution lets the lead stop exactly where the learner must take
    over, instead of arbitrarily cutting the answer at a character budget.
    When no key step can be located, the bounded opening remains the fallback.
    """
    text = answer_md.strip()
    if not text:
        return ""
    first_key = next(
        (
            str(step.get("step_md") or "")
            for step in steps
            if step.get("kind") == "key" and str(step.get("step_md") or "").strip()
        ),
        "",
    )
    prefix = text
    if first_key:
        haystack, positions = _normalised_with_positions(text)
        needle, _ = _normalised_with_positions(first_key)
        found = haystack.find(needle) if len(needle) >= 4 else -1
        if found < 0 and len(needle) >= 12:
            found = haystack.find(needle[:12])
        if found >= 0:
            prefix = text[: positions[found]]
            prefix = re.sub(r"\n\s*(?:\d+[.、)]|[-*])\s*$", "", prefix.rstrip()).strip()
    if not prefix:
        return ""
    return opening_lead_from_md(prefix, limit=limit)


def error_steps_student_view(wrong_steps: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """V2.2.0 / V-F3: student-visible step rows WITHOUT verdict.

    The stored snapshot keeps ``verdict`` for server-side judgement; the
    student projection must never expose which steps are wrong. ``lead_md``
    (read-only reasoning prose) passes through when present.
    """
    rows: list[dict[str, Any]] = []
    for row in wrong_steps or []:
        if not isinstance(row, dict):
            continue
        view: dict[str, Any] = {"ordinal": row.get("ordinal"), "latex": row.get("latex", "")}
        lead = row.get("lead_md")
        if isinstance(lead, str) and lead.strip():
            view["lead_md"] = lead
        rows.append(view)
    return rows


async def visible_published_problems(
    session: AsyncSession,
    *,
    scope: ContentScope,
    space_id: uuid.UUID,
) -> list[tuple[SolveProblem, Node]]:
    """Published problems of one space whose source node the caller may read.

    Soft-deleted nodes are excluded by ``apply_node_scope`` (I13), so a deleted
    exercise page hides its problems without any extra flag here.

    Args:
        session: database session.
        scope: the caller's resolved read scope.
        space_id: the book (server-injected, H1).

    Returns:
        list[tuple[SolveProblem, Node]]: problem + source node pairs in page
        order (node path, then ordinal).
    """
    stmt = (
        select(SolveProblem, Node)
        .join(Node, Node.id == SolveProblem.node_id)
        .where(
            SolveProblem.space_id == space_id,
            SolveProblem.status == SolveProblemStatus.PUBLISHED,
        )
        .order_by(Node.path, SolveProblem.ordinal)
    )
    stmt = apply_node_scope(stmt, scope)
    rows = (await session.execute(stmt)).all()
    return [(problem, node) for problem, node in rows if node_visible_to_user(node, scope)]


async def problem_student_projection(
    session: AsyncSession, problem: SolveProblem, earned: EarnState
) -> dict[str, Any]:
    """Student-facing problem payload (V-F3: no answer / no error index).

    What must never leak is ``answer_md``, ``first_error_idx`` and
    ``standard_reason``. The published reference steps are study material the
    student is allowed to see; ``kind`` is pedagogical metadata, not a secret.
    Steps the student still has to write alone come without their text (v3.8.0).

    Args:
        session: database session.
        problem: a published problem row.
        earned: what this student has earned (see ``solve.earned``).

    Returns:
        dict[str, Any]: ``{id, ordinal, title, statement_md, ref_steps}``.
    """
    steps = (
        (
            await session.execute(
                select(SolveRefStep)
                .where(SolveRefStep.problem_id == problem.id)
                .order_by(SolveRefStep.ordinal)
            )
        )
        .scalars()
        .all()
    )
    step_rows = [
        {"ordinal": step.ordinal, "step_md": step.step_md, "kind": step.kind} for step in steps
    ]
    return {
        "id": str(problem.id),
        "ordinal": problem.ordinal,
        "title": problem.title,
        "statement_md": problem.statement_md,
        "ref_steps": earned.project(steps),
        # 只取解答开头到第一个关键步之前；完整 answer_md 绝不外泄（V-F3）。
        "opening_md": (
            opening_lead_for_steps(problem.answer_md or "", step_rows) or OPENING_FALLBACK
        ),
    }


async def create_error_items_for_attempt(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    attempt: SolveAttempt,
) -> int:
    """Create one error item per incorrect step of a completed attempt.

    ``first_error_idx`` is the 0-based index of the FIRST incorrect step among
    the attempt's steps (ordinal order); it is stored server-side only and
    never projected to the student (V-F3). Uncertain steps do not create error
    items (V-D2: never punish what could not be judged).

    Args:
        session: database session (caller commits).
        user_id: the owner.
        attempt: a completed attempt with steps loaded.

    Returns:
        int: number of error items created (0 when nothing was incorrect).
    """
    steps = (
        (
            await session.execute(
                select(SolveStep)
                .where(SolveStep.attempt_id == attempt.id)
                .order_by(SolveStep.ordinal)
            )
        )
        .scalars()
        .all()
    )
    from app.services.solve.concept_perturb import classify_own_error

    repo = UserScopedRepository(session, SolveErrorItem, user_id=user_id)
    # Idempotency: one error item per (attempt, problem) -- a retried complete
    # must not duplicate the correction queue.
    existing = await repo.list(space_id=attempt.space_id, attempt_id=attempt.id)
    if existing:
        return 0
    refs = {
        ref.ordinal: ref
        for ref in (
            await session.execute(
                select(SolveRefStep).where(SolveRefStep.problem_id == attempt.problem_id)
            )
        )
        .scalars()
        .all()
    }

    def rule_for(ordinal: int, latex: str) -> str | None:
        ref = refs.get(ordinal)
        return classify_own_error(latex, ref.step_md) if ref is not None and latex else None

    created = await _create_self_fixed_item(
        session, repo, attempt=attempt, steps=steps, rule_for=rule_for
    )
    wrong = [step for step in steps if step.verdict.value == "incorrect"]
    if not wrong:
        return created
    first_idx = next(
        (index for index, step in enumerate(steps) if step.verdict.value == "incorrect"),
        None,
    )
    wrong_snapshot = [
        {
            "ordinal": step.ordinal,
            "latex": step.latex,
            "verdict": step.verdict.value,
            # V2.2.0：学生自己的作答没有参考散文，推理文字留空。
            "lead_md": "",
        }
        for step in steps
    ]
    await repo.insert(
        space_id=attempt.space_id,
        problem_id=attempt.problem_id,
        attempt_id=attempt.id,
        source=SolveErrorSource.ATTEMPT,
        wrong_steps=wrong_snapshot,
        first_error_idx=first_idx,
        standard_reason="",
        stage=SolveErrorStage.NONE,
        error_rule=rule_for(wrong[0].ordinal, wrong[0].latex),
    )
    return created + 1


async def _create_self_fixed_item(
    session: AsyncSession,
    repo: UserScopedRepository,
    *,
    attempt: SolveAttempt,
    steps: Sequence[SolveStep],
    rule_for: Any,
) -> int:
    """v4.5.0：写错后又当场改对的第一步，也进错题本，一天后再来重做.

    判定会被原地覆盖，所以从 ``step_submitted`` 事件里找：同一步先判错、最后判对。
    v4.5.0 起事件带 ``latex``（写错的原式）；更早的事件没有原式，跳过。
    """
    final = {step.ordinal: step for step in steps}
    events = (
        (
            await session.execute(
                select(SolveEvent)
                .where(SolveEvent.attempt_id == attempt.id, SolveEvent.kind == "step_submitted")
                .order_by(SolveEvent.created_at, SolveEvent.id)
            )
        )
        .scalars()
        .all()
    )
    wrong_latex: dict[int, str] = {}
    for event in events:
        payload = event.payload if isinstance(event.payload, dict) else {}
        ordinal = payload.get("ordinal")
        latex = payload.get("latex")
        wrong = payload.get("verdict") == "incorrect"
        if wrong and isinstance(ordinal, int) and isinstance(latex, str):
            wrong_latex.setdefault(ordinal, latex)
    fixed = [
        ordinal
        for ordinal in sorted(wrong_latex)
        if ordinal in final and final[ordinal].verdict == SolveVerdict.CORRECT
    ]
    if not fixed:
        return 0
    ordinal = fixed[0]
    ordered = sorted(steps, key=lambda step: step.ordinal)
    snapshot = [
        {
            "ordinal": step.ordinal,
            "latex": wrong_latex[ordinal] if step.ordinal == ordinal else step.latex,
            "verdict": "incorrect" if step.ordinal == ordinal else step.verdict.value,
            "lead_md": "",
        }
        for step in ordered
    ]
    await repo.insert(
        space_id=attempt.space_id,
        problem_id=attempt.problem_id,
        attempt_id=attempt.id,
        source=SolveErrorSource.ATTEMPT,
        wrong_steps=snapshot,
        first_error_idx=[step.ordinal for step in ordered].index(ordinal),
        standard_reason="",
        stage=SolveErrorStage.NONE,
        error_rule=rule_for(ordinal, wrong_latex[ordinal]),
        self_fixed=True,
        review_due_at=datetime.now(UTC) + timedelta(days=1),
    )
    return 1


async def load_owned_attempt(
    session: AsyncSession, *, user_id: uuid.UUID, attempt_id: uuid.UUID
) -> SolveAttempt:
    """Fetch the caller's attempt or raise 404 (existence never leaks).

    Args:
        session: database session.
        user_id: the principal.
        attempt_id: the attempt row id.

    Returns:
        SolveAttempt: the owned, non-deleted attempt.

    Raises:
        NotFound: missing, deleted, or owned by someone else -- all the same.
    """
    repo = UserScopedRepository(session, SolveAttempt, user_id=user_id)
    attempt = await repo.get(attempt_id)
    if attempt is None:
        raise NotFound("作答不存在")
    problem = await session.get(SolveProblem, attempt.problem_id)
    if problem is None or not problem_visible_to_user(problem, user_id):
        raise NotFound("作答不存在")
    return cast(SolveAttempt, attempt)


async def load_owned_error_item(
    session: AsyncSession, *, user_id: uuid.UUID, item_id: uuid.UUID
) -> SolveErrorItem:
    """Fetch the caller's error item or raise 404.

    Args:
        session: database session.
        user_id: the principal.
        item_id: the error item row id.

    Returns:
        SolveErrorItem: the owned, non-deleted item.

    Raises:
        NotFound: missing, deleted, or owned by someone else.
    """
    repo = UserScopedRepository(session, SolveErrorItem, user_id=user_id)
    item = await repo.get(item_id)
    if item is None:
        raise NotFound("错题不存在")
    problem = await session.get(SolveProblem, item.problem_id)
    if problem is None or not problem_visible_to_user(problem, user_id):
        raise NotFound("错题不存在")
    return cast(SolveErrorItem, item)


def attempt_is_active(attempt: SolveAttempt) -> bool:
    """Whether an attempt still accepts step submissions."""
    return attempt.status == SolveAttemptStatus.IN_PROGRESS


# ---------------------------------------------------------------------------
# Trial quota (V2.0.0 supplementary): lifetime totals, counted from rows
# ---------------------------------------------------------------------------


async def solve_trial_usage(session: AsyncSession, user_id: uuid.UUID) -> dict[str, Any]:
    """Lifetime solve usage of one account, counted from owned rows.

    Soft-deleted rows still count: deleting data must not refund quota.
    Practice counts DISTINCT problems ever attempted or generated in practice
    mode (resuming or starting a problem already generated never consumes a
    second slot); correction counts auto-generated items only.

    Args:
        session: database session.
        user_id: the principal.

    Returns:
        dict[str, Any]: ``{"practice_used", "correction_used"}``.
    """
    attempted_ids = select(SolveAttempt.problem_id.label("problem_id")).where(
        SolveAttempt.user_id == user_id
    )
    generated_ids = select(SolveProblem.id.label("problem_id")).where(
        SolveProblem.created_by == user_id,
        SolveProblem.source == "ai",
        func.jsonb_extract_path_text(sql_cast(SolveProblem.meta, JSONB), "quota_mode")
        == "practice",
    )
    practice_ids = union(attempted_ids, generated_ids).subquery()
    practice_used = int(
        await session.scalar(select(func.count()).select_from(practice_ids)) or 0
    )
    correction_used = int(
        await session.scalar(
            select(func.count())
            .select_from(SolveErrorItem)
            .where(
                SolveErrorItem.user_id == user_id,
                SolveErrorItem.source == SolveErrorSource.AUTO,
            )
        )
        or 0
    )
    return {"practice_used": practice_used, "correction_used": correction_used}


async def enforce_solve_trial_quota(session: AsyncSession, user: Any, *, mode: str) -> None:
    """Raise 40313 when a trial account exhausted one mode's lifetime quota.

    Non-trial accounts (activated / legacy) are unlimited and never counted.
    The state authority is ``access_service.get_access`` -- the same single
    source the expiry modal uses (v1.9 discipline).

    Args:
        session: database session.
        user: the authenticated account.
        mode: ``"practice"`` (大题陪写) or ``"correction"`` (改错题).

    Raises:
        SolveTrialLimit: quota exhausted for this mode.
        ValueError: unknown mode (programmer error, never user input).
    """
    if mode not in ("practice", "correction"):
        raise ValueError(f"unknown solve mode: {mode}")
    from app.services.access_service import STATE_TRIAL, get_access

    info = await get_access(session, user)
    if info.state != STATE_TRIAL:
        return
    usage = await solve_trial_usage(session, user.id)
    used = usage["practice_used"] if mode == "practice" else usage["correction_used"]
    if used >= SOLVE_TRIAL_LIMIT:
        label = "大题陪写" if mode == "practice" else "改错题"
        raise SolveTrialLimit(
            f"{label}的试用额度已用完（{SOLVE_TRIAL_LIMIT} 道题），购买激活码后不限次"
        )


# ---------------------------------------------------------------------------
# Auto-composed correction problems (zero model calls, V-D4)
# ---------------------------------------------------------------------------


async def create_auto_correction(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID,
    problem: SolveProblem,
    ref_steps: list[SolveRefStep],
    prefer: str | None = None,
) -> SolveErrorItem | None:
    """Compose one conceptual-error correction item from a published problem.

    v4.5.0：``prefer`` 是学生自己常犯的那类错，能造就优先造这一类。

    A KEY reference step is deterministically perturbed (inequality flip,
    fraction inversion, exponent sign, root removal, trig swap, sign-less
    transposition -- never a low-level arithmetic slip). The item stores the
    FULL step snapshot with the mutated step marked incorrect, so step1/2/3
    work exactly like an attempt-born item (attempt_id stays None).

    Idempotency: one active auto item per (user, problem); a second generate
    on the same problem returns the existing row without consuming quota.

    Args:
        session: database session (caller commits).
        user_id: the owner.
        space_id: the book.
        problem: a published problem of this book.
        ref_steps: its reference steps in ordinal order.
        prefer: v4.5.0 想练的那类错（规则名）。

    Returns:
        SolveErrorItem | None: the created (or existing) item, or None when
        no key step admits a conceptual mutation.
    """
    from app.services.solve.concept_perturb import Perturbation, perturb_step

    repo = UserScopedRepository(session, SolveErrorItem, user_id=user_id)
    existing = await repo.list(
        space_id=space_id, problem_id=problem.id, source=SolveErrorSource.AUTO
    )
    if existing:
        return cast(SolveErrorItem, existing[0])
    # V2.2.1：只注入第一个可解释的概念性错步（按步骤顺序取首处命中），
    # 其余步骤保持原样，绝不乱改。
    mutations: list[tuple[int, Perturbation]] = []
    if prefer:
        for index, step in enumerate(ref_steps):
            mutation = perturb_step(step.step_md, kind=step.kind, prefer=prefer)
            if mutation is not None and mutation.rule == prefer:
                mutations.append((index, mutation))
                break
    for index, step in enumerate(ref_steps):
        if len(mutations) >= _MAX_ERROR_STEPS:
            break
        mutation = perturb_step(step.step_md, kind=step.kind)
        if mutation is None:
            continue
        mutations.append((index, mutation))
        if len(mutations) >= _MAX_ERROR_STEPS:
            break
    if not mutations:
        return None
    wrong_ordinals = {ref_steps[index].ordinal for index, _ in mutations}
    wrong_latex_by_ordinal = {
        ref_steps[index].ordinal: mutation.wrong_latex for index, mutation in mutations
    }
    snapshot = [
        {
            "ordinal": ref.ordinal,
            "latex": (
                wrong_latex_by_ordinal[ref.ordinal]
                if ref.ordinal in wrong_ordinals
                else step_latex_from_md(ref.step_md)
            ),
            "verdict": (
                SolveVerdict.INCORRECT.value
                if ref.ordinal in wrong_ordinals
                else SolveVerdict.CORRECT.value
            ),
            # V2.2.0：参考步的散文推理（只读展示，不含公式答案）。
            "lead_md": step_prose_from_md(ref.step_md),
        }
        for ref in ref_steps
    ]
    item_id = await repo.insert(
        space_id=space_id,
        problem_id=problem.id,
        attempt_id=None,
        source=SolveErrorSource.AUTO,
        wrong_steps=snapshot,
        first_error_idx=mutations[0][0],
        standard_reason="\n".join(mutation.reason for _, mutation in mutations),
        stage=SolveErrorStage.NONE,
        error_rule=mutations[0][1].rule,
    )
    return cast(SolveErrorItem, await repo.get(item_id))


def error_item_student_projection(
    item: SolveErrorItem, *, title: str, statement_md: str
) -> dict[str, Any]:
    """Student-facing correction payload (V-F3: no index / no reason).

    Args:
        item: the owned error item.
        title: the source problem title (empty when hidden).
        statement_md: the source problem statement (empty when hidden).

    Returns:
        dict[str, Any]: the queue/list projection, including ``source``.
    """
    return {
        "id": str(item.id),
        "problem_id": str(item.problem_id),
        "problem_title": title,
        "statement_md": statement_md,
        # V2.2.0 / V-F3：verdict 留在服务端判定，学生端只见序号/公式/推理文字。
        "steps": error_steps_student_view(item.wrong_steps),
        "stage": item.stage.value,
        # V3.5.0：学生自己找对之后才回显错行，用于恢复「放大修改」；此前绝不下发。
        **(
            {"located_idx": item.first_error_idx}
            if item.stage != SolveErrorStage.NONE and item.first_error_idx is not None
            else {}
        ),
        "source": item.source.value,
        "created_at": item.created_at.isoformat() if item.created_at else None,
        # V2.1.1（契约5）：已生成的解释层数（0=未解释，封顶 3 与前端
        # explainMaxed 同口径）。只出层数，explain_history 原文不出学生端。
        "explanation_level": min(len(item.explain_history or []), 3),
        # v4.5.0：错因类别与按时重做（两种改错串联、遗忘规律复习）。
        **review_projection(item),
    }
