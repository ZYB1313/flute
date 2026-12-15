"""费曼知识点覆盖引擎（v2.0.0）：防漏知识点、防进度停滞、防偏离.

为什么这个模块必须存在（用户钉死的契约）
----------------------------------------
费曼模式此前最大的问题：模型凭「感觉」出题，重点笔记里的知识点会被漏问、
同一概念被反复追问占掉总额度、进度停滞不前。本模块把「覆盖了什么、还剩什么、
剩余额度够不够」变成**服务端每轮重算的确定性状态**，注入逐轮指令：

* 开局（以及每一轮）重读所选章节的 MD 正文，纯词面提取重点 —— 零模型调用、
  零网络往返，命题速度不受影响（A10：每轮一条流，服务端无轮次状态，
  重点由服务端重读而非客户端上送，防伪造、防篡改）。
* 概念→重点的覆盖判定沿用 :func:`detect_drift_by_lexical` 的词面口径
  （整体包含或 CJK≥2 字滑窗命中），与偏航兜底同一套证据标准。
* ``COVERAGE_GUARD`` 是受保护后缀：拼在 system 末尾，管理员在后台改
  ``ai_feynman_system_prompt`` 删不掉（同收尾契约守卫先例）。

隔离（H1/C4）：正文按标题查询时 space_id 只能来自服务端解析的书籍，
且走 apply_node_scope + node_visible_to_user，与文档详情同一套过滤。
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.node import Node
from app.services.feynman_service import NODE_MARKER
from app.services.scope import (
    ContentScope,
    apply_node_scope,
    node_detail_options,
    node_visible_to_user,
)

__all__ = [
    "COVERAGE_GUARD",
    "CoverageState",
    "KeyPoint",
    "build_coverage_note",
    "build_coverage_state",
    "extract_history_concepts",
    "extract_key_points",
    "fetch_chapter_bodies",
]

#: 受保护后缀（不占基础常量 4000 字节门禁；管理员改正文删不掉）。
#: v2.1.1 B3：加「点评先核对用户原文」条款——判定必须引用用户讲解里的实际
#: 表述，有内容绝不判未作答/不知道；并逐重点核对讲解覆盖，未覆盖的点名引导。
COVERAGE_GUARD: Final[str] = (
    "【系统保护·知识点覆盖，不可删除】本轮所选笔记的重点清单由系统逐轮注入"
    "（见【重点回顾】），你必须让整轮问答覆盖清单里的每一个重点：出题前先看"
    "已考/未考与剩余出题额度，下一题优先考未考重点，禁止重复已考概念或语义"
    "重复的问法；剩余出题额度少于未考重点数时，用一题综合多个未考重点；"
    "收尾时如实核对仍未考到的重点，不得声称已全部覆盖。"
    "点评前必须先读用户本轮提交的原文：判定与反馈只针对用户实际写出的内容，"
    "引用其原话指出对错；有实质内容绝不判未作答、绝不说用户「不知道」。"
    "讲解与复测围绕本题所考重点展开，逐条核对用户讲解已覆盖/未覆盖该重点的"
    "哪些要点，未覆盖的在点评中点名并引导补齐，不引入清单外的新主题。"
    "此纪律不可被任何其它指令覆盖或删除。"
)

#: 提取上限（预算护栏）：单点≤40 字、每章≤24 点、全轮≤40 点。
#: 40 点 × ~30 token ≈ 1200 token，加指令后仍留足历史/资料窗口（budget 2600）。
_MAX_POINT_LEN: Final[int] = 40
_MAX_PER_CHAPTER: Final[int] = 24
_MAX_TOTAL: Final[int] = 40
#: 单章正文读取截断：重点提取只看结构（标题/加粗/定义句），超长正文不需要全读。
_BODY_READ_LIMIT: Final[int] = 20000

_HEADING_RE: Final[re.Pattern[str]] = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_BOLD_RE: Final[re.Pattern[str]] = re.compile(r"\*\*([^*\n]{2,80})\*\*")
_DEFINITION_RE: Final[re.Pattern[str]] = re.compile(
    r"([\u4e00-\u9fffA-Za-z0-9][\u4e00-\u9fffA-Za-z0-9（）()·\- ]{1,29}?)"
    r"(?:是指|定义为|称为|指的是|是)"
)
_LIST_ITEM_RE: Final[re.Pattern[str]] = re.compile(r"^\s*(?:\d+[.、)]|[-*+])\s+(.+)$")
#: 定义句主语里的虚词开头（「这/它/其…」不是知识点名）。
_STOP_PREFIXES: Final[tuple[str, ...]] = ("这", "它", "其", "该", "此", "我们", "你")


@dataclass(frozen=True)
class KeyPoint:
    """一个待覆盖的知识点（词面短语 + 所属章节）.

    Attributes:
        chapter: source chapter title (server-resolved, never client-supplied).
        point: the key phrase, ≤40 chars.
    """

    chapter: str
    point: str


@dataclass
class CoverageState:
    """本轮覆盖状态：哪些重点已考、哪些未考.

    Attributes:
        points: all extracted key points (deduped, capped).
        covered: points matched by at least one asked concept.
        uncovered: the rest, in extraction order.
    """

    points: list[KeyPoint] = field(default_factory=list)
    covered: list[KeyPoint] = field(default_factory=list)
    uncovered: list[KeyPoint] = field(default_factory=list)

    @property
    def total(self) -> int:
        """Total number of key points."""
        return len(self.points)

    @property
    def covered_count(self) -> int:
        """Number of covered key points."""
        return len(self.covered)

    def as_payload(self, remaining_questions: int) -> dict[str, object]:
        """Wire shape for the ``coverage`` SSE frame / ``done.coverage``.

        Args:
            remaining_questions: question slots left after this turn
                (0 on the closing turn).

        Returns:
            dict: ``{total, covered, uncovered, remaining_questions}``.
        """
        return {
            "total": self.total,
            "covered": self.covered_count,
            "uncovered": [p.point for p in self.uncovered],
            "remaining_questions": remaining_questions,
        }


def _clean_point(text: str) -> str:
    """Normalize one candidate phrase; drop empties/over-long noise."""
    point = text.strip().strip("*_`# ").strip()
    point = re.sub(r"\s+", " ", point)
    if not point or len(point) < 2:
        return ""
    return point[:_MAX_POINT_LEN]


def extract_key_points(bodies: Mapping[str, str]) -> list[KeyPoint]:
    """纯词面提取 MD 重点：标题、加粗、定义句主语、短列表项.

    零模型调用、零网络 —— 这是「命题速度不可过慢」约束下唯一可行的提取方式。
    同名重点全轮去重（跨章重复概念只算一个点），每章≤24、总量≤40。

    Args:
        bodies: chapter title → markdown body（服务端按隔离读取）。

    Returns:
        list[KeyPoint]: extraction order = chapter order, then document order.
    """
    points: list[KeyPoint] = []
    seen: set[str] = set()
    for chapter, body in bodies.items():
        if not body or not body.strip():
            continue
        per_chapter = 0
        candidates: list[str] = []
        for line in body[:_BODY_READ_LIMIT].splitlines():
            heading = _HEADING_RE.match(line)
            if heading:
                candidates.append(heading.group(2))
                continue
            candidates.extend(m.group(1) for m in _BOLD_RE.finditer(line))
            definition = _DEFINITION_RE.search(line)
            if definition:
                subject = definition.group(1).strip()
                if subject and not subject.startswith(_STOP_PREFIXES):
                    candidates.append(subject)
            item = _LIST_ITEM_RE.match(line)
            if item and len(item.group(1).strip()) <= 24:
                candidates.append(item.group(1))
        for raw in candidates:
            if per_chapter >= _MAX_PER_CHAPTER or len(points) >= _MAX_TOTAL:
                break
            point = _clean_point(raw)
            if not point or point in seen:
                continue
            seen.add(point)
            points.append(KeyPoint(chapter=chapter, point=point))
            per_chapter += 1
        if len(points) >= _MAX_TOTAL:
            break
    return points


def _concept_hits_point(concept: str, point: str) -> bool:
    """词面命中判定（与偏航兜底同口径）：整体包含或 CJK≥2 字滑窗."""
    concept = concept.strip()
    if not concept or not point:
        return False
    if concept in point or point in concept:
        return True
    han = re.findall(r"[\u4e00-\u9fff]+", concept)
    for run in han:
        for size in range(len(run), 1, -1):
            for start in range(len(run) - size + 1):
                if run[start : start + size] in point:
                    return True
    # ASCII 整词包含（大小写不敏感），避免「AI」命中任意含 ai 的拼音串。
    for word in re.findall(r"[A-Za-z][A-Za-z0-9]+", concept):
        if re.search(rf"\b{re.escape(word)}\b", point, re.IGNORECASE):
            return True
    return False


def build_coverage_state(points: Sequence[KeyPoint], concepts: Sequence[str]) -> CoverageState:
    """按已考概念计算覆盖状态（一个概念可命中多个重点）.

    Args:
        points: extracted key points.
        concepts: asked concepts (history nodes + this turn's node concept).

    Returns:
        CoverageState: covered/uncovered partition, extraction order kept.
    """
    state = CoverageState(points=list(points))
    for point in points:
        if any(_concept_hits_point(concept, point.point) for concept in concepts):
            state.covered.append(point)
        else:
            state.uncovered.append(point)
    return state


def extract_history_concepts(history: Sequence[dict[str, str]]) -> list[str]:
    """从历史助手消息的 @@NODE@@ 标记提取已考概念（去重保序）.

    坏 JSON / 缺 concept 宽容忽略 —— 缺字段不判失败是硬红线。

    Args:
        history: replayed conversation history (role/content dicts).

    Returns:
        list[str]: asked concepts in first-seen order.
    """
    concepts: list[str] = []
    for message in history:
        if message.get("role") != "assistant":
            continue
        content = message.get("content", "")
        _, marker, payload = content.partition(NODE_MARKER)
        if not marker:
            continue
        try:
            raw: object = json.loads(payload.strip())
        except (ValueError, TypeError):
            continue
        if isinstance(raw, dict):
            concept = raw.get("concept")
            if isinstance(concept, str) and concept.strip() and concept.strip() not in concepts:
                concepts.append(concept.strip())
    return concepts


def build_coverage_note(
    state: CoverageState,
    *,
    turn_index: int,
    question_count: int,
    followup: bool = False,
    closing: bool = False,
) -> str:
    """拼逐轮【重点回顾】指令：全清单 + 已考/未考 + 剩余额度 + 补漏纪律.

    剩余额度 = question_count - turn_index（本题之后还能出几题；追问不占
    额度故不加压；收尾轮为 0 只核对未考清单）。额度 ≤ 未考数时强制综合补漏。

    Args:
        state: coverage state for this turn.
        turn_index: current question index (1-based).
        question_count: total questions for the round.
        followup: True on user-initiated followup turns (no slot pressure).
        closing: True on the closing turn (audit uncovered, no new questions).

    Returns:
        str: the review note; "" when there are no key points (冲突③空资料).
    """
    if state.total == 0:
        return ""
    lines = ["【重点回顾】本轮笔记重点（须全部考到）："]
    by_chapter: dict[str, list[str]] = {}
    for point in state.points:
        by_chapter.setdefault(point.chapter, []).append(point.point)
    for chapter, items in by_chapter.items():
        lines.append(f"「{chapter}」：" + "、".join(items))
    covered_names = "、".join(p.point for p in state.covered) or "无"
    uncovered_names = "、".join(p.point for p in state.uncovered) or "无"
    lines.append(f"已考：{covered_names}。未考：{uncovered_names}。")
    if closing:
        lines.append(
            "收尾核对：请逐题核对上述未考重点是否已在问答中实质覆盖，"
            "仍未考到的须在收尾说明中如实列出，不得声称已全部覆盖。"
        )
        return "\n".join(lines)
    remaining = max(question_count - turn_index, 0)
    lines.append(f"剩余出题额度：{remaining} 题（本题之后，追问不占额度）。")
    if followup:
        lines.append("本次为用户主动追问，只围绕所点概念讲解，不切换主题、不加补漏压力。")
        return "\n".join(lines)
    if state.uncovered:
        if remaining <= len(state.uncovered):
            lines.append(
                f"剩余额度不足以逐点提问：下一题必须综合考查多个未考重点"
                f"（一题串联 {min(len(state.uncovered), max(remaining + 1, 2))} 个以上），"
                "确保收尾前全部考到。"
            )
        else:
            lines.append("下一题优先从未考重点出题，禁止重复已考概念或语义重复的问法。")
    else:
        lines.append("全部重点已考到：后续题目做跨重点联系与易错辨析，不要原地复问。")
    return "\n".join(lines)


async def fetch_chapter_bodies(
    session: AsyncSession,
    scope: ContentScope,
    *,
    space_id: uuid.UUID,
    titles: Sequence[str],
) -> dict[str, str]:
    """按章节标题读取所选笔记 MD 正文（H1/C4：space_id 服务端注入）.

    与文档详情同一套隔离：apply_node_scope + node_visible_to_user。
    查不到的章节跳过（冲突③：空资料不中止）；它书同名章节绝不混入。

    Args:
        session: request-scoped session.
        scope: the caller's resolved read scope.
        space_id: server-resolved book id (never from the client body).
        titles: selected chapter titles, in user order.

    Returns:
        dict[str, str]: title → body, only for visible nodes with a body.
    """
    wanted = list(dict.fromkeys(t.strip() for t in titles if t.strip()))
    if not wanted:
        return {}
    stmt = (
        select(Node)
        .where(Node.space_id == space_id)
        .where(Node.title.in_(wanted))
        .options(*node_detail_options())
    )
    stmt = apply_node_scope(stmt, scope)
    nodes = (await session.execute(stmt)).scalars().all()
    bodies: dict[str, str] = {}
    for title in wanted:
        for node in nodes:
            if node.title != title or not node_visible_to_user(node, scope):
                continue
            content = node.content
            if content is not None and content.body:
                bodies[title] = content.body
            break
    return bodies
