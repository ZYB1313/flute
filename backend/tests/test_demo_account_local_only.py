"""演示账号只允许在本地使用，线上必须失效。

为什么需要这个文件
----------------
站主要求 ``demo@example.com`` 这个演示账号**只在本地可用**。它是一个任何人都
知道地址的账号，线上若还能登录，等于给付费站点开了一扇公开的门 —— 内容付费
形同虚设。

这类「按环境放行」的开关最容易写反，而且写反之后**本地一切正常**，只有上线
才暴露。所以两个方向都要断言：

1. 生产环境下，演示账号登录被拒绝。
2. 开发环境下，演示账号照常登录 —— 否则本地演示功能被误伤，站长自己没法验收。
3. 拒绝必须发生在**发码之前**。若只在登录那一步拦，攻击者仍能用这个地址反复
   触发发信，把站长的邮件额度烧光。
4. 普通账号在生产环境不受影响，否则就是把整站登录关掉了。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.main import create_app
from app.models.enums import UserRole, UserStatus
from app.models.user import User
from app.services.auth import get_user_by_email

_PREFIX = "/api/v1"
_DEMO_EMAIL = "demo@example.com"


@pytest.fixture
async def client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """绑定测试事务的 ASGI 客户端。

    Args:
        session: 测试会话。

    Yields:
        AsyncClient: 指向新建应用实例。
    """
    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db] = _override_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _settings_for(env: str) -> Settings:
    """构造指定运行环境的配置，其余沿用当前值。

    Args:
        env: development / staging / production。

    Returns:
        Settings: 覆盖 app_env 后的配置对象。
    """
    base = get_settings()
    return base.model_copy(update={"app_env": env})


async def _make_user(session: AsyncSession, email: str) -> None:
    """建一个正常状态的读者账号。

    Args:
        session: 测试会话。
        email: 邮箱地址。
    """
    session.add(User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE))
    await session.flush()
    assert await get_user_by_email(session, email) is not None


async def test_demo_login_rejected_in_production(
    client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """生产环境下演示账号不能登录。

    会因为这个改动而失败的实现：完全不区分环境，或把判断写成「非生产才拒绝」。
    """
    await _make_user(session, _DEMO_EMAIL)
    cfg = _settings_for("production")
    monkeypatch.setattr("app.services.auth.get_settings", lambda: cfg)

    sent = await client.post(
        f"{_PREFIX}/auth/send-code", json={"email": _DEMO_EMAIL, "purpose": "login"}
    )
    # 发码这一步就该被挡住，不能等到登录才拦。
    assert sent.status_code >= 400, sent.text


async def test_demo_login_allowed_in_development(
    client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """开发环境下演示账号照常可用，本地验收不受影响。

    会因为这个改动而失败的实现：无条件封禁演示账号。
    """
    await _make_user(session, _DEMO_EMAIL)
    cfg = _settings_for("development")
    monkeypatch.setattr("app.services.auth.get_settings", lambda: cfg)

    sent = await client.post(
        f"{_PREFIX}/auth/send-code", json={"email": _DEMO_EMAIL, "purpose": "login"}
    )
    assert sent.status_code == 200, sent.text


async def test_normal_account_unaffected_in_production(
    client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """生产环境下普通账号不受这条限制影响。

    会因为这个改动而失败的实现：把限制加在所有账号上，等于关掉整站登录。
    """
    email = f"reader-{uuid.uuid4().hex[:8]}@example.com"
    await _make_user(session, email)
    cfg = _settings_for("production")
    monkeypatch.setattr("app.services.auth.get_settings", lambda: cfg)

    sent = await client.post(f"{_PREFIX}/auth/send-code", json={"email": email, "purpose": "login"})
    assert sent.status_code == 200, sent.text
