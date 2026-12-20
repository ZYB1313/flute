"""Persist user→AI inputs for the admin ledger (1.2.1 task B).

站主改约 I20：管理后台可见用户发给 AI 的内容。本服务只负责**落库**，
读取/导出在管理端端点（admin/ai_content.py）。三个挂点都在 SSE 开流之前
（与 bump_ai_usage 同位置），落库失败不阻断对话——台账是观测面，不是业务闸。

存用户原话：chat 的当前轮提问、feynman 的 user_text、quiz 的全部作答。
v1.2.4 站主再次改约：AI 回复也落库（``record_ai_reply``），由流式端点在
流结束后用独立会话补写——请求会话那时已被 FastAPI 关闭。
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_message import AiUserMessage

__all__ = ["record_ai_reply", "record_quiz_answers", "record_user_input"]

logger = logging.getLogger("kbsite.ai_content")

#: 单条内容上限（与请求体 user_text 8000 同量级，留余量）。
_CONTENT_MAX = 12000


async def record_user_input(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID | None,
    mode: str,
    content: str,
    chapter: str = "",
    turn_index: int = 0,
    round_id: str = "",
) -> uuid.UUID | None:
    """Append one user→AI input. Best-effort: never breaks the conversation.

    Args:
        session: request-scoped session (caller commits).
        user_id: author.
        space_id: the book, if resolved.
        mode: chat / feynman / quiz.
        content: the user's own words; empty → skipped.
        chapter: client-injected chapter label.
        turn_index: 1-based feynman turn; 0 otherwise.
        round_id: feynman round / quiz submission id.

    Returns:
        uuid.UUID | None: 新行 id（供流结束后 ``record_ai_reply`` 补写回复）；
        空内容或落库失败返回 None。
    """
    text = content.strip()
    if not text:
        return None
    try:
        row = AiUserMessage(
            user_id=user_id,
            space_id=space_id,
            mode=mode,
            chapter=chapter[:300],
            turn_index=turn_index,
            round_id=round_id[:64],
            content=text[:_CONTENT_MAX],
        )
        session.add(row)
        await session.flush()
        return row.id
    except Exception:
        # 台账落库失败不该让用户对话失败；记日志，运维可查。
        logger.warning(
            "ai_content ledger write failed user=%s mode=%s", user_id, mode, exc_info=True
        )
        return None


async def record_ai_reply(
    session: AsyncSession, *, message_id: uuid.UUID | None, reply: str
) -> None:
    """Fill the AI reply onto an existing ledger row. Best-effort.

    v1.2.4：流式端点在流结束后用**独立会话**调用（请求会话那时已被
    FastAPI 关闭）。调用方负责 commit；本函数只改值，失败只记日志。

    Args:
        session: 独立会话（调用方 commit）。
        message_id: ``record_user_input`` 返回的行 id；None → 跳过。
        reply: 用户实际看到的 AI 回复全文；空白 → 跳过。
    """
    text = reply.strip()
    if message_id is None or not text:
        return
    try:
        row = await session.get(AiUserMessage, message_id)
        if row is not None:
            row.reply_content = text[:_CONTENT_MAX]
    except Exception:
        logger.warning(
            "ai_content reply write failed message=%s", message_id, exc_info=True
        )


async def record_quiz_answers(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID | None,
    chapter: str,
    answers: list[dict],
    submission_id: str | None,
) -> None:
    """Append one quiz submission as a readable text block.

    命题模式用户「发给 AI 的内容」是作答：把全部作答整理成「第N题：题干 →
    用户选择」的文本。判分结果（is_correct）也带上，便于运营看错因。

    Args:
        session: request-scoped session.
        user_id: author.
        space_id: the book.
        chapter: session chapter.
        answers: the answer dicts (stem/selected_index/correct_index/...).
        submission_id: idempotency id, used as round_id.
    """
    lines: list[str] = []
    for i, a in enumerate(answers, start=1):
        stem = str(a.get("stem") or "").strip()
        selected = a.get("selected_index")
        correct = a.get("correct_index")
        # 契约里没有 is_correct（客户端自称的不算数），对错由两个下标比出来。
        verdict = "答对" if selected is not None and selected == correct else "答错"
        lines.append(f"第{i}题（{verdict}）：{stem}｜用户选第{selected}项，正确第{correct}项")
    await record_user_input(
        session,
        user_id=user_id,
        space_id=space_id,
        mode="quiz",
        content="\n".join(lines),
        chapter=chapter,
        round_id=submission_id or "",
    )
