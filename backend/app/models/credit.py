"""Credits: the platform's single internal currency (v1.4).

Why a currency instead of a page counter
----------------------------------------
v1.3 metered self-built libraries in *pages*. That works for exactly one feature
and breaks the moment a second paid feature appears (a longer Feynman session, a
premium export, a bigger upload) — each would need its own counter, its own
purchase product, and its own refund rule, and the user would face three
unrelated balances.

Credits fix that by separating **what you buy** from **what you spend it on**:

* buying always adds Credits;
* each feature declares a price in Credits (pages cost ``credits_per_page``);
* the exchange rate lives in config, so it can be tuned without a migration.

The page allowance is therefore now a *derived view*, not the source of truth.
``/self-build/quota`` still reports pages, computed from the balance, so nothing
that already reads pages had to change semantics.

Ledger discipline (mirrors C1's append-only rule)
------------------------------------------------
:class:`CreditTransaction` is **append-only**. The balance on
:class:`CreditAccount` is a cache that must always equal the sum of the ledger;
a reconciliation test asserts that. Spending writes a negative row, granting a
positive one, and neither is ever updated or deleted. That is what makes
"why did my balance drop?" answerable, and what makes a double-charge detectable.

Idempotency
-----------
``ref_key`` is unique per account. A payment callback that arrives twice, or a
retry that re-charges the same parse part, hits the unique constraint instead of
moving money twice. This is the same trick the payment orders use with
``out_trade_no``, applied to the currency itself.
"""

from __future__ import annotations

import uuid
from typing import Final

from sqlalchemy import (
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPkMixin
from app.db.types import Guid, JsonDict

#: Default exchange rate: 1 parsed page = 10 Credits.
#:
#: Ten rather than one so future features can be priced *below* a page without
#: fractions (a chat turn at 2 Credits, an export at 5). Integer-only arithmetic
#: everywhere means no rounding disputes with a paying user.
DEFAULT_CREDITS_PER_PAGE: Final[int] = 10

#: Signup grant, expressed in Credits. 15000 = the 1500 pages promised in v1.3.
DEFAULT_SIGNUP_CREDITS: Final[int] = 15000

#: Referral bonuses (v1.5), in Credits. 2000 = 200 pages at the default rate.
#: The invitee gets theirs at registration; the inviter only after the invitee's
#: FIRST successful parse, so empty signups earn nothing.
DEFAULT_INVITE_INVITEE_CREDITS: Final[int] = 2000
DEFAULT_INVITE_INVITER_CREDITS: Final[int] = 2000
#: Cumulative ceiling on what one inviter can earn from referrals, so a single
#: account cannot farm unlimited compute.
DEFAULT_INVITE_INVITER_CAP_CREDITS: Final[int] = 20000


class CreditAccount(UUIDPkMixin, TimestampMixin, Base):
    """One user's Credit balance.

    Attributes:
        user_id: owner, unique — one wallet per account.
        balance: cached sum of the ledger. Never negative (a spend that would
            overdraw is refused before it is written).
        granted_total: lifetime Credits ever granted (signup + purchases + promos).
            Kept separately so "how much have I bought" is answerable without
            scanning the ledger.
        spent_total: lifetime Credits ever spent.
        month_spent: Credits spent in ``month_key``; the anti-congestion ceiling
            is expressed in Credits too, so it covers every future feature.
        month_key: first day of the month ``month_spent`` belongs to. Rolled over
            on write by whichever request notices it is stale — no cron needed.
    """

    __tablename__ = "credit_accounts"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_credit_accounts_user_id"),
        {"comment": "用户 Credits 余额（平台通用货币）"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    balance: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    granted_total: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    spent_total: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    month_spent: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    month_key: Mapped[str] = mapped_column(String(7), nullable=False, default="")


class CreditTransaction(UUIDPkMixin, TimestampMixin, Base):
    """One immutable movement of Credits.

    Attributes:
        user_id: owner (C3 double key with account).
        delta: signed amount. Positive grants, negative spends.
        balance_after: balance right after this row, for an auditable trail.
        reason: machine code — ``signup_grant`` / ``purchase`` / ``parse_spend``
            / ``admin_grant`` / ``migration_seed`` / ``refund``.
        ref_key: idempotency key, unique per user. Two deliveries of the same
            payment, or a retried charge for the same parse part, collide here
            instead of moving money twice.
        detail: human-readable context (job id, product id, page count).
    """

    __tablename__ = "credit_transactions"
    __table_args__ = (
        UniqueConstraint("user_id", "ref_key", name="uq_credit_tx_user_ref"),
        Index("ix_credit_tx_user_created", "user_id", "created_at"),
        {"comment": "Credits 流水（只追加，不修改不删除）"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    delta: Mapped[int] = mapped_column(Integer, nullable=False)
    balance_after: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(String(40), nullable=False)
    ref_key: Mapped[str] = mapped_column(String(120), nullable=False)
    detail: Mapped[dict] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )


__all__ = [
    "DEFAULT_CREDITS_PER_PAGE",
    "DEFAULT_SIGNUP_CREDITS",
    "CreditAccount",
    "CreditTransaction",
]
