"""Admin site-configuration routes (E8).

Read and write the runtime-editable site configuration: the notice board on the
login page, the afdian sales channel, and the reserved AI integration.

All routes sit behind ``CurrentAdmin``. The security properties worth naming,
because they are enforced here rather than hoped for:

* **Writes go through the whitelist.** :func:`config_service.set_many` rejects
  any key outside ``CONFIG_KEYS`` and rejects the whole batch when one key is
  bad, so a form cannot half-apply.
* **Secrets never come back.** The listing masks them to ``***set***``. Resubmitting
  that mask is a no-op on the stored value -- without that rule, saving an
  unrelated setting would blank the SMTP password, a failure that surfaces much
  later as "mail stopped working".
* **Every write is audited** with the acting admin's id, because a config change
  is exactly the kind of event someone later needs to attribute.

Note on SMTP: the ``smtp_*`` keys are editable here AND the mail service reads
them database-first (``config_service.mail_settings``), so saving the form takes
effect immediately. The ``/test-mail`` endpoint below sends one real labelled
test message through that same resolved configuration, so an operator can
verify the whole channel with one click instead of asking a reader to try.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession
from app.models.enums import AuditAction
from app.schemas.admin import ConfigBatchIn
from app.schemas.common import ok
from app.services import config_service, landing_service
from app.services.audit import write_audit

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.admin.config")

router = APIRouter(prefix="/config", tags=["admin-config"])


@router.get("", summary="读取全部站点配置")
async def get_all(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """Every stored config row, with secrets masked.

    Args:
        session: request-scoped database session.
        current: the admin principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with ``{items, notice_board}``. The
        notice board is included separately because it is the one value with
        sanitising and defaulting applied -- the raw ``login_notice`` row in
        ``items`` is what the edit form needs, while ``notice_board`` is what
        the login page renders.
    """
    items = await config_service.list_admin(session)
    board = await config_service.notice_board(session)
    return ok({"items": items, "notice_board": board})


@router.put("", summary="批量写入站点配置")
async def put_all(
    payload: ConfigBatchIn, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Write several config values at once.

    Args:
        payload: key to value. A masked secret submitted unchanged is ignored.
        session: request-scoped database session.
        current: the admin principal, recorded on the audit row.

    Returns:
        dict[str, Any]: ``ok`` envelope with the keys written and the refreshed
        public projection, so the caller can update its cached view without a
        second request.

    Raises:
        BadRequest: any key is outside the whitelist. Nothing is written in that
        case -- the batch is all-or-nothing.
    """
    written = await config_service.set_many(session, payload.values, actor_id=current.user.id)

    # Audited with the key NAMES only. Values are not recorded: several of them
    # are credentials, and an audit log readable by any admin is the wrong place
    # to accumulate copies of secrets.
    await write_audit(
        session,
        action=AuditAction.CONFIG_UPDATE,
        actor_user_id=current.user.id,
        target_type="site_config",
        detail={"keys": written},
    )

    return ok({"written": written, "public": await config_service.public_payload(session)})


