"""V2.0.0 solve extraction: exercise pages -> reviewable problems (V-A1).

Runs on the ``selfbuild`` queue (same dedicated worker as library builds):
extraction is offline batch work, never on the request path (V-D4). The
heuristic split is deliberately conservative -- a problem lands as
``needs_review`` unless it carries a non-empty answer AND at least two
key-classified steps, in which case it auto-publishes (V2.0.0 supplementary:
the solve modes must work without waiting for a manual review queue). Admin
review remains the final gate: an auto-published problem can still be
rejected, and a re-extraction never overwrites published/rejected rows.

Idempotency key is ``(node_id, ordinal)``: re-running a space never duplicates
problems, and a re-extraction refreshes the statement/answer of rows still in
``needs_review`` while leaving published/rejected rows untouched (an admin's
decision is not silently overwritten by a re-import).

Soft-deleted nodes are skipped here AND filtered at query time, so a deleted
exercise page can never resurface its problems.
"""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any, Final

from sqlalchemy import delete, select

from app.models.enums import SolveProblemStatus
from app.models.node import Node, NodeContent
from app.models.solve import SolveProblem, SolveRefStep
from app.services.quiz_service import is_exercise_page, is_meta_page
from app.tasks.celery_app import app, run_async, task_session

__all__ = ["extract_space_problems", "split_exercise_markdown"]

logger = logging.getLogger("kbsite.tasks.solve")

#: Per-run ceiling: a pathological book must not occupy the worker forever.
_MAX_PROBLEMS_PER_NODE: Final[int] = 200
_MAX_STATEMENT_CHARS: Final[int] = 20_000
_MAX_ANSWER_CHARS: Final[int] = 20_000

#: "## 第 N 题" / "### 12." style headings.
_HEADING_RE: Final[re.Pattern[str]] = re.compile(
    r"^(#{2,4})\s*(?:第\s*(\d+)\s*题[：:.、\s]*(.*)|(\d+)[.、．]\s*(.*))$"
)
#: Obsidian callout question block: "> [!question]- 标题".
_CALLOUT_RE: Final[re.Pattern[str]] = re.compile(
    r"^>\s*\[!question\]([-+]?)\s*(.*)$", re.IGNORECASE
)
#: Answer callout inside a question block.
_ANSWER_RE: Final[re.Pattern[str]] = re.compile(r"^>\s*\[!answer\]([-+]?)\s*(.*)$", re.IGNORECASE)
#: Plain numbered problem line: "1. ..." / "2、..." at line start.
_NUMBERED_RE: Final[re.Pattern[str]] = re.compile(r"^(\d{1,3})[.、．]\s+(.+)$")
#: A step line inside an answer block: "1. ..." / "- ..." / "①...".
_STEP_RE: Final[re.Pattern[str]] = re.compile(r"^(?:\d{1,3}[.、．)]|[-*]|\u2460-\u2473)\s*")

#: Lines that mark a step as KEY (judgement anchor) rather than routine.
_KEY_HINT_RE: Final[re.Pattern[str]] = re.compile(
    r"关键|核心|注意|易错|要点|定理|公式|定义", re.IGNORECASE
)


def _clean_inline(text: str) -> str:
    """Strip markdown emphasis/links enough for a plain title."""
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"\*(.+?)\*", r"\1", text)
    text = re.sub(r"\[(.+?)\]\([^)]*\)", r"\1", text)
    return text.strip()


def split_answer_steps(answer_md: str) -> list[dict[str, str]]:
    """Split an answer block into ordered reference steps.

    Heuristic: numbered/bulleted lines start a new step; other non-empty lines
    continue the current step. ``kind`` is ``key`` when the step text carries a
    key-step hint, else ``routine``. No hint machinery beyond regex -- the admin
    review is the real quality gate.

    Args:
        answer_md: raw answer block markdown (callout markers already removed).

    Returns:
        list[dict[str, str]]: ``{"step_md", "kind"}`` in order; empty when the
        answer has no usable lines.
    """
    steps: list[dict[str, str]] = []
    current: list[str] = []
    for raw in answer_md.splitlines():
        line = raw.strip()
        if not line:
            continue
        if _STEP_RE.match(line):
            if current:
                steps.append(_finish_step(current))
            current = [_STEP_RE.sub("", line, count=1).strip()]
        else:
            if not current:
                current = [line]
            else:
                current.append(line)
    if current:
        steps.append(_finish_step(current))
    return steps


