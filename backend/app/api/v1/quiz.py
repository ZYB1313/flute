r"""E 组命题模式的出题端点：SSE 透传（A1）+ 结构化 JSON 契约校验（E6）+ 降级。

事件流形状（与 ``ai.py`` 同一套 ``data: {...}\n\n`` 帧，前端 ``api/quiz.ts`` 按它解析）
--------------------------------------------------------------------
* ``queued`` —— 通道排队位次（A5），原样透传；
* ``question`` —— v1.6：单题校验通过即发（``index`` 1 起），供前端显示命制进度；
* ``reset`` —— v1.6：重生成前通知前端清空已收半轮题目；
* ``questions`` —— 校验通过的完整题目数组（含 ``correct_index`` / ``explain``：
  本地判分与提交后讲解都靠它们。E3 第二层管的是「不进 DOM」，不是「不过网络」；
  总纲明说这是防误看不防审查元素，不要为此自造加密方案）；
* ``degraded`` —— 两次生成都没产出合法题目时的人话通知（E6「降级普通对话并提示
  用户」），之后继续以 ``delta`` 帧流出**普通对话**回答；
* ``delta`` / ``error`` / ``done`` —— 降级对话的正文、流内失败与收尾。

为什么逐题校验逐题发、整轮收口再发全量
------------------------------------
E6 的单题校验（4 选项 / 越界 / 泄题特征 / 水问题）看到**一个完整题目对象**就判得了，
所以 v1.6 起用增量校验器：数组里每多一个完整对象立即校验并发 ``question`` 帧，
前端显示「正在命制第 xx 题」；恰好 4 题与跨题分布这两条整轮校验在流收口时做，
通过后补发 ``questions`` 全量帧（旧契约保持）。半截 JSON 仍然什么也断言不了——
增量校验器只消费配平的对象，未收完整的尾巴留在缓冲区等下一帧 DELTA。

为什么空资料短路在先、``ensure_available`` 在后
--------------------------------------------
与 ``ai.py`` 的对话端点同一顺序（那里有完整论证）：章节资料为空时 C4/T09 要求按
拒答模板如实告知，这是**确定的答案**，不该被误报成「AI 服务不可用」——先查通道
会把两种情况混在一起。

作答提交、复习队列与掌握度看板不在这里：它们不是 AI 入口，属学习数据面，挂在
:mod:`app.api.v1.learning`（``/learning`` 前缀）——C8 的「我的学习」页后续阶段
会直接复用那里的聚合端点。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import case, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.api.isolation import RequestScope, ResolvedSpace

# 复用对话端点的模块级依赖对象：同一个对象才能被 dependency_overrides 覆盖，
# 且 H1 的行为在两个端点间保持逐字一致。
from app.api.v1.ai import Gateway, get_gateway, resolve_space_from_slug  # noqa: F401
from app.core.config import get_settings
from app.core.deps import DbSession
from app.core.errors import FieldValidationError
from app.models.enums import NodeKind, PublishStatus
from app.models.node import Node, NodeContent
from app.schemas.common import ok
from app.services.ai_gateway.gateway import GatewayEventKind
from app.services.ai_gateway.routing import RoutingMode
from app.services.config_service import get_config
from app.services.mastery_weights import build_concept_weights, format_weight_block
from app.services.quiz_paper import (
    BATCH_SIZE,
    MAX_PAPER,
    MAX_SINGLE,
    MIN_PAPER,
    PAPER_RULE,
    DuplicateGuard,
    Plan,
    Slot,
    build_plan,
    excerpt_for,
    round_rules,
    shuffle_options,
    slot_block,
)
from app.services.quiz_service import (
    _SYSTEM_PROMPT_QUIZ,
    COMPREHENSIVE_RULES,
    QUIZ_CONTRACT_GUARD,
    QuizParseFailure,
    QuizQuestion,
    _QuizStreamValidator,
    assemble_quiz_messages,
    is_exercise_page,
    is_meta_page,
)
from app.services.rag_context import (
    REFUSAL_TEMPLATE,
    Passage,
    assemble_messages,
    estimate_tokens,
    truncate_to_tokens,
)
from app.services.rag_retrieval import build_learning_profile, retrieve_passages

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.quiz")

router = APIRouter(prefix="/ai", tags=["ai"])

#: H1 的按书解析依赖（与 ai.py 共享同一对象）。
ResolvedSpaceDep = Annotated[ResolvedSpace, Depends(resolve_space_from_slug)]

#: v2.0.2 需求2（上下文防溢出）：管理员可配命题正文的 token 硬顶。命题预算
#: 900，正文超长会把资料/画像/权重块整块挤光（system 永不裁），出题只能凭空
#: 编造。JSON 契约守卫恒追加、不占此额度也不被裁。默认常量实测 776 token，
#: 硬顶必须高于它（800），否则「无配置行回退默认」会被截断改形。
_QUIZ_CONFIGURED_PROMPT_MAX_TOKENS: Final[int] = 800

#: 降级通知的人话文案（K4：不提 JSON/模型/traceback）。
_DEGRADE_NOTICE: Final[str] = (
    "本次命题测验没有顺利出题，已切换为普通对话。下面先帮你梳理这一章的要点，"
    "你也可以直接输入问题。"
)

#: 降级对话的 user 请求（走普通对话管道：chat 提示 + 资料 + 画像，C4/C5 全套生效）。
_DEGRADE_QUERY: Final[str] = (
    "我想针对本章做一轮测验但没有成功。请用普通对话的方式，"
    "帮我梳理这一章的核心知识点。"
)

#: 重生成时附加的纠正消息（E6：重新生成**一次**；把失败原因带给模型，第二次的
#: 成功率远高于原样重发）。
_REGEN_INSTRUCTION: Final[str] = (
    "上一次输出不符合出题契约：{reason}。请严格按照输出契约重新生成，"
    "只输出一个 JSON 对象。"
)

#: E6 写死：一批题连续两次一道都没产出就停，不是可配项。
_MAX_EMPTY_ATTEMPTS: Final[int] = 2

#: 单章速测不带 count 时的题量（老客户端的契约）。
_DEFAULT_COUNT: Final[int] = 4

#: 查重时回看最近多少道做过的题。
_HISTORY_STEMS: Final[int] = 60

#: frontmatter 剥离（F4 的精神：元数据不进正文）。只剥开头的 ``---`` 块。
_FRONTMATTER_RE: Final[re.Pattern[str]] = re.compile(r"\A---\s*\n.*?\n---\s*\n?", re.DOTALL)

#: 专项训练最多为重点概念检索几个佐证片段（每个概念 1 条，够定位即可）。
_FOCUS_SEARCH_LIMIT: Final[int] = 3

#: 降级对话用的 system 提示：与 ``ai.py._SYSTEM_PROMPT_CHAT`` 同一段文字。刻意
#: 不 import 那个私有常量——两个端点的提示各自成文，改哪一个都不应牵动另一个。
_DEGRADE_SYSTEM_PROMPT: Final[str] = (
    "你是这本书的学习助教。只依据【书内资料】回答，资料里没有的内容如实说不知道，"
    "不要编造、不要引用书外知识。回答简洁，用中文。"
)


class QuizStartRequest(BaseModel):
    """一次出题请求。

    Attributes:
        session_type: 会话类型（D3：前端控件注入；决定难度配比，原文第 2 章）。
        chapter: 当前阅读章节（标题或路径）。服务端用它从库里取该章正文（T06/T13）
            并固化到落库记录（T31）；**不是** space_id——那只能来自路径 slug（H1）。
    """

    model_config = ConfigDict(extra="forbid")

    session_type: Literal["diagnostic", "specialized", "review"]
    chapter: str = Field(default="", max_length=300)
    #: v1.7 需求6：综合测试模式（多选章节，仅限正文）。默认 single 保持旧契约。
    mode: Literal["single", "comprehensive"] = "single"
    chapters: list[str] = Field(default_factory=list, max_length=20)
    #: V2.3.0：单章速测的题量（1-12）。综合组卷不收这个字段——题量由重点知识点
    #: 数量决定，客户端给了也不采用。
    count: int | None = Field(default=None, ge=1, le=MAX_SINGLE)
    #: V2.3.0：同名笔记时用路径点名到底是哪一篇（可空，空则按标题）。
    chapter_path: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def _check_mode(self) -> QuizStartRequest:
        """Single needs chapter; comprehensive needs >=2 distinct chapters."""
        if self.mode == "single":
            if not self.chapter.strip():
                raise ValueError("single 模式必须提供 chapter")
        else:
            uniq = list(dict.fromkeys(c.strip() for c in self.chapters if c.strip()))
            if len(uniq) < 2:
                raise ValueError("comprehensive 模式至少选择 2 个不同章节")
            self.chapters = uniq
            if not self.chapter.strip():
                self.chapter = uniq[0]
        return self


class BlueprintRequest(BaseModel):
    """Ask how a round over these notes would be composed, before generating it.

    Attributes:
        chapters: 选定的笔记（1 篇也可以：单章速测用它展示识别到的重点）。
        session_type: 影响难度配比。
    """

    model_config = ConfigDict(extra="forbid")

    chapters: list[str] = Field(min_length=1, max_length=20)
    session_type: Literal["diagnostic", "specialized", "review"] = "diagnostic"
    chapter_path: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def _distinct(self) -> BlueprintRequest:
        """Drop blanks and repeats, keep the learner's order."""
        self.chapters = list(dict.fromkeys(c.strip() for c in self.chapters if c.strip()))
        if not self.chapters:
            raise ValueError("至少选择一篇笔记")
        return self


