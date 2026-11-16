"""Payment (hupijiao) request and response schemas.

Kept in their own module rather than folded into ``admin.py``: the buyer-facing
shapes here are public API, while ``admin.py`` is explicitly the admin-only
projection. Mixing them would blur the boundary that module's docstring insists
on -- an admin payload carries fields (raw platform responses, masked secrets)
that must never appear on a public endpoint.

Security properties encoded in the types themselves:

* ``CreateOrderIn.email`` is an ``EmailStr``, so a malformed address is rejected
  at the boundary rather than parsed by hand later.
* No schema here carries ``appsecret``. The config admin form reads and writes it
  through the generic ``ConfigBatchIn`` / ``ConfigEntryOut`` pair, which masks it
  via ``SECRET_KEYS``; there is no payment-specific field that could leak it.
* ``PaymentOrderOut`` has a ``code_plaintext`` field that is ALWAYS ``None`` in a
  list/detail response -- the code is disclosed only once, at creation, through
  ``CreateOrderOut``. Its presence with a fixed null value keeps the frontend's
  shape stable without ever carrying a secret.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

__all__ = [
    "CallbackLogOut",
    "CodePoolGenerateIn",
    "CodePoolGenerateOut",
    "CreateOrderIn",
    "CreateOrderOut",
    "OrderStatusOut",
    "PaymentOrderOut",
]


class _Base(BaseModel):
    """Project-wide Pydantic behaviour for payment models.

    ``extra="ignore"`` on inbound payloads: the gateway's callback is a third
    party whose fields have changed before, and rejecting an unknown field would
    turn a harmless platform update into a dropped payment.
    """

    model_config = ConfigDict(populate_by_name=True, from_attributes=True, extra="ignore")


# ---------------------------------------------------------------------------
# buyer-facing: create order, poll status
# ---------------------------------------------------------------------------


class CreateOrderIn(_Base):
    """Start a purchase: the buyer's email plus a code sent to it.

    The verification code is not ceremony. Order creation locks an activation
    code out of a finite pool *before* any money moves, so an endpoint that
    accepted a bare email would let anyone drain the pool with orders addressed
    to emails they do not control -- a denial of service the per-IP rate limit
    cannot stop, since IPs are cheap to rotate. Proving control of the address
    makes each order cost the attacker a real mailbox.

    Attributes:
        email: where the licence will be bound once payment is confirmed.
        code: the numeric verification code sent to that address with
            ``purpose="purchase"``.
    """

    email: EmailStr = Field(max_length=320)
    code: str = Field(min_length=4, max_length=10)


class CreateOrderOut(_Base):
    """A freshly created order and its payment URLs.

    This is the ONLY response that may carry the QR / H5 URLs, and it is returned
    once, to the caller who created the order.

    Attributes:
        out_trade_no: our merchant order number; the frontend polls with it.
        status: always ``pending`` at creation.
        amount: the price charged, as a string to avoid float drift in JSON.
        qrcode_url: the PC scan-to-pay URL. Valid for about five minutes, so the
            frontend must show a countdown and let the buyer refresh.
        mobile_url: the H5 URL for a phone browser.
        expires_at: when the locked code is released if still unpaid, so the
            frontend can stop polling rather than poll a dead order forever.
    """

    out_trade_no: str
    status: str = "pending"
    amount: str
    qrcode_url: str = ""
    mobile_url: str = ""
    expires_at: str | None = None


class OrderStatusOut(_Base):
    """The result of polling an order's status.

    Deliberately thin: it answers "has this been paid yet?" and nothing more, so
    the poll endpoint cannot become an information leak about other orders. The
    buyer identifies the order by the ``out_trade_no`` they were just given.

    ``activation_code`` is populated **only for a paid order**, and only with the
    code locked to THAT order. The owner asked for the paid code to be displayed,
    copyable and auto-filled into the registration form; migration 0017 added a
    Fernet ciphertext column to make that possible (hashes alone cannot be
    reversed). Authorisation rests on the order number being an unguessable
    capability the buyer was just handed -- the same basis on which they may poll
    the status at all. It is never populated for a pending or cancelled order, so
    polling cannot be used to preview codes that have not been bought.

    Attributes:
        out_trade_no: the order polled.
        status: ``pending``, ``paid`` or ``cancelled``.
        activation_code: the buyer's own code once paid; None otherwise, or when
            the code predates the ciphertext column. The frontend then falls back
            to "已开通，请用邮箱登录".
    """

    out_trade_no: str
    status: str
    activation_code: str | None = None


# ---------------------------------------------------------------------------
# gateway callback
# ---------------------------------------------------------------------------


class HupijiaoNotify(_Base):
    """The form fields the gateway POSTs to the notify URL.

    Every field is optional at the type level because the payload is untrusted
    and may be missing or malformed; the handler validates what it needs and
    records the raw body regardless. ``hash`` is captured here so it can be
    excluded from re-signing during verification.

    Attributes:
        trade_order_id: our merchant order number, echoed back.
        total_fee: the amount the gateway says was paid.
        transaction_id: the gateway's transaction number.
        open_order_id: the gateway's internal order id.
        order_title: the product title as recorded by the gateway.
        status: ``OD`` paid, ``CD`` refunded, ``RD`` refunding, ``UD`` refund
            failed.
        plugins: the payment method used.
        attach: the passthrough value we sent at order time.
        appid: the application id the gateway used.
        time: the gateway's timestamp.
        nonce_str: the gateway's nonce.
        hash: the signature over the other fields.
    """

    trade_order_id: str | None = None
    total_fee: str | None = None
    transaction_id: str | None = None
    open_order_id: str | None = None
    order_title: str | None = None
    status: str | None = None
    plugins: str | None = None
    attach: str | None = None
    appid: str | None = None
    time: str | None = None
    nonce_str: str | None = None
    hash: str | None = None


# ---------------------------------------------------------------------------
# admin: order list / detail, pool generation, callback log
# ---------------------------------------------------------------------------


class PaymentOrderOut(_Base):
    """An order as shown in the admin console.

    Attributes:
        id: local order id.
        channel: which gateway placed it.
        out_trade_no: merchant order number.
        status: lifecycle state.
        buyer_email: the address the code was sold to.
        amount: the charged amount, as a string.
        title: product description.
        transaction_id: the gateway's transaction number, once paid.
        open_order_id: the gateway's internal order id.
        platform_status: the gateway's own status token, verbatim.
        code_prefix: first 8 characters of the bound code, enough to match a
            buyer's screenshot without disclosing the whole code.
        code_id: the linked activation code's id.
        paid_at: when payment was confirmed.
        cancelled_at: when an unpaid order was swept.
        created_at: when the order was created.
        code_plaintext: ALWAYS null. The code is shown once at creation and never
            again through a list or detail response; the field exists so the
            frontend has a stable shape and cannot accidentally render a secret.
    """

    id: str
    channel: str = "hupijiao"
    out_trade_no: str
    status: str
    buyer_email: str | None = None
    amount: str | None = None
    title: str | None = None
    transaction_id: str | None = None
    open_order_id: str | None = None
    platform_status: str | None = None
    code_prefix: str | None = None
    code_id: str | None = None
    paid_at: str | None = None
    cancelled_at: str | None = None
    created_at: str | None = None
    code_plaintext: None = None


class CallbackLogOut(_Base):
    """One recorded callback or query attempt, for the order detail view.

    Attributes:
        id: log row id.
        direction: ``notify`` (gateway pushed) or ``query`` (we polled).
        signature_valid: whether the hash matched.
        amount_matched: whether the amount matched, or null if never evaluated.
        result: the verdict recorded for this attempt.
        error_detail: why it was rejected, if it was.
        created_at: receipt time.
    """

    id: int
    direction: str
    signature_valid: bool
    amount_matched: bool | None = None
    result: str
    error_detail: str | None = None
    created_at: str | None = None


class CodePoolGenerateIn(_Base):
    """Generate a batch of activation codes into the pool.

    The last three fields are B2's 限次 / 绑定书 / 有效期起点. They default to
    today's behaviour (single-use, whole-site, immediately valid) so an existing
    caller sending only the original four fields is unaffected -- including the
    payment pool's own stock top-up.

    Attributes:
        count: how many codes to add.
        kind: entitlement tier the codes grant.
        expire_days: redemption window; 0 means the codes never expire.
        label: an operator's batch label, stored under the ``hupijiao:`` prefix.
        seats: how many distinct accounts may redeem each code.
        space_id: the single book each code unlocks; None means whole-site.
        valid_from_days: days from now before the codes become redeemable; 0 means
            immediately. Lets an operator pre-generate next semester's batch and
            hand it out early without it working early.
    """

    count: int = Field(default=10, ge=1, le=10_000)
    kind: Literal["full", "trial", "internal"] = "full"
    expire_days: int = Field(default=0, ge=0, le=3650)
    label: str = Field(default="", max_length=100)
    seats: int = Field(default=1, ge=1, le=1_000)
    space_id: str | None = Field(default=None, max_length=36)
    valid_from_days: int = Field(default=0, ge=0, le=3650)


class CodePoolGenerateOut(_Base):
    """The plaintext codes from a generation run, returned exactly once.

    Attributes:
        count: how many were generated.
        batch: the label they were stored under.
        codes: the plaintext codes. Shown once and never retrievable again --
        only their digests are stored -- so the admin must download or copy them
        now.
    """

    count: int
    batch: str
    codes: list[str] = Field(default_factory=list)
