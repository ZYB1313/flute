"""Access and audit logs (F7 / E10).

Two tables with different jobs, and the split matters:

* ``AccessLog`` is high-volume telemetry -- every content read, one row
  each, written from a background queue so it never adds latency to a
  request. Retention is short and a maintenance task prunes it.
* ``AuditLog`` is the compliance record -- who changed what, with a JSON
  detail blob. Low volume, long retention, filterable and CSV-exportable
  in the admin backend.

Neither is ever written inline in a request handler.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import BigIntPk, Guid, JsonDict, str_enum
from app.models.enums import AuditAction

__all__ = ["AccessLog", "AuditLog"]


class AccessLog(Base):
    """One row per observed request that touched content (F7).

    Written asynchronously by the consumer registered from
    :mod:`app.middleware.access_log`. ``node_id`` is nullable because most
    requests are not document reads.

    Attributes:
        id: surrogate key.
        user_id: acting user, or NULL when anonymous (share pages).
        node_id: document read, when applicable.
        ip: client address.
        action: logical action such as ``read_node`` / ``search``.
        method / path / status: HTTP facts, kept so an anomaly can be
            reconstructed without joining the web server log.
        duration_ms: handler time; the input for the slow-request report.
        trace_id: correlates this row with the client-visible request id.
        user_agent: truncated UA.
        ts: event time with millisecond precision.
    """

    __tablename__ = "access_logs"
    __table_args__ = (
        # Dashboard: PV over the last 7 days, grouped by day.
        Index("ix_access_logs_ts", "ts"),
        # Admin filter: everything one user did.
        Index("ix_access_logs_user_ts", "user_id", "ts"),
        # Anomaly review: everything from one address.
        Index("ix_access_logs_ip_ts", "ip", "ts"),
        # Backlink-adjacent analytics: which documents are actually read.
        Index("ix_access_logs_node_ts", "node_id", "ts"),
        {"comment": "High-volume request telemetry; pruned by maintenance"},
    )

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(Guid, nullable=True, index=True)
    node_id: Mapped[uuid.UUID | None] = mapped_column(Guid, nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    action: Mapped[str] = mapped_column(String(40), nullable=False, default="http")
    method: Mapped[str | None] = mapped_column(String(10), nullable=True)
    path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[float | None] = mapped_column(nullable=True)
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(300), nullable=True)
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    def __repr__(self) -> str:
        """Return a compact representation.

        Returns:
            str: action, user and node.
        """
        return f"<AccessLog {self.action} user={self.user_id} node={self.node_id}>"


class AuditLog(Base):
    """A compliance-grade record of a state change (E10).

    Attributes:
        id: surrogate key.
        actor_user_id: who did it. NULL means the system (a scheduled task).
        action: fixed vocabulary, so the admin filter is a dropdown rather
            than a free-text search across an ever-growing set of strings.
        target_type / target_id: what it was done to, e.g. ``node`` plus the
            node id. Kept generic so new target kinds need no migration.
        ip: address the action came from.
        detail_json: before/after values or context. Never contains a
            password, token or activation-code plaintext -- the service
            layer is responsible for that, and the tests in batch 13 assert
            it for the sensitive actions.
        ts: event time.
    """

    __tablename__ = "audit_logs"
    __table_args__ = (
        # The four filters the admin UI exposes (E10) are exactly these
        # three indexes plus the action index.
        Index("ix_audit_logs_actor_ts", "actor_user_id", "ts"),
        Index("ix_audit_logs_action_ts", "action", "ts"),
        Index("ix_audit_logs_ip_ts", "ip", "ts"),
        Index("ix_audit_logs_target", "target_type", "target_id"),
        Index("ix_audit_logs_ts", "ts"),
        {"comment": "Compliance record of state changes"},
    )

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True, autoincrement=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(Guid, nullable=True, index=True)
    action: Mapped[AuditAction] = mapped_column(
        str_enum(AuditAction, length=40),
        nullable=False,
    )
    target_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    target_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detail_json: Mapped[dict[str, Any] | None] = mapped_column(JsonDict, nullable=True)
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    def __repr__(self) -> str:
        """Return a compact representation.

        Returns:
            str: action, actor and target.
        """
        return (
            f"<AuditLog {self.action.value} actor={self.actor_user_id} "
            f"target={self.target_type}:{self.target_id}>"
        )
