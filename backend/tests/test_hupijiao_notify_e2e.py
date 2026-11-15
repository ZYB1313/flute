"""End-to-end verification of the hupijiao payment callback.

The signing maths already had 20 unit tests, but nothing exercised the actual
HTTP endpoint: a forged signature, a tampered amount, a duplicate delivery, an
unknown order. Those are exactly the cases that decide whether real money can
be stolen or double-spent, so they are pinned here against the real app, the
real migrated database and the real verification code -- only the outbound
gateway call is faked (there is no sandbox to talk to).

Every callback, accepted or rejected, must answer the literal string
``success``: the platform retries anything else six times, so a rejection that
returned an error status would amplify a forged notification into a retry
storm. The rejection is recorded in ``payment_callbacks`` and the audit trail,
not in the HTTP status.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

import app.models  # noqa: F401 - register every mapper
from app.api.v1 import payments as payments_api
from app.core.deps import get_db
from app.core.errors import register_exception_handlers
from app.core.security import hash_verification_code
from app.models.activation import License
from app.models.enums import CallbackResult, CodeKind, PaymentOrderStatus
from app.models.payment import PaymentCallback, PaymentOrder
from app.models.session import VerificationCode
from app.models.user import User
from app.services import config_service, payment_service
from app.services.code_pool_service import generate_pool
from app.services.hupijiao_service import build_sign
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking

_PREFIX = "hpj_notify_e2e"
_SECRET = "e2e-test-secret"
_APPID = "e2e-appid"
_PRICE = "9.90"
_NOTIFY = "/api/v1/payments/hupijiao/notify"


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    admin, name, url = build_migrated_url(_PREFIX)
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def engine(migrated_url: str) -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(migrated_url, poolclass=NullPool)
    yield eng
    await eng.dispose()


@pytest.fixture
async def db(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        yield session
        # Wipe in FK-safe order so cases stay independent.
        for model in (
            PaymentCallback,
            License,
            PaymentOrder,
            VerificationCode,
            User,
        ):
            await session.execute(delete(model))
        from app.models.activation import ActivationCode
        from app.models.site_config import SiteConfig

        await session.execute(delete(ActivationCode))
        await session.execute(delete(SiteConfig))
        await session.commit()


def _client(db: AsyncSession) -> AsyncClient:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(payments_api.router, prefix="/api/v1")

    async def _db() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[get_db] = _db
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _configure(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """Turn the gateway on with test credentials, DB-first like production."""
    await config_service.set_config(db, "hupijiao_enabled", True)
    await config_service.set_config(db, "hupijiao_appid", _APPID)
    await config_service.set_config(db, "hupijiao_appsecret", _SECRET)
    await config_service.set_config(db, "hupijiao_notify_url", "https://example.com/notify")
    await config_service.set_config(db, "hupijiao_price", _PRICE)
    await db.flush()
    # The endpoint throttles order creation per IP; neutralise it so several
    # orders in one test do not trip the limiter.
    async def _no_rate(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(payments_api, "check_rate", _no_rate)


async def _pool(db: AsyncSession, count: int = 3) -> None:
    await generate_pool(db, count=count, kind=CodeKind.FULL, expire_days=365)
    await db.flush()


async def _buyer_code(db: AsyncSession, email: str, code: str = "123456") -> None:
    db.add(
        VerificationCode(
            email=email,
            code_hash=hash_verification_code(email, code),
            purpose="purchase",
            expire_at=datetime.now(UTC) + timedelta(minutes=5),
            created_at=datetime.now(UTC),
        )
    )
    await db.flush()


def _fake_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the outbound client; the callback path never calls it."""
    class _Fake:
        async def create_order(self, **kw: Any) -> SimpleNamespace:
            return SimpleNamespace(
                order_id=f"HPJ{uuid.uuid4().hex[:12]}",
                qrcode_url="https://pay.example/qr",
                mobile_url="https://pay.example/h5",
            )

        async def query_order(self, **kw: Any) -> SimpleNamespace:
            return SimpleNamespace(status="OD", order_id="HPJQUERY")

    monkeypatch.setattr(payment_service, "_client", lambda cfg: _Fake())


