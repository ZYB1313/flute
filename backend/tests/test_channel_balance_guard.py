"""Balance watchdog: suspend at <= floor, resume only what IT suspended.

The money-critical invariants, pinned:

1. Balance <= floor disables the channel and records WHY (``balance_low``).
2. Balance above the floor resumes **only** rows carrying that marker -- an
   operator's manual disable must survive any balance recovery, or the machine
   would silently undo a human decision.
3. A failed balance query changes nothing: better to keep a paid channel alive
   one more cycle than to kill a revenue path on a network hiccup.
4. Every suspension and every resume is audited under its own verb.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_channel import ModelChannel
from app.models.enums import AuditAction
from app.models.log import AuditLog
from app.services import channel_balance
from app.services.channel_balance import BalanceInfo, check_channel_balances

_KEY = b"not-a-real-fernet-key-just-for-rows"


async def _paid_channel(session: AsyncSession, *, enabled: bool = True) -> ModelChannel:
    row = ModelChannel(
        id=uuid.uuid4(),
        name=f"paid-{uuid.uuid4().hex[:6]}",
        provider="deepseek",
        model="deepseek-flash",
        base_url="https://api.deepseek.com",
        key_encrypted="ciphertext-placeholder",
        upstream_max_concurrency=5,
        upstream_max_rpm=60,
        upstream_max_tpm=200000,
        weight=30,
        enabled=enabled,
    )
    session.add(row)
    await session.flush()
    return row


def _stub_balance(monkeypatch: pytest.MonkeyPatch, amount: Decimal | None) -> None:
    async def fake(_channel: ModelChannel, _key: bytes, **kw: object) -> BalanceInfo | None:
        if amount is None:
            return None
        return BalanceInfo(currency="CNY", amount=amount, available=True)

    monkeypatch.setattr(channel_balance, "fetch_balance", fake)


@pytest.mark.asyncio
async def test_low_balance_suspends_and_marks(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = await _paid_channel(session)
    _stub_balance(monkeypatch, Decimal("0.50"))

    result = await check_channel_balances(session, _KEY)
    assert result == {"checked": 1, "suspended": 1, "resumed": 0}

    await session.refresh(row)
    assert row.enabled is False
    assert row.auto_disabled_reason == "balance_low"

    audits = (
        (
            await session.execute(
                select(AuditLog).where(AuditLog.action == AuditAction.CHANNEL_BALANCE_GUARD)
            )
        )
        .scalars()
        .all()
    )
    assert len(audits) == 1
    assert audits[0].detail_json["change"] == "suspended"


@pytest.mark.asyncio
async def test_recovery_resumes_only_marked_rows(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    auto = await _paid_channel(session, enabled=False)
    auto.auto_disabled_reason = "balance_low"

    # An operator disabled this one on purpose. Balance recovery must NOT
    # resurrect it -- that is the whole point of the marker.
    manual = await _paid_channel(session, enabled=False)
    manual.auto_disabled_reason = None
    await session.flush()

    _stub_balance(monkeypatch, Decimal("5.00"))
    result = await check_channel_balances(session, _KEY)
    assert result["resumed"] == 1

    await session.refresh(auto)
    await session.refresh(manual)
    assert auto.enabled is True
    assert auto.auto_disabled_reason is None
    assert manual.enabled is False, "人工停用被余额恢复覆盖了"


@pytest.mark.asyncio
async def test_failed_query_changes_nothing(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = await _paid_channel(session)
    _stub_balance(monkeypatch, None)

    result = await check_channel_balances(session, _KEY)
    assert result == {"checked": 1, "suspended": 0, "resumed": 0}
    await session.refresh(row)
    assert row.enabled is True


@pytest.mark.asyncio
async def test_healthy_balance_leaves_enabled_row_alone(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = await _paid_channel(session)
    _stub_balance(monkeypatch, Decimal("9.99"))
    await check_channel_balances(session, _KEY)
    await session.refresh(row)
    assert row.enabled is True
    assert row.auto_disabled_reason is None
