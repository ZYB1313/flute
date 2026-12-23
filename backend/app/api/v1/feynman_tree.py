"""Feynman dialogue-tree endpoints (v3.3.0).

仍守 A10：每次请求只跑一轮就关流，用户思考时不占通道槽。与旧 ``/feynman/turn`` 的差别
是会话存在服务端：考哪个点、考到第几题、长出哪些分叉都以数据库为准，刷新、换设备都能
接着学，前端也不再重放历史。

写库时机刻意分段：**判定标记一到就提交**（分叉立刻可见，断流也不丢），点评写完存一次，
下一题出好再存一次。用户的原话在开流之前就已落库。

判定与出题是同一条 SSE 里的两次小请求。出好的题先过 ``question_problem`` 再给用户看：
没提到指定知识点、或扯到本轮别的知识点就重出一次，仍不行用保底问法——「问无关知识」
靠程序挡，不靠模型自觉。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.api.isolation import RequestScope, ResolvedSpace
from app.api.v1.ai import Gateway, resolve_space_from_slug
from app.api.v1.feynman import _address_note, _frame
from app.core.deps import DbSession
from app.core.errors import BadRequest, Conflict, FieldValidationError
from app.models.feynman_tree import FeynmanNode, FeynmanSession
from app.schemas.common import ok
from app.services import feynman_tree as tree
from app.services.access_service import bump_ai_usage
from app.services.ai_content_service import record_ai_reply, record_user_input
from app.services.ai_gateway.gateway import GatewayEventKind
from app.services.ai_gateway.routing import RoutingMode
from app.services.ai_guard import screen
from app.services.config_service import get_config
from app.services.feynman_tree_prompt import (
    ASK_PROMPT,
    BRANCH_FORMAT_GUARD,
    BRANCH_PROMPT,
    JUDGE_FORMAT_GUARD,
    JUDGE_ONLY_PROMPT,
    JUDGE_PROMPT,
    OPENING_REQUESTS,
    VOICE_PROMPTS,
    stage_text,
)
from app.services.quiz_service import is_exercise_page, is_meta_page
from app.services.rag_context import truncate_to_tokens
from app.services.rag_retrieval import retrieve_passages
from app.services.scope import ContentScope

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.feynman_tree")

router = APIRouter(prefix="/ai/spaces/{slug}/feynman", tags=["ai"])

ResolvedSpaceDep = Annotated[ResolvedSpace, Depends(resolve_space_from_slug)]

_HEADERS: Final[dict[str, str]] = {"X-Accel-Buffering": "no", "Cache-Control": "no-store"}
_TEXT_MAX: Final[int] = 2000
#: 后台可改提示词的 token 硬顶：粘贴超长文也不会把资料挤没（格式守卫不受影响）。
_PROMPT_MAX_TOKENS: Final[int] = 1600
_VOICE_MAX_TOKENS: Final[int] = 600
#: 分叉里带给模型的最近消息数。
_BRANCH_WINDOW: Final[int] = 12
_LEVELS: Final[dict[str, str]] = {
    "beginner": "入门",
    "intermediate": "进阶",
    "advanced": "精通",
}
#: 单次输出上限：都是短内容，封顶后跑偏的长输出不会拖住整轮。
_ASK_TOKENS: Final[int] = 300
_JUDGE_TOKENS: Final[int] = 900
#: 出题总预算（秒）：超时就用保底问法，用户不为一道题干等。
_ASK_BUDGET: Final[float] = 12.0
_RETRY_TEXT: Final[str] = "回答中断，点击重试"
_REFUSAL_REPLY: Final[str] = "没关系，先记在分叉里。你可以现在就去弄懂它，也可以走完主线再回来。"
#: 点评照抄了用户原话、又没有写出差在哪时的保底说法。
_PLAIN_REPLY: Final[dict[str | None, str]] = {
    "correct": "讲清楚了。",
    "partial": "方向是对的，还差关键的一步。",
    "vague": "还看不出你是怎么理解它的。",
    "wrong": "这里的理解有偏差。",
    None: "这道题没能判定，可以从这个节点继续问。",
}


class PlanRequest(BaseModel):
    """Preview: how many questions the selected notes will produce."""

    model_config = ConfigDict(extra="forbid")

    chapters: list[str] = Field(min_length=1, max_length=20)


class SessionRequest(PlanRequest):
    """Start a round. The number of questions is never accepted from the client."""

    level: Literal["beginner", "intermediate", "advanced"] = "beginner"
    persona: Literal["student", "teacher"] = "student"
    guide: Literal["exam", "explore"] = "exam"


class AnswerRequest(BaseModel):
    """The reader's own words for one main-line question."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=_TEXT_MAX)


