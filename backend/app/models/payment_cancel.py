"""Weekly quota for buyer-initiated cancellation of unpaid Credits orders.

One row per account and Beijing-time Monday. The counter is advanced with an
atomic PostgreSQL upsert, so two open tabs cannot both spend the last chance.
Cancellations made by the expiry sweep or the operator never touch this table.
"""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import CheckConstraint, Date, ForeignKey, Integer, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPkMixin
from app.db.types import Guid

__all__ = ["PaymentCancelUsage"]


class PaymentCancelUsage(UUIDPkMixin, TimestampMixin, Base):
    """Successful buyer cancellations in one local-calendar week.

    Attributes:
        user_id: owner of the counter.
        week_start: Monday in ``Asia/Shanghai`` for this counter row.
        used: successful self-service cancellations in that week.
    """

    __tablename__ = "payment_cancel_usages"
    __table_args__ = (
        UniqueConstraint("user_id", "week_start", name="uq_payment_cancel_usages_user_week"),
        CheckConstraint("used >= 0", name="used_nonnegative"),
        {"comment": "用户每周主动取消待支付加量包订单次数"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    week_start: Mapped[date] = mapped_column(Date, nullable=False)
    used: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
