"""Public site routes: unauthenticated configuration and buyer code retrieval.

Two groups live here because both are reachable *without* a session, which is
what makes them worth separating from ``content.py``:

* ``GET /site/config`` backs the login and register pages -- site name, the
  notice board, whether registration is open. Everything it returns is already
  public by nature; the projection is built by
  :func:`app.services.config_service.public_payload`, whose key whitelist is the
  control that keeps SMTP credentials and the afdian token out.

* ``POST /site/my-codes`` lets a buyer retrieve the activation code they paid
  for, by the email they used on afdian. This is the most enumeration-sensitive
  endpoint on the site: it takes an email and returns that person's codes, so it
  gets a tight per-IP rate limit and deliberately reveals nothing about whether
  an address has codes.

WHY ``my-codes`` IS A POST
--------------------------
The email is the buyer's only credential here. A GET would put it in the query
string, which lands in access logs, proxy logs and browser history. POST keeps
it in the body, where the access-log middleware already treats it as opaque.

WHY THE RESPONSE IS THE SAME SHAPE WHEN NOTHING IS FOUND
--------------------------------------------------------
Returning 404 or a distinguishing message for "no such email" would turn the
endpoint into an oracle for which addresses bought codes. An empty list is
indistinguishable from "address unknown", which is the only safe answer. The
buyer who genuinely has codes and mistyped gets the same screen as one who has
none -- slightly worse UX, and a deliberate trade.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse

from app.core.deps import DbSession, request_ip
from app.core.errors import NotFound
from app.core.ratelimit import check_rate
from app.schemas.admin import BuyerCodesIn
from app.schemas.common import ok
from app.services import config_service, landing_service
from app.services.afdian_service import find_codes_by_email

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.public")

router = APIRouter(prefix="/site", tags=["site"])


async def _rate_buyer_code(request: Request) -> None:
    """Throttle buyer code retrieval (F5).

    This endpoint maps an email to that person's codes, so without a budget it
    is an enumeration oracle for the buyer list. The limit is per IP and tight;
    a legitimate buyer checks once, so this never affects them.

    Args:
        request: the incoming request.

    Raises:
        TooManyRequests: when the per-IP limit is exceeded.
    """
    await check_rate("buyer_code", request, "rate_limit_buyer_code")


@router.get("/config", summary="公开站点配置")
async def site_config(session: DbSession) -> dict[str, Any]:
    """Unauthenticated site configuration for the login and register pages.

    Args:
        session: request-scoped database session.

    Returns:
        dict[str, Any]: ``ok`` envelope with the public projection -- site name,
        registration switch, notice board and afdian entry point. Secrets are
        excluded by the whitelist, not by filtering here.
    """
    payload = await config_service.public_payload(session)
    payload["notice_board"] = await config_service.notice_board(session)
    # v4.2.0：官网宣传页页脚，经 landing_service 清洗（链接只认 http(s)/mailto）。
    payload["landing_footer"] = await landing_service.public_footer(session)
    return ok(payload)


@router.get("/landing-qr", summary="官网宣传页页脚二维码")
async def landing_qr(session: DbSession) -> FileResponse:
    """后台上传的二维码图片；没上传过返回 404，页面继续用自带的默认图。

    URL 带版本号（?v=），换图即换地址，所以可以放心长缓存。
    """
    found = await landing_service.qr_file(session)
    if found is None:
        raise NotFound("未设置二维码")
    path, mime, _ = found
    return FileResponse(path, media_type=mime, headers={"Cache-Control": "public, max-age=86400"})


@router.get("/apk-download", summary="本站镜像的 Android 安装包直链")
async def apk_download(session: DbSession) -> FileResponse:
    r"""Serve the mirrored APK from this server (V2.0.3 官网高速下载).

    V2.0.5：本站是**唯一**下载通路——官网按钮不再回退 GitHub。本地还没有
    镜像文件时按需强制抓取一次（force=True 忽略巡检开关：用户显式点了
    下载，理应拿到包），成功后立即服务；抓取失败才 404，文案引导稍后
    重试而不是把用户推去 GitHub 慢通路。文件名来自配置但经白名单正则
    校验（``^[\\w.-]+\\.apk$``），路径穿越不可能；只读镜像目录这一个文件。

    Args:
        session: request-scoped database session.

    Returns:
        FileResponse: the APK with an attachment filename.

    Raises:
        NotFound: the on-demand mirror fetch failed and no file is servable.
    """
    from app.services.apk_mirror import FILENAME_RE, apk_dir, check_and_sync

    async def _servable_filename() -> str:
        name = str(
            await config_service.get_config(session, "apk_local_filename", default="") or ""
        )
        if not name or not FILENAME_RE.match(name):
            return ""
        return name if (apk_dir() / name).is_file() else ""

    filename = await _servable_filename()
    if not filename:
        # 按需镜像：check_and_sync 失败不抛（人话 message），这里只看结果。
        result = await check_and_sync(session, force=True)
        await session.commit()
        if result.get("update_available"):
            filename = await _servable_filename()
    if not filename:
        raise NotFound("安装包正在准备中，请稍后重试")
    return FileResponse(
        apk_dir() / filename,
        media_type="application/vnd.android.package-archive",
        filename=filename,
    )


@router.get("/notice", summary="登录页告示板")
async def notice_board(session: DbSession) -> dict[str, Any]:
    """The login-page notice board on its own.

    Separate from ``/site/config`` so the login page can refresh just the board
    (an admin edits it far more often than the site name) without re-fetching
    everything, and so the board can be polled cheaply after a purchase.

    Args:
        session: request-scoped database session.

    Returns:
        dict[str, Any]: ``ok`` envelope with the sanitised board.
    """
    return ok(await config_service.notice_board(session))


@router.post(
    "/my-codes",
    summary="凭邮箱查询我的激活码",
    dependencies=[Depends(_rate_buyer_code)],
)
async def my_codes(
    payload: BuyerCodesIn,
    request: Request,
    session: DbSession,
) -> dict[str, Any]:
    """Return the activation codes belonging to one buyer's email.

    Args:
        payload: the email used on the afdian order.
        request: the incoming request, for the audit IP.
        session: request-scoped database session.

    Returns:
        dict[str, Any]: ``ok`` envelope with a list of
        ``{out_trade_no, code, status, created_at}``. Empty when the address has
        no live codes -- deliberately indistinguishable from an unknown address,
        so this cannot be used to enumerate buyers.
    """
    email = str(payload.email)
    codes = await find_codes_by_email(session, email)

    # Audited without the address itself: the audit log is readable by any
    # admin, and recording "who looked up which email" there would build a
    # secondary record of buyer identities that nobody asked for. The IP is
    # kept because that is what makes abuse detectable.
    logger.info(
        "buyer code lookup: ip=%s found=%d", request_ip(request), len(codes)
    )
    return ok({"email": email, "codes": codes})
