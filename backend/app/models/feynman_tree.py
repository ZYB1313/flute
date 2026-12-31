"""Feynman learning sessions and their dialogue tree (v3.3.0).

用户态两表，纪律与 ``learning_entries`` 相同：不进 search_vector / links / Redis /
version_service，读写一律 (user_id, space_id) 双键过滤（C3）。

为什么不继续把树塞进 ``learning_entries``：那张表只追加，而对话树每答一题都要更新
（判定、点评、分叉、追问记录），还要支持中断后接着学。判定结论仍然同步写进
``learning_entries``，掌握度口径只有一份。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPkMixin
from app.db.types import Guid, JsonDict

__all__ = ["FeynmanNode", "FeynmanSession"]


class FeynmanSession(UUIDPkMixin, TimestampMixin, Base):
    """One feynman round over the chapters the reader picked.

    Attributes:
        user_id: owner (C3 first key).
        space_id: book (C3 second key).
        title: chapter label shown on the dashboard.
        chapters: selected note titles, in reader order.
        level: beginner / intermediate / advanced.
        persona: student / teacher.
        guide: exam / explore.
        status: active / completed / stopped. Branches stay usable in all three.
        skipped_points: key points that did not fit into this round.
        finished_at: when the main line was completed or stopped.
        deleted_at: logical delete for expired trial accounts (v1.9 D3).
    """

    __tablename__ = "feynman_sessions"
    __table_args__ = (
        Index("ix_feynman_sessions_user_space_created", "user_id", "space_id", "created_at"),
        {"comment": "费曼学习会话（用户态）；不进检索/图谱/缓存/版本链路"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    space_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("spaces.id", ondelete="SET NULL"), nullable=True
    )
    #: v4.7.0（0059）：所在知识库被删除时，``space_id`` 置空、这里记下原库 id（无外键），
    #: 供新库匹配时认领；``space_id`` 非空时恒为 NULL。
    origin_space_id: Mapped[uuid.UUID | None] = mapped_column(Guid, nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    chapters: Mapped[list[Any]] = mapped_column(
        JsonDict, nullable=False, default=list, server_default=text("'[]'")
    )
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    persona: Mapped[str] = mapped_column(String(16), nullable=False)
    guide: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default=text("'active'")
    )
    skipped_points: Mapped[list[Any]] = mapped_column(
        JsonDict, nullable=False, default=list, server_default=text("'[]'")
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class FeynmanNode(UUIDPkMixin, TimestampMixin, Base):
    """One node of the tree: a main-line question or a branch conversation.

    Attributes:
        session_id: owning session.
        parent_id: node this branch grew from; None on the main line.
        kind: main / branch.
        ordinal: main line: question order. Branch: creation order in the session.
        concept: display name.
        points: key points a main node covers (several when points outnumber slots).
        chapter: source note of the points.
        question_type: one of the four question types, picked by the server.
        status: main: pending / asked / judged. Branch: open / learning / resolved.
        verdict: correct / partial / wrong / vague / unanswered, or None.
        confused: the reader voiced confusion even if the answer held up.
        by_user: the reader opened this branch, not the judgement.
        gap: one sentence on what is missing.
        question: what was asked.
        answer: the reader's own words.
        feedback: the tutor's comment.
        messages: branch conversation, oldest first.
    """

    __tablename__ = "feynman_nodes"
    __table_args__ = (
        Index("ix_feynman_nodes_session", "session_id", "kind", "ordinal"),
        {"comment": "费曼对话树节点（主线题 / 分叉追问）"},
    )

    session_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("feynman_sessions.id", ondelete="CASCADE"), nullable=False
    )
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("feynman_nodes.id", ondelete="CASCADE"), nullable=True
    )
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    concept: Mapped[str] = mapped_column(String(200), nullable=False)
    points: Mapped[list[Any]] = mapped_column(
        JsonDict, nullable=False, default=list, server_default=text("'[]'")
    )
    chapter: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=text("''")
    )
    question_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="", server_default=text("''")
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    verdict: Mapped[str | None] = mapped_column(String(16), nullable=True)
    confused: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    by_user: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    gap: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default=text("''"))
    question: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("''")
    )
    answer: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default=text("''"))
    feedback: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("''")
    )
    messages: Mapped[list[Any]] = mapped_column(
        JsonDict, nullable=False, default=list, server_default=text("'[]'")
    )