def _finish_step(lines: list[str]) -> dict[str, str]:
    """Join step lines and classify key vs routine."""
    text = "\n".join(lines).strip()
    kind = "key" if _KEY_HINT_RE.search(text) else "routine"
    return {"step_md": text, "kind": kind}


def split_exercise_markdown(body: str) -> list[dict[str, Any]]:
    """Split one exercise page into problem records (heuristic, review-gated).

    Three recognised shapes, tried in order of explicitness:

    1. ``## 第 N 题`` / ``### N.`` headings;
    2. ``> [!question]-`` callout blocks (answer via ``> [!answer]-`` inside);
    3. plain numbered lines ``1. ...`` when neither of the above is present.

    Args:
        body: the page markdown.

    Returns:
        list[dict[str, Any]]: ``{"ordinal", "title", "statement_md",
        "answer_md", "steps"}`` per problem, ordinal 1-based in page order.
    """
    lines = body.splitlines()
    problems: list[dict[str, Any]] = []

    # ---- shape 1 & 2: scan for heading / callout starts -------------------
    starts: list[tuple[int, str, str]] = []  # (line_index, title, kind)
    for index, line in enumerate(lines):
        heading = _HEADING_RE.match(line.strip())
        if heading:
            title = _clean_inline(heading.group(3) or heading.group(5) or "")
            starts.append((index, title, "heading"))
            continue
        callout = _CALLOUT_RE.match(line.strip())
        if callout:
            starts.append((index, _clean_inline(callout.group(2)), "callout"))

    if starts:
        for position, (start, title, kind) in enumerate(starts):
            end = starts[position + 1][0] if position + 1 < len(starts) else len(lines)
            block = lines[start + 1 : end]
            statement_lines: list[str] = []
            answer_lines: list[str] = []
            in_answer = False
            for raw in block:
                stripped = raw.strip()
                answer_marker = _ANSWER_RE.match(stripped)
                if answer_marker:
                    in_answer = True
                    if answer_marker.group(2):
                        answer_lines.append(answer_marker.group(2))
                    continue
                if kind == "callout":
                    if stripped.startswith(">"):
                        content = stripped.lstrip(">").strip()
                        if in_answer:
                            answer_lines.append(content)
                        else:
                            statement_lines.append(content)
                    elif stripped:
                        # A non-quoted line ends the callout block.
                        break
                else:
                    if in_answer:
                        answer_lines.append(stripped)
                    else:
                        statement_lines.append(raw)
            statement = "\n".join(statement_lines).strip()
            answer = "\n".join(answer_lines).strip()
            if not statement and not title:
                continue
            problems.append(
                {
                    "ordinal": len(problems) + 1,
                    "title": title[:400],
                    "statement_md": statement[:_MAX_STATEMENT_CHARS],
                    "answer_md": answer[:_MAX_ANSWER_CHARS],
                    "steps": split_answer_steps(answer),
                }
            )
            if len(problems) >= _MAX_PROBLEMS_PER_NODE:
                break
        return problems

    # ---- shape 3: plain numbered lines ------------------------------------
    numbered: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        match = _NUMBERED_RE.match(line.strip())
        if match:
            numbered.append((index, _clean_inline(match.group(2))))
    if len(numbered) >= 2:
        for position, (start, first_line) in enumerate(numbered):
            end = numbered[position + 1][0] if position + 1 < len(numbered) else len(lines)
            block = [first_line] + [ln.strip() for ln in lines[start + 1 : end]]
            numbered_statement_lines: list[str] = []
            numbered_answer_lines: list[str] = []
            in_answer = False
            for raw in block:
                answer_marker = _ANSWER_RE.match(raw.strip())
                if answer_marker:
                    in_answer = True
                    if answer_marker.group(2):
                        numbered_answer_lines.append(answer_marker.group(2))
                    continue
                if in_answer:
                    numbered_answer_lines.append(raw)
                else:
                    numbered_statement_lines.append(raw)
            statement = "\n".join(numbered_statement_lines).strip()
            answer = "\n".join(numbered_answer_lines).strip()
            problems.append(
                {
                    "ordinal": len(problems) + 1,
                    "title": first_line[:80],
                    "statement_md": statement[:_MAX_STATEMENT_CHARS],
                    "answer_md": answer[:_MAX_ANSWER_CHARS],
                    "steps": split_answer_steps(answer),
                }
            )
            if len(problems) >= _MAX_PROBLEMS_PER_NODE:
                break
    return problems