def _frame(payload: dict[str, Any]) -> str:
    r"""Serialize one SSE frame (与 ``ai.py._serialize`` 同一形状).

    Args:
        payload: 事件字典。

    Returns:
        str: ``data: {...}\n\n``。
    """
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _strip_frontmatter(body: str) -> str:
    """Drop the leading frontmatter block (F4：元数据不得当正文出现).

    Args:
        body: 该章 markdown 源文。

    Returns:
        str: 剥掉 frontmatter 后的正文。
    """
    return _FRONTMATTER_RE.sub("", body, count=1)


async def _find_note(
    session: AsyncSession, scope: RequestScope, *, space_id: Any, chapter: str
) -> tuple[str, str] | None:
    """Look a note up by path or title; ``None`` when absent or not body text.

    Args:
        session: database session。
        scope: 调用者读作用域。
        space_id: 只能取这本书的资料（H1）。
        chapter: 章节路径或标题。

    Returns:
        tuple | None: ``(标题, 含属性块的原文)``。
    """
    from app.services.scope import apply_node_scope

    stmt = (
        select(Node, NodeContent.body)
        .join(NodeContent, NodeContent.node_id == Node.id)
        .where(
            Node.space_id == space_id,
            Node.kind == NodeKind.MD,
            Node.published_status == PublishStatus.PUBLISHED,
            or_(
                Node.path == chapter,
                Node.path == f"{chapter}.md",
                Node.title == chapter,
            ),
        )
        # 路径是唯一的、标题不是：同名笔记时优先认路径命中的那一篇。
        .order_by(case((Node.path == chapter, 0), else_=1), Node.path)
        .limit(1)
    )
    row = (await session.execute(apply_node_scope(stmt, scope))).first()
    if row is None:
        return None
    node, body = row
    title, path = str(node.title), str(node.path or "")
    # v1.6 需求2：学习地图/看板/错因/组卷等非正文页不得作为命题素材。
    # 1.2.1 任务二：习题章节同样不得作为命题素材。
    if is_meta_page(title, path) or is_exercise_page(title, path):
        return None
    return title, str(body)