class BranchRequest(BaseModel):
    """Open a branch on any node; empty concept = the node itself."""

    model_config = ConfigDict(extra="forbid")

    concept: str = Field(default="", max_length=60)


class BranchTurnRequest(BaseModel):
    """One message inside a branch; empty opens it or retries a lost reply."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(default="", max_length=_TEXT_MAX)


def _check_chapters(titles: Sequence[str]) -> list[str]:
    """Reject exercise and study-guide pages; they are not something to explain."""
    clean = list(dict.fromkeys(t.strip() for t in titles if t.strip()))
    for title in clean:
        if is_exercise_page(title, "") or is_meta_page(title, ""):
            raise FieldValidationError(f"「{title}」不是正文笔记，不能用于费曼讲解")
    if not clean:
        raise FieldValidationError("请选择要学习的章节")
    return clean


#: 三份提示词：配置键、内置版本、恒追加的格式守卫。
_PROMPTS: Final[dict[str, tuple[str, str, str]]] = {
    "ask": ("ai_feynman_ask_prompt", ASK_PROMPT, ""),
    "judge": ("ai_feynman_judge_prompt", JUDGE_PROMPT, JUDGE_FORMAT_GUARD),
    "branch": ("ai_feynman_branch_prompt", BRANCH_PROMPT, BRANCH_FORMAT_GUARD),
}


async def _voice(session: AsyncSession, name: str, kind: str) -> str:
    """The persona or guide-mode prompt, cut down to the section this call needs."""
    configured = await get_config(session, f"ai_feynman_{name}_prompt", default="")
    text = configured.strip() if isinstance(configured, str) else ""
    return truncate_to_tokens(stage_text(text or VOICE_PROMPTS[name], kind), _VOICE_MAX_TOKENS)


async def _system(session: AsyncSession, row: FeynmanSession, nickname: str, kind: str) -> str:
    """Assemble the system prompt; the output-format guard always comes last."""
    key, default, guard = _PROMPTS[kind]
    configured = await get_config(session, key, default="")
    base = configured.strip() if isinstance(configured, str) else ""
    parts = [
        truncate_to_tokens(base or default, _PROMPT_MAX_TOKENS),
        await _voice(session, row.persona, kind),
        await _voice(session, row.guide, kind),
        f"用户熟练度：{_LEVELS[row.level]}。",
        _address_note(row.persona, nickname),
        guard,
    ]
    return "\n\n".join(p for p in parts if p)


def _quote(text: str) -> str:
    """Neutralise protocol markers inside reader-supplied text."""
    return text.replace("@@", "@ @").strip()


@dataclass(frozen=True, slots=True)
class _Ask:
    """Everything needed to write one question after the request session is gone."""

    node_id: uuid.UUID
    messages: list[dict[str, str]]
    own: tuple[str, ...]
    others: tuple[str, ...]
    fallback: str


async def _plan_question(
    session: AsyncSession,
    row: FeynmanSession,
    nodes: Sequence[FeynmanNode],
    node: FeynmanNode,
    body: str,
    nickname: str,
) -> _Ask:
    """Bind the next question to one node: its points, its paragraphs, nothing else."""
    own = tuple(node.points) or (node.concept,)
    # 章节名本身是背景（问 ε-δ 难免提到「函数极限」），不算扯到别的知识点。
    others = tuple(
        p
        for n in nodes
        if n.kind == "main" and n.id != node.id
        for p in n.points
        if p not in node.chapter
    )
    asked = [f"- {' '.join(n.question.split())[:80]}" for n in nodes if n.question][-10:]
    material = tree.main_section(body, own)
    parts = [
        f"请就「{'、'.join(own)}」出一道题，题型是{node.question_type}。",
        f"所在章节：{node.chapter}",
        f"资料：\n{material or '（没有找到对应原文，只问这个知识点的基本含义）'}",
        f"这些知识点另有题目，不要提到：{'、'.join(others)}" if others else "",
        "已问过的题，不要重复：\n" + "\n".join(asked) if asked else "",
        f"现在只输出关于「{'、'.join(own)}」的一个问句。",
    ]
    return _Ask(
        node_id=node.id,
        messages=[
            {"role": "system", "content": await _system(session, row, nickname, "ask")},
            {"role": "user", "content": "\n\n".join(p for p in parts if p)},
        ],
        own=own,
        others=others,
        fallback=_plain_question(node),
    )


async def _bodies(
    session: AsyncSession, scope: ContentScope, space_id: uuid.UUID, titles: Sequence[str]
) -> dict[str, str]:
    """Note bodies by title, through the same visibility gates as reading."""
    chapters = await tree.fetch_chapters(session, scope, space_id=space_id, titles=titles)
    return {c.title: c.body for c in chapters}


async def _save_reply(message_id: uuid.UUID | None, reply: str) -> None:
    """Complete the AI-input ledger; a ledger failure never breaks the round."""
    if message_id is None or not reply:
        return
    from app.db.session import get_session_factory

    try:
        async with get_session_factory()() as db:
            await record_ai_reply(db, message_id=message_id, reply=reply)
            await db.commit()
    except Exception:
        logger.warning("费曼回复落台账失败 message=%s", message_id, exc_info=True)


@router.post("/plan")
async def preview_plan(
    current: CurrentUser,
    body: PlanRequest,
    session: DbSession,
    scope: RequestScope,
    space: ResolvedSpaceDep,
) -> dict[str, Any]:
    """Count the key points of the selected notes (no model call, no quota)."""
    titles = _check_chapters(body.chapters)
    chapters = await tree.fetch_chapters(session, scope, space_id=space.space_id, titles=titles)
    return ok(tree.build_plan(chapters).as_payload())


@router.get("/sessions")
async def list_sessions(
    current: CurrentUser, session: DbSession, space: ResolvedSpaceDep
) -> dict[str, Any]:
    """This reader's rounds in this book, newest first."""
    items = await tree.list_summaries(session, user_id=current.user.id, space_id=space.space_id)
    return ok({"items": items})


