"""费曼对话树：知识点清单、出题调度、判定落库、分叉（v3.3.0）.

职责边界：**进度由这里决定，模型只负责提问、判定和讲解**。

* 知识点取笔记作者写在属性里的 ``keywords``；没有的才从标题等处抽取。每个知识点一道
  主线题，点数多于题位时把相邻的点并进同一题，不悄悄丢掉。
* 主线每题只判一次。答得不好（或用户说没懂）就在该节点下长出一条分叉，主线照常前进，
  所以同一个点不会反复占住主线。
* 判定落在「服务端记着的当前题」上，不靠模型报题号。
* 每次判定同步写 ``learning_entries``，掌握度、待复习与命题重考沿用同一份口径。
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, FieldValidationError, NotFound
from app.models.enums import EntryType
from app.models.feynman_tree import FeynmanNode, FeynmanSession
from app.models.learning import LearningEntry
from app.models.node import Node
from app.services import quiz_paper
from app.services.feynman_service import (
    QUESTION_TYPES,
    TREE_VERDICT_TO_SEVERITY,
    TREE_VERDICTS,
    _is_unanswered,
    question_mix,
)
from app.services.feynman_tree_prompt import FEYNMAN_TREE_PROMPT_VERSION, JUDGE_MARKER
from app.services.isolation import UserScopedRepository
from app.services.rag_context import truncate_to_tokens
from app.services.scope import (
    ContentScope,
    apply_node_scope,
    node_detail_options,
    node_visible_to_user,
)

__all__ = [
    "MAX_QUESTIONS",
    "Chapter",
    "Judgement",
    "MarkerStream",
    "Plan",
    "add_branch",
    "build_plan",
    "clean_reply",
    "create_session",
    "current_main",
    "fetch_chapters",
    "finish_session",
    "get_node",
    "get_session",
    "is_echo",
    "is_question",
    "is_refusal",
    "judge_branch",
    "judge_main",
    "list_nodes",
    "list_summaries",
    "main_section",
    "node_out",
    "parse_judgement",
    "question_problem",
    "read_object",
    "session_out",
]

#: 一轮最多几道主线题，再多用户坐不住。
MAX_QUESTIONS: Final[int] = 10
#: 点数超过题位时一题最多串几个点。
_MAX_POINTS_PER_QUESTION: Final[int] = 3
#: 没写 keywords 的笔记最多抽几个点（示例书作者自己写 3–8 个）。
_MAX_EXTRACTED: Final[int] = 8
#: 一轮的节点总数上限与单条分叉的消息上限：防止一棵树无限占库。
_MAX_NODES: Final[int] = 80
MAX_MESSAGES: Final[int] = 80
#: 每个知识点给模型看的原文上限。
_SECTION_TOKENS: Final[int] = 900

_CONCEPT_LEN: Final[int] = 60
_GAP_LEN: Final[int] = 200
_FORK_LEN: Final[int] = 16


# ---------------------------------------------------------------------------
# 知识点清单
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Chapter:
    """One selected note.

    Attributes:
        title: note title.
        body: markdown body.
        keywords: key points the author listed in the note's properties.
    """

    title: str
    body: str
    keywords: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Slot:
    """One main-line question before it is asked."""

    points: tuple[str, ...]
    chapter: str
    question_type: str


@dataclass(slots=True)
class Plan:
    """The main line of a round.

    Attributes:
        slots: questions in order.
        skipped: key points that did not fit.
    """

    slots: list[Slot] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def as_payload(self) -> dict[str, Any]:
        """Preview shown before the round starts."""
        return {
            "question_count": len(self.slots),
            "point_count": sum(len(s.points) for s in self.slots),
            "slots": [{"points": list(s.points), "chapter": s.chapter} for s in self.slots],
            "skipped": self.skipped,
        }


def _read_keywords(data: Any) -> tuple[str, ...]:
    """Read ``keywords`` from a note's properties; accepts a string or a list."""
    raw = data.get("keywords") if isinstance(data, Mapping) else None
    if isinstance(raw, str):
        words: list[str] = re.split(r"[,，、;；]", raw.strip("[] "))
    elif isinstance(raw, list):
        words = [w for w in raw if isinstance(w, str)]
    else:
        return ()
    out: list[str] = []
    for word in words:
        name = re.sub(r"[*`#]|\[\[|\]\]", "", word).strip(" \"'")
        # 作者写的词基本照单全收，只剔除「练习」「总结」这类不是知识点的词。
        if not name or len(name) > _CONCEPT_LEN or quiz_paper.is_generic_name(name):
            continue
        if name not in out:
            out.append(name)
    return tuple(out)


