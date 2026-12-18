"""Admin console and afdian sales-channel schemas.

Split from the public schemas because the two audiences must never share a
projection by accident: an admin payload carries fields (a buyer's email, an
order's raw platform payload, masked secrets) that would be a leak on a public
endpoint. Distinct classes make "this shape is admin-only" a property of the
type, not a convention the reader has to remember.

Dates are ISO-8601 strings and ids are strings, matching the rest of the API:
UUIDs cross the JSON boundary as text and the frontend never guesses a wire
format.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

__all__ = [
    "AfdianManualOrderIn",
    "AfdianOrderOut",
    "AfdianQueryIn",
    "AfdianWebhookPayload",
    "BindEmailIn",
    "BuyerCodeOut",
    "BuyerCodesIn",
    "ConfigBatchIn",
    "ConfigEntryOut",
    "NoticeBoardOut",
    "PublicSiteConfigOut",
]


class _Base(BaseModel):
    """Project-wide Pydantic behaviour for admin models.

    ``extra="ignore"`` on inbound payloads rather than ``forbid``: the afdian
    webhook is a third party whose fields have changed before, and rejecting an
    unknown field would turn a harmless platform update into a lost order.
    """

    model_config = ConfigDict(populate_by_name=True, from_attributes=True, extra="ignore")


# ---------------------------------------------------------------------------
# public site configuration (login / register page)
# ---------------------------------------------------------------------------


class NoticeBoardOut(_Base):
    """The admin-editable notice shown on the login and register pages.

    Attributes:
        enabled: whether to render the board at all. An unconfigured site sends
            ``false`` so the page shows no empty frame.
        title: short heading.
        body: free text. Rendered as escaped text by the frontend, never as
            HTML -- the board is admin-authored but still untrusted at the
            point of display.
        link_url: optional http(s) target. Already sanitised server-side: a
            non-http(s) scheme arrives as an empty string.
        link_text: label for the link.
    """

    enabled: bool = False
    title: str = ""
    body: str = ""
    link_url: str = ""
    link_text: str = ""


class PublicSiteConfigOut(_Base):
    """The unauthenticated site payload backing the login/register pages.

    Contains only :data:`app.services.config_service.PUBLIC_KEYS`. Every SMTP
    field, the afdian token and webhook secret, and the AI key are excluded by
    construction -- there is no field here that could carry them.

    Attributes:
        site_name: display name.
        site_logo_url: optional logo.
        registration_enabled: whether the register tab is usable (A7).
        notice_board: the login-page notice board.
        afdian_enabled: whether the afdian sales channel is switched on.
        afdian_home_url: the operator's afdian page, for that affordance.
        afdian_entry_visible: whether the afdian *frontend entry points* are
            shown. Distinct from ``afdian_enabled``: the channel can be on (its
            webhook still serving historical orders) while its buyer-facing
            buttons are hidden because the own-QR channel is now live.
        manual_pay_enabled: whether the own-QR purchase flow is switched on, so
            the login page can show its buy button.
        manual_pay_entry_visible: whether the own-QR frontend entry points are
            shown, independent of the channel switch.
    """

    site_name: str = "Flute"
    site_logo_url: str = ""
    registration_enabled: bool = True
    notice_board: NoticeBoardOut = Field(default_factory=NoticeBoardOut)
    afdian_enabled: bool = False
    afdian_home_url: str = ""
    afdian_entry_visible: bool = False
    manual_pay_enabled: bool = False
    manual_pay_entry_visible: bool = False


# ---------------------------------------------------------------------------
# buyer self-service code retrieval
# ---------------------------------------------------------------------------


class BuyerCodesIn(_Base):
    """Request a buyer's codes by the email they paid with.

    Attributes:
        email: the address used on the afdian order. This is the only
            credential the buyer has, which is why the endpoint is rate-limited
            per IP -- it must not be an enumeration oracle for other buyers'
            codes.
    """

    email: EmailStr = Field(max_length=320)


class BuyerCodeOut(_Base):
    """One live activation code belonging to the buyer.

    Attributes:
        out_trade_no: the afdian order the code came from, so a buyer with
            several orders can tell them apart.
        code: the activation code in cleartext. This is the ONE endpoint that
            discloses a code, and it discloses only the caller's own.
        status: order lifecycle state, always ``issued`` here.
        created_at: when the code was minted.
    """

    out_trade_no: str
    code: str
    status: str = "issued"
    created_at: str | None = None


# ---------------------------------------------------------------------------
# afdian webhook + admin sales operations
# ---------------------------------------------------------------------------


class AfdianWebhookPayload(_Base):
    """The body afdian POSTs to the webhook URL.

    Mirrors the platform's documented envelope. ``data`` is left loosely typed
    on purpose: the guide shows ``{"type": "order", "order": {...}}`` but has
    added fields before, and a strict model here would reject a valid delivery.

    Attributes:
        ec: platform status code; 200 means the notification is well-formed.
        em: platform message.
        data: the payload, containing the order object.
    """

    ec: int = 200
    em: str = "ok"
    data: dict[str, Any] = Field(default_factory=dict)


class BindEmailIn(_Base):
    """Bind an email to a parked order and mint its code.

    Attributes:
        email: the buyer's address, entered by an admin after reading the
            order's raw payload.
        code_length: optional override for the code's random length.
        code_kind: optional entitlement tier override.
        code_expire_days: optional redemption-window override.
    """

    email: EmailStr = Field(max_length=320)
    code_length: int | None = Field(default=None, ge=8, le=32)
    code_kind: Literal["full", "trial", "internal"] | None = None
    code_expire_days: int | None = Field(default=None, ge=0, le=3650)


class AfdianQueryIn(_Base):
    """Trigger a manual pull of recent orders from the platform.

    Attributes:
        page: which page of orders to pull. The platform returns 50 per page,
            newest first.
        out_trade_no: pull one specific order instead of a page, for resolving
            a single buyer's complaint.
    """

    page: int = Field(default=1, ge=1, le=1000)
    out_trade_no: str | None = Field(default=None, max_length=64)


class AfdianManualOrderIn(_Base):
    """Record an order that arrived outside the platform.

    For a payment made by bank transfer or in person: the operator enters the
    details and gets a code, using the same minting path as a real order so the
    audit trail and the buyer's retrieval experience are identical.

    Attributes:
        out_trade_no: a locally-meaningful reference, e.g. ``MANUAL-2026-001``.
        email: the buyer's address; required, because a manual order exists to
            hand someone a code.
        total_amount: what was received, for the books.
        code_length: optional override for the code's random length.
        code_kind: optional entitlement tier override.
        code_expire_days: optional redemption-window override.
        note: free-text context.
    """

    out_trade_no: str = Field(min_length=1, max_length=64)
    email: EmailStr = Field(max_length=320)
    total_amount: str | None = Field(default=None, max_length=32)
    code_length: int | None = Field(default=None, ge=8, le=32)
    code_kind: Literal["full", "trial", "internal"] | None = None
    code_expire_days: int | None = Field(default=None, ge=0, le=3650)
    note: str | None = Field(default=None, max_length=500)


class AfdianOrderOut(_Base):
    """An order as shown in the admin console.

    Attributes:
        id: local order id.
        out_trade_no: platform order number.
        status: lifecycle state.
        buyer_email: bound address, or null when parked.
        remark: the buyer's order note, verbatim -- what an admin reads when
            extraction failed.
        total_amount: amount paid, as a string to avoid float drift.
        show_amount: pre-discount display amount.
        plan_id: purchased plan.
        platform_user_id: the buyer's afdian id.
        paid_at: when the platform reported payment.
        created_at: when this site first saw the order.
        code_plaintext: ALWAYS null. The code is not stored in cleartext and is
            shown once, at mint time. The field exists so the frontend has a
            stable shape and never accidentally renders a secret.
        code_prefix: first 8 characters, enough to match a buyer's screenshot.
        code_id: the linked activation code's id.
    """

    id: str
    out_trade_no: str
    status: str
    buyer_email: str | None = None
    remark: str | None = None
    total_amount: str | None = None
    show_amount: str | None = None
    plan_id: str | None = None
    platform_user_id: str | None = None
    paid_at: str | None = None
    created_at: str | None = None
    code_plaintext: None = None
    code_prefix: str | None = None
    code_id: str | None = None


# ---------------------------------------------------------------------------
# admin configuration
# ---------------------------------------------------------------------------


class ConfigEntryOut(_Base):
    """One stored config row for the admin form.

    Attributes:
        key: config key.
        value: the value, or ``***set***`` for a secret.
        is_secret: whether the value is masked, so the form can disable the
            field's "reveal" affordance and warn on overwrite.
        updated_at: last modification time, shown so a stale hot-reload is
            visible to the operator.
    """

    key: str
    value: Any = None
    is_secret: bool = False
    updated_at: str | None = None


class ConfigBatchIn(_Base):
    """Write several config values at once.

    Attributes:
        values: key to value. Every key must be whitelisted; the first offender
            rejects the whole batch, so a form cannot half-apply and leave the
            operator believing an unrelated setting saved.
    """

    values: dict[str, Any]
