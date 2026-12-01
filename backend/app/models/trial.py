"""Per-user daily AI action counter (v1.9, decision D2).

试用账号每日 AI 动作（问答/命题/费曼合并计数）的**持久化**台账。
Redis 键 ``kbsite:aidaily:{user_id}:{北京日期}`` 是热路径计数器（限额判定
以它为准），本表是落库副本，用途有二：

1. 到期弹窗的价值回顾「向 AI 提问 N 次」需要跨天累计，Redis 键按日过期
   后无从回放，必须有持久化记录；
2. Redis 故障/重启后当日计数可从本表回填，限额不被清零绕过。

``day`` 是北京时间（Asia/Shanghai）自然日的 date，与 Redis 键同口径；
数据库统一存 UTC 时刻，date 本身无时区歧义。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UUIDPkMixin
from app.db.types import Guid

__all__ = ["AiDailyUsage"]


class AiDailyUsage(UUIDPkMixin, Base):
    """One user's AI action count for one Beijing calendar day.

    Attributes:
        user_id: owner; CASCADE so deleting an account removes its counters.
        day: Beijing calendar date (D2 reset boundary).
        used: merged count of chat/quiz/feynman actions started that day.
        updated_at: last bump, for observability only.
    """

    __tablename__ = "ai_daily_usage"
    __table_args__ = (
        UniqueConstraint("user_id", "day", name="uq_ai_daily_usage_user_day"),
        {"comment": "试用每日 AI 动作计数（北京时间自然日，D2）"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    day: Mapped[date] = mapped_column(Date, nullable=False)
    used: Mapped[int] = mapped_column(nullable=False, default=0, server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    def __repr__(self) -> str:
        """Return a log-safe representation.

        Returns:
            str: user, day and count.
        """
        return f"<AiDailyUsage user={self.user_id} day={self.day} used={self.used}>"
