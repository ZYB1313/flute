"""Schemas for import batches, version history and signed URLs.

These schemas are kept in a dedicated module rather than spread across
``admin.py`` and ``node.py`` because they serve the batch-7/8 services
exclusively and would bloat the existing schema files with unrelated
shapes.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "DiffOut",
    "ImportReportOut",
    "SignedUrlOut",
    "UploadBatchOut",
    "VersionOut",
]


class _Base(BaseModel):
    """Project-wide Pydantic behaviour."""

    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


class ImportReportOut(_Base):
    """Per-file outcomes of an import run.

    Attributes:
        added: paths of newly created nodes.
        updated: paths whose content changed.
        skipped: paths that were unchanged.
        failed: ``(path, reason)`` pairs for failures.
    """

    added: list[str] = Field(default_factory=list)
    updated: list[str] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)
    failed: list[dict[str, str]] = Field(default_factory=list)


class UploadBatchOut(_Base):
    """Summary of an import batch.

    Attributes:
        id: batch UUID.
        source: ``zip`` / ``git`` / ``single``.
        status: lifecycle state.
        label: human-readable name.
        report: per-file outcomes (null while running).
        created_at: when the batch was started.
    """

    id: str
    source: str
    status: str
    label: str | None = None
    report: dict[str, Any] | None = None
    created_at: str


class VersionOut(_Base):
    """Metadata for one document version (no body).

    Attributes:
        id: version UUID.
        version_no: monotonically increasing number.
        sha256: body digest.
        created_at: when this version was superseded.
        created_by: admin who triggered it.
        change_note: optional reason.
    """

    id: str
    version_no: int
    sha256: str
    created_at: str
    created_by: str | None = None
    change_note: str | None = None


class DiffOut(_Base):
    """Unified diff between two versions.

    Attributes:
        old_version_no: the earlier version number.
        new_version_no: the later version number.
        diff: unified diff text.
    """

    old_version_no: int
    new_version_no: int
    diff: str


class SignedUrlOut(_Base):
    """A signed download URL for an attachment.

    Attributes:
        url: the full signed URL with query parameters.
        expires_at: unix timestamp when the URL expires.
    """

    url: str
    expires_at: int