async def fetch_chapters(
    session: AsyncSession,
    scope: ContentScope,
    *,
    space_id: uuid.UUID,
    titles: Sequence[str],
) -> list[Chapter]:
    """Read the selected notes through the same gates as the document page (H1/C4).

    Args:
        session: database session.
        scope: the caller's read scope.
        space_id: server-resolved book.
        titles: selected note titles, in reader order.

    Returns:
        list[Chapter]: visible notes only, in the given order.
    """
    wanted = list(dict.fromkeys(t.strip() for t in titles if t.strip()))
    stmt = apply_node_scope(
        select(Node)
        .where(Node.space_id == space_id, Node.title.in_(wanted))
        .order_by(Node.path)
        .options(*node_detail_options()),
        scope,
    )
    nodes = (await session.execute(stmt)).scalars().all()
    out: list[Chapter] = []
    for title in wanted:
        for node in nodes:
            if node.title != title or not node_visible_to_user(node, scope):
                continue
            body = node.content.body if node.content is not None else ""
            props = node.frontmatter.data if node.frontmatter is not None else {}
            out.append(Chapter(title=title, body=body or "", keywords=_read_keywords(props)))
            break
    return out


def _points_of(chapter: Chapter) -> list[str]:
    """Key points of one note: author's keywords first, extraction as fallback."""
    if chapter.keywords:
        return list(chapter.keywords)
    ranked = quiz_paper.rank_points({chapter.title: chapter.body})
    return [p.name for p in ranked[:_MAX_EXTRACTED]] or [chapter.title]


def _question_types(count: int, level: str) -> list[str]:
    """Spread the four question types over ``count`` questions, easy to hard."""
    if count < 3:
        return [QUESTION_TYPES[0], QUESTION_TYPES[3]][:count]
    mix = question_mix(count, level)
    return [name for name, n in zip(QUESTION_TYPES, mix, strict=True) for _ in range(n)]


def build_plan(chapters: Sequence[Chapter], level: str = "beginner") -> Plan:
    """Turn the selected notes into the main line: one question per key point.

    More points than :data:`MAX_QUESTIONS` are merged with their neighbours from
    the same note. Whatever still does not fit is reported in ``skipped`` so the
    reader sees it; nothing is dropped silently.

    Args:
        chapters: notes in reader order.
        level: decides the question-type mix.

    Returns:
        Plan: deterministic for the same input.
    """
    seen: set[str] = set()
    grouped: list[tuple[str, list[str]]] = []
    for chapter in chapters:
        own = [p for p in _points_of(chapter) if p not in seen]
        seen.update(own)
        if own:
            grouped.append((chapter.title, own))
    if not grouped:
        return Plan()

    # 逐步放宽「一题几个点」，直到放得下；同一题的点只来自同一篇笔记。
    cells: list[tuple[str, list[str]]] = []
    for size in range(1, _MAX_POINTS_PER_QUESTION + 1):
        cells = [
            (title, points[i : i + size])
            for title, points in grouped
            for i in range(0, len(points), size)
        ]
        if len(cells) <= MAX_QUESTIONS:
            break
    skipped: list[str] = []
    if len(cells) > MAX_QUESTIONS:
        # 各篇轮流取，避免选了多篇却只考前几篇。
        order: list[tuple[str, list[str]]] = []
        lanes = [[c for c in cells if c[0] == title] for title, _ in grouped]
        while any(lanes):
            order.extend(lane.pop(0) for lane in lanes if lane)
        kept = order[:MAX_QUESTIONS]
        skipped = [p for cell in cells if cell not in kept for p in cell[1]]
        cells = [cell for cell in cells if cell in kept]
    types = _question_types(len(cells), level)
    return Plan(
        slots=[
            Slot(points=tuple(points), chapter=title, question_type=kind)
            for (title, points), kind in zip(cells, types, strict=True)
        ],
        skipped=skipped,
    )


