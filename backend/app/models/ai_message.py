"""User→AI input ledger (1.2.1 task B: admin visibility, owner-ratified).

站主明确要求管理后台能看到「不同模式下用户发给 AI 的内容」并可导出 .md。
这与早期 I20「后台永远看不到对话内容」的纪律相反——**站主本轮明确改约**，
I20 文案与泄漏扫描测试口径已同步更新（见 docs/HANDOFF 与 MASTER_PROMPT）。

存**用户发给 AI 的内容**（提问/讲述/作答）；v1.2.4 站主再次改约：AI 的
回复也一并落库（``reply_content``），管理端两侧同屏可查、可随 .md 导出。
回复在流结束后用独立会话补写，best-effort，不阻断对话。三种模式：

* ``chat``：普通问答的当前轮提问；
* ``feynman``：费曼讲解的用户讲述（开轮/收尾轮无用户文本，不落）；
* ``quiz``：命题作答提交（四条作答整理成一段文本）。

append-only：无 updated_at / deleted_at（与 learning_entries 的 C1 同精神）。
用户删号 CASCADE 清除。管理端读取走独立端点 + 审计，不混进通用后台列表。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UUIDPkMixin
from app.db.types import Guid

__all__ = ["AiUserMessage"]


class AiUserMessage(UUIDPkMixin, Base):
    """One user→AI input, append-only.

    Attributes:
        user_id: author; CASCADE so deleting an account removes its ledger.
        space_id: the book the input was about; SET NULL if the book is deleted.
        mode: ``chat`` / ``feynman`` / ``quiz``.
        chapter: chapter label the client injected (may be empty).
        turn_index: 1-based turn within a feynman round; 0 for chat/quiz.
        round_id: feynman round id / quiz submission id, for grouping.
        content: the user's own words.
        reply_content: the AI reply shown to the user (v1.2.4; '' until written).
        created_at: server timestamp.
    """

    __tablename__ = "ai_user_messages"
    __table_args__ = (
        {"comment": "用户发给 AI 的内容台账（1.2.1 任务B，站主改约 I20）"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    space_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("spaces.id", ondelete="SET NULL"), nullable=True, index=True
    )
    mode: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    chapter: Mapped[str] = mapped_column(
        String(300), nullable=False, default="", server_default=text("''")
    )
    turn_index: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    round_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default=text("''")
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    reply_content: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("''")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    def __repr__(self) -> str:
        """Return a log-safe representation (never the content itself).

        Returns:
            str: user, mode and length only.
        """
        return f"<AiUserMessage user={self.user_id} mode={self.mode} len={len(self.content)}>"
