"""Versioned system prompts injected into the model (D1).

D1 requires the runtime prompt to be a compressed version carrying a version
number and a content hash, stored in ``prompt_templates`` or written as a code
constant. This project does both, and the split is deliberate:

* the **code constant** (e.g. ``feynman_service.FEYNMAN_SYSTEM_PROMPT``) is the
  single source of truth. Tests assert against it, so a protected teaching rule
  cannot be edited away without a test going red.
* this **table** is the operational record. Migration 0013 seeds it by importing
  those constants, so an operator can answer "which prompt produced this round"
  from the database, and a future admin page can list versions without reading
  source.

Storing two hand-maintained copies would let them drift; the migration imports
the constants instead, and :func:`prompt_fingerprint` recomputes the hash from
the text rather than trusting a stored value.

Why ``content_hash`` is a column and not derived on read
--------------------------------------------------------
``learning_entries.payload`` records the hash of the prompt that produced a
round. Comparing that against a recomputed hash only detects drift if the
historical value was persisted at the time. The column is the durable anchor.

The table is deliberately NOT user-owned: it holds no ``user_id`` and is never
filtered by the C3 double key. It is configuration, like ``site_config``.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Final

from sqlalchemy import DateTime, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import BigIntPk

__all__ = ["PromptTemplate", "prompt_fingerprint"]

#: Longest prompt name. Names are stable identifiers like ``feynman`` / ``quiz``,
#: not human titles, so this is generous.
_NAME_MAX: Final[int] = 64

#: Version strings are semver-ish (``feynman-1.0.0``).
_VERSION_MAX: Final[int] = 64


def prompt_fingerprint(content: str) -> str:
    """SHA-256 of a prompt's UTF-8 bytes (D1).

    Args:
        content: the exact text injected as the system message.

    Returns:
        str: hex digest. Computed, never hard-coded, so it cannot disagree with
        the text actually sent to the model.
    """
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


class PromptTemplate(Base):
    """One version of one compressed system prompt.

    Attributes:
        id: surrogate primary key.
        name: stable prompt identifier (``feynman``, ``quiz``).
        version: operator-visible version, bumped whenever the text changes.
        content: the compressed prompt actually injected. Never the original
            skill essay -- D1 forbids putting that in context.
        content_hash: SHA-256 of ``content``, the anchor a learning record's
            recorded hash is compared against.
        source_ref: which skill and which confirmed table this was transcribed
            from, so a reviewer can trace every clause. A reference string, NOT
            a filesystem path used at runtime (D6).
        created_at: when this version was registered.
    """

    __tablename__ = "prompt_templates"
    __table_args__ = (
        # One row per (name, version): re-running the seed migration must not
        # create a second copy of the same version, and two different prompts
        # must never share a name+version pair.
        UniqueConstraint("name", "version", name="uq_prompt_templates_name_version"),
        {"comment": "Compressed system prompts with version and content hash (D1)"},
    )

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(_NAME_MAX), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(_VERSION_MAX), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    source_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        """Return a compact representation without the prompt body.

        Returns:
            str: name, version and hash prefix. The body is omitted because a
            repr ends up in logs, and the prompt is long.
        """
        return f"<PromptTemplate {self.name}@{self.version} {self.content_hash[:8]}>"