@router.post("/sessions")
async def start_session(
    current: CurrentUser,
    body: SessionRequest,
    session: DbSession,
    scope: RequestScope,
    space: ResolvedSpaceDep,
) -> dict[str, Any]:
    """Create a round with its main line laid out. The first question is a separate stream."""
    titles = _check_chapters(body.chapters)
    chapters = await tree.fetch_chapters(session, scope, space_id=space.space_id, titles=titles)
    row = await tree.create_session(
        session,
        user_id=current.user.id,
        space_id=space.space_id,
        plan=tree.build_plan(chapters, body.level),
        chapters=[c.title for c in chapters],
        level=body.level,
        persona=body.persona,
        guide=body.guide,
    )
    await session.commit()
    return ok(tree.session_out(row, await tree.list_nodes(session, row.id)))


@router.get("/sessions/{session_id}")
async def read_session(
    current: CurrentUser, session_id: uuid.UUID, session: DbSession, space: ResolvedSpaceDep
) -> dict[str, Any]:
    """The whole tree, including branch conversations."""
    row = await tree.get_session(
        session, user_id=current.user.id, space_id=space.space_id, session_id=session_id
    )
    return ok(tree.session_out(row, await tree.list_nodes(session, row.id)))


@router.post("/sessions/{session_id}/stop")
async def stop_session(
    current: CurrentUser, session_id: uuid.UUID, session: DbSession, space: ResolvedSpaceDep
) -> dict[str, Any]:
    """End the main line early. What was answered stays; branches remain usable."""
    row = await tree.get_session(
        session, user_id=current.user.id, space_id=space.space_id, session_id=session_id
    )
    await tree.finish_session(session, row, "stopped")
    await session.commit()
    return ok(tree.session_out(row, await tree.list_nodes(session, row.id)))


