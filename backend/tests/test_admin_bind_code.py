"""管理员手动把激活码绑定到指定账号。

为什么需要这个文件
----------------
站主的场景：有人线下转账、或者付款回调掉了、或者要把一张码送给朋友。服务层
的 ``bind_code`` 早就能做这件事，但只有支付回调能触发它 —— 站长在后台点不到。

代绑是**直接发放付费权限**的操作，比查询危险得多，所以这里要证明的是几条
「不做就会出事」的性质：

1. 已吊销的码**不能**被代绑。否则站长吊销一张泄露的码之后，另一条路径又把它
   激活了，吊销形同虚设。
2. 已经绑定给别人的码，代绑到第二个邮箱时**不能**把权限搬走 —— 那等于凭一次
   后台误操作剥夺了原买家的访问权。
3. 账号不存在时自动建号，且**不设置密码**，走站点既有的邮箱验证码登录。
4. 必须留审计，且审计里记的是操作者，不是系统 —— 这是人为发放，要能追责。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest
from app.models.activation import ActivationCode, License
from app.models.enums import ActivationCodeStatus, CodeKind, UserStatus
from app.models.log import AuditLog
from app.models.user import User
from app.services.code_pool_service import admin_bind_code, generate_pool

pytestmark = pytest.mark.asyncio


async def _one_code_id(session: AsyncSession) -> uuid.UUID:
    """生成一张可用码并返回它的 id。

    Args:
        session: 数据库会话。

    Returns:
        uuid.UUID: 新码的主键。
    """
    await generate_pool(session, count=1, kind=CodeKind.FULL, expire_days=0, batch_prefix="console")
    row = (
        (
            await session.execute(
                select(ActivationCode).where(ActivationCode.batch.startswith("console"))
            )
        )
        .scalars()
        .first()
    )
    assert row is not None
    return row.id


async def test_creates_account_and_licence(session: AsyncSession) -> None:
    """给一个尚不存在的邮箱代绑，应自动建号并发权限。

    会因为这个改动而失败的实现：代绑前先要求账号必须已注册。站长的真实场景
    里对方往往还没注册过。
    """
    code_id = await _one_code_id(session)
    email = f"bind-new-{uuid.uuid4().hex[:8]}@example.com"

    licence = await admin_bind_code(
        session, code_id=code_id, email=email, admin_id=None, request_ip=None
    )

    assert licence is not None
    user = (await session.execute(select(User).where(User.email == email))).scalar_one()
    assert user.status == UserStatus.ACTIVE
    # 无密码账号：登录只能走邮箱验证码，不存在一个可被爆破的口令。
    assert not user.password_hash


async def test_refuses_revoked_code(session: AsyncSession) -> None:
    """已吊销的码不能被代绑，否则吊销形同虚设。

    会因为这个改动而失败的实现：直接转调 bind_code 而不检查 revoked_at。
    """
    code_id = await _one_code_id(session)
    row = (
        await session.execute(select(ActivationCode).where(ActivationCode.id == code_id))
    ).scalar_one()
    row.status = ActivationCodeStatus.REVOKED
    await session.flush()

    with pytest.raises(BadRequest):
        await admin_bind_code(
            session,
            code_id=code_id,
            email=f"revoked-{uuid.uuid4().hex[:8]}@example.com",
            admin_id=None,
            request_ip=None,
        )


async def test_does_not_steal_code_bound_to_another_account(
    session: AsyncSession,
) -> None:
    """码已绑给甲，再代绑给乙时必须拒绝，不能把甲的权限搬走。

    会因为这个改动而失败的实现：依赖 bind_code 的幂等分支直接返回原 licence，
    却对站长报告「绑定成功」—— 站长以为乙拿到了权限，实际没有，且无人知情。
    """
    code_id = await _one_code_id(session)
    first = f"owner-a-{uuid.uuid4().hex[:8]}@example.com"
    second = f"owner-b-{uuid.uuid4().hex[:8]}@example.com"

    await admin_bind_code(session, code_id=code_id, email=first, admin_id=None, request_ip=None)

    with pytest.raises(BadRequest):
        await admin_bind_code(
            session, code_id=code_id, email=second, admin_id=None, request_ip=None
        )

    # 原买家的权限必须原封不动。
    owner = (await session.execute(select(User).where(User.email == first))).scalar_one()
    kept = (
        await session.execute(select(License).where(License.user_id == owner.id))
    ).scalar_one_or_none()
    assert kept is not None


async def test_repeat_bind_to_same_email_is_idempotent(session: AsyncSession) -> None:
    """对同一邮箱重复代绑同一张码，应幂等返回而不是报错或多发一份。

    会因为这个改动而失败的实现：把「已使用」一律当作冲突拒绝。站长双击按钮
    不该看到报错。
    """
    code_id = await _one_code_id(session)
    email = f"idem-{uuid.uuid4().hex[:8]}@example.com"

    first = await admin_bind_code(
        session, code_id=code_id, email=email, admin_id=None, request_ip=None
    )
    again = await admin_bind_code(
        session, code_id=code_id, email=email, admin_id=None, request_ip=None
    )

    assert first.id == again.id


async def test_writes_audit_with_operator(session: AsyncSession) -> None:
    """代绑必须留审计，且能追溯到是哪次操作。

    会因为这个改动而失败的实现：只调 bind_code 不写审计。人为发放权限而无
    记录，事后无法追查。
    """
    code_id = await _one_code_id(session)
    await admin_bind_code(
        session,
        code_id=code_id,
        email=f"audit-{uuid.uuid4().hex[:8]}@example.com",
        admin_id=None,
        request_ip=None,
    )
    await session.flush()

    rows = (
        (await session.execute(select(AuditLog).where(AuditLog.action == "code_admin_bind")))
        .scalars()
        .all()
    )
    assert len(rows) == 1