def _auto_publishable(record: dict[str, Any]) -> bool:
    """Whether an extracted record may skip the manual review queue.

    Conservative heuristic (V2.0.0 supplementary): a non-empty answer block
    plus at least two KEY steps means the problem has enough structure for
    both practice judgement and conceptual auto-correction. Anything weaker
    stays ``needs_review``.

    Args:
        record: one split problem record.

    Returns:
        bool: True when auto-publish is safe enough.
    """
    if not (record.get("answer_md") or "").strip():
        return False
    key_steps = sum(1 for step in record.get("steps", []) if step.get("kind") == "key")
    return key_steps >= 2


async def extract_space_problems_async(
    session: Any = None, *, space_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """Extract reviewable problems from every exercise page of one space.

    Args:
        session: optional injected session (tests).
        space_id: the book to scan; None scans nothing (returns zeros).

    Returns:
        dict[str, Any]: counters ``{"nodes", "created", "refreshed"}``.
    """
    created = 0
    refreshed = 0
    nodes_scanned = 0
    async with task_session(session) as db:
        if space_id is None:
            return {"nodes": 0, "created": 0, "refreshed": 0}
        stmt = (
            select(Node, NodeContent.body)
            .join(NodeContent, NodeContent.node_id == Node.id)
            .where(Node.space_id == space_id, Node.deleted_at.is_(None))
        )
        rows = (await db.execute(stmt)).all()
        for node, body in rows:
            if not is_exercise_page(node.title, node.path):
                continue
            if is_meta_page(node.title, node.path):
                continue
            nodes_scanned += 1
            records = split_exercise_markdown(body or "")
            for record in records:
                existing = (
                    await db.execute(
                        select(SolveProblem).where(
                            SolveProblem.node_id == node.id,
                            SolveProblem.ordinal == record["ordinal"],
                        )
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    # Only refresh rows still awaiting review; an admin's
                    # publish/reject decision survives re-extraction.
                    if existing.status == SolveProblemStatus.NEEDS_REVIEW:
                        existing.title = record["title"]
                        existing.statement_md = record["statement_md"]
                        existing.answer_md = record["answer_md"]
                        await db.execute(
                            delete(SolveRefStep).where(SolveRefStep.problem_id == existing.id)
                        )
                        for step_index, step in enumerate(record["steps"], start=1):
                            db.add(
                                SolveRefStep(
                                    problem_id=existing.id,
                                    ordinal=step_index,
                                    step_md=step["step_md"],
                                    kind=step["kind"],
                                )
                            )
                        if _auto_publishable(record):
                            existing.status = SolveProblemStatus.PUBLISHED
                            existing.meta = {"source": "heuristic_v1_auto", "auto": True}
                        refreshed += 1
                    continue
                auto = _auto_publishable(record)
                problem = SolveProblem(
                    space_id=space_id,
                    node_id=node.id,
                    ordinal=record["ordinal"],
                    title=record["title"],
                    statement_md=record["statement_md"],
                    answer_md=record["answer_md"],
                    status=(
                        SolveProblemStatus.PUBLISHED if auto else SolveProblemStatus.NEEDS_REVIEW
                    ),
                    meta=(
                        {"source": "heuristic_v1_auto", "auto": True}
                        if auto
                        else {"source": "heuristic_v1"}
                    ),
                )
                db.add(problem)
                await db.flush()
                for step_index, step in enumerate(record["steps"], start=1):
                    db.add(
                        SolveRefStep(
                            problem_id=problem.id,
                            ordinal=step_index,
                            step_md=step["step_md"],
                            kind=step["kind"],
                        )
                    )
                created += 1
        await db.commit()
    logger.info(
        "solve extract done space=%s nodes=%s created=%s refreshed=%s",
        space_id,
        nodes_scanned,
        created,
        refreshed,
    )
    return {"nodes": nodes_scanned, "created": created, "refreshed": refreshed}


@app.task(name="app.tasks.solve_tasks.extract_space_problems")
def extract_space_problems(space_id: str) -> dict[str, Any]:
    """Celery entry: extract problems for one space (selfbuild queue).

    Args:
        space_id: the book's UUID as a string.

    Returns:
        dict[str, Any]: extraction counters.
    """
    return run_async(extract_space_problems_async(space_id=uuid.UUID(space_id)))