@router.post("/sessions/{session_id}/nodes/{node_id}/branch")
async def open_branch(
    current: CurrentUser,
    session_id: uuid.UUID,
    node_id: uuid.UUID,
    body: BranchRequest,
    session: DbSession,
    space: ResolvedSpaceDep,
) -> dict[str, Any]:
    """Let the reader grow a branch from any node that has already been discussed."""
    row = await tree.get_session(
        session, user_id=current.user.id, space_id=space.space_id, session_id=session_id
    )
    parent = await tree.get_node(session, row, node_id)
    if parent.kind == "main" and parent.status != "judged":
        raise BadRequest("先回答这道题，再从这里分叉")
    node = await tree.add_branch(session, row, parent, concept=body.concept, by_user=True)
    await session.commit()
    return ok(tree.node_out(node))


@router.post("/sessions/{session_id}/question")
async def ask_question(
    current: CurrentUser,
    session_id: uuid.UUID,
    gateway: Gateway,
    session: DbSession,
    scope: RequestScope,
    space: ResolvedSpaceDep,
) -> StreamingResponse:
    """Stream the question of the current main node (opening, or after a break)."""
    row = await tree.get_session(
        session, user_id=current.user.id, space_id=space.space_id, session_id=session_id
    )
    nodes = await tree.list_nodes(session, row.id)
    node = tree.current_main(nodes)
    if row.status != "active" or node is None:
        raise Conflict("本轮已经结束")
    if node.question:
        raise Conflict("这道题已经出好了，刷新即可看到")
    await gateway.ensure_available(RoutingMode.FEYNMAN)
    await bump_ai_usage(session, current.user)
    bodies = await _bodies(session, scope, space.space_id, [node.chapter])
    ask = await _plan_question(
        session,
        row,
        nodes,
        node,
        bodies.get(node.chapter, ""),
        current.user.username or "",
    )
    await session.commit()
    return _stream(_Round(gateway, row.id, current.user.id).question(ask))


@router.post("/sessions/{session_id}/nodes/{node_id}/answer")
async def answer_question(
    current: CurrentUser,
    session_id: uuid.UUID,
    node_id: uuid.UUID,
    body: AnswerRequest,
    gateway: Gateway,
    session: DbSession,
    scope: RequestScope,
    space: ResolvedSpaceDep,
) -> StreamingResponse:
    """Judge one answer, comment on it and ask the next question, in one stream."""
    row = await tree.get_session(
        session, user_id=current.user.id, space_id=space.space_id, session_id=session_id
    )
    nodes = await tree.list_nodes(session, row.id)
    node = tree.current_main(nodes)
    if row.status != "active" or node is None or node.id != node_id or not node.question:
        raise Conflict("这道题已经答过了，刷新即可看到最新进度")
    await gateway.ensure_available(RoutingMode.FEYNMAN)
    await bump_ai_usage(session, current.user)
    text = body.text.strip()
    if not text:
        raise FieldValidationError("请先写下你的回答")
    node.answer = text
    upcoming = tree.current_main([n for n in nodes if n.id != node.id])
    bodies = await _bodies(
        session,
        scope,
        space.space_id,
        [node.chapter, *([upcoming.chapter] if upcoming else [])],
    )
    material = tree.main_section(bodies.get(node.chapter, ""), node.points)
    nickname = current.user.username or ""
    brief = (
        f"【知识点】{'、'.join(node.points)}\n【问题】{node.question}\n\n"
        f"【判定依据】\n{material or '（没有找到对应原文，按学科常识判定）'}\n\n"
        f"【用户的回答】\n{_quote(text)}"
    )
    messages = [
        {"role": "system", "content": await _system(session, row, nickname, "judge")},
        {"role": "user", "content": brief},
    ]
    ask = (
        await _plan_question(
            session, row, nodes, upcoming, bodies.get(upcoming.chapter, ""), nickname
        )
        if upcoming is not None
        else None
    )
    message_id = await record_user_input(
        session,
        user_id=current.user.id,
        space_id=space.space_id,
        mode="feynman",
        content=text,
        chapter=node.chapter,
        turn_index=node.ordinal,
        round_id=str(row.id),
    )
    await session.commit()
    round_ = _Round(gateway, row.id, current.user.id, message_id)
    return _stream(round_.answer(node.id, text, messages, ask))