async def _resolve_material(
    session: AsyncSession,
    scope: RequestScope,
    *,
    space_id: Any,
    chapter: str,
    focus_concepts: Sequence[str] = (),
) -> list[Passage]:
    """Resolve the chapter's material from the library (T06/T13：从库取该章正文).

    两级解析：先按路径 / 标题直查该章节点（走 ``apply_node_scope``，未发布/隐藏
    节点与检索一样不可见）；直查不中再走全文检索兜底。专项训练再为重点概念各补
    一条佐证片段（T14：薄弱概念可能不在本章，资料不足就出不了有出处的题）。

    Args:
        session: database session。
        scope: 调用者读作用域。
        space_id: 只能取这本书的资料（H1）。
        chapter: 章节路径或标题。
        focus_concepts: 专项训练的重点概念（可空）。

    Returns:
        list[Passage]: 资料片段，可能为空——空即 C4/T09 的拒答触发条件。
    """
    passages: list[Passage] = []
    row = await _find_note(session, scope, space_id=space_id, chapter=chapter)
    if row is not None:
        title, body = row
        text = _strip_frontmatter(body).strip()
        if text:
            passages.append(Passage(title=title, text=text, score=1e9))

    if not passages:
        # 直查不中（前端传的是标题片段、或章节名与路径不一致）→ 检索兜底。
        # 多取几条再过滤元信息页，保证正文片段不被目录/前言挤占。
        hits = await retrieve_passages(session, scope, space_id=space_id, query=chapter, limit=8)
        passages.extend(
            hit
            for hit in hits
            if not is_meta_page(hit.title, "") and not is_exercise_page(hit.title, "")
        )
        passages = passages[:4]

    for concept in list(focus_concepts)[:_FOCUS_SEARCH_LIMIT]:
        # 重点概念带 🔴/🟡 优先级标记（T45），检索只用裸概念名，标记不进查询。
        bare = concept.replace("🔴", "").replace("🟡", "").strip()
        if not bare:
            continue
        hits = await retrieve_passages(
            session, scope, space_id=space_id, query=bare, limit=1
        )
        for hit in hits:
            if is_meta_page(hit.title, ""):
                continue
            # 去重：薄弱概念的佐证片段经常就是本章正文本身，重复条目只烧预算。
            if not any(p.title == hit.title and p.text == hit.text for p in passages):
                passages.append(hit)
    return passages


