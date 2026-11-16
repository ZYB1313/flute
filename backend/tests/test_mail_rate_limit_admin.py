"""邮箱小时上限必须能在后台改，且改了就生效。

为什么需要这个文件
----------------
站长的诉求：每小时每个邮箱最多发几封验证码，要能在后台图形界面调。
此前这个值只读环境变量（``MAIL_RATE_LIMIT_PER_HOUR``），改它要改服务器配置
并重启 —— 对不懂代码的站长等于不可调。

要断言的性质：
1. 后台设了 1，第二封就被拒（证明数据库的值真的进了判定）。
2. 后台设得比环境变量大时，以数据库为准（证明不是"取两者较小"之类的错误合并）。
3. 后台没设时回落到环境变量（不破坏密钥注入式部署）。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import Conflict
from app.services.auth import send_verification_code
from app.services.config_service import set_config

pytestmark = pytest.mark.asyncio


def _addr() -> str:
    """每次测试用独立邮箱，避免小时计数互相污染。

    Returns:
        str: 唯一邮箱地址。
    """
    return f"cap-{uuid.uuid4().hex[:10]}@example.com"


async def test_admin_cap_of_one_blocks_second_send(session: AsyncSession) -> None:
    """后台设 1 封/小时，第二封必须被拒。

    会因为这个改动而失败的实现：判定仍读环境变量（默认 20），第二封照发。
    """
    await set_config(session, "mail_rate_limit_per_hour", 1)
    addr = _addr()

    await send_verification_code(session, email=addr, purpose="login", request_ip=None)

    with pytest.raises(Conflict):
        await send_verification_code(session, email=addr, purpose="login", request_ip=None)


async def test_admin_cap_overrides_env_upwards(session: AsyncSession) -> None:
    """环境变量限 1、后台设 5 时，连发两封应成功（数据库优先，双向）。

    会因为这个改动而失败的实现：取 min(env, db)，或只允许下调不允许上调。
    """
    await set_config(session, "mail_rate_limit_per_hour", 5)
    addr = _addr()
    cfg = get_settings().model_copy(update={"mail_rate_limit_per_hour": 1})

    await send_verification_code(
        session, email=addr, purpose="login", request_ip=None, settings=cfg
    )
    await send_verification_code(
        session, email=addr, purpose="login", request_ip=None, settings=cfg
    )


async def test_falls_back_to_env_when_unset(session: AsyncSession) -> None:
    """后台没设时用环境变量的值。

    会因为这个改动而失败的实现：数据库无值就当作无限大，限流形同虚设。
    """
    addr = _addr()
    cfg = get_settings().model_copy(update={"mail_rate_limit_per_hour": 1})

    await send_verification_code(
        session, email=addr, purpose="login", request_ip=None, settings=cfg
    )
    with pytest.raises(Conflict):
        await send_verification_code(
            session, email=addr, purpose="login", request_ip=None, settings=cfg
        )
