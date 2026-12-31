"""V3.5.0 手写识别计费：成功才扣、试用 3 次同价、余额不足不调用外部服务."""

from __future__ import annotations

import base64
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import ServiceUnavailable
from app.services import access_service, credit_service
from app.services.solve import ink_billing
from app.services.solve.ink import InkResult
from tests.test_solve_core_v2 import (  # noqa: F401 - fixtures used by name
    _app,
    _bind_factory,
    _client,
    _RecordingGateway,
    db,
    migrated_url,
    session_factory,
)
from tests.test_solve_ink_v350 import _png
from tests.test_solve_v221 import _auth_context, _grant_licence, _make_user


@pytest.fixture(autouse=True)
async def _legacy_billing(session_factory: async_sessionmaker[AsyncSession]) -> None:
    """v4.6.0：本文件钉的是手动定价下的旧扣费路径（见 tests/_legacy_billing.py）."""
    from tests._legacy_billing import use_legacy_billing

    await use_legacy_billing(session_factory)


_BODY = {"image": base64.b64encode(_png()).decode()}


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from app.api.v1 import solve as solve_api

    state: dict[str, Any] = {"calls": 0, "latex": "x", "error": None}

    async def fake(*_: Any) -> InkResult:
        state["calls"] += 1
        if state["error"]:
            raise state["error"]
        return InkResult(latex=state["latex"], confidence=0.9, doubtful=False)

    async def yes(*_: Any) -> bool:
        return True

    async def no_rate(*_: Any, **__: Any) -> None:
        return None

    monkeypatch.setattr(solve_api, "recognize_ink", fake)
    monkeypatch.setattr(solve_api, "check_rate", no_rate)
    monkeypatch.setattr(access_service, "bump_daily_count", yes)
    monkeypatch.setattr(ink_billing, "_enabled", yes)
    return state


async def _balance(factory: Any, user: Any) -> int:
    async with factory() as session:
        return (await credit_service.credit_view(session, user_id=user.id)).balance


async def test_only_successful_recognition_is_charged(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession], service: Any  # noqa: F811
) -> None:
    user = await _make_user(db, email="ink-a@example.com")
    await _grant_licence(db, user)
    await credit_service.get_or_create_account(db, user_id=user.id)
    await db.commit()
    before = await _balance(session_factory, user)
    async with _client(_app(_RecordingGateway(), session_factory, _auth_context(user))) as client:
        good = (await client.post("/api/v1/solve/ink", json=_BODY)).json()["data"]
        service["latex"] = ""
        blank = (await client.post("/api/v1/solve/ink", json=_BODY)).json()["data"]
        service["error"] = ServiceUnavailable("down")
        failed = await client.post("/api/v1/solve/ink", json=_BODY)
    assert good["charged"] == ink_billing.DEFAULT_INK_PRICE
    assert good["quote"]["trial_left"] is None
    assert blank["charged"] == 0
    assert failed.status_code == 503
    assert await _balance(session_factory, user) == before - ink_billing.DEFAULT_INK_PRICE


async def test_trial_pays_and_stops_after_three(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
    service: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = await _make_user(db, email="ink-b@example.com")
    await credit_service.get_or_create_account(db, user_id=user.id)
    await db.commit()

    class _Trial:
        state = access_service.STATE_TRIAL

    async def trial(*_: Any, **__: Any) -> _Trial:
        return _Trial()

    monkeypatch.setattr(access_service, "get_access", trial)
    before = await _balance(session_factory, user)
    async with _client(_app(_RecordingGateway(), session_factory, _auth_context(user))) as client:
        left = [
            (await client.post("/api/v1/solve/ink", json=_BODY)).json()["data"]["quote"]["trial_left"]
            for _ in range(3)
        ]
        fourth = await client.post("/api/v1/solve/ink", json=_BODY)
    assert left == [2, 1, 0]
    assert fourth.status_code == 403
    assert fourth.json()["code"] == 40313
    assert service["calls"] == 3, "超限后不得再调用付费识别"
    assert await _balance(session_factory, user) == before - 3 * ink_billing.DEFAULT_INK_PRICE


async def test_empty_wallet_never_reaches_the_provider(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession], service: Any  # noqa: F811
) -> None:
    user = await _make_user(db, email="ink-c@example.com")
    await _grant_licence(db, user)
    account = await credit_service.get_or_create_account(db, user_id=user.id)
    account.balance = 10
    await db.commit()
    async with _client(_app(_RecordingGateway(), session_factory, _auth_context(user))) as client:
        resp = await client.post("/api/v1/solve/ink", json=_BODY)
    assert resp.status_code == 400 and "Credits 不足" in resp.json()["msg"]
    assert service["calls"] == 0


async def test_status_tells_missing_credentials_from_a_closed_switch(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from types import SimpleNamespace

    from app.services import config_service

    def keys(app_id: str, secret: str) -> None:
        fake = SimpleNamespace(simpletex_app_id=app_id, simpletex_app_secret=secret)
        monkeypatch.setattr(ink_billing, "get_settings", lambda: fake)

    keys("", "")
    assert await ink_billing.ink_status(db) == {"switched_on": True, "has_credentials": False}
    keys("id", "secret")
    assert await ink_billing.ink_status(db) == {"switched_on": True, "has_credentials": True}
    await config_service.set_many(db, {"solve_ink_enabled": False})
    assert (await ink_billing.ink_status(db))["switched_on"] is False
    await db.rollback()


async def test_console_credentials_are_encrypted_masked_and_preferred(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from types import SimpleNamespace

    from app.services import config_service

    env = SimpleNamespace(simpletex_app_id="env-id", simpletex_app_secret="env-secret")
    monkeypatch.setattr(ink_billing, "get_settings", lambda: env)
    assert await ink_billing.ink_credentials(db) == ("env-id", "env-secret")
    # 只填一半不生效：绝不把后台的 ID 和 .env 的 Secret 混着用。
    await config_service.set_many(db, {"simpletex_app_id": " web-id "})
    assert await ink_billing.ink_credentials(db) == ("env-id", "env-secret")
    await config_service.set_many(db, {"simpletex_app_secret": "web-secret"})
    assert await ink_billing.ink_credentials(db) == ("web-id", "web-secret")
    # 库里是密文；后台列表是掩码；原样提交掩码不覆盖。
    assert "web-secret" not in str(await config_service.get_secret(db, "simpletex_app_secret"))
    rows = {r["key"]: r for r in await config_service.list_admin(db)}
    assert rows["simpletex_app_secret"]["value"] == config_service.MASK
    await config_service.set_many(db, {"simpletex_app_secret": config_service.MASK})
    assert await ink_billing.ink_credentials(db) == ("web-id", "web-secret")
    await db.rollback()
