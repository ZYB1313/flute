"""Per-account interactive AI diagrams and the answer they explain (v2.4.0).

The answer is part of the chart, not a disposable prompt: as long as the chart
is kept, its paired AI reply is kept with it. The renderer consumes a validated
declarative ``spec`` only. Generated HTML, CSS and JavaScript never enter this
table or the main document.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPkMixin
from app.db.types import Guid, JsonDict

__all__ = ["AiChart"]


class AiChart(UUIDPkMixin, TimestampMixin, Base):
    """One saved learning diagram, owned by exactly one account.

    Attributes:
        user_id: owner; every read and write filters on this column.
        kind: one of the five whitelisted visual kinds.
        title: short display title produced by the chart model.
        question: the learner's question that led to the paired answer.
        answer_markdown: the AI explanation this diagram was generated from.
        spec: validated renderer input; never executable markup.
        status: ``generating`` / ``ready`` / ``failed``.
        credits_cost: Credits actually charged at creation time.
        tokens_used: total tokens reported by the gateway, for cost monitoring.
        error_text: human-safe failure summary for operators.
        completed_at: when generation finished, successfully or not.
    """

    __tablename__ = "ai_charts"
    __table_args__ = (
        Index("ix_ai_charts_user_created", "user_id", "created_at"),
        Index("ix_ai_charts_status_updated", "status", "updated_at"),
        {"comment": "用户 AI 交互图解与绑定的文字回答"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    title: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    question: Mapped[str] = mapped_column(Text, nullable=False, default="")
    answer_markdown: Mapped[str] = mapped_column(Text, nullable=False)
    spec: Mapped[dict] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="generating", server_default="generating"
    )
    credits_cost: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    tokens_used: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    error_text: Mapped[str | None] = mapped_column(String(200), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
