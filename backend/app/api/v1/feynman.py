"""Feynman tutoring endpoints — one SSE per turn (A10 / D7 / D8).

The shape of this module IS the A10 guarantee. There is deliberately **no**
endpoint that holds a stream open across a whole round:

* ``POST /ai/spaces/{slug}/feynman/turn`` opens a stream, generates ONE turn
  (a question, or a judgement + explanation), closes it, and returns. The
  gateway's ``finally`` releases the channel slot at that point.
* the reader then thinks and types for as long as they like. **No request is
  open**, so the slot is free for other readers — measured in
  ``tests/test_stage_p2_2_inflight.py`` on a 1-concurrency channel.
* their next submission is a NEW request that re-acquires a slot.

State lives on the client and is replayed as ``history`` (C5 keeps the last 6
turns). The server keeps no per-round session object, which is what makes the
"no long connection" property structural rather than a matter of discipline:
there is nothing server-side that could keep a stream alive between turns.

D8: this is a separate router, separate request schema and separate frontend
state machine from the quiz浮窗. Switching modes discards the client's history,
so no context crosses between them.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import asdict
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.api.deps import CurrentUser
from app.api.isolation import RequestScope, ResolvedSpace
from app.api.v1.ai import Gateway, get_gateway, resolve_space_from_slug  # noqa: F401
from app.core.config import get_settings
from app.core.deps import DbSession
from app.core.errors import FieldValidationError
from app.services.ai_gateway.gateway import GatewayEventKind
from app.services.ai_gateway.routing import RoutingMode
from app.services.config_service import get_config
from app.services.feynman_coverage import (
    COVERAGE_GUARD,
    build_coverage_note,
    build_coverage_state,
    extract_history_concepts,
    extract_key_points,
    fetch_chapter_bodies,
)
from app.services.feynman_service import (
    CLOSING_CONTRACT_GUARD,
    FEYNMAN_SYSTEM_PROMPT,
    FORMAT_RETRY_INSTRUCTION,
    GUIDE_BLOCKS,
    NODE_MARKER,
    NODE_PROTOCOL_BLOCK,
    PERSONA_LABELS,
    RECALIBRATION_BLOCK,
    ClosingResult,
    detect_drift_by_lexical,
    parse_closing_payload,
    parse_node_frame,
    persist_weaknesses,
    question_mix,
    reconcile_closing,
    record_parse_failure,
)
from app.services.mastery_weights import build_concept_weights, format_weight_block
from app.services.quiz_service import is_exercise_page, is_meta_page
from app.services.rag_context import Passage, assemble_feynman_messages, truncate_to_tokens
from app.services.rag_retrieval import build_learning_profile, retrieve_passages

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.feynman")

router = APIRouter(prefix="/ai", tags=["ai"])

ResolvedSpaceDep = Annotated[ResolvedSpace, Depends(resolve_space_from_slug)]

#: D7: one format-correction retry, no more. Not a config knob — a second retry
#: on a 1-concurrency channel would double the wait for everyone behind it.
_MAX_CLOSING_ATTEMPTS: Final[int] = 2

#: 假设④: 3–10 questions. Below 3 the four types cannot each appear; above 10 a
#: 1-concurrency channel queues too long to be usable.
_MIN_QUESTIONS: Final[int] = 3
_MAX_QUESTIONS: Final[int] = 10

#: How many turns of history the client may replay. C5 caps the budget at 6
#: rounds; accepting more would just be trimmed, so the bound is stated here too.
_MAX_HISTORY: Final[int] = 24

#: v2.0.2 需求2（上下文防溢出）：单轮讲述的 token 硬顶。请求体允许 8000 字符
#: （中文≈8000 token），而费曼预算 2600 里 system 提示已占一千余 —— 超长讲述
#: 会把问答记录（收尾判定的直接依据）整块挤光，正是「本章无薄弱点」假象的
#: 同款根因。截断只作用于拼进指令的讲述文本，台账仍记原文。
_FEYNMAN_USER_TEXT_MAX_TOKENS: Final[int] = 600

#: v2.0.2 需求2：管理员可配费曼正文的 token 硬顶。基础常量受 4000 字节门禁
#: （≈1300 token），1600 留余量；档位段/收尾契约/节点协议/覆盖守卫恒追加、
#: 不占此额度也不被裁 —— 管理员粘贴长文不会删掉任何受保护契约。
_FEYNMAN_CONFIGURED_PROMPT_MAX_TOKENS: Final[int] = 1600


class FeynmanTurnRequest(BaseModel):
    """One turn of a feynman round (D3: every parameter injected by the frontend).

    Attributes:
        chapter: the chapter under discussion. Used to fetch that chapter's body
            and stamped onto the stored record. NOT space_id — that comes only
            from the path slug (H1).
        level: 入门/进阶/精通 as the wire enum. Default ``beginner`` per 假设③.
        question_count: total questions for the round, 3–10 (假设④), default 6
            (the skill's own default).
        turn_index: which question this turn is about, 1-based.
        user_text: the reader's own explanation, empty on the opening turn.
        history: prior turns, oldest first. Replayed by the client because the
            server keeps no round state (A10).
        closing: True when the round is finished and the model must emit the
            D7 weakness list instead of another question.
        round_id: idempotency key for the closing record (A9 retries).
    """

    model_config = ConfigDict(extra="forbid")

    chapter: str = Field(min_length=1, max_length=300)
    level: Literal["beginner", "intermediate", "advanced"] = "beginner"
    question_count: int = Field(default=6, ge=_MIN_QUESTIONS, le=_MAX_QUESTIONS)
    turn_index: int = Field(default=1, ge=1, le=_MAX_QUESTIONS)
    user_text: str = Field(default="", max_length=8000)
    history: list[dict[str, str]] = Field(default_factory=list, max_length=_MAX_HISTORY)
    closing: bool = False
    round_id: str = Field(default="", max_length=64)
    #: 1.2 (F63): AI persona, injected by the setup dropdown. ``student`` =
    #: 好奇的学生 (default), ``teacher`` = 循循善诱的教师. Affects tone and
    #: guidance only, never the judgement standards or the closing contract.
    persona: Literal["student", "teacher"] = "student"
    #: 1.2.1 任务四：双档引导。``exam`` = 备考复习（**默认**，应试练习导向），
    #: ``explore`` = 深度探索（概念理解导向，沿用现有 Skill）。只影响提问导向，
    #: 判定/收尾契约不变。旧客户端不传该字段时落默认档。
    guide: Literal["exam", "explore"] = "exam"
    #: v1.7 需求6：综合测试模式（多选章节，跨章联系概念）。默认 single 保持旧契约。
    mode: Literal["single", "comprehensive"] = "single"
    chapters: list[str] = Field(default_factory=list, max_length=20)
    #: 1.8.0 对话树：用户从树上主动发起的分叉追问所点概念。非空即追问轮——
    #: 不占题数额度、不受模型追问次数限制；node 帧强制 is_followup=true。
    #: 旧客户端不传该字段，行为与从前完全一致。
    followup_concept: str = Field(default="", max_length=200)
    #: 1.10.0 判定守卫：收尾轮随请求上传的逐轮判定记录（前端 treeNodes 派生，
    #: 含回填后的 user_answer）。服务端用它对账收尾清单——模型漏判/解析失败
    #: 时确定性补齐，绝不把有实质解释的回答冤枉成未作答。旧客户端不传即空，
    #: 行为与从前完全一致。
    #: v2.1.1 B3：普通轮也接受该字段——前端 history 不带 @@NODE@@ 标记，
    #: 已考概念只能从这里补进覆盖引擎（见端点内并集逻辑）。
    round_nodes: list[dict[str, Any]] = Field(default_factory=list, max_length=_MAX_HISTORY)

    @model_validator(mode="after")
    def _check_mode(self) -> FeynmanTurnRequest:
        """Comprehensive needs >=2 distinct chapters; single keeps chapter."""
        if self.mode == "comprehensive":
            uniq = list(dict.fromkeys(c.strip() for c in self.chapters if c.strip()))
            if len(uniq) < 2:
                raise ValueError("comprehensive 模式至少选择 2 个不同章节")
            self.chapters = uniq
        return self


def _frame(payload: dict[str, Any]) -> str:
    r"""Serialize one SSE frame.

    Args:
        payload: the event body.

    Returns:
        str: a ``data:`` line terminated by a blank line.
    """
    import json

    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


_QUESTION_SPLIT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:第\s*\d+\s*题[：:]?\s*)|(?:追问[：:]\s*)"
)


def _history_dedup_note(history: Sequence[dict[str, str]]) -> str:
    """Build the asked-concepts / asked-questions list for the next question.

    v1.9.0：纯词面提取历史里的已考概念（节点标记 concept）与已问题目
    （助手消息问句），拼进逐轮指令让模型出题前自查语义重复。零额外模型
    调用、零网络往返，命题速度不受影响；空历史返回空串（首轮不注入）。

    Args:
        history: replayed conversation history (role/content dicts).

    Returns:
        str: the dedup note, or "" when there is no assistant history.
    """
    concepts: list[str] = []
    questions: list[str] = []
    for message in history:
        if message.get("role") != "assistant":
            continue
        content = message.get("content", "")
        visible, marker, payload = content.partition(NODE_MARKER)
        if marker:
            try:
                raw: object = json.loads(payload.strip())
            except (ValueError, TypeError):
                raw = None
            if isinstance(raw, dict):
                concept = raw.get("concept")
                if isinstance(concept, str) and concept.strip() and concept not in concepts:
                    concepts.append(concept.strip())
        for segment in _QUESTION_SPLIT_RE.split(visible):
            pieces = segment.split("？")
            # 除最后一段（点评/讲解碎片）外，每段都是一个完整问句，补回问号。
            questions.extend(piece.strip() + "？" for piece in pieces[:-1] if piece.strip())
    if not questions and not concepts:
        return ""
    dedup: list[str] = []
    for question in questions:
        if question not in dedup:
            dedup.append(question)
    note = "【出题判重】已考概念：" + ("、".join(concepts[:12]) or "无") + "。"
    note += "已问题目：" + "；".join(q[:60] for q in dedup[:8]) + "。"
    note += "下一题禁与上述题目语义重复或变相复问，优先从未考概念出题。"
    return note


def _round_records_note(records: Sequence[dict[str, Any]]) -> str:
    """Build the 【本轮判定记录】 block injected into the closing instruction.

    1.10.0 判定守卫：前端把逐轮 node 帧（含回填的回答）随收尾请求上传，
    这里拼成逐题清单让模型核对——服务端随后还会用同一份记录确定性对账，
    模型漏判/解析失败都不再产出空清单。空记录返回空串（旧客户端兼容）。

    Args:
        records: client-uploaded round-node dicts.

    Returns:
        str: the records note, or "" when there are no usable records.
    """
    lines: list[str] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        concept = record.get("concept")
        if not isinstance(concept, str) or not concept.strip():
            continue
        index = record.get("index")
        label = f"第{index}题" if isinstance(index, int) and not isinstance(index, bool) else "某题"
        verdict = record.get("verdict")
        verdict_text = verdict if isinstance(verdict, str) and verdict else "未判定"
        answer = record.get("user_answer")
        answer_text = (
            answer.strip()[:120] if isinstance(answer, str) and answer.strip() else "（空）"
        )
        followup = "追问" if record.get("is_followup") is True else "主干"
        lines.append(
            f"{label}「{concept.strip()[:60]}」{followup} 判定={verdict_text} 回答={answer_text}"
        )
    if not lines:
        return ""
    return (
        "\n【本轮判定记录】以下是系统逐轮记录的判定与回答，收尾清单必须与它逐题对齐："
        "非 correct 的概念不得遗漏；有实质回答的题不得记未作答。\n" + "\n".join(lines[:24])
    )


def _address_note(persona: str, nickname: str) -> str:
    """V2.1.2 需求：按口气称呼用户昵称的 per-turn 指令段.

    老师模式直接称昵称；学生模式称「昵称+老师」。未设昵称返回空串。
    昵称压平空白（防换行伪造独立指令段）并截断到账号上限 20 字。
    「适度」纪律写死：不是每句都喊名字，开场/点评/鼓励处自然带出即可。
    """
    name = " ".join(nickname.split())[:20].strip()
    if not name:
        return ""
    if persona == "student":
        return (
            f"我的昵称是「{name}」，你作为好奇的学生请称呼我「{name}老师」，"
            "适度自然地提及，不必每句都称呼。"
        )
    return (
        f"我的昵称是「{name}」，你作为老师可以直接称呼我的昵称「{name}」，"
        "适度自然地提及，不必每句都称呼。"
    )


def _turn_instruction(
    body: FeynmanTurnRequest,
    mix: tuple[int, int, int, int],
    coverage_note: str = "",
    nickname: str = "",
) -> str:
    """Build the per-turn instruction carrying the injected parameters.

    The parameters are stated in the user message rather than asked for, which
    is how D3's "frontend injects, model never asks" is enforced in practice.

    Args:
        body: the turn request.
        mix: per-type question counts for this round.
        coverage_note: v2.0.0 覆盖引擎的【重点回顾】段（服务端每轮重算，
            空串=无重点，冲突③照常）。收尾轮核对未考清单，普通轮带剩余额度。
        nickname: V2.1.2 当前账号昵称（空串=未设置，不注入称呼段）。
            收尾轮只输出 JSON，恒不注入。

    Returns:
        str: the instruction text for this turn.
    """
    persona_label = PERSONA_LABELS[body.persona]
    address_note = _address_note(body.persona, nickname)
    # v2.0.2 需求2：讲述文本加 token 硬顶（台账在端点里记原文，这里只裁发往
    # 模型的副本）。超限截断加省略标记，模型知道讲述不完整，不会拿半截内容
    # 当完整证据判定。
    user_text = truncate_to_tokens(body.user_text.strip(), _FEYNMAN_USER_TEXT_MAX_TOKENS)
    if body.closing:
        return (
            f"本轮 {body.question_count} 题已全部走完。请逐题核对上下文中的本轮问答记录，"
            "把非正确档（部分正确/错误/含糊/未作答/讲后仍未通过）整理成 weaknesses，"
            "把判正确且复测守住的概念列入 passed，"
            "并按【系统保护·收尾契约】输出 tree 轨迹（逐节点 index/concept/verdict/"
            "is_followup/parent_index/related/drift），只输出收尾 JSON 对象，"
            "不要输出任何其它文字。"
            + _round_records_note(body.round_nodes)
            + (f"\n{coverage_note}" if coverage_note else "")
        )
    if body.followup_concept.strip():
        # 1.8.0 分叉追问：用户从树上点 ★ 主动发起，服务端无状态（A10），
        # 语境由前端快照 history 全量重放，这里只点名概念与额度纪律。
        return (
            f"章节限定：{body.chapter}。"
            f"我主动从对话树发起追问，想继续弄清「{body.followup_concept.strip()}」。"
            f"我的补充是：{user_text}\n"
            f"请以「{persona_label}」性格只围绕这一个概念讲解或追问，"
            "不要切换到其它主题目；这次追问不占题数额度，不受追问次数限制。"
            "讲解或提问后提完即停等我回应。" + address_note
            + (f"\n{coverage_note}" if coverage_note else "")
        )
    dedup_note = _history_dedup_note(body.history)
    if body.turn_index == 1 and not body.user_text.strip():
        comprehensive_note = (
            "【综合测试】跨章节："
            + "、".join(body.chapters)
            + "。至少 2 题须跨章联系概念（前置/后继/对比），逐题内部标注来源章。"
            if body.mode == "comprehensive"
            else ""
        )
        return (
            comprehensive_note
            + f"章节：{body.chapter}。熟练度：{body.level}。总题数：{body.question_count}。"
            f"四类题量配比（概念理解/原理推导/易错辨析/实际应用）："
            f"{mix[0]}/{mix[1]}/{mix[2]}/{mix[3]}。"
            f"AI 性格：{persona_label}。"
            "这些参数已由系统确定，不要再问我。请以该性格提出第 1 题，"
            "提完即停等我回答。" + dedup_note + address_note
            + (f"\n{coverage_note}" if coverage_note else "")
        )
    # 1.2.1 任务三：后续轮也重申章节（首轮指令在历史裁剪里可能被整轮丢掉，
    # 章节名只出现在首轮是越界提问的根因之一）。
    scope_note = (
        "【综合测试】跨章节：" + "、".join(body.chapters) + "。"
        if body.mode == "comprehensive"
        else f"章节限定：{body.chapter}。"
    )
    # v2.1.1 B1：判定对象钉死为「上一条助手消息里的问题 + 本次提交的原文」。
    # 旧指令只说「这是第 N 题…我的回答是」，模型会把题号当成新出题指令、
    # 把回答当空——用户写了内容仍收到出题/收尾话术，下一轮反馈还说「不知道」。
    # 回答放在指令末尾（最靠近生成端），判定条款在前后各钉一次。
    answer_anchor = (
        "先针对你上一条消息里的问题判定我下面的回答：点评必须引用我回答中的"
        "实际表述，不得当作我没回答、不得说我不知道。"
        if user_text.strip()
        else ""
    )
    answer_block = (f"我的回答是：{user_text}" if user_text.strip() else "我的回答是：") + "\n"
    return (
        f"这是第 {body.turn_index} 题（共 {body.question_count} 题）。"
        f"{scope_note}"
        + answer_anchor
        + f"请以「{persona_label}」性格按四档判定；非正确档按性格讲解并讲完换角度复测，"
        "复测通过才提下一问，复测不过记「讲后仍未通过」进下一问；"
        "若我答对就简短肯定直接提下一问，不质疑不复问。"
        "讲解须对照本题所考重点逐条核对我已讲清/漏掉的要点，漏掉的点名引导。"
        "一题只问一个问题；同一概念最多追问一次，仍不清就讲解后换下一概念。"
        "追问不占题数额度，我主动发起的追问不受次数限制；"
        "你主动复测须标 is_followup=true 与 is_retest=true，同样不占额度。"
        "提问不得越出上述章节范围。提完即停。"
        + dedup_note
        + address_note
        + (f"\n{coverage_note}" if coverage_note else "")
        + "\n"
        + answer_block
    )


@router.post("/spaces/{slug}/feynman/turn")
async def feynman_turn(
    current: CurrentUser,
    body: FeynmanTurnRequest,
    gateway: Gateway,
    session: DbSession,
    scope: RequestScope,
    space: ResolvedSpaceDep,
) -> StreamingResponse:
    """Run ONE feynman turn and close the stream (A10).

    Args:
        current: the signed-in reader; owns the stored record.
        body: injected parameters plus the reader's own explanation.
        gateway: process-wide gateway singleton.
        session: request-scoped session; retrieval and profile are read before
            the stream opens.
        scope: the caller's read scope.
        space: the book, already validated by H1.

    Returns:
        StreamingResponse: ``text/event-stream`` for this turn only.

    Raises:
        NoChannelAvailable: no usable channel (same 503 as the chat endpoint).
    """
    request_id = uuid.uuid4().hex
    round_id = body.round_id or request_id
    mix = question_mix(body.question_count, body.level)

    # 1.2.1 任务二：习题章节不得作为费曼讲解对象（前端已不可选，这里拦强触发）。
    targets = body.chapters if body.mode == "comprehensive" else [body.chapter]
    for target in targets:
        if is_exercise_page(target, ""):
            raise FieldValidationError(
                f"「{target}」是习题章节，不能用于费曼讲解；请选择正文笔记章节"
            )

    profile = await build_learning_profile(
        session, user_id=current.user.id, space_id=space.space_id
    )
    # v1.7 需求5：全量学习记录量化权重注入费曼（弱点加权提问、过关降权、
    # 擅长降权），画像保底 80 token 防被历史整块裁掉。
    weights = await build_concept_weights(session, user_id=current.user.id, space_id=space.space_id)
    weight_block = format_weight_block(weights)
    if weight_block:
        profile = f"{profile}\n{weight_block}" if profile else weight_block
    if body.mode == "comprehensive":
        # v1.7 需求6：逐章检索合并（去重），跨章资料供联系概念题。
        merged: list[Passage] = []
        seen: set[str] = set()
        for chapter in body.chapters:
            hits = await retrieve_passages(
                session, scope, space_id=space.space_id, query=chapter, limit=3
            )
            for hit in hits:
                # 1.2.1 任务二/三：元信息页与习题片段不得混入讲解素材。
                if is_meta_page(hit.title, "") or is_exercise_page(hit.title, ""):
                    continue
                key = f"{hit.title}:{hit.text[:80]}"
                if key not in seen:
                    seen.add(key)
                    merged.append(hit)
        passages: Sequence[Passage] = merged
    else:
        raw = await retrieve_passages(
            session,
            scope,
            space_id=space.space_id,
            query=body.user_text.strip() or body.chapter,
        )
        passages = [
            hit
            for hit in raw
            if not is_meta_page(hit.title, "") and not is_exercise_page(hit.title, "")
        ]

    # v2.0.0 覆盖引擎（用户钉死契约）：每轮服务端重读所选章节 MD、纯词面
    # 重提重点（零模型调用，命题速度不受影响）；已考概念从历史节点标记推导
    # （A10 无轮次状态，客户端不上传重点，防伪造）。查不到正文=重点为空，
    # 照常流（冲突③）。
    # v2.1.1 B3：前端把 @@NODE@@ 标记剥离成独立 node 帧后才存 history，
    # 重放历史里从来没有标记——只读 history 会恒得空已考清单，模型每轮都
    # 以为一个重点没考过，判重与补漏全部失效（跑偏根因）。round_nodes 是
    # 前端逐轮 node 帧的权威记录，现随每轮上传，这里并集补上已考概念。
    # 重点清单本身仍由服务端重读，客户端只能声称「考过什么」，不能伪造重点。
    chapter_bodies = await fetch_chapter_bodies(
        session, scope, space_id=space.space_id, titles=targets
    )
    key_points = extract_key_points(chapter_bodies)
    asked_concepts = extract_history_concepts(body.history)
    for record in body.round_nodes:
        if not isinstance(record, dict):
            continue
        concept = record.get("concept")
        if isinstance(concept, str) and concept.strip() and concept.strip() not in asked_concepts:
            asked_concepts.append(concept.strip())
    coverage_state = build_coverage_state(key_points, asked_concepts)
    coverage_note = build_coverage_note(
        coverage_state,
        turn_index=body.turn_index,
        question_count=body.question_count,
        followup=bool(body.followup_concept.strip()),
        closing=body.closing,
    )

    headers = {"X-Accel-Buffering": "no", "Cache-Control": "no-store"}

    # 冲突③ (ratified): an empty retrieval does NOT abort a feynman round.
    # Feynman questions come from the reader's own account, not copied out of the
    # book, so an unimported chapter is still usable. The prompt makes the model
    # declare the gap instead of refusing. This differs deliberately from the
    # quiz endpoint, which must refuse because it would otherwise invent questions.
    if not passages:
        logger.info(
            "费曼资料为空，按冲突③继续本轮并声明 user=%s space=%s chapter=%s request=%s",
            current.user.id,
            space.name,
            body.chapter,
            request_id,
        )

    await gateway.ensure_available(RoutingMode.FEYNMAN)

    # v1.9 D2：试用每日 AI 动作限额（与问答/命题合并计数）。
    from app.services.access_service import bump_ai_usage

    await bump_ai_usage(session, current.user)

    # 1.2.1 任务B：用户讲述落台账（开轮/收尾轮 user_text 为空，自动跳过）。
    # v1.2.4：拿到行 id，流结束后用独立会话补写 AI 回复。
    from app.services.ai_content_service import record_ai_reply, record_user_input

    message_id = await record_user_input(
        session,
        user_id=current.user.id,
        space_id=space.space_id,
        mode="feynman",
        content=body.user_text,
        chapter=body.chapter,
        turn_index=body.turn_index,
        round_id=round_id,
    )
    # 显式提交：流阶段请求会话已被 FastAPI 关闭，提问行必须先落库。
    await session.commit()

    # 1.1: feynman gets its OWN budget and history-first trimming. The chat
    # assembler's 400-token C5 budget is smaller than the feynman system prompt
    # alone, so it trimmed away ALL history/passages/profile -- the closing turn
    # then saw no answer evidence and probabilistically emitted an empty list
    # ("本章无薄弱点"). The window covers the whole round (question_count turns).
    # 1.2.1 任务四：档位段拼入 system（基础常量不动，4000 字节门禁只钉基础）。
    # v1.2.6 需求4：正文后台可配（ai_feynman_system_prompt），缺行/空值回退
    # 代码常量；收尾 JSON 契约守卫恒追加，管理员改正文删不掉契约。
    configured = await get_config(session, "ai_feynman_system_prompt", default="")
    base_prompt = (
        configured.strip()
        if isinstance(configured, str) and configured.strip()
        else FEYNMAN_SYSTEM_PROMPT
    )
    # v2.0.2 需求2：可配正文加 token 硬顶 —— system 永不裁，管理员粘贴长文会
    # 把问答记录（收尾判定依据）整块挤光。截断在受保护后缀拼接**之前**，档位
    # 段/收尾契约/节点协议/覆盖守卫一个字都不会少。
    base_prompt = truncate_to_tokens(base_prompt, _FEYNMAN_CONFIGURED_PROMPT_MAX_TOKENS)
    system_prompt = (
        base_prompt
        + "\n"
        + GUIDE_BLOCKS[body.guide]
        + "\n"
        + CLOSING_CONTRACT_GUARD
        + "\n"
        + NODE_PROTOCOL_BLOCK
        # v2.0.0 覆盖守卫：受保护后缀恒追加，管理员改正文删不掉（写死契约）。
        + "\n"
        + COVERAGE_GUARD
    )
    # 1.8.0 偏航词面兜底的比对范围：章节标题 + 注入资料正文（不含画像/历史，
    # 防止用户自己扯远的词反过来给越界概念「洗白」）。
    drift_scope = "\n".join([*targets, *(hit.text for hit in passages)])
    # 1.2.1 任务三：每 N 轮重读校准（默认 3，环境变量可调）。校准块拼在 system
    # 末尾——靠近生成端重申语气与章节边界；收尾轮同样校准（语气不跑偏）。
    settings = get_settings()
    if body.turn_index % settings.ai_feynman_recalibrate_every_turns == 0:
        system_prompt += "\n" + RECALIBRATION_BLOCK
    messages = assemble_feynman_messages(
        # V2.1.2：昵称绑定账号（users.username），老师直称/学生称「昵称老师」。
        query=_turn_instruction(
            body, mix, coverage_note, nickname=current.user.username or ""
        ),
        passages=passages,
        history=body.history,
        profile=profile,
        system_prompt=system_prompt,
        budget=settings.ai_feynman_context_budget_tokens,
        history_turns=max(body.question_count, 6),
        profile_floor=80,
    )

    async def _body() -> AsyncIterator[str]:
        """Stream this turn; on the closing turn, parse → retry once → persist."""
        if not body.closing:
            # 1.8.0：普通轮不再是纯透传——正文照常流式下发，但尾部的
            # @@NODE@@ 标记要剥离成独立 node 帧。只保留「可能构成标记前缀」
            # 的尾字符（≤len(NODE_MARKER)-1），其余立即下发，流式体感不变；
            # 无标记时全文原样（旧提示词兼容，缺 node 不判失败）。
            pending = ""
            marker_at = -1
            visible_parts: list[str] = []
            async for event in gateway.stream(
                mode=RoutingMode.FEYNMAN, messages=messages, request_id=request_id
            ):
                if event.kind is GatewayEventKind.QUEUED:
                    yield _frame({"type": "queued", "position": event.position})
                elif event.kind is GatewayEventKind.DELTA:
                    pending += event.text
                    if marker_at < 0:
                        found = pending.find(NODE_MARKER)
                        if found >= 0:
                            marker_at = found
                    if marker_at >= 0:
                        head, pending = pending[:marker_at], pending[marker_at:]
                        if head:
                            visible_parts.append(head)
                            yield _frame({"type": "delta", "text": head})
                        continue
                    keep = 0
                    for size in range(min(len(pending), len(NODE_MARKER) - 1), 0, -1):
                        if NODE_MARKER.startswith(pending[-size:]):
                            keep = size
                            break
                    head, pending = pending[: len(pending) - keep], pending[len(pending) - keep :]
                    if head:
                        visible_parts.append(head)
                        yield _frame({"type": "delta", "text": head})
                elif event.kind is GatewayEventKind.ERROR:
                    yield _frame({"type": "error", "text": "回答中断，点击重试"})
                    break
                elif event.kind is GatewayEventKind.DONE:
                    break
            visible_text = "".join(visible_parts)
            node_frame: dict[str, Any] | None = None
            if marker_at >= 0 and pending.startswith(NODE_MARKER):
                node_frame = parse_node_frame(pending[len(NODE_MARKER) :])
                if node_frame is not None:
                    # 偏航双重判定：模型自报 OR 后端词面兜底，任一命中即偏航。
                    node_frame["drift"] = bool(node_frame["drift"]) or detect_drift_by_lexical(
                        node_frame["concept"], drift_scope
                    )
                    if body.followup_concept.strip():
                        node_frame["is_followup"] = True
                    if node_frame["index"] is None:
                        # v1.9.0：模型漏报 index 时按历史问答节点数兜底推导
                        # （每条助手回复一个节点），追问轮不撞父节点号。
                        node_frame["index"] = (
                            sum(1 for m in body.history if m.get("role") == "assistant") + 1
                        )
                    if node_frame["is_retest"]:
                        node_frame["is_followup"] = True
            elif pending:
                # 半个标记前缀悬在流尾（上游截断）：不当正文泄漏，也不判失败。
                if not NODE_MARKER.startswith(pending):
                    visible_parts.append(pending)
                    visible_text += pending
                    yield _frame({"type": "delta", "text": pending})
            # v1.2.4：AI 点评落台账（独立会话，请求会话此时已关闭）；
            # 1.8.0：落剥离标记后的正文，管理端导出不带协议噪声。
            if message_id is not None and visible_text:
                try:
                    from app.db.session import get_session_factory

                    factory = get_session_factory()
                    async with factory() as ledger_session:
                        await record_ai_reply(
                            ledger_session,
                            message_id=message_id,
                            reply=visible_text,
                        )
                        await ledger_session.commit()
                except Exception:
                    logger.warning(
                        "费曼回复落台账失败 user=%s request=%s",
                        current.user.id,
                        request_id,
                        exc_info=True,
                    )
            if node_frame is not None:
                yield _frame({"type": "node", "turn_index": body.turn_index, **node_frame})
            # v2.0.0 覆盖引擎：本轮节点概念并入已考，重算覆盖统计随流下发。
            # 独立 coverage 帧先于 done（旧前端忽略未知帧）；done 带同份统计。
            turn_concepts = [*asked_concepts]
            if node_frame is not None and node_frame.get("concept"):
                turn_concepts.append(str(node_frame["concept"]))
            final_state = build_coverage_state(key_points, turn_concepts)
            coverage_payload = final_state.as_payload(max(body.question_count - body.turn_index, 0))
            yield _frame({"type": "coverage", "turn_index": body.turn_index, **coverage_payload})
            yield _frame(
                {"type": "done", "turn_index": body.turn_index, "coverage": coverage_payload}
            )
            return

        # ---- closing turn: D7 contract, buffered because it must be parsed ----
        closing: ClosingResult | None = None
        attempt_messages = messages
        raw = ""
        reason = ""
        tokens: int | None = None
        for attempt in range(_MAX_CLOSING_ATTEMPTS):
            chunks: list[str] = []
            failed = False
            try:
                async for event in gateway.stream(
                    mode=RoutingMode.FEYNMAN,
                    messages=attempt_messages,
                    request_id=f"{request_id}-close-{attempt}",
                ):
                    if event.kind is GatewayEventKind.QUEUED:
                        yield _frame({"type": "queued", "position": event.position})
                    elif event.kind is GatewayEventKind.DELTA:
                        chunks.append(event.text)
                    elif event.kind is GatewayEventKind.USAGE:
                        # C7: usage comes from the response body, carried on its
                        # own USAGE event. Reading it off DONE would always yield
                        # 0, because DONE carries no usage -- the record would
                        # silently claim every round cost nothing.
                        tokens = event.tokens
                    elif event.kind is GatewayEventKind.ERROR:
                        failed = True
                        reason = "上游中断"
                        break
                    elif event.kind is GatewayEventKind.DONE:
                        break
            except Exception:
                logger.exception(
                    "费曼收尾流异常 user=%s request=%s attempt=%s",
                    current.user.id,
                    request_id,
                    attempt,
                )
                failed = True
                reason = "上游中断"

            raw = "".join(chunks)
            if not failed:
                parsed, failure = parse_closing_payload(raw)
                if failure is None and parsed is not None:
                    # 1.10.0 判定守卫：以逐轮判定记录对账，补齐模型漏判。
                    closing = reconcile_closing(parsed, body.round_nodes)
                    break
                reason = failure or "解析失败"
                logger.warning(
                    "费曼收尾解析失败 user=%s request=%s attempt=%s reason=%s",
                    current.user.id,
                    request_id,
                    attempt,
                    reason,
                )
            if attempt + 1 < _MAX_CLOSING_ATTEMPTS:
                # D7's single format-correction retry. A fresh stream, so the
                # slot was released between attempts too.
                attempt_messages = [
                    *messages,
                    {"role": "user", "content": FORMAT_RETRY_INSTRUCTION.format(reason=reason)},
                ]

        # 1.10.0 判定守卫：模型收尾解析失败但客户端带了逐轮判定记录时，
        # 直接由记录确定性合成清单（不再 closing_failed）——没答完/模型坏输出
        # 都不该让读者看到「本轮没有薄弱点」或失败提示。无记录保持原失败留痕。
        if closing is None and body.round_nodes:
            closing = reconcile_closing(None, body.round_nodes)

        if closing is not None:
            await persist_weaknesses(
                session,
                user_id=current.user.id,
                space_id=space.space_id,
                chapter=body.chapter,
                items=closing.weaknesses,
                round_id=round_id,
                tokens_used=tokens,
                passed=closing.passed,
                persona=body.persona,
                # 1.8.0（步5）：探究轨迹随收尾统一落库；缺 tree 时为空列表，
                # persist 侧不写 tree 行（缺字段不判失败是硬红线）。
                tree=closing.tree,
            )
            await session.commit()
            # v1.2.4：收尾报文（薄弱点帧同源）落台账，独立会话。
            if message_id is not None and raw.strip():
                try:
                    from app.db.session import get_session_factory

                    factory = get_session_factory()
                    async with factory() as ledger_session:
                        await record_ai_reply(ledger_session, message_id=message_id, reply=raw)
                        await ledger_session.commit()
                except Exception:
                    logger.warning(
                        "费曼收尾回复落台账失败 user=%s request=%s",
                        current.user.id,
                        request_id,
                        exc_info=True,
                    )
            yield _frame(
                {
                    "type": "weaknesses",
                    "round_id": round_id,
                    "weaknesses": [item.as_contract() for item in closing.weaknesses],
                    "passed": closing.passed,
                    # 1.8.0：轨迹随收尾帧下发；旧提示词无 tree 时为空数组，
                    # 前端向后兼容（缺字段不判失败是硬红线）。
                    "tree": [asdict(node) for node in closing.tree],
                }
            )
            yield _frame(
                {
                    "type": "done",
                    "turn_index": body.turn_index,
                    "coverage": coverage_state.as_payload(0),
                }
            )
            return

        # D7: 禁止静默丢弃. The failed round leaves a durable record carrying the
        # raw reply, and the reader is told plainly rather than shown an empty list.
        await record_parse_failure(
            session,
            user_id=current.user.id,
            space_id=space.space_id,
            chapter=body.chapter,
            raw_text=raw,
            reason=reason,
            round_id=round_id,
            attempts=_MAX_CLOSING_ATTEMPTS,
        )
        await session.commit()
        yield _frame(
            {
                "type": "closing_failed",
                "round_id": round_id,
                "text": (
                    "本轮薄弱点清单没有整理成功，已记录以便排查。你仍可去「我的学习」查看此前记录。"
                ),
            }
        )
        yield _frame(
            {
                "type": "done",
                "turn_index": body.turn_index,
                "coverage": coverage_state.as_payload(0),
            }
        )

    return StreamingResponse(
        _body(), media_type="text/event-stream; charset=utf-8", headers=headers
    )