@router.post("/sessions/{session_id}/nodes/{node_id}/turn")
async def branch_turn(
    current: CurrentUser,
    session_id: uuid.UUID,
    node_id: uuid.UUID,
    body: BranchTurnRequest,
    gateway: Gateway,
    session: DbSession,
    scope: RequestScope,
    space: ResolvedSpaceDep,
) -> StreamingResponse:
    """One turn inside a branch: answer the reader, or judge what they explained."""
    row = await tree.get_session(
        session, user_id=current.user.id, space_id=space.space_id, session_id=session_id
    )
    node = await tree.get_node(session, row, node_id, lock=True)
    if node.kind != "branch":
        raise BadRequest("只有分叉可以自由追问")
    text = body.text.strip()
    blocked = screen(text)
    if blocked is not None:
        raise BadRequest(blocked)
    history = list(node.messages)
    awaiting_reply = bool(history) and history[-1]["role"] == "user"
    if not text and history and not awaiting_reply:
        raise FieldValidationError("请先写下你的问题或讲解")
    if len(history) >= tree.MAX_MESSAGES:
        raise BadRequest("这条分叉已经聊了很久，换一个分叉或新开一条继续吧")
    await gateway.ensure_available(RoutingMode.FEYNMAN)
    await bump_ai_usage(session, current.user)
    if text:
        if awaiting_reply:
            history.pop()
        history.append({"role": "user", "content": text})
        node.messages = history

    nodes = await tree.list_nodes(session, row.id)
    by_id = {n.id: n for n in nodes}
    path: list[FeynmanNode] = []
    cursor: FeynmanNode | None = node
    while cursor is not None and len(path) < 12:
        path.append(cursor)
        cursor = by_id.get(cursor.parent_id) if cursor.parent_id else None
    root = path[-1]
    bodies = await _bodies(session, scope, space.space_id, [node.chapter])
    material = tree.main_section(bodies.get(node.chapter, ""), [node.concept, *root.points])
    hits = await retrieve_passages(
        session, scope, space_id=space.space_id, query=text or node.concept, limit=3
    )
    extra = "\n".join(
        f"《{h.title}》{h.text}"
        for h in hits
        if not is_meta_page(h.title, "") and h.title != node.chapter
    )
    context = "\n\n".join(
        p
        for p in (
            await _system(session, row, current.user.username or "", "branch"),
            f"【这条分叉要弄懂的点】{node.concept}",
            "【从主线到这里】" + " → ".join(n.concept for n in reversed(path)),
            f"【主线那一题】{root.question}\n用户当时的回答：{_quote(root.answer)[:600]}\n"
            f"差在哪：{node.gap or root.gap or '用户想继续了解'}",
            f"【本章资料】\n{material}" if material else "",
            f"【本书其它相关片段】\n{truncate_to_tokens(extra, 500)}" if extra else "",
        )
        if p
    )
    messages = [{"role": "system", "content": context}]
    messages += [
        {"role": m["role"], "content": truncate_to_tokens(_quote(m["content"]), 700)}
        for m in history[-_BRANCH_WINDOW:]
    ]
    if not history:
        messages.append(
            {
                "role": "user",
                "content": OPENING_REQUESTS[row.persona],
            }
        )
    message_id = await record_user_input(
        session,
        user_id=current.user.id,
        space_id=space.space_id,
        mode="feynman",
        content=text,
        chapter=node.chapter,
        turn_index=root.ordinal,
        round_id=str(row.id),
    )
    await session.commit()
    said = history[-1]["content"] if history else ""
    brief = (
        f"【知识点】{node.concept}\n【判定依据】\n{material or '（按学科常识判定）'}\n\n"
        f"【用户的讲解】\n{_quote(said)}"
    )
    round_ = _Round(gateway, row.id, current.user.id, message_id)
    return _stream(round_.branch(node.id, said, messages, brief))


