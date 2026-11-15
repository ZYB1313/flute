"""Schemas for admin dashboard, health reports, audit queries, and node/user management.

Separated from :mod:`app.schemas.admin` to avoid merge conflicts with the
afdian/config schemas that live there. This file covers batch 12's admin
interfaces only.

All dates are ISO-8601 strings and UUIDs are strings, matching the project
convention established in :mod:`app.schemas.admin`.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "AuditLogOut",
    "AuditQueryParams",
    "BrokenLinkOut",
    "DashboardSummary",
    "DuplicateTitleOut",
    "EmptyDocumentOut",
    "HealthReport",
    "LargeAttachmentOut",
    "NodeManageIn",
    "NodeManageOut",
    "UserManageOut",
]


class _Base(BaseModel):
    """Project-wide Pydantic behaviour for admin dashboard models."""

    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------


class DashboardSummary(_Base):
    """Aggregated dashboard metrics for the admin console.

    Attributes:
        total_documents: published + draft nodes (excluding folders).
        total_users: registered accounts (excluding deleted).
        active_codes: activation codes that are still redeemable.
        pv_last_7_days: page views over the last 7 days, grouped by day.
        anomalous_logins_today: login attempts flagged as suspicious today.
    """

    total_documents: int = 0
    total_users: int = 0
    active_codes: int = 0
    pv_last_7_days: list[dict[str, Any]] = Field(default_factory=list)
    anomalous_logins_today: int = 0


# ---------------------------------------------------------------------------
# Health report
# ---------------------------------------------------------------------------


class BrokenLinkOut(_Base):
    """A dangling wikilink reference.

    Attributes:
        src_node_id: the document containing the broken link.
        src_title: title of the source document.
        dst_title: the link text as written (what the author intended).
        kind: link type (wikilink/embed/ref).
    """

    src_node_id: str
    src_title: str
    dst_title: str | None = None
    kind: str = "wikilink"


class DuplicateTitleOut(_Base):
    """Documents sharing the same title within a space.

    Attributes:
        title: the duplicated title.
        node_ids: IDs of the documents sharing it.
        space_id: which library they belong to.
    """

    title: str
    node_ids: list[str] = Field(default_factory=list)
    space_id: str


class EmptyDocumentOut(_Base):
    """A document with zero or near-zero content.

    Attributes:
        node_id: the empty document.
        title: its title.
        word_count: cached word count from NodeContent.
    """

    node_id: str
    title: str
    word_count: int = 0


class LargeAttachmentOut(_Base):
    """An asset exceeding the configured size threshold.

    Attributes:
        node_id: the asset node.
        title: filename or title.
        size: byte size.
        mime: content type.
    """

    node_id: str
    title: str
    size: int = 0
    mime: str | None = None


class HealthReport(_Base):
    """Composite health check result.

    Attributes:
        broken_links: dangling references.
        duplicate_titles: documents sharing titles.
        empty_documents: documents with no content.
        large_attachments: oversized assets.
    """

    broken_links: list[BrokenLinkOut] = Field(default_factory=list)
    duplicate_titles: list[DuplicateTitleOut] = Field(default_factory=list)
    empty_documents: list[EmptyDocumentOut] = Field(default_factory=list)
    large_attachments: list[LargeAttachmentOut] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Audit log query
# ---------------------------------------------------------------------------


class AuditQueryParams(_Base):
    """Filter parameters for audit log queries.

    Attributes:
        actor_user_id: filter by acting user.
        action: filter by audit verb.
        ip: filter by source address.
        start_ts / end_ts: time range.
        page / size: pagination.
    """

    actor_user_id: str | None = None
    action: str | None = None
    ip: str | None = None
    start_ts: str | None = None
    end_ts: str | None = None
    page: int = Field(default=1, ge=1)
    size: int = Field(default=20, ge=1, le=200)


class AuditLogOut(_Base):
    """One audit log entry for display.

    Attributes:
        id: row id.
        actor_user_id: who acted.
        action: what they did.
        target_type / target_id: what was affected.
        ip: source address.
        detail_json: contextual data.
        ts: when it happened.
    """

    id: str
    actor_user_id: str | None = None
    action: str
    target_type: str | None = None
    target_id: str | None = None
    ip: str | None = None
    detail_json: dict[str, Any] | None = None
    ts: str


# ---------------------------------------------------------------------------
# Node management
# ---------------------------------------------------------------------------


class NodeManageIn(_Base):
    """Request body for node management operations.

    Attributes:
        published_status: new publication state.
        visible_scope: new visibility scope.
        visible_batch: batch restriction (when scope is ``batch``).
        publish_at: scheduled publication time.
        parent_id: move to this parent folder (UUID string).
    """

    published_status: str | None = None
    visible_scope: str | None = None
    visible_batch: str | None = None
    publish_at: str | None = None
    parent_id: str | None = None


class NodeManageOut(_Base):
    """Node summary for admin listing.

    Attributes:
        id: node UUID.
        title: display title.
        path: space-relative path.
        kind: entry type.
        published_status: current state.
        visible_scope: current scope.
        updated_at: last modification.
    """

    id: str
    title: str
    path: str
    kind: str
    published_status: str
    visible_scope: str
    updated_at: str | None = None


# ---------------------------------------------------------------------------
# User management
# ---------------------------------------------------------------------------


class UserManageOut(_Base):
    """User summary for admin listing.

    Attributes:
        id: user UUID.
        email: account address.
        role: user or admin.
        status: account lifecycle state.
        license_status: entitlement state (if any).
        license_expire_at: when access expires.
        last_login_at: most recent login.
        login_count: total logins.
    """

    id: str
    email: str
    role: str
    status: str
    license_status: str | None = None
    license_expire_at: str | None = None
    last_login_at: str | None = None
    login_count: int = 0
