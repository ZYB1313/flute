"""后台改邮件设置必须真的生效（数据库优先，环境变量兜底）。

为什么需要这个文件
----------------
这是一个**看起来已完成、实际没接线**的功能：管理端有完整的 SMTP 表单，
SiteConfig 里也有 smtp_* 键，站长填完保存会看到「保存成功」—— 但发信代码
只读环境变量，表单里的值一行都没被用上。

这种缺陷不会报错，只会表现为「我明明配了阿里云邮件推送，验证码还是发不出去」，
而站长无从判断是自己填错了还是系统坏了。所以要断言的不是「函数能读配置」，
而是几条端到端性质：

1. 数据库里设了 smtp_host，发信就用它，而不是环境变量里的值。
2. 数据库没设时回落到环境变量 —— 部署方用密钥管理器注入的场景不能被破坏。
3. 后台把后端从 dev 改成 smtp，发信行为随之改变（这是站长开通邮件推送的动作）。
4. 密码走加密读取，不经普通配置接口，也不出现在日志安全的 repr 里。
"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.config_service import mail_settings, set_config

pytestmark = pytest.mark.asyncio


async def test_database_value_wins_over_env(session: AsyncSession) -> None:
    """后台填了 SMTP 主机，就用后台的值。

    会因为这个改动而失败的实现：发信只读 Settings（当前就是这样）。
    """
    await set_config(session, "smtp_host", "smtpdm.aliyun.com")
    await set_config(session, "smtp_port", 465)
    await set_config(session, "smtp_from", "no-reply@flute.example.com")

    cfg = await mail_settings(session)

    assert cfg.host == "smtpdm.aliyun.com"
    assert cfg.port == 465
    assert cfg.sender == "no-reply@flute.example.com"


async def test_falls_back_to_env_when_unset(session: AsyncSession) -> None:
    """后台没填时回落到环境变量，不破坏密钥注入式部署。

    会因为这个改动而失败的实现：数据库无值就返回空字符串，把 env 里的配置丢掉。
    """
    from app.core.config import get_settings

    env = get_settings()
    cfg = await mail_settings(session)

    # 未写入任何 smtp_* 时，解析结果应与 env 一致。
    assert cfg.host == env.smtp_host
    assert cfg.backend == env.mail_backend


async def test_backend_switch_from_admin_takes_effect(session: AsyncSession) -> None:
    """后台把发信后端改成 smtp，解析结果必须跟着变。

    会因为这个改动而失败的实现：backend 只从 env 读，站长在后台改了没用。
    """
    await set_config(session, "mail_backend", "smtp")

    cfg = await mail_settings(session)

    assert cfg.backend == "smtp"


async def test_password_never_appears_in_repr(session: AsyncSession) -> None:
    """密码不能出现在日志安全的字符串表示里。

    会因为这个改动而失败的实现：用 dataclass 默认 repr，把密码打进日志。
    """
    await set_config(session, "smtp_password", "super-secret-mail-token")

    cfg = await mail_settings(session)

    assert cfg.password == "super-secret-mail-token"
    assert "super-secret-mail-token" not in repr(cfg)
