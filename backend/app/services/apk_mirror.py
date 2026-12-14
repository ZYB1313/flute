"""V2.0.3 APK mirror: scan GitHub for a newer release, cache it on this server.

站主诉求：官网安装包直连 GitHub raw 网速慢。本服务定期（Celery beat）或
手动（后台「检查更新」按钮）读取仓库 ``version.json``，发现新版就把 APK
流式下载到本站存储卷 ``<storage_local_root>/apk/``，成功后删除同目录旧版
APK，并把版本号/文件名写进 site_config（官网静态页 fetch 公开投影渲染
下载按钮，直链走 ``GET /api/v1/site/apk-download``）。

纪律：

* **失败不抛**：网络/解析/下载任何失败都返回带人话 message 的结果字典，
  定时任务不会因 GitHub 抖动而炸掉 worker；已镜像的旧版继续可用。
* **只删自己目录里的 .apk**：清理范围严格限定 ``<storage>/apk/*.apk``，
  不碰存储卷其他内容；下载先写 ``.part`` 临时名，校验大小后才 rename，
  半成品不会顶掉正在服务的旧包。
* **trust_env=False**：不吃宿主机代理环境变量（与上游客户端同纪律）。
"""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Any, Final

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

__all__ = ["DEFAULT_REPO", "apk_dir", "check_and_sync"]

logger = logging.getLogger("kbsite.apk_mirror")

#: 默认仓库（owner/name），后台 apk_github_repo 可改。
DEFAULT_REPO: Final[str] = "liuhan49/bubeiwenke_update"

#: 仓库字面校验：只允许 owner/name，防配置注入路径或 URL。
_REPO_RE: Final[re.Pattern[str]] = re.compile(r"^[\w.-]+/[\w.-]+$")

#: 文件名校验：只允许安全字符 + .apk 后缀（防路径穿越，公开下载端点同用）。
FILENAME_RE: Final[re.Pattern[str]] = re.compile(r"^[\w.-]+\.apk$", re.IGNORECASE)

#: APK 最小合理体积：小于 1MB 的「安装包」视为坏下载（错误页/截断）。
_MIN_APK_BYTES: Final[int] = 1024 * 1024

#: 读超时是相邻读间隔，流式下载大文件不受总时长限制；连接 10s 快速失败。
_HTTP_TIMEOUT: Final[httpx.Timeout] = httpx.Timeout(60.0, connect=10.0)


def apk_dir() -> Path:
    """Directory holding the mirrored APK (under the storage volume)."""
    from app.core.config import get_settings

    return Path(get_settings().storage_local_root) / "apk"


def _filename_from_url(apk_url: str, version: str) -> str:
    """Derive a safe local filename from the release apkUrl."""
    match = re.search(r"/([^/?#]+\.apk)(?:[?#]|$)", apk_url, re.IGNORECASE)
    name = match.group(1) if match else f"bubei-wenke-{version}.apk"
    return name if FILENAME_RE.match(name) else f"bubei-wenke-{version}.apk"


async def _fetch_version(client: httpx.AsyncClient, raw_root: str) -> dict[str, Any]:
    """GET version.json with one retry; raise on persistent failure."""
    url = f"{raw_root}version.json?t={int(time.time())}"
    last_exc: Exception | None = None
    for _ in range(2):
        try:
            response = await client.get(url)
            response.raise_for_status()
            data = response.json()
            if isinstance(data, dict):
                return data
            raise ValueError("version.json 不是对象")
        except Exception as exc:
            last_exc = exc
    raise last_exc if last_exc is not None else ValueError("version.json 读取失败")


async def check_and_sync(
    session: AsyncSession,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Scan the GitHub repo and mirror a newer APK onto this server.

    Args:
        session: database session (caller commits config writes).
        force: True（后台手动检查）时忽略镜像开关与同版跳过，强制拉取；
            False（定时巡检）时开关关闭直接返回、同版且本地文件在则跳过。

    Returns:
        dict[str, Any]: 前端 ApkCheckOut 形状
        ``{latest_version, current_version, update_available, message}``，
        成功镜像时另带 ``filename``。**任何失败都不抛**，message 给人话。
    """
    from app.services.config_service import get_config, set_many

    enabled = await get_config(session, "apk_mirror_enabled", default=True)
    raw_repo = await get_config(session, "apk_github_repo", default=DEFAULT_REPO)
    stored_version = str(await get_config(session, "apk_current_version", default="1.7.1"))
    stored_filename = str(await get_config(session, "apk_local_filename", default="") or "")

    result: dict[str, Any] = {
        "latest_version": None,
        "current_version": stored_version,
        "update_available": False,
        "message": "",
    }
    if not enabled and not force:
        result["message"] = "APK 镜像已关闭"
        return result
    repo = raw_repo.strip() if isinstance(raw_repo, str) else DEFAULT_REPO
    if not _REPO_RE.match(repo):
        repo = DEFAULT_REPO
    raw_root = f"https://raw.githubusercontent.com/{repo}/main/"

    try:
        async with httpx.AsyncClient(
            trust_env=False, timeout=_HTTP_TIMEOUT, follow_redirects=True
        ) as client:
            data = await _fetch_version(client, raw_root)
            version = str(data.get("versionName") or "").strip()
            apk_url = str(data.get("apkUrl") or "").strip()
            if not version or not apk_url:
                result["message"] = "检查更新失败：远端版本信息不完整"
                return result
            result["latest_version"] = version
            filename = _filename_from_url(apk_url, version)
            target = apk_dir() / filename
            if not force and version == stored_version and stored_filename and target.exists():
                result["message"] = f"已是最新版 v{version}"
                return result
            download_url = (
                apk_url
                if apk_url.startswith(("http://", "https://"))
                else raw_root + apk_url.lstrip("/")
            )
            directory = apk_dir()
            directory.mkdir(parents=True, exist_ok=True)
            part = directory / (filename + ".part")
            size = 0
            async with client.stream("GET", download_url) as response:
                response.raise_for_status()
                with part.open("wb") as handle:
                    async for chunk in response.aiter_bytes():
                        handle.write(chunk)
                        size += len(chunk)
            if size < _MIN_APK_BYTES:
                part.unlink(missing_ok=True)
                result["message"] = "检查更新失败：下载的安装包不完整，已丢弃"
                return result
            part.replace(target)
    except Exception:
        logger.warning("APK 镜像巡检失败 repo=%s", repo, exc_info=True)
        result["message"] = "检查更新失败：网络或服务响应过慢，请稍后重试"
        return result

    # 成功后才清理旧版：只删本目录里其他 .apk 与残留 .part（都是本服务自产物）。
    for old in directory.iterdir():
        if old.is_file() and old != target and old.suffix in (".apk", ".part"):
            old.unlink(missing_ok=True)
    await set_many(
        session,
        {"apk_current_version": version, "apk_local_filename": filename},
    )
    result.update(
        {
            "current_version": version,
            "update_available": True,
            "message": f"已镜像 v{version} 到本站，官网下载已切换为本站直链",
            "filename": filename,
        }
    )
    return result
