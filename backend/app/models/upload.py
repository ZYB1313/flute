"""Import batches (E2 / E3).

One row per import run -- a zip upload, a git sync or a single-file add.
The per-file outcome lives in ``report_json`` so the admin sees exactly what
was added, updated, skipped or failed and why, without a second table.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, UUIDPkMixin
from app.db.types import Guid, JsonDict, str_enum
from app.models.enums import UploadSource, UploadStatus

if TYPE_CHECKING:
    from app.models.space import Space
    from app.models.user import User

__all__ = ["UploadBatch"]


class UploadBatch(UUIDPkMixin, Base):
    """A single import/sync run and its report.

    Attributes:
        space_id: target library.
        source: ``zip`` / ``git`` / ``single``.
        status: lifecycle; ``partial`` means some files failed but others
            imported, which is the normal outcome for a large vault.
        label: human name, e.g. the zip filename or the git ref.
        report_json: ``{added, updated, skipped, failed:[{path, reason}],
        started_at, finished_at}``. Written once at completion.
        git_url / git_branch: provenance for git syncs, stored without the
            token so the credential never lands in the database.
        stats_json: running counters, updated while the batch is in flight
            so the UI can show progress before the report exists.
        created_by: admin who started it.
        created_at / updated_at: timings.
    """

    __tablename__ = "upload_batches"
    __table_args__ = (
        Index("ix_upload_batches_space_created", "space_id", "created_at"),
        Index("ix_upload_batches_status", "status"),
        # I11 idempotency probe: "has this exact archive been imported into this
        # space before". Two-column equality on the hot upload path.
        Index("ix_upload_batches_space_archive", "space_id", "archive_sha256"),
        {"comment": "Import and git-sync runs with their reports"},
    )

    space_id: Mapped[uuid.UUID] = mapped_column(
        Guid,
        ForeignKey("spaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    source: Mapped[UploadSource] = mapped_column(str_enum(UploadSource), nullable=False)
    status: Mapped[UploadStatus] = mapped_column(
        str_enum(UploadStatus),
        nullable=False,
        default=UploadStatus.PENDING,
    )
    label: Mapped[str | None] = mapped_column(String(300), nullable=True)
    #: I11: digest of the uploaded ARCHIVE (not of any single file).
    #:
    #: The pre-existing idempotency is per-file (``nodes.sha256``), which still
    #: walks every entry, re-parses and re-indexes. I11 asks for "already
    #: imported, no changes" WITHOUT re-running the pipeline, and that can only
    #: be answered before extraction -- which needs a digest of the whole zip.
    #: NULL for git syncs and for batches created before this column existed.
    archive_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    report_json: Mapped[dict[str, Any] | None] = mapped_column(JsonDict, nullable=True)
    stats_json: Mapped[dict[str, Any] | None] = mapped_column(JsonDict, nullable=True)
    git_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    git_branch: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    space: Mapped[Space] = relationship("Space")
    creator: Mapped[User | None] = relationship("User")

    @property
    def is_terminal(self) -> bool:
        """Whether the batch has finished.

        Returns:
            bool: True for success/partial/failed/cancelled.
        """
        return self.status in {
            UploadStatus.SUCCESS,
            UploadStatus.PARTIAL,
            UploadStatus.FAILED,
            UploadStatus.CANCELLED,
        }

    def __repr__(self) -> str:
        """Return a compact representation.

        Returns:
            str: source, status and label.
        """
        return f"<UploadBatch {self.source.value} {self.status.value} {self.label!r}>"
