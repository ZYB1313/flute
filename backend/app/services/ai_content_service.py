"""Persist user→AI inputs for the admin ledger (1.2.1 task B).

站主改约 I20：管理后台可见用户发给 AI 的内容。本服务只负责**落库**，
读取/导出在管理端端点（admin/ai_content.py）。三个挂点都在 SSE 开流之前
（与 bump_ai_usage 同位置），落库失败不阻断对话——台账是观测面，不是业务闸。

只存用户原话：chat 的当前轮提问、feynman 的 user_text、quiz 的四条作答。
模型回复一律不存（需求范围 + 防膨胀）。
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_message import AiUserMessage

__all__ = ["record_quiz_answers", "record_user_input"]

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
) -> None:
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
    """
    text = content.strip()
    if not text:
        return
    try:
        session.add(
            AiUserMessage(
                user_id=user_id,
                space_id=space_id,
                mode=mode,
                chapter=chapter[:300],
                turn_index=turn_index,
                round_id=round_id[:64],
                content=text[:_CONTENT_MAX],
            )
        )
        await session.flush()
    except Exception:
        # 台账落库失败不该让用户对话失败；记日志，运维可查。
        logger.warning(
            "ai_content ledger write failed user=%s mode=%s", user_id, mode, exc_info=True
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

    命题模式用户「发给 AI 的内容」是作答：把四条作答整理成「第N题：题干 →
    用户选择」的文本。判分结果（is_correct）也带上，便于运营看错因。

    Args:
        session: request-scoped session.
        user_id: author.
        space_id: the book.
        chapter: session chapter.
        answers: the four answer dicts (stem/selected_index/correct_index/...).
        submission_id: idempotency id, used as round_id.
    """
    lines: list[str] = []
    for i, a in enumerate(answers, start=1):
        stem = str(a.get("stem") or "").strip()
        selected = a.get("selected_index")
        correct = a.get("correct_index")
        verdict = "答对" if a.get("is_correct") else "答错"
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