async def _create_order(client: AsyncClient, email: str) -> str:
    resp = await client.post(
        "/api/v1/payments/orders", json={"email": email, "code": "123456"}
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["out_trade_no"]


def _notify_params(out_trade_no: str, *, fee: str = _PRICE, status: str = "OD") -> dict[str, str]:
    params = {
        "trade_order_id": out_trade_no,
        "total_fee": fee,
        "transaction_id": f"TX{uuid.uuid4().hex[:10]}",
        "open_order_id": f"HPJ{uuid.uuid4().hex[:10]}",
        "order_title": "Flute 知识库会员",
        "status": status,
        "appid": _APPID,
        "time": str(int(time.time())),
        "nonce_str": uuid.uuid4().hex,
    }
    params["hash"] = build_sign(params, _SECRET)
    return params


async def _last_result(db: AsyncSession) -> str:
    row = (
        await db.execute(
            select(PaymentCallback).order_by(PaymentCallback.id.desc()).limit(1)
        )
    ).scalar_one()
    return row.result.value


@pytest.mark.asyncio
async def test_valid_callback_settles_order_and_binds_licence(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _configure(db, monkeypatch)
    await _pool(db)
    email = "buyer-ok@example.com"
    await _buyer_code(db, email)
    _fake_gateway(monkeypatch)

    async with _client(db) as client:
        order_no = await _create_order(client, email)
        resp = await client.post(_NOTIFY, data=_notify_params(order_no))
        assert resp.status_code == 200
        assert resp.text == "success"

    order = (
        await db.execute(select(PaymentOrder).where(PaymentOrder.out_trade_no == order_no))
    ).scalar_one()
    assert order.status == PaymentOrderStatus.PAID
    assert await _last_result(db) == CallbackResult.ACCEPTED.value

    user = (await db.execute(select(User).where(User.email == email))).scalar_one()
    lic = (await db.execute(select(License).where(License.user_id == user.id))).scalar_one()
    assert lic.expire_at > datetime.now(UTC)


@pytest.mark.asyncio
async def test_forged_signature_is_rejected_and_issues_nothing(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _configure(db, monkeypatch)
    await _pool(db)
    email = "buyer-forge@example.com"
    await _buyer_code(db, email)
    _fake_gateway(monkeypatch)

    async with _client(db) as client:
        order_no = await _create_order(client, email)
        params = _notify_params(order_no)
        params["hash"] = "0" * 32  # attacker does not know the secret
        resp = await client.post(_NOTIFY, data=params)
        assert resp.status_code == 200
        assert resp.text == "success"  # still ack, but nothing fulfilled

    order = (
        await db.execute(select(PaymentOrder).where(PaymentOrder.out_trade_no == order_no))
    ).scalar_one()
    assert order.status == PaymentOrderStatus.PENDING
    assert await _last_result(db) == CallbackResult.REJECTED_SIGNATURE.value
    assert (await db.execute(select(func.count()).select_from(License))).scalar() == 0


@pytest.mark.asyncio
async def test_tampered_amount_is_rejected(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _configure(db, monkeypatch)
    await _pool(db)
    email = "buyer-amt@example.com"
    await _buyer_code(db, email)
    _fake_gateway(monkeypatch)

    async with _client(db) as client:
        order_no = await _create_order(client, email)
        # Valid signature over a WRONG amount: signature alone is not enough.
        resp = await client.post(_NOTIFY, data=_notify_params(order_no, fee="0.01"))
        assert resp.text == "success"

    order = (
        await db.execute(select(PaymentOrder).where(PaymentOrder.out_trade_no == order_no))
    ).scalar_one()
    assert order.status == PaymentOrderStatus.PENDING
    assert await _last_result(db) == CallbackResult.REJECTED_AMOUNT.value


@pytest.mark.asyncio
async def test_duplicate_delivery_is_idempotent(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _configure(db, monkeypatch)
    await _pool(db)
    email = "buyer-dup@example.com"
    await _buyer_code(db, email)
    _fake_gateway(monkeypatch)

    async with _client(db) as client:
        order_no = await _create_order(client, email)
        params = _notify_params(order_no)
        first = await client.post(_NOTIFY, data=params)
        second = await client.post(_NOTIFY, data=params)
        assert first.text == second.text == "success"

    assert await _last_result(db) == CallbackResult.DUPLICATE.value
    assert (await db.execute(select(func.count()).select_from(License))).scalar() == 1
    paid = (
        await db.execute(
            select(func.count())
            .select_from(PaymentOrder)
            .where(PaymentOrder.status == PaymentOrderStatus.PAID)
        )
    ).scalar()
    assert paid == 1


@pytest.mark.asyncio
async def test_unknown_order_is_recorded_not_crashed(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _configure(db, monkeypatch)
    async with _client(db) as client:
        resp = await client.post(_NOTIFY, data=_notify_params("NO-SUCH-ORDER"))
        assert resp.status_code == 200
        assert resp.text == "success"
    assert await _last_result(db) == CallbackResult.NOT_FOUND.value


@pytest.mark.asyncio
async def test_non_paid_status_does_not_issue(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _configure(db, monkeypatch)
    await _pool(db)
    email = "buyer-wp@example.com"
    await _buyer_code(db, email)
    _fake_gateway(monkeypatch)

    async with _client(db) as client:
        order_no = await _create_order(client, email)
        resp = await client.post(_NOTIFY, data=_notify_params(order_no, status="WP"))
        assert resp.text == "success"

    order = (
        await db.execute(select(PaymentOrder).where(PaymentOrder.out_trade_no == order_no))
    ).scalar_one()
    assert order.status == PaymentOrderStatus.PENDING
    assert await _last_result(db) == CallbackResult.REJECTED_STATUS.value