# ---------------------------------------------------------------------------
# 本题资料：只给知识点对应的段落
# ---------------------------------------------------------------------------

_HEADING_RE: Final = re.compile(r"^#{1,6}\s+")


def _sections(body: str) -> list[str]:
    """Split a note at its headings."""
    out: list[list[str]] = [[]]
    in_code = False
    for line in body.splitlines():
        if line.lstrip().startswith("```"):
            in_code = not in_code
        if not in_code and _HEADING_RE.match(line) and any(x.strip() for x in out[-1]):
            out.append([])
        out[-1].append(line)
    return ["\n".join(lines).strip() for lines in out if any(x.strip() for x in lines)]


def _relevance(section: str, point: str) -> float:
    """How much a section is about ``point``; headings count most."""
    heading, _, rest = section.partition("\n")
    squeeze = str.maketrans("", "", " $\\*_`")
    head, text, name = (s.translate(squeeze).lower() for s in (heading, rest, point))
    if not name:
        return 0.0
    score = 6.0 * (name in head) + min(text.count(name), 5)
    if score == 0 and len(name) > 2:
        grams = [name[i : i + 2] for i in range(len(name) - 1)]
        score = sum(2 * (g in head) + (g in text) for g in grams) / len(grams)
    return score


def main_section(body: str, points: Sequence[str], *, max_tokens: int = _SECTION_TOKENS) -> str:
    """Pick the paragraphs of one note that talk about ``points``.

    Args:
        body: full note body.
        points: key points of the question.
        max_tokens: ceiling for the excerpt.

    Returns:
        str: excerpt in document order; the note's opening when nothing matches.
    """
    parts = _sections(body)
    if not parts:
        return ""
    picked: set[int] = set()
    title = parts[0].partition("\n")[0]
    for point in points:
        if _relevance(title, point) >= 6:
            # 知识点就是这一章本身：每个小节都会提到它，真正讲它的是开头的定义。
            picked.update(range(min(2, len(parts))))
            continue
        ranked = sorted(range(len(parts)), key=lambda i: (-_relevance(parts[i], point), i))
        picked.update(i for i in ranked[:2] if _relevance(parts[i], point) > 0)
    if not picked:
        picked = {0}
    share = max(120, max_tokens // len(picked))
    return "\n\n".join(truncate_to_tokens(parts[i], share) for i in sorted(picked))


# ---------------------------------------------------------------------------
# 模型输出：标记剥离与判定解析
# ---------------------------------------------------------------------------


#: 模型偶尔用中文写档位。
_VERDICT_ALIASES: Final[dict[str, str | None]] = {
    "正确": "correct",
    "部分正确": "partial",
    "错误": "wrong",
    "含糊": "vague",
    "未作答": "unanswered",
    "null": None,
    "": None,
}


@dataclass(frozen=True, slots=True)
class Judgement:
    """What the model decided about the reader's words."""

    verdict: str | None = None
    confused: bool = False
    gap: str = ""
    fork: str = ""
    resolved: bool = False


def read_object(text: str) -> tuple[dict[str, Any] | None, int]:
    r"""Read one JSON object at the start of ``text``, tolerating raw LaTeX.

    模型在 JSON 里写公式时几乎从不转义反斜杠：``\varepsilon`` 直接解析报错，
    ``\to`` 更糟，会被读成制表符。所以先按原样找到对象结尾，再把反斜杠当普通字符。

    Args:
        text: model output starting at the opening brace.

    Returns:
        tuple: the object and where it ends. ``(None, 0)`` when it is not closed
        yet, ``(None, end)`` when it is closed but broken.
    """
    if not text.startswith("{"):
        return None, 0
    depth, quoted, end = 0, False, 0
    for index, char in enumerate(text):
        if char == '"' and text[index - 1] != "\\":
            quoted = not quoted
        elif not quoted and char in "{}":
            depth += 1 if char == "{" else -1
            if depth == 0:
                end = index + 1
                break
    if end == 0:
        return None, 0
    raw = re.sub(r'\\+(?!["\\])', lambda _: "\\\\", text[:end])
    try:
        obj = json.loads(raw)
    except ValueError:
        return None, end
    return (obj, end) if isinstance(obj, dict) else (None, end)


def _short(value: Any, limit: int) -> str:
    """Collapse whitespace and clip."""
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _fork_name(value: Any) -> str:
    """Keep a fork only when it reads like a name; a sentence is not a node title."""
    name = _short(value, _CONCEPT_LEN).strip("「」\"'。. ")
    return name if len(name) <= _FORK_LEN else ""


def parse_judgement(raw: Any) -> Judgement | None:
    """Validate a judgement object; anything unusable becomes None."""
    if not isinstance(raw, dict) or not ({"verdict", "resolved"} & raw.keys()):
        return None
    verdict = raw.get("verdict")
    if isinstance(verdict, str):
        verdict = _VERDICT_ALIASES.get(verdict.strip(), verdict.strip().lower())
    if verdict is not None and verdict not in TREE_VERDICTS:
        return None
    return Judgement(
        verdict=verdict,
        confused=raw.get("confused") is True,
        gap=_short(raw.get("gap"), _GAP_LEN),
        fork=_fork_name(raw.get("fork")),
        resolved=raw.get("resolved") is True,
    )


class MarkerStream:
    """Incrementally split model output into text and the judgement marker.

    The marker may be cut anywhere across chunks. Text is released as soon as it
    can no longer be the start of one, so streaming stays smooth and protocol
    noise never reaches the reader.
    """

    #: 判定 JSON 再长也到不了这个数；超过说明模型写坏了，丢掉标记继续走正文。
    _MAX_JSON: Final = 1200

    def __init__(self) -> None:
        """Start with an empty buffer."""
        self._buffer = ""

    def feed(self, text: str) -> list[tuple[str, Any]]:
        """Add a chunk; return ``("text", str)`` and ``("judge", obj)`` events."""
        self._buffer += text
        return self._drain(final=False)

    def flush(self) -> list[tuple[str, Any]]:
        """Release whatever is left once the stream has ended."""
        return self._drain(final=True)

    def _drain(self, *, final: bool) -> list[tuple[str, Any]]:
        out: list[tuple[str, Any]] = []
        while self._buffer:
            at = self._buffer.find(JUDGE_MARKER)
            if at < 0:
                tail = self._partial()
                # 流尾悬着的半个标记不是正文；孤零零一个 @ 则当正文放行。
                keep = 0 if final and tail < 2 else tail
                cut = len(self._buffer) - keep
                if cut:
                    out.append(("text", self._buffer[:cut]))
                self._buffer = "" if final else self._buffer[cut:]
                break
            if at:
                out.append(("text", self._buffer[:at]))
                self._buffer = self._buffer[at:]
            body = self._buffer[len(JUDGE_MARKER) :].lstrip(" \t\r\n:：`")
            if not body:
                if final:
                    self._buffer = ""
                break
            obj, end = read_object(body)
            if obj is None:
                waiting = body.startswith("{") and end == 0 and len(body) < self._MAX_JSON
                if waiting and not final:
                    break
                self._buffer = body.partition("\n")[2]
                continue
            out.append(("judge", obj))
            self._buffer = body[end:].lstrip("`")
        return out

    def _partial(self) -> int:
        """Length of the longest buffer tail that could begin the marker."""
        for size in range(min(len(self._buffer), len(JUDGE_MARKER) - 1), 0, -1):
            if JUDGE_MARKER.startswith(self._buffer[-size:]):
                return size
        return 0


# ---------------------------------------------------------------------------
# 对模型产出的确定性把关
# ---------------------------------------------------------------------------

_SQUEEZE: Final = re.compile(r"[\s$\\*_`{}()（）「」\"'“”，,。.？?！!：:；;、\-]")

_CONFUSED_RE: Final = re.compile(
    r"(?:不太?|没太?|搞不|弄不|看不|没有|没搞|没弄)(?:懂|明白|理解|清楚|弄懂|搞懂)"
    r"|不知道为什么|拿不准|不确定|想不通"
)
_ASKING_RE: Final = re.compile(
    r"[?？]|为什么|为啥|什么|怎么|如何|哪里|哪个|能不能|可不可以|是不是|举个?例|讲讲|再讲|不懂|吗"
)

#: 公式里的希腊字母与写成汉字/符号的同一个概念要能对上（``ε-δ`` 与 ``$\\varepsilon$``）。
_GREEK: Final[dict[str, str]] = {
    r"\varepsilon": "ε",
    r"\epsilon": "ε",
    r"\delta": "δ",
    r"\alpha": "α",
    r"\beta": "β",
    r"\lambda": "λ",
    r"\theta": "θ",
    r"\pi": "π",
}


def _squeeze(text: str) -> str:
    """Drop spaces, punctuation and LaTeX noise so names compare reliably."""
    for latex, char in _GREEK.items():
        text = text.replace(latex, char)
    return _SQUEEZE.sub("", text).lower()


def _mentions(text: str, name: str) -> bool:
    """Whether ``text`` names the point, allowing small rewording (常量与变量 / 常量和变量)."""
    if name in text:
        return True
    grams = [name[i : i + 2] for i in range(len(name) - 1)]
    return len(name) > 2 and sum(g in text for g in grams) * 2 >= len(grams)


def question_problem(question: str, own: Sequence[str], others: Sequence[str]) -> str:
    """Why a generated question may not be shown; "" when it is fine.

    A question must name (one of) its own key points and must not bring in another
    point of the same round -- that one has, or will have, its own question.

    Args:
        question: model output.
        own: key points this question is about.
        others: every other key point of the round.

    Returns:
        str: a reason usable as a correction hint, or "".
    """
    text = _squeeze(question)
    if not text:
        return "没有写出题目"
    mine = [_squeeze(p) for p in own]
    if not any(_mentions(text, m) for m in mine if m):
        return f"题目里没有出现「{own[0]}」"
    for name in mine:
        text = text.replace(name, "")
    for other in others:
        name = _squeeze(other)
        if len(name) >= 2 and name in text and not any(name in m for m in mine):
            return f"题目扯到了「{other}」"
    return ""


def clean_reply(text: str) -> str:
    """Trim the comment and drop a leading 「点评：」 label."""
    return re.sub(r"^\s*(?:【?点评】?\s*[:：]?)\s*", "", text).strip()


def is_echo(reply: str, said: str) -> bool:
    """Whether the comment merely repeats the reader's own words."""
    a, b = _squeeze(clean_reply(reply)), _squeeze(said)
    return not a or (len(b) >= 2 and (a == b or (len(a) <= len(b) * 1.2 and b in a)))


def is_refusal(text: str) -> bool:
    """An empty answer or a whole-sentence 「不会」: no model call is needed."""
    return _is_unanswered(text)


def is_question(text: str) -> bool:
    """Whether the reader is asking rather than explaining."""
    return _ASKING_RE.search(text) is not None


# ---------------------------------------------------------------------------
# 读写（C3：user_id 由仓储钉死，space_id 由路由解析）
# ---------------------------------------------------------------------------


async def create_session(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID,
    plan: Plan,
    chapters: Sequence[str],
    level: str,
    persona: str,
    guide: str,
) -> FeynmanSession:
    """Create the round with its whole main line laid out."""
    if not plan.slots:
        raise FieldValidationError("所选内容里没有找到可以讲的知识点，请换一篇正文笔记")
    row = FeynmanSession(
        user_id=user_id,
        space_id=space_id,
        title="、".join(chapters)[:500],
        chapters=list(chapters),
        level=level,
        persona=persona,
        guide=guide,
        status="active",
        skipped_points=plan.skipped,
    )
    session.add(row)
    await session.flush()
    session.add_all(
        FeynmanNode(
            session_id=row.id,
            kind="main",
            ordinal=index,
            concept="、".join(slot.points)[:200],
            points=list(slot.points),
            chapter=slot.chapter[:500],
            question_type=slot.question_type,
            status="pending",
        )
        for index, slot in enumerate(plan.slots, start=1)
    )
    await session.flush()
    return row


async def get_session(
    session: AsyncSession, *, user_id: uuid.UUID, space_id: uuid.UUID, session_id: uuid.UUID
) -> FeynmanSession:
    """Read one round; someone else's or another book's is a plain 404."""
    repo = UserScopedRepository(session, FeynmanSession, user_id=user_id)
    row = await repo.get(session_id)
    if row is None or row.space_id != space_id:
        raise NotFound("没有找到这次费曼学习记录")
    return row  # type: ignore[no-any-return]


async def list_nodes(session: AsyncSession, session_id: uuid.UUID) -> list[FeynmanNode]:
    """All nodes: main line in question order, then branches in creation order."""
    rows = await session.scalars(
        select(FeynmanNode)
        .where(FeynmanNode.session_id == session_id)
        .order_by(FeynmanNode.kind.desc(), FeynmanNode.ordinal)
    )
    return list(rows)


async def get_node(
    session: AsyncSession, owner: FeynmanSession, node_id: uuid.UUID, *, lock: bool = False
) -> FeynmanNode:
    """Read one node of an already authorised session."""
    stmt = select(FeynmanNode).where(FeynmanNode.id == node_id, FeynmanNode.session_id == owner.id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    row = await session.scalar(stmt)
    if row is None:
        raise NotFound("没有找到这个节点")
    return row


def current_main(nodes: Sequence[FeynmanNode]) -> FeynmanNode | None:
    """The main-line question waiting to be asked or answered."""
    return next((n for n in nodes if n.kind == "main" and n.status != "judged"), None)


def node_out(node: FeynmanNode) -> dict[str, Any]:
    """Wire shape of one node."""
    return {
        "id": str(node.id),
        "parent_id": str(node.parent_id) if node.parent_id else None,
        "kind": node.kind,
        "ordinal": node.ordinal,
        "concept": node.concept,
        "chapter": node.chapter,
        "status": node.status,
        "verdict": node.verdict,
        "confused": node.confused,
        "by_user": node.by_user,
        "gap": node.gap,
        "question": node.question,
        "answer": node.answer,
        "feedback": node.feedback,
        "messages": node.messages,
    }


def _tally(nodes: Sequence[FeynmanNode]) -> dict[str, int]:
    """Counts shown on the tree header and the dashboard."""
    mains = [n for n in nodes if n.kind == "main"]
    branches = [n for n in nodes if n.kind == "branch"]
    judged = [n for n in mains if n.status == "judged"]
    return {
        "total": len(mains),
        "answered": len(judged),
        "mastered": sum(1 for n in judged if n.verdict == "correct"),
        "branches": len(branches),
        "branches_open": sum(1 for n in branches if n.status != "resolved"),
    }


def session_out(
    row: FeynmanSession, nodes: Sequence[FeynmanNode], *, with_nodes: bool = True
) -> dict[str, Any]:
    """Wire shape of one round."""
    now = current_main(nodes) if row.status == "active" else None
    payload: dict[str, Any] = {
        "id": str(row.id),
        "title": row.title,
        "chapters": row.chapters,
        "level": row.level,
        "persona": row.persona,
        "guide": row.guide,
        "status": row.status,
        "skipped_points": row.skipped_points,
        "current_node_id": str(now.id) if now else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
        **_tally(nodes),
    }
    if with_nodes:
        payload["nodes"] = [node_out(n) for n in nodes]
    return payload


async def list_summaries(
    session: AsyncSession, *, user_id: uuid.UUID, space_id: uuid.UUID, limit: int = 30
) -> list[dict[str, Any]]:
    """This reader's rounds in one book, newest first."""
    repo = UserScopedRepository(session, FeynmanSession, user_id=user_id)
    rows = list(
        await session.scalars(
            repo.scope_select(
                select(FeynmanSession)
                .where(FeynmanSession.space_id == space_id)
                .order_by(FeynmanSession.created_at.desc())
                .limit(limit)
            )
        )
    )
    if not rows:
        return []
    by_session: dict[uuid.UUID, list[FeynmanNode]] = {}
    for node in await session.scalars(
        select(FeynmanNode)
        .where(FeynmanNode.session_id.in_([r.id for r in rows]))
        .order_by(FeynmanNode.ordinal)
    ):
        by_session.setdefault(node.session_id, []).append(node)
    return [session_out(r, by_session.get(r.id, []), with_nodes=False) for r in rows]


def _entry(
    owner: FeynmanSession,
    kind: EntryType,
    *,
    chapter: str | None,
    concept: str | None = None,
    severity: str | None = None,
    payload: dict[str, Any],
) -> LearningEntry:
    """One append-only learning record produced by this round."""
    return LearningEntry(
        user_id=owner.user_id,
        space_id=owner.space_id,
        chapter=chapter or None,
        entry_type=kind,
        concept_name=concept[:200] if concept else None,
        severity=severity,
        payload={"round_id": str(owner.id), "source": "feynman", **payload},
    )


async def add_branch(
    session: AsyncSession,
    owner: FeynmanSession,
    parent: FeynmanNode,
    *,
    concept: str,
    by_user: bool,
    gap: str = "",
) -> FeynmanNode:
    """Grow a branch under ``parent``; an identical open one is reused."""
    name = _short(concept, _CONCEPT_LEN) or parent.concept[:_CONCEPT_LEN]
    existing = await session.scalar(
        select(FeynmanNode).where(
            FeynmanNode.parent_id == parent.id,
            FeynmanNode.concept == name,
            FeynmanNode.status != "resolved",
        )
    )
    if existing is not None:
        return existing
    total, top = (
        await session.execute(
            select(func.count(), func.max(FeynmanNode.ordinal)).where(
                FeynmanNode.session_id == owner.id
            )
        )
    ).one()
    if total >= _MAX_NODES:
        raise BadRequest("这棵树已经很大了，建议新开一轮继续学")
    node = FeynmanNode(
        session_id=owner.id,
        parent_id=parent.id,
        kind="branch",
        ordinal=int(top or 0) + 1,
        concept=name,
        chapter=parent.chapter,
        status="open",
        by_user=by_user,
        gap=gap,
    )
    session.add(node)
    await session.flush()
    return node


async def judge_main(
    session: AsyncSession, owner: FeynmanSession, node: FeynmanNode, verdict: Judgement | None
) -> FeynmanNode | None:
    """Record the verdict of a main-line question; grow a branch when shaky.

    ``None`` means the model never produced a usable verdict: the question is
    closed as undecided and nothing is written to the mastery records, because a
    guess there would be a false claim about the reader.

    Returns:
        FeynmanNode | None: the new branch, if any.
    """
    node.status = "judged"
    if verdict is None:
        await session.flush()
        return None
    value = verdict.verdict
    if _is_unanswered(node.answer):
        value = "unanswered"
    elif value == "unanswered":
        # 用户写了实质内容，模型却判「未作答」：按看不出是否真懂处理。
        value = "vague"
    node.verdict = value
    # 弱模型常漏报困惑：用户自己说了没懂，就以用户的话为准。
    node.confused = verdict.confused or _CONFUSED_RE.search(node.answer) is not None
    shaky = value != "correct"
    node.gap = verdict.gap if shaky or node.confused else ""
    branch: FeynmanNode | None = None
    if shaky or node.confused:
        # 分叉名撞上主线别的知识点会让人分不清：那一点有自己的题，这里仍叫本题的名字。
        taken = {
            p for n in await list_nodes(session, owner.id) if n.kind == "main" for p in n.points
        }
        name = "" if verdict.fork in taken else verdict.fork
        branch = await add_branch(session, owner, node, concept=name, by_user=False, gap=node.gap)
    for point in node.points or [node.concept]:
        if shaky:
            session.add(
                _entry(
                    owner,
                    EntryType.WEAKNESS,
                    chapter=node.chapter,
                    concept=point,
                    severity=TREE_VERDICT_TO_SEVERITY[value or "vague"],
                    payload={
                        "node_id": str(branch.id) if branch else str(node.id),
                        "evidence": f"第 {node.ordinal} 题：{node.gap or '没有讲清楚'}",
                        "suggestion": (
                            f"到对话树的「{branch.concept if branch else point}」分叉弄懂它，"
                            "再用自己的话讲一遍。"
                        ),
                        "question_type": node.question_type,
                    },
                )
            )
        else:
            session.add(
                _entry(
                    owner,
                    EntryType.FEYNMAN_PASS,
                    chapter=node.chapter,
                    concept=point,
                    payload={"node_id": str(node.id)},
                )
            )
    await session.flush()
    return branch


async def judge_branch(
    session: AsyncSession, owner: FeynmanSession, node: FeynmanNode, verdict: Judgement | None
) -> FeynmanNode | None:
    """Apply one branch turn: verdict, resolution and a possible sub-branch."""
    if node.status == "open":
        node.status = "learning"
    if verdict is None:
        await session.flush()
        return None
    if verdict.verdict is not None:
        node.verdict = verdict.verdict
    if verdict.resolved and node.status != "resolved":
        node.status = "resolved"
        node.verdict = "correct"
        parent = await session.get(FeynmanNode, node.parent_id) if node.parent_id else None
        # 判定长出的那条分叉弄懂了 = 主线这一题的缺口补上了，掌握度随之翻绿。
        if parent is not None and parent.kind == "main" and not node.by_user:
            for point in parent.points or [parent.concept]:
                session.add(
                    _entry(
                        owner,
                        EntryType.FEYNMAN_PASS,
                        chapter=parent.chapter,
                        concept=point,
                        payload={"node_id": str(node.id), "via": "branch"},
                    )
                )
    child: FeynmanNode | None = None
    if verdict.fork and not verdict.resolved and verdict.fork != node.concept:
        child = await add_branch(session, owner, node, concept=verdict.fork, by_user=False)
    await session.flush()
    return child


async def finish_session(session: AsyncSession, owner: FeynmanSession, status: str) -> None:
    """Close the main line and write the round snapshot (idempotent)."""
    if owner.status != "active":
        return
    owner.status = status
    owner.finished_at = datetime.now(UTC)
    nodes = [n for n in await list_nodes(session, owner.id) if n.kind == "main"]
    judged = [n for n in nodes if n.verdict is not None]
    if judged:
        session.add(
            _entry(
                owner,
                EntryType.FEYNMAN,
                chapter=owner.title,
                payload={
                    "source": "feynman_tree",
                    "status": status,
                    "prompt_version": FEYNMAN_TREE_PROMPT_VERSION,
                    "passed": [n.concept for n in judged if n.verdict == "correct"],
                    "weakness_count": sum(1 for n in judged if n.verdict != "correct"),
                },
            )
        )
    await session.flush()
