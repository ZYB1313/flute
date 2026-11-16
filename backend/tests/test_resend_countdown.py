"""重发倒计时默认 120 秒。

站主要求把「获取验证码」后的重复发送倒计时从 60 秒改为 120 秒，配合
「邮件送达较慢」的提示，给真实邮件留出送达时间，避免用户 60 秒就狂点重发、
把上一封还没到的码作废。

要守住的性质：
1. 配置默认值是 120（新部署不写环境变量也生效）。
2. 发码接口回给前端的 resend_after 就是 120，前端倒计时才有正确的起点。
"""

from __future__ import annotations

import uuid

import pytest

from app.core.config import Settings
from app.services.auth import send_verification_code


def test_default_resend_interval_is_120() -> None:
    """默认重发间隔必须是 120 秒。

    会因为这个改动而失败的实现：沿用旧的 60 秒默认值。
    """
    assert Settings().verify_code_resend_interval_seconds == 120


@pytest.mark.asyncio
async def test_send_code_returns_120_countdown(session) -> None:
    """发码成功后回给前端的倒计时起点是 120。

    会因为这个改动而失败的实现：接口仍回 60，前端按钮 60 秒就解禁。
    """
    addr = f"countdown-{uuid.uuid4().hex[:8]}@example.com"
    _, resend_after = await send_verification_code(
        session, email=addr, purpose="login", request_ip=None
    )
    assert resend_after == 120
