"""Snapshot of a deleted library, kept so students' data can find a new home (v4.7.0).

删除知识库时，正文、条目照删（作者删书就是不想再留这些内容），但学生在这本书里
留下的画线、学习记录、费曼会话、做题与错题不删：它们的 ``space_id`` 置空，
``origin_space_id`` 记下原库 id，变成「未归属」。

本表每本被删的书一行，存的是**匹配用的最少信息**：书名、标识、作者，以及每个
条目的指纹（路径、标题、源文件哈希、正文归一化哈希）。只有被画线或被做题引用的
条目才额外存一小段正文开头（``sample``），供最后一档模糊匹配用——不留整本正文。

之后新建或导入内容相近的库、或学生打开某本库时，``space_rebind`` 拿这份快照去和
新库的条目比对，把未归属的数据挂回去；挂不上的继续留在这里，学生在「我的学习」
里能看到，也能手动指定到某本库。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UUIDPkMixin
from app.db.types import Guid, JsonDict

__all__ = ["DetachedSpace"]


class DetachedSpace(UUIDPkMixin, Base):
    """One deleted library's fingerprint.

    Attributes:
        origin_space_id: id the library had; preserved rows carry the same value
            in their own ``origin_space_id``. No foreign key: the row is gone.
        name: display name at deletion time.
        slug: URL identifier at deletion time.
        visibility: ``private`` (self-built) or an operator visibility. Decides
            which new libraries may claim the data: a private book only matches
            another private book of the same owner.
        owner_id: self-built owner, NULL for operator books.
        deleted_by: who deleted it (audit context, no FK on purpose).
        nodes: ``[{"id", "path", "title", "sha256", "body_hash", "fid", "sample"}]``.
            ``sample`` only for referenced nodes.
        problems: fingerprints of the detached solve problems, see
            :func:`app.services.space_rebind.snapshot_and_detach`.
        matched_space_id: the library that claimed this snapshot automatically.
        matched_at: when that happened.
        tried: ``{space_id: signature}`` of automatic attempts, so opening the
            same unchanged library does not redo the comparison every time.
        created_at: deletion time.
    """

    __tablename__ = "detached_spaces"
    __table_args__ = (
        Index("ix_detached_spaces_origin", "origin_space_id", unique=True),
        Index("ix_detached_spaces_owner", "owner_id"),
        {"comment": "已删知识库的条目指纹；学生数据挂回新库用（v4.7.0）"},
    )

    origin_space_id: Mapped[uuid.UUID] = mapped_column(Guid, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    visibility: Mapped[str] = mapped_column(String(16), nullable=False, default="licensed")
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    deleted_by: Mapped[uuid.UUID | None] = mapped_column(Guid, nullable=True)
    nodes: Mapped[list[Any]] = mapped_column(
        JsonDict, nullable=False, default=list, server_default=text("'[]'")
    )
    problems: Mapped[list[Any]] = mapped_column(
        JsonDict, nullable=False, default=list, server_default=text("'[]'")
    )
    matched_space_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("spaces.id", ondelete="SET NULL"), nullable=True
    )
    matched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    tried: Mapped[dict[str, Any]] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )

    def __repr__(self) -> str:
        """Return a compact representation without any body text.

        Returns:
            str: origin id and node count.
        """
        return f"<DetachedSpace {self.origin_space_id} nodes={len(self.nodes or [])}>"
