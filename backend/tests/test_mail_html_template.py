"""验证码邮件必须套用站主给的 HTML 模板，且有效期不能说谎。

为什么需要这个文件
----------------
站主提供了阿里云邮件推送的 HTML 模板（蓝色卡片 + 大号验证码）。要守住的性质：

1. 发出去的邮件是 multipart/alternative：纯文本兜底 + HTML 正文。只发 HTML 会让
   老旧客户端显示空白；只发纯文本则模板白做。
2. HTML 里必须有真实验证码与模板的主色（#1890ff），证明模板真的被用上而不是
   又被拼成另一套样子。
3. **有效期必须按配置渲染**。模板原文写「10 分钟」，但站点实际 TTL 由配置决定；
   硬抄 10 分钟会让读者以为码还能用，实际已过期 —— 这类"邮件说谎"最难查。
4. 三个后端（dev/smtp/resend）都拿到同一份 HTML，不出现"这个通道有样式那个没有"。
"""

from __future__ import annotations

import pytest

from app.core.config import get_settings
from app.services.email import build_code_message, render_code_mail


def test_render_includes_code_brand_color_and_true_ttl() -> None:
    """HTML 正文含验证码、模板主色、以及按配置算出的有效期。

    会因为这个改动而失败的实现：沿用旧纯文本模板、或把有效期硬写成 10 分钟。
    """
    cfg = get_settings()
    subject, text, html = render_code_mail(cfg, "482913")

    assert "482913" in html
    assert "#1890ff" in html
    ttl_min = max(1, cfg.verify_code_ttl_seconds // 60)
    assert f"{ttl_min} 分钟" in html
    # 纯文本兜底同样要带验证码，供不支持 HTML 的客户端使用。
    assert "482913" in text
    assert "Flute" in subject


def test_message_is_multipart_alternative() -> None:
    """邮件必须是 multipart/alternative：先纯文本后 HTML。

    会因为这个改动而失败的实现：只 set_content 纯文本，或只挂 HTML。
    """
    cfg = get_settings()
    subject, text, html = render_code_mail(cfg, "112233")
    msg = build_code_message(cfg, "reader@example.com", subject, text, html)

    assert msg.get_content_type() == "multipart/alternative"
    parts = msg.get_payload()
    assert len(parts) == 2
    assert parts[0].get_content_type() == "text/plain"
    assert parts[1].get_content_type() == "text/html"
    assert "112233" in parts[1].get_payload(decode=True).decode("utf-8")


def test_html_is_escaped_against_injection() -> None:
    """验证码以外的变量不得把 HTML 结构带歪。

    验证码是纯数字，但站点名出现在正文里；若站点名被改成含尖括号的内容，
    不能变成可执行的标签。会因为这个改动而失败的实现：直接字符串拼接。
    """
    cfg = get_settings().model_copy(update={"site_name": "<img src=x onerror=alert(1)>"})
    _, _, html = render_code_mail(cfg, "999888")

    assert "<img src=x onerror" not in html


def test_dev_backend_accepts_html_without_crash(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """dev 后端收到 HTML 参数不报错，日志里能看到正文。

    会因为这个改动而失败的实现：send 签名没加 html 参数，调用即 TypeError。
    """
    import asyncio
    import logging

    from app.services.email import EmailSender

    cfg = get_settings().model_copy(update={"mail_backend": "dev"})
    sender = EmailSender(cfg)
    subject, text, html = render_code_mail(cfg, "556677")

    with caplog.at_level(logging.INFO, logger="kbsite.mail"):
        asyncio.run(sender._backend.send("dev@example.com", subject, text, html))
    assert "556677" in caplog.text


@pytest.mark.asyncio
async def test_ttl_is_admin_tunable_and_mail_tells_truth(session) -> None:
    """后台把有效期改成 600 秒后，邮件写 10 分钟，且码真的 10 分钟内有效。

    会因为这个改动而失败的实现：邮件有效期硬编码、或码的实际过期时间仍读
    环境变量 —— 那样邮件说 10 分钟、实际 5 分钟作废，读者只会以为系统坏了。
    """
    from datetime import UTC, datetime, timedelta

    from app.services.auth import send_verification_code
    from app.services.config_service import set_config

    await set_config(session, "verify_code_ttl_seconds", 600)

    _, text, html = render_code_mail(
        get_settings().model_copy(update={"verify_code_ttl_seconds": 600}), "314159"
    )
    assert "10 分钟" in html

    import uuid

    addr = f"ttl-{uuid.uuid4().hex[:8]}@example.com"
    dev_code, _ = await send_verification_code(
        session, email=addr, purpose="login", request_ip=None
    )

    from app.services.auth import verify_code_row

    row = await verify_code_row(session, email=addr, purpose="login", code=dev_code or "")
    assert row is not None
    # 过期时间应落在约 10 分钟后，而不是默认的 5 分钟。
    delta = row.expire_at - datetime.now(UTC)
    assert timedelta(minutes=9) < delta <= timedelta(minutes=10, seconds=30)