async def _resolve_bodies(
    session: AsyncSession,
    scope: RequestScope,
    *,
    space_id: Any,
    chapters: Sequence[str],
    path: str = "",
) -> tuple[dict[str, str], list[str]]:
    """Read every selected note in full, for planning and for excerpts.

    组卷预览与实际出题都从这里取正文，所以界面上说的题量就是实际题量。

    Args:
        session: database session。
        scope: 调用者读作用域。
        space_id: 只取这本书（H1）。
        chapters: 选定的笔记。
        path: 单篇时的节点路径（同名笔记消歧）。

    Returns:
        tuple: ``({笔记名: 正文}, [没有可用正文的笔记])``。
    """
    bodies: dict[str, str] = {}
    missing: list[str] = []
    for chapter in chapters:
        # 属性块留着：``keywords`` 是作者自己标的重点，组卷先认它。
        note = None
        if path and len(chapters) == 1:
            note = await _find_note(session, scope, space_id=space_id, chapter=path)
        note = note or await _find_note(session, scope, space_id=space_id, chapter=chapter)
        if note is not None and _strip_frontmatter(note[1]).strip():
            bodies[chapter] = note[1]
            continue
        passages = await _resolve_material(session, scope, space_id=space_id, chapter=chapter)
        text = "\n\n".join(p.text for p in passages).strip()
        if text:
            bodies[chapter] = text
        else:
            missing.append(chapter)
    return bodies, missing


def _reject_exercises(chapters: Sequence[str], path: str = "") -> None:
    """1.2.1 任务二：习题章节不得作为命题对象（前端已不可选，这里是第二道闸）."""
    for target in chapters:
        if is_exercise_page(target, path if len(chapters) == 1 else ""):
            raise FieldValidationError(
                f"「{target}」是习题章节，不能用于命题；请选择正文笔记章节"
            )


async def _answered_stems(session: AsyncSession, *, user_id: Any, space_id: Any) -> list[str]:
    """Stems this learner answered recently in this book, newest first."""
    from app.models.enums import EntryType
    from app.models.learning import LearningEntry
    from app.services.isolation import UserScopedRepository

    repo = UserScopedRepository(session, LearningEntry, user_id=user_id)
    rows = (
        await session.execute(
            repo.scope_select(
                select(LearningEntry.payload)
                .where(LearningEntry.space_id == space_id)
                .where(LearningEntry.entry_type == EntryType.QUIZ)
                .order_by(LearningEntry.created_at.desc(), LearningEntry.id.desc())
                .limit(_HISTORY_STEMS)
            )
        )
    ).scalars()
    return [str(p["stem"]) for p in rows if isinstance(p, dict) and p.get("stem")]


