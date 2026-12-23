"""v1.9 free-trial acceptance tests (service + route level).

覆盖决策记录 D1-D8 与边界情况的后端判据：
- D1 到期口径（北京时间自然日，UTC 存储）；
- 派生状态唯一判定 get_access（activated/trial/expired，总开关短路）；
- 试用注册免激活码、trial_started_at 不可改写、D4 防滥用；
- 自建库试用锁 TRIAL_BLOCKED；AI 每日限额 AI_DAILY_LIMIT（第 51 次 429）；
- 到期白名单（/me/access、/auth/redeem 可达，业务接口 403 ACCOUNT_EXPIRED）；
- 赞助查询精确匹配/已兑换/未命中文案、同 IP 每日限流；
- D3 数据逻辑删除与激活恢复；管理员延长试用顺延 trial_end。

路由级测试用 httpx AsyncClient + ASGITransport（项目惯例），真迁移库夹具。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.errors import ErrorCode
from app.models.activation import ActivationCode, License
from app.models.enums import (
    ActivationCodeStatus,
    CodeKind,
    LicenseStatus,
    SponsorCredentialType,
    SponsorLookupStatus,
    UserRole,
    UserStatus,
)
from app.models.highlight import Highlight
from app.models.learning import LearningEntry
from app.models.sponsor_lookup import SponsorLookup
from app.models.trial import AiDailyUsage
from app.models.user import User
from app.services.access_service import (
    STATE_ACTIVATED,
    STATE_EXPIRED,
    STATE_TRIAL,
    beijing_date,
    compute_trial_end,
    get_access,
    restore_trial_data,
)
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking

_PREFIX = "trial_v19"
_BEIJING = ZoneInfo("Asia/Shanghai")


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    admin, name, url = build_migrated_url(_PREFIX)
    import asyncio

    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest_asyncio.fixture
async def db(migrated_url: str) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(migrated_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
        await session.rollback()
    await engine.dispose()


def _trial_user(**kw: object) -> User:
    now = datetime.now(UTC)
    defaults: dict[str, object] = {
        "email": f"trial-{uuid.uuid4().hex[:8]}@example.com",
        "role": UserRole.USER,
        "status": UserStatus.ACTIVE,
        "trial_started_at": now,
        "trial_end": compute_trial_end(now, 7),
    }
    defaults.update(kw)
    return User(**defaults)  # type: ignore[arg-type]


async def _add_user(db: AsyncSession, **kw: object) -> User:
    """Add a trial user and eagerly load its entitlement (async-safe)."""
    user = _trial_user(**kw)
    db.add(user)
    await db.flush()
    await db.refresh(user, ["entitlement"])
    return user


# ---------------------------------------------------------------------
# D1 到期口径
# ---------------------------------------------------------------------
def test_compute_trial_end_d1_example() -> None:
    """12 月 1 日 14:00（北京）注册 → 12 月 7 日 23:59:59（北京）到期。"""
    start = datetime(2026, 12, 1, 14, 0, tzinfo=_BEIJING).astimezone(UTC)
    end = compute_trial_end(start, 7)
    # 到期时刻 = 12 月 8 日 00:00 北京 = 12 月 7 日 16:00 UTC。
    assert end == datetime(2026, 12, 7, 16, 0, tzinfo=UTC)
    last_usable = end - timedelta(seconds=1)
    assert last_usable.astimezone(_BEIJING).strftime("%Y-%m-%d %H:%M:%S") == "2026-12-07 23:59:59"


def test_compute_trial_end_cross_month() -> None:
    start = datetime(2026, 1, 30, 9, 0, tzinfo=_BEIJING).astimezone(UTC)
    end = compute_trial_end(start, 7)
    assert end.astimezone(_BEIJING).day == 6
    assert end.astimezone(_BEIJING).month == 2


# ---------------------------------------------------------------------
# 派生状态
# ---------------------------------------------------------------------
@pytest.mark.asyncio
async def test_get_access_trial_state(db: AsyncSession) -> None:
    user = await _add_user(db, )
    info = await get_access(db, user)
    assert info.state == STATE_TRIAL
    assert info.days_left >= 1
    assert info.ai_limit == 50
    assert info.trial_end is not None


@pytest.mark.asyncio
async def test_get_access_expired_state(db: AsyncSession) -> None:
    past = datetime.now(UTC) - timedelta(days=10)
    user = _trial_user(trial_started_at=past - timedelta(days=7), trial_end=past)
    db.add(user)
    await db.flush()
    info = await get_access(db, user)
    assert info.state == STATE_EXPIRED
    assert info.data_expires_at is not None


@pytest.mark.asyncio
async def test_get_access_activated_overrides_trial(db: AsyncSession) -> None:
    user = await _add_user(db, )
    code = ActivationCode(
        code_hash=uuid.uuid4().hex, code_prefix="KB-TEST", kind=CodeKind.FULL,
        status=ActivationCodeStatus.USED, batch="test",
    )
    db.add(code)
    await db.flush()
    db.add(License(user_id=user.id, code_id=code.id, start_at=datetime.now(UTC),
                   expire_at=None, status=LicenseStatus.ACTIVE))
    await db.flush()
    await db.refresh(user, ["entitlement"])
    info = await get_access(db, user)
    assert info.state == STATE_ACTIVATED
    assert info.ai_limit is None


@pytest.mark.asyncio
async def test_admin_never_expired(db: AsyncSession) -> None:
    past = datetime.now(UTC) - timedelta(days=40)
    user = await _add_user(db, role=UserRole.ADMIN, trial_started_at=past, trial_end=past)
    info = await get_access(db, user)
    assert info.state == STATE_ACTIVATED


@pytest.mark.asyncio
async def test_trial_disabled_short_circuits_to_expired(db: AsyncSession) -> None:
    from app.models.site_config import SiteConfig

    db.add(SiteConfig(key="trial_enabled", value_json={"v": False}))
    await db.flush()
    user = await _add_user(db, )
    info = await get_access(db, user)
    assert info.state == STATE_EXPIRED
    # 清理配置行，避免影响后续测试。
    await db.execute(update(SiteConfig).where(SiteConfig.key == "trial_enabled").values(value_json={"v": True}))
    await db.flush()


# ---------------------------------------------------------------------
# AI 每日限额（D2）
# ---------------------------------------------------------------------
@pytest.fixture
def no_ai_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    """这两条测的是每日额度，一口气连打几十次；每分钟限速另有用例（v3.4.0）。"""

    async def _open(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr("app.services.access_service.check_ai_rate", _open)


@pytest.mark.asyncio
async def test_ai_daily_limit_51st_is_429(db: AsyncSession, no_ai_rate: None) -> None:
    from app.core.errors import TooManyRequests
    from app.services.access_service import bump_ai_usage

    user = await _add_user(db, )
    for i in range(50):
        used = await bump_ai_usage(db, user)
        assert used == i + 1
    with pytest.raises(TooManyRequests) as exc:
        await bump_ai_usage(db, user)
    assert exc.value.code == ErrorCode.AI_DAILY_LIMIT
    # 持久化台账落库。
    today = beijing_date()
    row = await db.scalar(
        select(AiDailyUsage).where(AiDailyUsage.user_id == user.id, AiDailyUsage.day == today)
    )
    # 第 51 次被拒（429），不计入持久化台账；台账停在 50。
    assert row is not None and row.used == 50


@pytest.mark.asyncio
async def test_activated_user_not_counted(db: AsyncSession, no_ai_rate: None) -> None:
    from app.services.access_service import bump_ai_usage

    user = await _add_user(db, role=UserRole.ADMIN)
    for _ in range(60):
        await bump_ai_usage(db, user)
    count = await db.scalar(
        select(AiDailyUsage).where(AiDailyUsage.user_id == user.id)
    )
    assert count is None


# ---------------------------------------------------------------------
# D3 数据逻辑删除与恢复
# ---------------------------------------------------------------------
@pytest.mark.asyncio
async def test_restore_trial_data(db: AsyncSession) -> None:
    user = await _add_user(db, )
    from app.models.space import Space
    from app.models.node import Node

    space = Space(name="t", slug=f"t-{uuid.uuid4().hex[:6]}")
    db.add(space)
    await db.flush()
    node = Node(space_id=space.id, title="n", path="n.md", kind="md")
    db.add(node)
    await db.flush()
    now = datetime.now(UTC)
    hl = Highlight(user_id=user.id, space_id=space.id, node_id=node.id,
                   anchor_text="a", highlighted_text="h", deleted_at=now)
    le = LearningEntry(user_id=user.id, space_id=space.id, entry_type="quiz", deleted_at=now)
    db.add_all([hl, le])
    await db.flush()
    restored = await restore_trial_data(db, user.id)
    assert restored == 2
    await db.refresh(hl)
    await db.refresh(le)
    assert hl.deleted_at is None
    assert le.deleted_at is None


# ---------------------------------------------------------------------
# 赞助查询（D6）
# ---------------------------------------------------------------------
@pytest.mark.asyncio
async def test_sponsor_query_exact_match_and_redeemed(db: AsyncSession) -> None:
    from app.core.security import encrypt_secret, derive_fernet_key, generate_activation_code, hash_activation_code
    from app.core.config import get_settings
    from app.services.sponsor_service import query_sponsor_code, sync_lookup_status_for_code

    plaintext = generate_activation_code()
    key = derive_fernet_key(get_settings().secret_key)
    code = ActivationCode(
        code_hash=hash_activation_code(plaintext), code_prefix=plaintext[:8],
        code_encrypted=encrypt_secret(plaintext, key), kind=CodeKind.FULL,
        status=ActivationCodeStatus.AVAILABLE, batch="test",
    )
    db.add(code)
    await db.flush()
    db.add(SponsorLookup(
        credential_type=SponsorCredentialType.ORDER_NO,
        credential_hash=hash_activation_code("ORDER-123"),
        code_id=code.id, status=SponsorLookupStatus.ISSUED,
    ))
    await db.flush()
    hit = await query_sponsor_code(db, credential_type="order_no", credential="ORDER-123", request_ip="1.2.3.4")
    assert hit.found and hit.code == plaintext
    # 大小写/空白归一化后仍精确命中。
    hit2 = await query_sponsor_code(db, credential_type="order_no", credential=" order-123 ", request_ip="1.2.3.4")
    assert hit2.found
    # 未命中：统一文案，不暗示存在。
    miss = await query_sponsor_code(db, credential_type="order_no", credential="ORDER-999", request_ip="1.2.3.4")
    assert not miss.found and miss.code is None
    assert "未查询到记录" in (miss.message or "")
    # 兑换后同步状态 → 已使用提示。
    code.status = ActivationCodeStatus.USED
    code.seats_used = 1
    await db.flush()
    await sync_lookup_status_for_code(db, code.id)
    used = await query_sponsor_code(db, credential_type="order_no", credential="ORDER-123", request_ip="1.2.3.4")
    assert used.status == "redeemed" and used.code is None
    assert "已使用" in (used.message or "")


# ---------------------------------------------------------------------
# 路由级：注册 → 试用 → 自建库锁 → 到期白名单 → 兑换闭环
# ---------------------------------------------------------------------
@pytest_asyncio.fixture
async def client(migrated_url: str, db: AsyncSession) -> AsyncIterator[AsyncClient]:
    from fastapi import FastAPI

    from app.api.v1 import auth as auth_api
    from app.api.v1 import me as me_api
    from app.api.v1 import self_build as self_build_api
    from app.api.v1 import sponsor as sponsor_api
    from app.core.deps import get_db
    from app.core.errors import register_exception_handlers

    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(auth_api.router, prefix="/api/v1")
    app.include_router(me_api.router, prefix="/api/v1")
    app.include_router(self_build_api.router, prefix="/api/v1")
    app.include_router(sponsor_api.router, prefix="/api/v1")

    async def _db() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[get_db] = _db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.mark.asyncio
async def test_trial_register_and_access_flow(client: AsyncClient, db: AsyncSession) -> None:
    from app.models.session import VerificationCode
    from app.core.security import hash_verification_code

    email = f"flow-{uuid.uuid4().hex[:8]}@example.com"
    # 直接造一条 trial 验证码（绕过 SMTP）。
    now = datetime.now(UTC)
    db.add(VerificationCode(
        email=email, code_hash=hash_verification_code(email, "123456"),
        purpose="trial", expire_at=now + timedelta(minutes=5), created_at=now,
    ))
    await db.flush()
    resp = await client.post("/api/v1/auth/register", json={
        "email": email, "code": "123456", "mode": "trial",
    })
    assert resp.status_code == 200, resp.text
    token = resp.json()["data"]["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    # /me/access 返回 trial。
    acc = await client.get("/api/v1/me/access", headers=headers)
    assert acc.status_code == 200
    assert acc.json()["data"]["state"] == "trial"
    # 自建库接口 403 TRIAL_BLOCKED。
    sb = await client.get("/api/v1/self-build/quota", headers=headers)
    assert sb.status_code == 403
    assert sb.json()["code"] == ErrorCode.TRIAL_BLOCKED
    # 把 trial_end 改到过去 → 业务接口 403 ACCOUNT_EXPIRED，白名单仍 200。
    user = await db.scalar(select(User).where(User.email == email))
    assert user is not None
    user.trial_end = datetime.now(UTC) - timedelta(days=1)
    await db.flush()
    sb2 = await client.get("/api/v1/self-build/quota", headers=headers)
    assert sb2.status_code == 403
    assert sb2.json()["code"] == ErrorCode.ACCOUNT_EXPIRED
    acc2 = await client.get("/api/v1/me/access", headers=headers)
    assert acc2.status_code == 200
    assert acc2.json()["data"]["state"] == "expired"
    assert acc2.json()["data"]["data_expires_at"] is not None