@router.post("/landing-qr", summary="上传官网宣传页二维码")
async def upload_landing_qr(
    file: UploadFile, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """替换宣传页页脚的二维码。按内容判定格式，只收 PNG/JPG/WebP，不超过 2 MB。"""
    data = await file.read(landing_service.MAX_QR_BYTES + 1)
    footer = await landing_service.save_qr(session, data, actor_id=current.user.id)
    await write_audit(
        session,
        action=AuditAction.CONFIG_UPDATE,
        actor_user_id=current.user.id,
        target_type="site_config",
        detail={"keys": ["landing_qr"]},
    )
    return ok(footer)


@router.delete("/landing-qr", summary="恢复宣传页默认二维码")
async def reset_landing_qr(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """删除上传的二维码，宣传页回到自带的默认图。"""
    footer = await landing_service.clear_qr(session, actor_id=current.user.id)
    await write_audit(
        session,
        action=AuditAction.CONFIG_UPDATE,
        actor_user_id=current.user.id,
        target_type="site_config",
        detail={"keys": ["landing_qr"]},
    )
    return ok(footer)


@router.get("/landing-footer", summary="读取宣传页页脚")
async def get_landing_footer(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """后台表单用：与宣传页拿到的同一份清洗后的内容（含默认值）。"""
    return ok(await landing_service.public_footer(session))


@router.get("/public-preview", summary="预览公开配置")
async def public_preview(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """What the login page will actually receive.

    Exists so an operator can confirm a credential is NOT leaking to the public
    surface before publishing, rather than discovering it afterwards by reading
    the browser's network tab.

    Args:
        session: request-scoped database session.
        current: the admin principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with the public projection and the
        sanitised notice board -- exactly the shape ``/site/config`` returns.
    """
    payload = await config_service.public_payload(session)
    payload["notice_board"] = await config_service.notice_board(session)
    return ok(payload)


class TestMailIn(BaseModel):
    """Recipient for the one-click test mail.

    Attributes:
        to: 收信邮箱。站长填自己的邮箱，收到即证明整条发信链路通。
    """

    model_config = ConfigDict(extra="forbid")

    to: str = Field(min_length=3, max_length=254)


@router.post("/test-mail", summary="发送测试邮件")
async def send_test_mail(
    payload: TestMailIn, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Send one real test message with the saved mail configuration.

    为什么需要它：站长配完 SMTP 后，唯一的验证方式本来是"找个读者试登录"——
    失败了还分不清是配置错还是对方邮箱的问题。这个按钮把验证变成一次点击：
    收到信 = 链路通；报错 = 错误原因直接显示在后台。

    Args:
        payload: 收件地址。
        session: 请求级数据库会话。
        current: 操作管理员。

    Returns:
        dict[str, Any]: ``ok`` 信封，``{sent: true, backend: ...}``。

    Raises:
        BadRequest: 邮箱格式不对。
        ServiceUnavailable: 发信失败，detail 带可读原因。
    """
    from app.core.errors import BadRequest, ErrorCode, ServiceUnavailable
    from app.services.email import MailDeliveryError, send_code_with_db_settings

    addr = payload.to.strip().lower()
    if "@" not in addr or addr.startswith("@") or addr.endswith("@"):
        raise BadRequest("邮箱格式不正确", code=ErrorCode.BAD_REQUEST)

    resolved = await config_service.mail_settings(session)
    try:
        # 复用真实发码通道（含数据库优先解析），但正文写明是测试信。
        await send_code_with_db_settings(session, addr, "000000", test_mode=True)
    except MailDeliveryError as exc:
        raise ServiceUnavailable(f"测试邮件发送失败：{exc}", code=ErrorCode.BAD_REQUEST) from exc

    logger.info("admin=%s sent test mail via %s", current.user.email, resolved.backend)
    return ok({"sent": True, "backend": resolved.backend})


@router.post("/captcha-check", summary="人机验证连通性自检")
async def captcha_check(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """Probe the captcha configuration without a human challenge.

    原理：拿一个**故意非法**的验证参数去问阿里云。返回 F002/F003（参数为空/
    格式不合法）恰恰证明**签名、密钥、场景全部正确**——请求已经通过了身份
    认证、走到了业务判定层。若返回 403 类错误则是密钥/权限/开通问题，错误
    码会原样告诉站长。

    这样站长不用先找真人滑一次滑块就能确认配置，排查成本从"来回试"变成
    "点一下看结果"。

    Args:
        session: 请求级数据库会话。
        current: 操作管理员。

    Returns:
        dict[str, Any]: ``ok`` 信封，``{reachable, config_ok, code, message}``。
    """
    import httpx

    from app.services.captcha_service import probe_captcha

    cfg = await config_service.captcha_settings(session)
    if not cfg.enabled:
        return ok(
            {
                "reachable": False,
                "config_ok": False,
                "code": "disabled",
                "message": "人机验证开关未打开。先填好下方各项，再打开开关后点自检。",
            }
        )
    try:
        result = await probe_captcha(cfg)
    except httpx.HTTPError:
        return ok(
            {
                "reachable": False,
                "config_ok": False,
                "code": "network",
                "message": "连不上阿里云验证码服务，请检查服务器网络。",
            }
        )
    return ok(result)