def _stream(source: AsyncIterator[str]) -> StreamingResponse:
    """Wrap frames as an SSE response for this turn only (A10)."""
    return StreamingResponse(
        source, media_type="text/event-stream; charset=utf-8", headers=_HEADERS
    )


class _Broken(Exception):
    """The upstream stopped mid-turn."""


class _Round:
    """Runs one turn. Holds ids only: request-scoped ORM rows are gone by now."""

    def __init__(
        self,
        gateway: Any,
        session_id: uuid.UUID,
        user_id: uuid.UUID,
        message_id: uuid.UUID | None = None,
    ) -> None:
        """Remember what this turn needs."""
        self.gateway = gateway
        self.session_id = session_id
        self.user_id = user_id
        self.message_id = message_id
        self.request_id = uuid.uuid4().hex
        self._calls = 0

    async def _events(
        self, messages: list[dict[str, str]], max_tokens: int = _JUDGE_TOKENS
    ) -> AsyncIterator[tuple[str, Any]]:
        """Model output as queued / text / judge events.

        思考模式关掉：短判定和一句话出题用不上，首字却要多等十几秒。
        """
        self._calls += 1
        scanner = tree.MarkerStream()
        async for event in self.gateway.stream(
            mode=RoutingMode.FEYNMAN,
            messages=messages,
            request_id=f"{self.request_id}-{self._calls}",
            enable_thinking=False,
            max_tokens=max_tokens,
        ):
            if event.kind is GatewayEventKind.QUEUED:
                yield ("queued", event.position)
            elif event.kind is GatewayEventKind.DELTA:
                for item in scanner.feed(event.text):
                    yield item
            elif event.kind is GatewayEventKind.ERROR:
                raise _Broken
            elif event.kind is GatewayEventKind.DONE:
                break
        for item in scanner.flush():
            yield item

    async def _whole(self, messages: list[dict[str, str]], max_tokens: int = _ASK_TOKENS) -> str:
        """Run one call to the end and return its text."""
        events = self._events(messages, max_tokens)
        return "".join([str(v) async for kind, v in events if kind == "text"])

    async def _load(
        self, db: AsyncSession, node_id: uuid.UUID
    ) -> tuple[FeynmanSession, FeynmanNode]:
        """Re-read the round and lock the node being written."""
        owner = await db.get(FeynmanSession, self.session_id)
        if owner is None or owner.user_id != self.user_id:
            raise _Broken
        return owner, await tree.get_node(db, owner, node_id, lock=True)

    async def _closing_frames(self, db: AsyncSession, *changed: FeynmanNode) -> list[str]:
        """Final node states and the refreshed session header."""
        owner = await db.get(FeynmanSession, self.session_id)
        assert owner is not None
        nodes = await tree.list_nodes(db, owner.id)
        return [
            *(_frame({"type": "node", "node": tree.node_out(n)}) for n in changed),
            _frame(
                {"type": "session", "session": tree.session_out(owner, nodes, with_nodes=False)}
            ),
        ]

    async def _judge_only(self, brief: str) -> tree.Judgement | None:
        """Ask for the verdict alone when a reply carried none that is usable."""
        messages = [
            {"role": "system", "content": JUDGE_ONLY_PROMPT},
            {"role": "user", "content": brief},
        ]
        try:
            text = await self._whole(messages)
            start = text.find("{")
            raw = tree.read_object(text[start:])[0] if start >= 0 else None
        except _Broken:
            logger.warning("费曼补判失败 request=%s", self.request_id)
            return None
        found = tree.parse_judgement(raw)
        if found is None or found.verdict is None:
            logger.warning("费曼补判没有可用结论 request=%s", self.request_id)
            return None
        return found

    async def _write_question(self, ask: _Ask) -> list[str]:
        """Write, check and store one question; returns its frames."""
        return await self._store_question(ask, await self._draft_question(ask))

    async def _draft_question(self, ask: _Ask) -> str:
        """Write one question within the time budget; "" means use the fallback."""
        try:
            async with asyncio.timeout(_ASK_BUDGET):
                return await self._checked_question(ask)
        except TimeoutError:
            logger.warning("费曼出题超时，用保底问法 request=%s", self.request_id)
            return ""

    async def _checked_question(self, ask: _Ask) -> str:
        """Let the model write one question and check it; "" means use the fallback.

        出题不逐字下发：题目只有一两句，先检查再给用户看，比流式更重要。
        """
        messages = ask.messages
        text = ""
        for _ in range(2):
            draft = (await self._whole(messages)).strip()
            problem = tree.question_problem(draft, ask.own, ask.others)
            if not problem:
                text = draft
                break
            logger.info("费曼出题未过检查 request=%s reason=%s", self.request_id, problem)
            messages = [
                *ask.messages,
                {"role": "assistant", "content": draft or "（空）"},
                {
                    "role": "user",
                    "content": f"{problem}。重写：只问「{'、'.join(ask.own)}」，一个问句。",
                },
            ]
        return text

    async def _store_question(self, ask: _Ask, text: str) -> list[str]:
        """Save the question and return its frames."""
        from app.db.session import get_session_factory

        async with get_session_factory()() as db:
            _, node = await self._load(db, ask.node_id)
            if not node.question:
                node.question = text or ask.fallback
                node.status = "asked"
            await db.flush()
            frames = await self._closing_frames(db, node)
            await db.commit()
        return frames

    async def question(self, ask: _Ask) -> AsyncIterator[str]:
        """Opening question, or the one lost in a break."""
        try:
            for frame in await self._write_question(ask):
                yield frame
            yield _frame({"type": "done"})
        except Exception:
            self._log("出题")
            yield _frame({"type": "error", "text": _RETRY_TEXT})

    async def answer(
        self,
        node_id: uuid.UUID,
        said: str,
        messages: list[dict[str, str]],
        ask: _Ask | None,
    ) -> AsyncIterator[str]:
        """Verdict first (committed at once), then the comment, then the next question."""
        feedback = ""
        judged = False
        # 下一题只看自己的知识点，与这次回答互不依赖：收到回答就同时开始出题，用户读完
        # 点评时题目通常已经写好。判定失败要重答时会白花一次很短的调用，换来每轮都更快。
        drafting = asyncio.create_task(self._draft_question(ask)) if ask is not None else None
        try:
            if tree.is_refusal(said):
                # 「不会」不需要模型来判，用户也不必等。
                feedback = _REFUSAL_REPLY
                refusal = tree.Judgement(verdict="unanswered", gap="还没有讲")
                for frame in await self._apply_main(node_id, refusal):
                    yield frame
                judged = True
                yield _delta(node_id, "feedback", feedback)
            else:
                try:
                    async for kind, value in self._events(messages):
                        if kind == "queued":
                            yield _frame({"type": "queued", "position": value})
                        elif kind == "judge" and not judged:
                            verdict = tree.parse_judgement(value)
                            if verdict is not None and verdict.verdict is not None:
                                for frame in await self._apply_main(node_id, verdict):
                                    yield frame
                                judged = True
                        elif kind == "text" and (feedback or value.strip()):
                            piece = value if feedback else value.lstrip()
                            feedback += piece
                            yield _delta(node_id, "feedback", piece)
                except _Broken:
                    if not judged:
                        raise
                    # 判定已经落库：点评断在半路，把收到的存下来继续往下走。
                    logger.warning("费曼点评中断，判定已保存 request=%s", self.request_id)
                if not judged:
                    second = await self._judge_only(messages[-1]["content"])
                    for frame in await self._apply_main(node_id, second):
                        yield frame
            for frame in await self._finish_answer(node_id, said, feedback, last=ask is None):
                yield frame
            await _save_reply(self.message_id, feedback.strip())
            if ask is not None and drafting is not None:
                draft = await drafting
                for frame in await self._store_question(ask, draft):
                    yield frame
            yield _frame({"type": "done"})
        except Exception:
            self._log("判定")
            yield _frame({"type": "error", "text": _RETRY_TEXT})
        finally:
            if drafting is not None and not drafting.done():
                # 用户中途离开：停掉出题，立刻归还通道槽位。
                drafting.cancel()
                await asyncio.gather(drafting, return_exceptions=True)

    async def _apply_main(self, node_id: uuid.UUID, verdict: tree.Judgement | None) -> list[str]:
        """Commit the verdict and its branch right away; return their frames."""
        from app.db.session import get_session_factory

        async with get_session_factory()() as db:
            owner, node = await self._load(db, node_id)
            if node.status == "judged":
                # 另一个标签页先提交了同一题。
                raise _Broken
            branch = await tree.judge_main(db, owner, node, verdict)
            frames = [
                _frame({"type": "node", "node": tree.node_out(n)})
                for n in (node, branch)
                if n is not None
            ]
            await db.commit()
        return frames

    async def _finish_answer(
        self, node_id: uuid.UUID, said: str, feedback: str, *, last: bool
    ) -> list[str]:
        """Store the comment; on the last question close the main line."""
        from app.db.session import get_session_factory

        async with get_session_factory()() as db:
            owner, node = await self._load(db, node_id)
            text = tree.clean_reply(feedback)
            if tree.is_echo(text, said):
                text = f"这里还差一点：{node.gap}" if node.gap else _PLAIN_REPLY[node.verdict]
            node.feedback = text
            await db.flush()
            if last:
                await tree.finish_session(db, owner, "completed")
            frames = await self._closing_frames(db, node)
            await db.commit()
        return frames

    async def branch(
        self, node_id: uuid.UUID, said: str, messages: list[dict[str, str]], brief: str
    ) -> AsyncIterator[str]:
        """Stream one tutor reply inside a branch."""
        from app.db.session import get_session_factory

        text = ""
        verdict: tree.Judgement | None = None
        try:
            async for kind, value in self._events(messages):
                if kind == "queued":
                    yield _frame({"type": "queued", "position": value})
                elif kind == "judge" and verdict is None:
                    verdict = tree.parse_judgement(value)
                elif kind == "text" and (text or value.strip()):
                    piece = value if text else value.lstrip()
                    text += piece
                    yield _delta(node_id, "reply", piece)
            if not text.strip():
                raise _Broken
            explaining = said != "" and not tree.is_question(said) and not tree.is_refusal(said)
            if explaining and (verdict is None or verdict.verdict is None):
                # 用户明明在讲解，模型却没给判定：单独补判，讲对了就算弄懂。
                second = await self._judge_only(brief)
                if second is not None:
                    verdict = tree.Judgement(
                        verdict=second.verdict,
                        resolved=second.verdict == "correct" and not second.confused,
                        fork=verdict.fork if verdict is not None else "",
                    )
            elif not explaining and verdict is not None and verdict.resolved:
                # 提问或「懂了」不算弄懂，必须自己讲对。
                verdict = tree.Judgement(verdict=None, fork=verdict.fork)
            async with get_session_factory()() as db:
                owner, node = await self._load(db, node_id)
                child = await tree.judge_branch(db, owner, node, verdict)
                node.messages = [
                    *node.messages,
                    {"role": "assistant", "content": text.strip()},
                ]
                await db.flush()
                frames = await self._closing_frames(
                    db, *(n for n in (node, child) if n is not None)
                )
                await db.commit()
            for frame in frames:
                yield frame
            await _save_reply(self.message_id, text.strip())
            yield _frame({"type": "done"})
        except Exception:
            self._log("分叉追问")
            yield _frame({"type": "error", "text": _RETRY_TEXT})

    def _log(self, stage: str) -> None:
        """Log the failure without any reader content."""
        logger.warning(
            "费曼%s中断 user=%s session=%s request=%s",
            stage,
            self.user_id,
            self.session_id,
            self.request_id,
            exc_info=True,
        )


def _delta(node_id: uuid.UUID, part: str, text: str) -> str:
    """One text frame addressed to a node."""
    return _frame({"type": "delta", "node_id": str(node_id), "part": part, "text": text})


def _plain_question(node: FeynmanNode) -> str:
    """Fallback wording when the model forgot to ask: the round must not stall."""
    return f"请用自己的话讲讲「{node.concept}」：它说的是什么，什么情况下会用到？"
