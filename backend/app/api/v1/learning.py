"""学习数据面：命题作答落库（E4）、复习队列（E5）与掌握度看板（C8 / T34）。

为什么这些端点不挂在 ``/ai`` 下
------------------------------
它们不是 AI 入口：不调上游、不走 SSE、不烧通道槽。挂 ``/learning`` 前缀让
「AI 面」与「学习数据面」在路由层就分开——C8 的「我的学习」页后续阶段直接复用
这里的聚合端点，不会去翻 AI 路由。

H1 在这里怎么生效
----------------
三个端点共用与 ``ai.py`` **同一个** :func:`resolve_space_from_slug` 依赖对象：
``space_id`` 只从路径 slug 服务端解析，请求体夹带 ``space_id`` 直接 400；
``user_id`` 一律来自登录态（C3），由 :class:`UserScopedRepository` 在构造时钉死，
任何调用都无法按请求覆盖。
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.api.deps import CurrentUser
from app.api.isolation import ResolvedSpace

# 与 ai.py / quiz.py 共享同一依赖对象（H1 行为逐字一致，测试可一并覆盖）。
from app.api.v1.ai import resolve_space_from_slug
from app.api.v1.highlights import _export_principal, _query_without_signature
from app.core.deps import DbSession
from app.core.errors import BadRequest, ErrorCode, FieldValidationError, NotFound
from app.models.enums import EntryType
from app.models.learning import LearningEntry
from app.models.space import Space
from app.schemas.common import ok
from app.services import signed_url_service
from app.services.content import list_visible_spaces
from app.services.isolation import UserScopedRepository
from app.services.mastery_service import (
    add_to_review_queue,
    compute_dashboard,
    compute_mastery,
    compute_review_due,
    export_learning_data,
    purge_learning_data,
    record_quiz_submission,
)
from app.services.notes_service import forbid_notes_export
from app.services.quiz_paper import MAX_PAPER
from app.services.scope import scope_from_context

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.learning")

router = APIRouter(prefix="/learning", tags=["learning"])

#: H1 的按书解析依赖（三个端点共用）。
ResolvedSpaceDep = Annotated[ResolvedSpace, Depends(resolve_space_from_slug)]


class QuizAnswer(BaseModel):
    """一条作答（前端本地判分的结果 + 服务端重算所需的最小字段集）。

    Attributes:
        question_index: 题号（1 起，连续）。
        stem: 题干原文。落进 payload 供两处使用：复习队列重考时的「不得照搬」
            （最近原题注入），与用户回看错题。
        concept_name: 考察的概念名（C8 聚合键）。
        difficulty: 归一化难度（wire 值，前端从 ``questions`` 帧原样带回）。
        selected_index: 用户选择（0-3）；``None`` 表示未作答（UI 不该发生，
            后端按答错处理，不猜）。
        correct_index: 正确项下标（0-3）。它随 ``questions`` 帧到过前端（E4 本地
            判分需要），这里**只用于服务端重算**，客户端自称的 ``is_correct``
            根本不在契约里——想伪造「全对」改不了服务端的比较。
    """

    model_config = ConfigDict(extra="forbid")

    question_index: int = Field(ge=1, le=MAX_PAPER)
    stem: str = Field(min_length=1, max_length=1000)
    concept_name: str = Field(min_length=1, max_length=200)
    difficulty: Literal["easy", "medium", "hard"]
    selected_index: int | None = Field(default=None, ge=0, le=3)
    correct_index: int = Field(ge=0, le=3)
    #: v1.7 需求6：综合测试时题目归属章节（随 question 帧带回）；单章模式可空。
    chapter: str | None = Field(default=None, max_length=300)


class QuizSubmissionRequest(BaseModel):
    """一轮命题测验的提交。

    Attributes:
        chapter: 会话章节（展示用回显；落库的章节以服务端解析的为准）。
        session_type: 会话类型（进 payload，供后续分析重考效果）。
        answers: 每题一条，题号从 1 起连续（E1：全部作答后才可提交；有缺号即拒绝）。
        submission_id: 客户端为**这一轮**生成的标识，重试时必须复用同一个值。
            带上它，网络重试就不会重复落库；不带则退化为原行为（每次都新增），
            因此老客户端不会被这个字段挡在门外。
    """

    model_config = ConfigDict(extra="forbid")

    chapter: str = Field(min_length=1, max_length=300)
    session_type: Literal["diagnostic", "specialized", "review"] = "diagnostic"
    answers: list[QuizAnswer] = Field(min_length=1, max_length=MAX_PAPER)
    submission_id: str | None = Field(default=None, min_length=8, max_length=64)


class ReviewQueueRequest(BaseModel):
    """「加入复习队列」请求（E5）。

    Attributes:
        concept_name: 答错题的概念名。
        chapter: 会话章节，可空。
    """

    model_config = ConfigDict(extra="forbid")

    concept_name: str = Field(min_length=1, max_length=200)
    chapter: str | None = Field(default=None, max_length=300)


@router.post("/spaces/{slug}/quiz/submit")
async def submit_quiz(
    current: CurrentUser,
    body: QuizSubmissionRequest,
    session: DbSession,
    space: ResolvedSpaceDep,
) -> dict[str, Any]:
    """Persist one quiz round and return the refreshed mastery (E4 / 门禁五).

    Args:
        current: 已登录读者。
        body: 本轮全部作答。
        session: 请求作用域会话。
        space: 已通过 H1 校验的书（space_id 服务端注入）。

    Returns:
        dict[str, Any]: ``{"entry_ids": [...], "mastery": {...}}``——看板在同一个
        响应里拿到刷新后的聚合，前端不用再发第二轮请求。
    """
    numbers = sorted(answer.question_index for answer in body.answers)
    if numbers != list(range(1, len(numbers) + 1)):
        raise FieldValidationError("作答必须每题一条、题号从 1 起连续")
    entry_ids = await record_quiz_submission(
        session,
        user_id=current.user.id,
        space_id=space.space_id,
        chapter=body.chapter,
        session_type=body.session_type,
        answers=[answer.model_dump() for answer in body.answers],
        submission_id=body.submission_id,
    )
    # 1.2.1 任务B：用户作答落台账（命题模式用户发给 AI 的内容）。
    from app.services.ai_content_service import record_quiz_answers

    await record_quiz_answers(
        session,
        user_id=current.user.id,
        space_id=space.space_id,
        chapter=body.chapter,
        answers=[answer.model_dump() for answer in body.answers],
        submission_id=body.submission_id,
    )
    await session.commit()
    mastery = await compute_mastery(session, user_id=current.user.id, space_id=space.space_id)
    logger.info(
        "命题作答落库 user=%s space=%s chapter=%s entries=%s",
        current.user.id,
        space.name,
        body.chapter,
        len(entry_ids),
    )
    return ok({"entry_ids": [str(eid) for eid in entry_ids], "mastery": mastery})


@router.post("/spaces/{slug}/review-queue")
async def add_review_queue(
    current: CurrentUser,
    body: ReviewQueueRequest,
    session: DbSession,
    space: ResolvedSpaceDep,
) -> dict[str, Any]:
    """Append one weakness entry from the E5 button (假设清单⑨).

    Args:
        current: 已登录读者。
        body: 概念名 + 可空章节。
        session: 请求作用域会话。
        space: 已通过 H1 校验的书。

    Returns:
        dict[str, Any]: ``{"entry_id": ..., "mastery": {...}}``。
    """
    entry_id = await add_to_review_queue(
        session,
        user_id=current.user.id,
        space_id=space.space_id,
        concept_name=body.concept_name,
        chapter=body.chapter,
    )
    await session.commit()
    mastery = await compute_mastery(session, user_id=current.user.id, space_id=space.space_id)
    return ok({"entry_id": str(entry_id), "mastery": mastery})


@router.get("/spaces/{slug}/mastery")
async def mastery(
    current: CurrentUser,
    session: DbSession,
    space: ResolvedSpaceDep,
) -> dict[str, Any]:
    """Return the live mastery summary for the dashboard (C8 / 门禁五).

    Args:
        current: 已登录读者（双键第一半）。
        session: 请求作用域会话。
        space: 已通过 H1 校验的书（双键第二半）。

    Returns:
        dict[str, Any]: ``compute_mastery`` 的聚合结果。
    """
    return ok(
        await compute_mastery(session, user_id=current.user.id, space_id=space.space_id)
    )


@router.get("/spaces/{slug}/dashboard")
async def dashboard(
    current: CurrentUser,
    session: DbSession,
    space: ResolvedSpaceDep,
) -> dict[str, Any]:
    """The whole 「我的学习」 dashboard, aggregated live (C8).

    Superset of ``/mastery``: adds the feynman weakness list with D7 severity and
    evidence, plus a feynman round count. Kept as a separate route so the existing
    ``/mastery`` contract -- which the quiz浮窗 already consumes -- is unchanged.

    Args:
        current: 已登录读者。
        session: 请求作用域会话。
        space: 已通过 H1 校验的书。

    Returns:
        dict[str, Any]: 看板聚合结果。每次调用重新计算，不读缓存、不落文件。
    """
    return ok(
        await compute_dashboard(session, user_id=current.user.id, space_id=space.space_id)
    )


@router.get("/spaces/{slug}/review-due")
async def review_due(
    current: CurrentUser,
    session: DbSession,
    space: ResolvedSpaceDep,
) -> dict[str, Any]:
    """「今日待复习 N 条」 for the homepage card (C8).

    Args:
        current: 已登录读者。
        session: 请求作用域会话。
        space: 已通过 H1 校验的书。

    Returns:
        dict[str, Any]: ``count`` 与其背后的 ``items``。由查询实时算出，无调度表。
    """
    return ok(
        await compute_review_due(session, user_id=current.user.id, space_id=space.space_id)
    )


#: 单选题选项下标 → 字母（历史回看时把 selected_index 渲染成人话）。
_OPTION_LETTERS: tuple[str, ...] = ("A", "B", "C", "D")


def _render_user_answer(payload: Any) -> str:
    """Render the stored ``selected_index`` as a human-readable choice.

    learning_entries 只存 ``selected_index``（0-3）与 ``correct_index``，**不存
    选项原文**（那是出题帧的内容，落库契约里没有）。所以历史回看只能把用户当时
    选的下标渲染成选项字母；未作答（None）或老数据缺字段给空串，不臆造选项文本。

    Args:
        payload: quiz 记录的 jsonb 载荷。

    Returns:
        str: 形如「选项C」；未作答/缺字段为空串。
    """
    if not isinstance(payload, dict):
        return ""
    selected = payload.get("selected_index")
    if selected is None:
        return ""
    try:
        index = int(selected)
    except (TypeError, ValueError):
        return ""
    if 0 <= index < len(_OPTION_LETTERS):
        return f"选项{_OPTION_LETTERS[index]}"
    return ""


@router.get("/stats/overall")
async def stats_overall(current: CurrentUser, session: DbSession) -> dict[str, Any]:
    """Cumulative quiz stats across ALL books for the current reader (v1.2.4).

    跨书累计「累计作答/累计答对/累计答错」。只统计 ``entry_type='quiz'`` 的作答
    （weakness/feynman/widget_quiz 不是作答），并经仓储排除逻辑删除行（v1.9 D3）。

    accuracy 口径与按书统计 :func:`app.services.mastery_service.compute_mastery`
    的 ``_accuracy`` **完全一致**：是**百分数**（0-100），``round(..., 1)`` 保留一位
    小数。纯 quiz 数据没有「半对」，即 ``correct / answered * 100``。``answered=0``
    时 accuracy 为 0（不返回 null，前端直接渲染）。

    Args:
        current: 已登录读者（只统计其本人数据，C3）。
        session: 请求作用域会话。

    Returns:
        dict[str, Any]: ``{"answered", "correct", "wrong", "accuracy"}``。
    """
    repo = UserScopedRepository(session, LearningEntry, user_id=current.user.id)
    quiz_filter = LearningEntry.entry_type == EntryType.QUIZ
    answered = int(
        await session.scalar(
            repo.scope_select(
                select(func.count()).select_from(LearningEntry).where(quiz_filter)
            )
        )
        or 0
    )
    correct = int(
        await session.scalar(
            repo.scope_select(
                select(func.count())
                .select_from(LearningEntry)
                .where(quiz_filter)
                .where(LearningEntry.payload["is_correct"].as_boolean().is_(True))
            )
        )
        or 0
    )
    accuracy = round(correct / answered * 100, 1) if answered else 0
    return ok(
        {
            "answered": answered,
            "correct": correct,
            "wrong": answered - correct,
            "accuracy": accuracy,
        }
    )


@router.get("/history")
async def history(
    current: CurrentUser,
    session: DbSession,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> dict[str, Any]:
    """Paginated quiz-answer history across ALL books, newest first (v1.2.4).

    供「点击累计数字查看历史答过的题」。按 ``created_at`` 倒序；``page_size`` 上限
    100（超限由统一校验处理器渲染为 400）。书名经 LEFT JOIN 取：书行缺失时
    ``space_name`` 给空串不报错（正常删书会连带清掉学习记录，这里是防御性兜底）。

    Args:
        current: 已登录读者（只看本人历史，C3）。
        session: 请求作用域会话。
        page: 1 起的页码。
        page_size: 每页条数（1-100）。

    Returns:
        dict[str, Any]: ``{"items": [...], "total": int}``；每条六字段
        ``id/space_name/question/user_answer/correct/created_at``。
    """
    repo = UserScopedRepository(session, LearningEntry, user_id=current.user.id)
    quiz_filter = LearningEntry.entry_type == EntryType.QUIZ
    total = int(
        await session.scalar(
            repo.scope_select(
                select(func.count()).select_from(LearningEntry).where(quiz_filter)
            )
        )
        or 0
    )
    rows = (
        await session.execute(
            repo.scope_select(
                select(LearningEntry, Space.name)
                .outerjoin(Space, Space.id == LearningEntry.space_id)
                .where(quiz_filter)
                .order_by(LearningEntry.created_at.desc(), LearningEntry.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
    ).all()
    items: list[dict[str, Any]] = []
    for entry, space_name in rows:
        payload = entry.payload if isinstance(entry.payload, dict) else {}
        items.append(
            {
                "id": str(entry.id),
                "space_name": space_name or "",
                "question": str(payload.get("stem") or ""),
                "user_answer": _render_user_answer(payload),
                "correct": bool(payload.get("is_correct")),
                "created_at": entry.created_at.isoformat() if entry.created_at else "",
            }
        )
    return ok({"items": items, "total": total})


@router.post("/spaces/{slug}/export/sign", summary="签发学习导出签名 URL")
async def sign_export_data(
    slug: str,
    current: CurrentUser,
    session: DbSession,
    space: ResolvedSpaceDep,
) -> dict[str, Any]:
    """Issue a signed URL the browser can download without headers (v1.8).

    Args:
        slug: 书的 slug（H1 解析）。
        current: 已登录读者。
        session: 请求作用域会话。
        space: 已通过 H1 校验的书。

    Returns:
        dict[str, Any]: ``ok`` 封装的 ``{url, expires_at}``。
    """
    forbid_notes_export(current.user_id, slug)
    route = f"/learning/spaces/{slug}/export"
    url = await signed_url_service.issue_export_url(route, "", user_id=str(current.user_id))
    return ok({"url": url, "expires_at": int(url.split("e=")[1].split("&")[0])})


async def _resolve_space_for_export(session: DbSession, principal: Any, slug: str) -> Any:
    """Re-run the H1 visibility check for a signature-authed export caller."""
    scope = scope_from_context(principal)
    visible = await list_visible_spaces(session, scope)
    space = next((sp for sp in visible if sp.slug == slug), None)
    if space is None:
        raise NotFound("知识库不存在或无权访问", code=ErrorCode.SPACE_FORBIDDEN)
    return space


@router.get("/spaces/{slug}/export")
async def export_data(
    slug: str,
    request: Request,
    session: DbSession,
    authorization: Annotated[str | None, Header()] = None,
    e: Annotated[int | None, Query()] = None,
    u: Annotated[str | None, Query(max_length=64)] = None,
    n: Annotated[str | None, Query(max_length=64)] = None,
    s: Annotated[str | None, Query(max_length=128)] = None,
) -> StreamingResponse:
    """Stream this reader's learning data as a JSON download (C8 / 假设⑨).

    ``StreamingResponse`` over an async generator: rows are serialised one at a
    time and never buffered whole, and no temporary file is created (J1 / D6).
    ``Content-Disposition`` makes the browser save it rather than render it.

    鉴权双通道（v1.8）：Bearer 头，或 ``export/sign`` 签发的单次签名 URL；
    签名路径仍重跑 H1 可见性校验（许可吊销即时生效）。

    Args:
        slug: 书的 slug。
        request: 入站请求（重建签名绑定的查询串）。
        session: 请求作用域会话。
        authorization: 可选 Bearer 头。
        e: 签名过期时间戳。
        u: 签发用户 id。
        n: 单次 nonce。
        s: HMAC 签名。

    Returns:
        StreamingResponse: ``application/json`` 附件流。
    """
    principal = await _export_principal(
        session,
        authorization,
        route=f"/learning/spaces/{slug}/export",
        query=_query_without_signature(request),
        e=e,
        u=u,
        n=n,
        s=s,
    )
    forbid_notes_export(principal.user.id, slug)
    space = await _resolve_space_for_export(session, principal, slug)
    return StreamingResponse(
        export_learning_data(session, user_id=principal.user.id, space_id=space.id),
        media_type="application/json; charset=utf-8",
        headers={
            # ASCII filename on purpose: a non-ASCII Content-Disposition value
            # needs RFC 5987 encoding, and getting it wrong makes some browsers
            # save a mangled name. ``space.name`` is a Chinese display name, so
            # the id is used instead -- ResolvedSpace carries only id and name,
            # and the id is both ASCII and stable.
            "Content-Disposition": f'attachment; filename="learning-{space.id}.json"',
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
        },
    )


@router.delete("/spaces/{slug}/data")
async def purge_data(
    current: CurrentUser,
    session: DbSession,
    space: ResolvedSpaceDep,
    confirm: bool = False,
) -> dict[str, Any]:
    """Erase this reader's learning entries and highlights in this book (C8).

    Requires ``?confirm=true``. A DELETE that fires on a stray click would destroy
    study history the user cannot recover, so the intent must be explicit; the
    frontend shows a second confirmation dialog before sending it.

    The account, licence and activation records are untouched (假设⑧). This is the
    one sanctioned exception to C1's append-only rule -- see
    :func:`app.services.mastery_service.purge_learning_data`.

    Args:
        current: 已登录读者。
        session: 请求作用域会话。
        space: 已通过 H1 校验的书。
        confirm: 必须显式为 true 才执行。

    Returns:
        dict[str, Any]: 各表删除行数。

    Raises:
        BadRequest: ``confirm`` 不为 true（400，不是静默不执行——静默会让前端
            以为已清空）。
    """
    if not confirm:
        raise BadRequest("清空学习数据需要显式确认", code=ErrorCode.BAD_REQUEST)
    removed = await purge_learning_data(
        session, user_id=current.user.id, space_id=space.space_id
    )
    await session.commit()
    return ok(removed)
