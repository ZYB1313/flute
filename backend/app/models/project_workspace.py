"""Per-account snapshot of the learner's personal project book (v2.5.0).

The browser remains usable offline; this table is the account-synced canonical
snapshot. It stores the same validated structure as the local/export format so
one user can continue on desktop and tablet. One row per account.
"""

from __future__ import annotations

import uuid
from typing import Any, ClassVar

from sqlalchemy import ForeignKey, Integer, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin
from app.db.types import Guid, JsonDict

__all__ = ["ProjectWorkspace"]


class ProjectWorkspace(TimestampMixin, Base):
    """The latest cloud snapshot and optimistic-concurrency revision.

    Attributes:
        user_id: owner and primary key; a user has exactly one project book.
        projects: validated list of projects/blockers/logs/AI idea cards.
        revision: incremented on every accepted write; stale writes get 409.
    """

    __tablename__ = "project_workspaces"
    __table_args__: ClassVar[dict[str, str]] = {"comment": "用户账号同步的项目本快照（乐观版本号）"}

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    projects: Mapped[list[Any]] = mapped_column(
        JsonDict, nullable=False, default=list, server_default=text("'[]'")
    )
    revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