async def _focus_and_stems(
    session: AsyncSession,
    *,
    user_id: Any,
    space_id: Any,
    limit: int = 6,
) -> tuple[list[str], list[str]]:
    """Collect weak concepts and their most recent quiz stems (T14 的数据源改库).

    薄弱概念沿用画像的聚合口径（``entry_type='weakness'`` 计数）；最近原题从
    ``quiz`` 记录的 ``payload.stem`` 取——出题落库时特意存了题干，就是为了在这里
    配合「不得照搬」让换新情境重考可验证（对照表 T14/T33）。

    Args:
        session: database session。
        user_id: 归属用户（双键第一半）。
        space_id: 归属书（双键第二半）。
        limit: 最多几个概念。

    Returns:
        tuple: ``(重点概念列表, 最近原题列表)``。
    """
    from app.models.enums import EntryType
    from app.models.learning import LearningEntry
    from app.services.isolation import UserScopedRepository

    repo = UserScopedRepository(session, LearningEntry, user_id=user_id)
    # 1.2（T45）：重点概念按 🔴>🟡 优先级注入。状态由「最新一次判定」决定，与看板
    # 聚合同一口径：weakness（部分正确/含糊）=🟡，weakness（错误/未作答/讲后仍未
    # 通过）=🔴，quiz 答对或 feynman_pass=🟢。已翻 🟢 的概念不再重考。
    rows = (
        await session.execute(
            repo.scope_select(
                select(
                    LearningEntry.concept_name,
                    LearningEntry.entry_type,
                    LearningEntry.severity,
                    LearningEntry.payload,
                    LearningEntry.created_at,
                )
                .where(LearningEntry.space_id == space_id)
                .where(LearningEntry.concept_name.is_not(None))
                .where(
                    LearningEntry.entry_type.in_(
                        (EntryType.WEAKNESS, EntryType.QUIZ, EntryType.FEYNMAN_PASS)
                    )
                )
                .order_by(LearningEntry.created_at.asc(), LearningEntry.id.asc())
            )
        )
    ).all()

    # 每个概念维护「最新判定」与出现次数。按 created_at 升序遍历，后写覆盖先写，
    # 遍历结束即最新状态（同刻并列由 id 升序定胜者，与 mastery_service 一致）。
    latest: dict[str, dict[str, Any]] = {}
    for name, entry_type, severity, payload, created_at in rows:
        if not name:
            continue
        key = str(name)
        bucket = latest.setdefault(key, {"hits": 0, "outcome": "wrong", "at": created_at})
        bucket["hits"] += 1
        if entry_type == EntryType.WEAKNESS:
            outcome = "half" if severity in ("部分正确", "含糊") else "wrong"
        elif entry_type == EntryType.FEYNMAN_PASS:
            outcome = "correct"
        else:  # QUIZ
            outcome = (
                "correct"
                if isinstance(payload, dict) and payload.get("is_correct")
                else "wrong"
            )
        bucket["outcome"] = outcome
        bucket["at"] = created_at

    # 🔴 优先、🟡 次之；同级按出现次数降序、名字定序（可复现）。🟢 剔除。
    ranked = sorted(
        (
            (name, b)
            for name, b in latest.items()
            if b["outcome"] in ("wrong", "half")
        ),
        key=lambda kv: (
            0 if kv[1]["outcome"] == "wrong" else 1,
            -kv[1]["hits"],
            kv[0],
        ),
    )
    concepts = [
        f"{name}{'🔴' if b['outcome'] == 'wrong' else '🟡'}"
        for name, b in ranked[:limit]
    ]
    if not concepts:
        return [], []

    stems: list[str] = []
    seen: set[str] = set()
    for name, _b in ranked[:limit]:
        rows = (
            await session.execute(
                repo.scope_select(
                    select(LearningEntry.payload)
                    .where(LearningEntry.space_id == space_id)
                    .where(LearningEntry.entry_type == EntryType.QUIZ)
                    .where(LearningEntry.concept_name == name)
                    .order_by(LearningEntry.created_at.desc())
                    .limit(1)
                )
            )
        ).all()
        for (payload,) in rows:
            stem = payload.get("stem") if isinstance(payload, dict) else None
            if isinstance(stem, str) and stem.strip() and stem not in seen:
                seen.add(stem)
                stems.append(stem)
    return concepts, stems


@router.post("/spaces/{slug}/quiz/blueprint")
async def quiz_blueprint(
    current: CurrentUser,
    body: BlueprintRequest,
    session: DbSession,
    scope: RequestScope,
    space: ResolvedSpaceDep,
) -> dict[str, Any]:
    """Explain how many questions these notes lead to, and why (V2.3.0).

    纯词面提取，零模型调用、不计 AI 次数，界面可以在勾选变化时随时重算。

    Args:
        current: 已登录读者。
        body: 选定的笔记。
        session: 请求作用域会话。
        scope: 调用者读作用域。
        space: 已通过 H1 校验的书。

    Returns:
        dict[str, Any]: 题量、知识点清单（按笔记分组）、分区与分值、规则原文。
    """
    _reject_exercises(body.chapters, body.chapter_path)
    bodies, missing = await _resolve_bodies(
        session,
        scope,
        space_id=space.space_id,
        chapters=body.chapters,
        path=body.chapter_path,
    )
    plan = build_plan(bodies, session_type=body.session_type) if bodies else Plan(slots=[])
    return ok(
        {
            "count": len(plan.slots),
            "found": plan.found,
            "used": len(plan.points),
            "min": MIN_PAPER,
            "max": MAX_PAPER,
            "rule": PAPER_RULE,
            "sections": plan.sections,
            "chapters": [
                {
                    "title": chapter,
                    "points": [p.name for p in plan.points if p.chapter == chapter],
                    "questions": sum(1 for s in plan.slots if s.chapter == chapter),
                    "missing": chapter in missing,
                }
                for chapter in body.chapters
            ],
        }
    )


