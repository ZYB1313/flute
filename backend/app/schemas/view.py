"""View and share-link request/response schemas (D3 / D4).

Two separate concerns share this module because they are tightly coupled:
a saved view *becomes* a share link when ``is_shared`` is turned on, and
the share response embeds the view's filter definition so the public page
can render the same result set without re-authenticating.

Password handling follows the same pattern as user authentication: the
client sends cleartext, the server hashes with bcrypt before storing, and
the hash never leaves the database. The ``ShareOut`` projection therefore
carries ``has_password`` rather than the hash itself.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.filter_dsl import ConditionGroup

__all__ = [
    "ShareOut",
    "SharePasswordIn",
    "ViewCreate",
    "ViewOut",
    "ViewShareRequest",
    "ViewUpdate",
]


class _Base(BaseModel):
    """Project-wide Pydantic behaviour for view models."""

    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


class ViewCreate(_Base):
    """Payload for saving a new filter view.

    Attributes:
        name: display name chosen by the saver.
        filters: the compiled filter DSL tree.
        result_view: which presentation to open with.
        space_id: optional space scope.
    """

    name: str = Field(min_length=1, max_length=200)
    filters: ConditionGroup
    result_view: str = "list"
    space_id: str | None = None


class ViewUpdate(_Base):
    """Payload for updating an existing view.

    All fields are optional so a partial update does not require the client
    to re-send unchanged values.

    Attributes:
        name: new display name.
        filters: replacement filter tree.
        result_view: new presentation mode.
    """

    name: str | None = Field(default=None, min_length=1, max_length=200)
    filters: ConditionGroup | None = None
    result_view: str | None = None


class ViewShareRequest(_Base):
    """Payload for turning a view into a public share link.

    Attributes:
        is_shared: True to mint a token, False to revoke sharing.
        password: optional plaintext password; hashed server-side.
        expire_days: validity period in days, capped at 7 by the service.
    """

    is_shared: bool = True
    password: str | None = Field(default=None, max_length=100)
    expire_days: int = Field(default=7, ge=1, le=7)


class SharePasswordIn(_Base):
    """Password verification payload for a protected share.

    Attributes:
        password: the cleartext password to check.
    """

    password: str = Field(min_length=1, max_length=100)


class ViewOut(_Base):
    """Public projection of a saved view.

    Attributes:
        id: view UUID.
        name: display name.
        filters: the stored filter DSL tree.
        result_view: presentation mode.
        space_id: optional space scope.
        is_shared: whether a public link exists.
        public_token: the share token, only returned to the owner.
        has_password: whether the share is password-protected.
        expire_at: share expiry timestamp.
        visit_count: hit counter for the admin list.
        watermark_text: provenance line for the shared page.
        created_at: creation timestamp.
        updated_at: last modification timestamp.
    """

    id: str
    name: str
    filters: dict[str, Any]
    result_view: str
    space_id: str | None = None
    is_shared: bool
    public_token: str | None = None
    has_password: bool = False
    expire_at: datetime | None = None
    visit_count: int = 0
    watermark_text: str | None = None
    created_at: datetime
    updated_at: datetime


class ShareOut(_Base):
    """Public projection of a share link (view or document).

    Carries everything the read-only page needs to render, including the
    filter definition for view shares and the node data for document shares.

    Attributes:
        token: the share token (echoed back for cache keying).
        kind: ``view`` or ``document``.
        name: view name or node title.
        filters: the filter DSL tree (view shares only).
        result_view: presentation mode (view shares only).
        watermark_text: provenance line.
        has_password: whether a password is required.
        allow_download: whether attachments may be offered (doc shares only).
        og_title: Open Graph title for social previews.
        og_description: Open Graph description.
    """

    token: str
    kind: str
    name: str
    filters: dict[str, Any] | None = None
    result_view: str | None = None
    watermark_text: str | None = None
    has_password: bool = False
    allow_download: bool = False
    og_title: str | None = None
    og_description: str | None = None
