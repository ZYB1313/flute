"""v4.1.1：后台把用户提升为管理员 / 取消管理员。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password, verify_password
from app.db.session import get_db
from app.main import create_app
from app.models.enums import UserRole, UserStatus
from app.models.log import AuditLog
from app.models.session import LoginSession
from app.models.user import User
from app.services.auth import create_session_pair, get_user_by_email

_OPERATOR_PASSWORD = "correct horse battery"
_NEW_PASSWORD = "violet-Tango-7391"


@pytest.fixture
async def client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db] = _override_db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def _user(session: AsyncSession, email: str, role: UserRole, **extra: Any) -> User:
    status = extra.pop("status", UserStatus.ACTIVE)
    session.add(User(email=email, role=role, status=status, **extra))
    await session.flush()
    user = await get_user_by_email(session, email)
    assert user is not None
    return user


async def _operator(session: AsyncSession) -> tuple[User, dict[str, str]]:
    admin = await _user(
        session, "boss@example.com", UserRole.ADMIN, password_hash=hash_password(_OPERATOR_PASSWORD)
    )
    pair = await create_session_pair(
        session, user=admin, audience="kb-site-admin", request_ip="203.0.113.5"
    )
    return admin, {"Authorization": f"Bearer {pair.access_token}"}


def _url(user_id: uuid.UUID) -> str:
    return f"/api/v1/admin/users/{user_id}/role"


async def _ops(session: AsyncSession) -> list[str]:
    rows = await session.execute(select(AuditLog).where(AuditLog.target_type == "user_role"))
    return [str((row.detail_json or {}).get("op")) for row in rows.scalars()]


async def test_promote_sets_role_and_password_and_is_audited(
    client: AsyncClient, session: AsyncSession
) -> None:
    _, headers = await _operator(session)
    reader = await _user(session, "reader@example.com", UserRole.USER)
    res = await client.patch(
        _url(reader.id),
        headers=headers,
        json={"role": "admin", "new_password": _NEW_PASSWORD, "password": _OPERATOR_PASSWORD},
    )
    assert res.status_code == 200, res.text
    await session.refresh(reader)
    assert reader.role == UserRole.ADMIN
    assert verify_password(_NEW_PASSWORD, reader.password_hash or "")
    assert await _ops(session) == ["promote_admin"]

    # 新管理员真的能用这个密码登录后台。
    login = await client.post(
        "/api/v1/auth/admin/login",
        json={"email": "reader@example.com", "password": _NEW_PASSWORD},
    )
    assert login.status_code == 200, login.text


@pytest.mark.parametrize(
    ("patch", "hint"),
    [({"password": "wrong"}, "登录密码不正确"), ({"new_password": "short"}, "初始密码不符合要求")],
)
async def test_promote_refused_leaves_the_reader_unchanged(
    client: AsyncClient, session: AsyncSession, patch: dict[str, str], hint: str
) -> None:
    _, headers = await _operator(session)
    reader = await _user(session, "reader@example.com", UserRole.USER)
    body = {"role": "admin", "new_password": _NEW_PASSWORD, "password": _OPERATOR_PASSWORD}
    res = await client.patch(_url(reader.id), headers=headers, json=body | patch)
    assert res.status_code == 400
    assert hint in res.text
    await session.refresh(reader)
    assert reader.role == UserRole.USER
    assert reader.password_hash is None


async def test_disabled_account_cannot_be_promoted(
    client: AsyncClient, session: AsyncSession
) -> None:
    _, headers = await _operator(session)
    reader = await _user(session, "off@example.com", UserRole.USER, status=UserStatus.DISABLED)
    res = await client.patch(
        _url(reader.id),
        headers=headers,
        json={"role": "admin", "new_password": _NEW_PASSWORD, "password": _OPERATOR_PASSWORD},
    )
    assert res.status_code == 400
    await session.refresh(reader)
    assert reader.role == UserRole.USER


async def test_demote_revokes_sessions_and_self_demotion_is_refused(
    client: AsyncClient, session: AsyncSession
) -> None:
    admin, headers = await _operator(session)
    other = await _user(
        session, "second@example.com", UserRole.ADMIN, password_hash=hash_password(_NEW_PASSWORD)
    )
    await create_session_pair(session, user=other, audience="kb-site-admin", request_ip=None)
    body = {"role": "user", "password": _OPERATOR_PASSWORD}

    mine = await client.patch(_url(admin.id), headers=headers, json=body)
    assert mine.status_code == 400

    res = await client.patch(_url(other.id), headers=headers, json=body)
    assert res.status_code == 200, res.text
    await session.refresh(other)
    assert other.role == UserRole.USER
    assert other.password_hash is None
    live = await session.execute(
        select(LoginSession).where(
            LoginSession.user_id == other.id, LoginSession.revoked_at.is_(None)
        )
    )
    assert live.scalars().all() == []


async def test_reader_token_cannot_change_roles(
    client: AsyncClient, session: AsyncSession
) -> None:
    reader = await _user(session, "reader@example.com", UserRole.USER)
    pair = await create_session_pair(
        session, user=reader, audience="kb-site-user", request_ip=None
    )
    res = await client.patch(
        _url(reader.id),
        headers={"Authorization": f"Bearer {pair.access_token}"},
        json={"role": "admin", "new_password": _NEW_PASSWORD},
    )
    assert res.status_code in (401, 403)
    await session.refresh(reader)
    assert reader.role == UserRole.USER


async def test_email_search_treats_underscore_literally(
    client: AsyncClient, session: AsyncSession
) -> None:
    _, headers = await _operator(session)
    await _user(session, "a_b@example.com", UserRole.USER)
    await _user(session, "axb@example.com", UserRole.USER)
    data = (await client.get("/api/v1/admin/users?q=A_B", headers=headers)).json()["data"]
    assert [row["email"] for row in data["items"]] == ["a_b@example.com"]
    assert data["confirm_with"] == "password"
