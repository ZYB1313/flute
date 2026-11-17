"""真实发信时绝不把验证码回给调用方。

为什么需要这个文件
----------------
发现过一个真实泄漏：环境变量 MAIL_BACKEND=dev（本地默认）而站长在后台把
发信后端配成 smtp 时，发码接口仍按「环境是 dev」把验证码明文回给调用方——
但邮件其实已经真实发出。任何能调发码接口的人都能直接拿到验证码登录他人邮箱。

根因：回码判断读的是环境变量，而真实发信走的是数据库优先的解析结果，两者不一致。
修复后回码判断必须与真实发信后端同源。

要守住的性质：
1. 环境 dev + 数据库 smtp（真实发信）→ dev_code 必须为 None。
2. 环境 dev + 数据库未设（真实走 dev，只记日志）→ dev_code 回码，保留本地便利。
"""

from __future__ import annotations

import uuid

import pytest

from app.core.config import get_settings
from app.services.auth import send_verification_code
from app.services.config_service import set_config

pytestmark = pytest.mark.asyncio


async def test_no_code_echo_when_real_smtp_configured(session, monkeypatch) -> None:
    """环境是 dev 但后台配了真实 smtp 时，不得回码。

    会因为这个改动而失败的实现：回码判断读环境变量而非解析后的后端。
    """
    # 只测回码判定，不真的外发邮件。
    async def _noop(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("app.services.auth.send_code_with_db_settings", _noop)
    await set_config(session, "mail_backend", "smtp")
    await set_config(session, "smtp_host", "smtp.example.com")
    await set_config(session, "smtp_from", "no-reply@example.com")
    addr = f"leak-{uuid.uuid4().hex[:8]}@example.com"

    dev_code, _ = await send_verification_code(
        session, email=addr, purpose="login", request_ip=None
    )
    assert dev_code is None


async def test_code_echoed_only_when_dev_actually_used(session) -> None:
    """真实走 dev（只记日志不发信）时才回码，保留本地自测便利。

    会因为这个改动而失败的实现：一刀切不回码，本地开发失去自动填码便利。
    """
    cfg = get_settings()
    assert cfg.mail_backend == "dev"
    addr = f"devok-{uuid.uuid4().hex[:8]}@example.com"

    dev_code, _ = await send_verification_code(
        session, email=addr, purpose="login", request_ip=None
    )
    assert dev_code is not None
