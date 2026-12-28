"""官网宣传页页脚：联系方式与二维码（v4.2.0，后台可改）。

宣传页是 nginx 直出的静态页，没有 Vue 运行时；它在加载后 fetch
``GET /site/config``，读其中的 ``landing_footer`` 投影重绘页脚。静态 HTML 里
写死的那份内容同时是兜底：接口不通或后台从未改过时，页面与原来一模一样。

两个配置键：

* ``landing_footer`` —— ``{title, items: [{label, value, url}]}``，后台表单整体写入；
* ``landing_qr`` —— ``{file, v}``，只由本模块的上传/恢复默认写入。图片本身存在
  存储卷 ``site/`` 目录下，经 ``GET /site/landing-qr`` 公开读取。

页脚渲染在未登录的公开页面上，因此读取时一律当不可信内容处理：链接只认
http(s) 与 mailto，文本限长，条目限数；图片按内容（而非文件名）判定类型。
"""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import Any, Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest
from app.services import config_service

__all__ = [
    "DEFAULT_FOOTER",
    "MAX_QR_BYTES",
    "clear_qr",
    "public_footer",
    "qr_file",
    "save_qr",
]

#: 与宣传页静态 HTML 中写死的内容一致：后台没改过时什么都不变。
#: 名称原样显示（冒号是名称的一部分），名称不以冒号结尾时页面在中间补一个空格。
DEFAULT_FOOTER: Final[dict[str, Any]] = {
    "title": "联系我们",
    "items": [
        {"label": "Flute 社区", "value": "QQ 群：1135980031", "url": ""},
        {"label": "邮箱：", "value": "flute1266@qq.com", "url": ""},
        {"label": "B站：", "value": "KarlinKerman", "url": ""},
        {"label": "抖音：", "value": "Karlin_K", "url": ""},
    ],
}

MAX_QR_BYTES: Final[int] = 2 * 1024 * 1024
_MAX_ITEMS: Final[int] = 12
_MAX_TITLE: Final[int] = 40
_MAX_LABEL: Final[int] = 40
_MAX_VALUE: Final[int] = 200
_SAFE_LINK = re.compile(r"^(https?://|mailto:)", re.IGNORECASE)
_QR_FILE = re.compile(r"^landing-qr\.(png|jpg|webp)$")
_MIME = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}


def _qr_dir() -> Path:
    from app.core.config import get_settings

    return Path(get_settings().storage_local_root) / "site"


def _text(value: Any, limit: int) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _sanitize(raw: Any) -> dict[str, Any]:
    """把存储值整理成可直接渲染的形状；形状不对就退回默认。"""
    if not isinstance(raw, dict):
        return {"title": DEFAULT_FOOTER["title"], "items": [dict(i) for i in DEFAULT_FOOTER["items"]]}
    items: list[dict[str, str]] = []
    for entry in raw.get("items") or []:
        if not isinstance(entry, dict):
            continue
        label = _text(entry.get("label"), _MAX_LABEL)
        value = _text(entry.get("value"), _MAX_VALUE)
        if not label and not value:
            continue
        url = _text(entry.get("url"), 500)
        items.append({"label": label, "value": value, "url": url if _SAFE_LINK.match(url) else ""})
        if len(items) >= _MAX_ITEMS:
            break
    return {"title": _text(raw.get("title"), _MAX_TITLE), "items": items}


async def qr_file(session: AsyncSession) -> tuple[Path, str, int] | None:
    """已上传的二维码：(路径, mime, 版本号)；没有或文件丢了返回 None。"""
    meta = await config_service.get_config(session, "landing_qr")
    if not isinstance(meta, dict):
        return None
    name = meta.get("file")
    if not isinstance(name, str) or not (m := _QR_FILE.match(name)):
        return None
    path = _qr_dir() / name
    if not path.is_file():
        return None
    version = meta.get("v")
    return path, _MIME[m.group(1)], version if isinstance(version, int) else 0


async def public_footer(session: AsyncSession) -> dict[str, Any]:
    """宣传页拿到的页脚：``{title, items, qr_url}``。qr_url 为空表示用页面自带的默认图。"""
    footer = _sanitize(await config_service.get_config(session, "landing_footer"))
    found = await qr_file(session)
    footer["qr_url"] = f"/api/v1/site/landing-qr?v={found[2]}" if found else ""
    return footer


def _kind(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _write(directory: Path, name: str, data: bytes) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    tmp = directory / f".{name}.tmp"
    tmp.write_bytes(data)
    tmp.replace(directory / name)
    for other in directory.glob("landing-qr.*"):
        if other.name != name:
            other.unlink(missing_ok=True)


async def save_qr(session: AsyncSession, data: bytes, *, actor_id: Any) -> dict[str, Any]:
    """保存上传的二维码并换版本号（浏览器缓存随之失效）。"""
    if not data:
        raise BadRequest("没有收到图片")
    if len(data) > MAX_QR_BYTES:
        raise BadRequest(f"图片不能超过 {MAX_QR_BYTES // 1024 // 1024} MB")
    kind = _kind(data)
    if kind is None:
        raise BadRequest("只支持 PNG、JPG、WebP 图片")
    name = f"landing-qr.{kind}"
    await asyncio.to_thread(_write, _qr_dir(), name, data)
    await config_service.set_config(
        session, "landing_qr", {"file": name, "v": int(time.time())}, actor_id=actor_id
    )
    return await public_footer(session)


def _remove(directory: Path) -> None:
    for f in directory.glob("landing-qr.*"):
        f.unlink(missing_ok=True)


async def clear_qr(session: AsyncSession, *, actor_id: Any) -> dict[str, Any]:
    """删掉上传的二维码，宣传页回到自带的默认图。"""
    await asyncio.to_thread(_remove, _qr_dir())
    await config_service.set_config(session, "landing_qr", None, actor_id=actor_id)
    return await public_footer(session)