@router.post("/spaces/{slug}/quiz")
async def start_quiz(
    current: CurrentUser,
    body: QuizStartRequest,
    gateway: Gateway,
    session: DbSession,
    scope: RequestScope,
    space: ResolvedSpaceDep,
) -> StreamingResponse:
    """Generate one quiz round: a quick test over one note, or a composed paper.

    先排命题清单（:mod:`app.services.quiz_paper`），再分批生成、逐题校验与查重，
    没通过的题位下一批补。单章默认 4 题、可选 1-12；综合的题量由重点知识点数决定。

    Args:
        current: 已登录读者（画像与落库的归属）。
        body: 会话类型 + 章节。
        gateway: 进程级网关单例。
        session: 请求作用域会话（检索与画像都在开流前查完）。
        scope: 调用者读作用域。
        space: 已通过 H1 校验的书。

    Returns:
        StreamingResponse: ``text/event-stream``。

    Raises:
        NoChannelAvailable: 有资料可出题但没有任何可用通道（与对话端点同款 503）。
    """
    request_id = uuid.uuid4().hex

    comprehensive = body.mode == "comprehensive"
    _reject_exercises(body.chapters if comprehensive else [body.chapter], body.chapter_path)

    # 画像按双键查（C3）。T07：掌握度画像注入出题上下文（薄弱概念影响选题方向，
    # 最近错因影响干扰项设计——都是原文「薄弱概念重考」的数据底座）。
    profile = await build_learning_profile(
        session, user_id=current.user.id, space_id=space.space_id
    )
    # v1.7 需求5：全部会话类型都受全量学习记录量化权重影响（弱点加权、
    # 过关降权、擅长偶尔巩固）。专项训练保留 🔴> 旧重点概念口径，
    # 诊断/复习按权重配额取重点概念。
    weights = await build_concept_weights(
        session, user_id=current.user.id, space_id=space.space_id
    )
    weight_block = format_weight_block(weights)
    if body.session_type == "specialized":
        focus_concepts, recent_stems = await _focus_and_stems(
            session, user_id=current.user.id, space_id=space.space_id
        )
    else:
        # 诊断/复习：权重经【量化权重】块影响题量分配（提示词规则4），
        # 【重点概念】/【最近原题】保持专项训练专属（旧门禁语义不变）。
        focus_concepts, recent_stems = [], []

    # 同一篇笔记既用来排题位也用来取片段；专项训练的薄弱概念可能在别的笔记里，
    # 另取佐证片段一起带上。
    extras: list[Passage] = []
    if comprehensive:
        bodies, missing = await _resolve_bodies(
            session, scope, space_id=space.space_id, chapters=body.chapters
        )
        if missing:
            bodies = {}
    else:
        bodies, _missing = await _resolve_bodies(
            session,
            scope,
            space_id=space.space_id,
            chapters=[body.chapter],
            path=body.chapter_path,
        )
        if focus_concepts:
            found = await _resolve_material(
                session,
                scope,
                space_id=space.space_id,
                chapter=body.chapter_path or body.chapter,
                focus_concepts=focus_concepts,
            )
            own = bodies.get(body.chapter, "")
            extras = [p for p in found if p.text.strip() and p.text.strip() not in own]
    material = [
        Passage(title=t, text=_strip_frontmatter(b), score=1e9) for t, b in bodies.items()
    ] or extras

    headers = {
        "X-Accel-Buffering": "no",
        "Cache-Control": "no-store",
    }

    if not material:
        # C4 / T09：资料为空 → 固定拒答模板，不调上游，不凭空出题。
        logger.info(
            "命题出题资料为空，走拒答模板 user=%s space=%s chapter=%s request=%s",
            current.user.id,
            space.name,
            body.chapter,
            request_id,
        )

        async def _refusal() -> AsyncIterator[str]:
            yield _frame({"type": "delta", "text": REFUSAL_TEMPLATE})
            yield _frame({"type": "done"})

        return StreamingResponse(
            _refusal(),
            media_type="text/event-stream; charset=utf-8",
            headers=headers,
        )

    # 预检必须在 StreamingResponse 之前（理由同 ai.py 模块 docstring）。
    await gateway.ensure_available(RoutingMode.QUIZ)

    # v1.9 D2：试用每日 AI 动作限额（与问答/费曼合并计数，拒答短路不计）。
    from app.services.access_service import bump_ai_usage

    await bump_ai_usage(session, current.user)

    # v1.2.6 需求4：正文后台可配（ai_quiz_system_prompt），缺行/空值回退
    # 代码常量；JSON 输出契约守卫恒追加，管理员改正文删不掉契约。
    configured = await get_config(session, "ai_quiz_system_prompt", default="")
    quiz_base = (
        configured.strip()
        if isinstance(configured, str) and configured.strip()
        else _SYSTEM_PROMPT_QUIZ
    )
    # v2.0.2 需求2：可配正文加 token 硬顶（理由同问答/费曼）。截断在契约守卫
    # 判定之前 —— 守卫是否追加仍看正文里有没有 correct_index，截断不会把契约
    # 关键词裁掉后误判（800 token 高于默认正文 776，正常配置逐字不动）。
    quiz_base = truncate_to_tokens(quiz_base, _QUIZ_CONFIGURED_PROMPT_MAX_TOKENS)
    # 正文自带契约（默认常量就带）时不重复追加，守住 900 token 出题预算；
    # 管理员把契约删了才补上受保护后缀。
    quiz_system = (
        quiz_base if "correct_index" in quiz_base else quiz_base + "\n" + QUIZ_CONTRACT_GUARD
    )
    plan = build_plan(
        bodies or {p.title: p.text for p in extras},
        session_type=body.session_type,
        count=None if comprehensive else (body.count or _DEFAULT_COUNT),
        focus=[c.strip("🔴🟡 ") for c in focus_concepts],
    )
    #: 老客户端（单章、不带 count）只认得六个字段与原来的帧；其余请求多给题位信息。
    rich = comprehensive or body.count is not None
    guard = DuplicateGuard(
        await _answered_stems(session, user_id=current.user.id, space_id=space.space_id)
    )
    settings = get_settings()

    def _batch_messages(batch: Sequence[Slot], asked: Sequence[str]) -> list[dict[str, str]]:
        """Build one batch: only the passages that its questions are about."""
        wanted: dict[str, list[str]] = {}
        for slot in batch:
            wanted.setdefault(slot.chapter, []).append(slot.point)
            if slot.partner:
                wanted.setdefault(slot.partner_chapter, []).append(slot.partner)
        texts = {t: b for t, b in bodies.items() if t in wanted} or bodies
        room = settings.ai_quiz_material_budget_tokens
        side = [(p.title, p.text) for p in extras[:_FOCUS_SEARCH_LIMIT]]
        share = max(200, (room - 240 * len(side)) // max(1, len(texts)))
        picked = [(t, excerpt_for(b, wanted.get(t, []), share)) for t, b in texts.items()]
        picked += [(t, excerpt_for(b, [s.point for s in batch], 240)) for t, b in side]
        system = quiz_system.replace("恰好 4 项", f"恰好 {len(batch)} 项") + round_rules(len(batch))
        messages = assemble_quiz_messages(
            session_type=body.session_type,
            material=picked,
            focus_concepts=focus_concepts,
            recent_stems=recent_stems,
            profile=profile,
            weight_block=weight_block,
            # 提示词与纪律不占资料的额度：总预算 = 固定部分 + 资料额度。
            budget=estimate_tokens(system)
            + (estimate_tokens(COMPREHENSIVE_RULES) if comprehensive else 0)
            + settings.ai_quiz_context_budget_tokens
            + room,
            system_prompt=system,
            comprehensive=comprehensive,
            chapters=body.chapters,
        )
        tail = "\n\n" + slot_block(batch)
        if asked:
            # 只带题干前段：够模型避开，又不让 20 题的后几批把预算撑爆。
            tail += "\n\n【已出题目】（不得相同或近似）\n" + "\n".join(
                f"- {stem[:60]}" for stem in asked
            )
        messages[-1]["content"] += tail
        return messages

    def _question_payload(q: QuizQuestion, slot: Slot) -> dict[str, Any]:
        """Serialize one validated question (wire 契约六字段 + 题位信息)."""
        payload: dict[str, Any] = {
            "stem": q.stem,
            "options": list(q.options),
            "correct_index": q.correct_index,
            "explain": q.explain,
            "concept_name": q.concept_name,
            "difficulty": q.difficulty,
        }
        if rich:
            payload["level"] = slot.level
        if comprehensive:
            payload["chapter"] = slot.chapter
            payload["score"] = slot.score
        return payload

    async def _body() -> AsyncIterator[str]:
        """Generate batch by batch, refill rejected slots, degrade when nothing works.

        每校验通过一题立即发 ``question`` 帧（index 1 起）；整轮收口再发 ``questions``
        全量帧。一批里先出的好题保留，坏题与重复题的题位排到下一批补出——只有**一题都
        还没产出**时才发 ``reset``（前端据此显示「正在重新命题」）。
        """
        accepted: list[dict[str, Any]] = []
        asked: list[str] = []
        pending: list[Slot] = list(plan.slots)
        tries: dict[int, int] = {}
        empty = 0
        calls = 0
        # 每个题位平均给两次机会，足够补齐个别坏题，又不会没完没了。
        max_calls = 2 * -(-len(pending) // BATCH_SIZE)
        reason = ""
        if rich:
            yield _frame(
                {"type": "plan", "total": len(plan.slots), "sections": plan.sections}
            )
        while pending and calls < max_calls and empty < _MAX_EMPTY_ATTEMPTS:
            batch = pending[:BATCH_SIZE]
            messages = _batch_messages(batch, asked)
            if reason:
                messages = [
                    *messages,
                    {"role": "user", "content": _REGEN_INSTRUCTION.format(reason=reason)},
                ]
            calls += 1
            reason = ""
            done: set[int] = set()
            broken = False
            validator = _QuizStreamValidator()
            position = 0
            try:
                async for event in gateway.stream(
                    mode=RoutingMode.QUIZ, messages=messages, request_id=request_id,
                    # v2.0.1 需求7a：命题是结构化 JSON 输出，思考模式只烧
                    # reasoning tokens 拖慢首字（先例 self_build_service）。
                    enable_thinking=False,
                ):
                    if event.kind is GatewayEventKind.QUEUED:
                        yield _frame({"type": "queued", "position": event.position})
                    elif event.kind is GatewayEventKind.DELTA:
                        for outcome in validator.feed(event.text):
                            if position >= len(batch):
                                break
                            slot = batch[position]
                            position += 1
                            if isinstance(outcome, QuizParseFailure):
                                # 契约或泄题问题：后面的题多半同样不可信，停下重来。
                                reason = outcome.reason
                                broken = True
                                break
                            clash = guard.clashes(outcome)
                            if clash == "round" or (clash and not tries.get(slot.number)):
                                reason = f"「{outcome.stem[:30]}」与已出过的题重复，请换情境重出"
                                continue
                            question = shuffle_options(outcome)
                            guard.add(question)
                            asked.append(question.stem)
                            done.add(slot.number)
                            payload = _question_payload(question, slot)
                            accepted.append(payload)
                            yield _frame(
                                {
                                    "type": "question",
                                    "index": len(accepted),
                                    "question": payload,
                                }
                            )
                        if broken:
                            break
                    elif event.kind is GatewayEventKind.ERROR:
                        reason = reason or "上游中断"
                        break
                    elif event.kind is GatewayEventKind.DONE:
                        break
            except asyncio.CancelledError:
                # v2.0.1 需求7c：客户端断开/放弃叫停 → Starlette 取消 body 生成器。
                # 显式记日志后 re-raise（禁 request.is_disconnected 轮询：它在
                # StreamingResponse 下恒 False）。网关侧会清排队残留并归还槽。
                logger.info(
                    "命题流被取消（客户端断开/叫停） user=%s request=%s call=%s",
                    current.user.id,
                    request_id,
                    calls,
                )
                raise
            except Exception:
                logger.exception(
                    "命题出题流异常 user=%s request=%s call=%s",
                    current.user.id,
                    request_id,
                    calls,
                )
                reason = reason or "上游中断"

            pending = [s for s in pending if s.number not in done]
            for slot in batch:
                tries[slot.number] = tries.get(slot.number, 0) + 1
            if done:
                empty = 0
            else:
                empty += 1
                reason = reason or "没有输出合法的题目 JSON"
            if len(done) < len(batch):
                logger.warning(
                    "命题批次未出满 user=%s request=%s call=%s got=%s/%s reason=%s",
                    current.user.id,
                    request_id,
                    calls,
                    len(done),
                    len(batch),
                    reason,
                )
                if not accepted and pending and empty < _MAX_EMPTY_ATTEMPTS:
                    yield _frame({"type": "reset"})

        if accepted:
            if pending:
                yield _frame(
                    {
                        "type": "notice",
                        "text": (
                            f"原定 {len(plan.slots)} 题，其中 {len(pending)} 题没有通过"
                            f"查重或质量检查，已去掉，本轮共 {len(accepted)} 题。"
                        ),
                    }
                )
            yield _frame({"type": "questions", "questions": accepted})
            yield _frame({"type": "done"})
            return

        # E6：重生成仍失败 → 降级普通对话并提示用户。走**普通对话**管道
        # （chat 提示 + 资料 + 画像，assemble_messages 的 C5 预算全套生效）。
        yield _frame({"type": "degraded", "text": _DEGRADE_NOTICE})
        degraded_messages = assemble_messages(
            query=_DEGRADE_QUERY,
            passages=material,
            history=[],
            profile=profile,
            system_prompt=_DEGRADE_SYSTEM_PROMPT,
        )
        try:
            async for event in gateway.stream(
                mode=RoutingMode.CHAT, messages=degraded_messages, request_id=request_id
            ):
                if event.kind is GatewayEventKind.DELTA:
                    yield _frame({"type": "delta", "text": event.text})
                elif event.kind is GatewayEventKind.QUEUED:
                    yield _frame({"type": "queued", "position": event.position})
                elif event.kind is GatewayEventKind.ERROR:
                    yield _frame({"type": "error", "text": "普通对话也没有回答成功，请稍后重试"})
                    break
                elif event.kind is GatewayEventKind.DONE:
                    break
        except asyncio.CancelledError:
            # 同主生成循环：取消必须传播，不吞成 error 帧继续占着连接。
            logger.info(
                "降级对话流被取消（客户端断开/叫停） user=%s request=%s",
                current.user.id,
                request_id,
            )
            raise
        except Exception:
            logger.exception("降级对话流异常 user=%s request=%s", current.user.id, request_id)
            yield _frame({"type": "error", "text": "普通对话也没有回答成功，请稍后重试"})
        yield _frame({"type": "done"})

    return StreamingResponse(
        _body(),
        media_type="text/event-stream; charset=utf-8",
        headers=headers,
    )
