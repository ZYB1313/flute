"""AI results attached to a reader's own notes (v3.6.0).

整理、改详略、解释都**另存**在这里，从不写回笔记正文：原文只由用户自己改，
要不要采用、插到哪里由用户点按钮决定。随笔记或账号一起删除。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UUIDPkMixin
from app.db.types import Guid, JsonDict

__all__ = ["NoteAiResult"]


class NoteAiResult(UUIDPkMixin, Base):
    """One finished AI output for one note.

    Attributes:
        user_id: owner; every read filters on it.
        node_id: the note it was made from.
        action: ``organize`` / ``detail`` / ``explain``.
        level: requested level of detail, 1 (one sentence) to 5 (fullest).
        source_text: the passage the user selected (or the whole note).
        content: the AI's markdown.
        sources: own notes the explanation drew on.
        created_at: server timestamp.
    """

    __tablename__ = "note_ai_results"
    __table_args__ = (
        Index("ix_note_ai_results_node_created", "node_id", "created_at"),
        {"comment": "笔记的 AI 整理/详略/解释结果，不覆盖原文"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    node_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("nodes.id", ondelete="CASCADE"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    level: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default=text("3")
    )
    source_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    sources: Mapped[list[Any]] = mapped_column(
        JsonDict, nullable=False, default=list, server_default=text("'[]'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
