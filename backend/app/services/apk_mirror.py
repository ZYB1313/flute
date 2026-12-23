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
* **多源、断点续传（v3.5.0）**：raw、GitHub 接口、jsDelivr、github.com 依次尝试，
  换源时接着已下好的部分继续；下完按 ZIP 结构校验，截断的包不会上线。
  上游 ``version.json`` 的 apkUrl 会写成 ``api.github.com/…/contents/x.apk``，直接 GET
  只会拿到一段 JSON 说明，必须换算成文件地址——这是此前同步必败的原因。
* **trust_env=False**：不吃宿主机代理环境变量（与上游客户端同纪律）。
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
import zipfile
from pathlib import Path
from typing import Any, Final

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

__all__ = ["DEFAULT_REPO", "apk_dir", "check_and_sync", "sync_with_patience"]

logger = logging.getLogger("kbsite.apk_mirror")

#: 上游仓库（owner/name）。V2.0.5 站主要求**写死**：抓取源恒为本仓库，
#: 后台不再提供可编辑入口（apk_github_repo 配置键保留但不再被读取）。
DEFAULT_REPO: Final[str] = "liuhan49/bubeiwenke_update"

#: 文件名校验：只允许安全字符 + .apk 后缀（防路径穿越，公开下载端点同用）。
FILENAME_RE: Final[re.Pattern[str]] = re.compile(r"^[\w.-]+\.apk$", re.IGNORECASE)

#: APK 最小合理体积：小于 1MB 的「安装包」视为坏下载（错误页/截断）。
_MIN_APK_BYTES: Final[int] = 1024 * 1024

#: 读超时是相邻读间隔，流式下载大文件不受总时长限制；连接 10s 快速失败。
_HTTP_TIMEOUT: Final[httpx.Timeout] = httpx.Timeout(60.0, connect=10.0)


#: GitHub 接口默认返回 JSON；带上它才返回文件本身。
_RAW_HEADERS: Final[dict[str, str]] = {"Accept": "application/vnd.github.raw"}
#: 锁文件超过这个时间视为上次进程被杀后的残留。
_LOCK_STALE_SECONDS: Final[int] = 900


def apk_dir() -> Path:
    """Directory holding the mirrored APK (under the storage volume)."""
    from app.core.config import get_settings

    return Path(get_settings().storage_local_root) / "apk"


def _filename_from_url(apk_url: str, version: str) -> str:
    """Derive a safe local filename from the release apkUrl."""
    match = re.search(r"/([^/?#]+\.apk)(?:[?#]|$)", apk_url, re.IGNORECASE)
    name = match.group(1) if match else f"bubei-wenke-{version}.apk"
    return name if FILENAME_RE.match(name) else f"bubei-wenke-{version}.apk"


def _repo_path(url: str) -> str | None:
    """Path of a file inside DEFAULT_REPO, or None for any other address.

    Args:
        url: relative path, raw/blob/jsDelivr address or contents-API address.

    Returns:
        str | None: repository-relative path without query string.
    """
    clean = re.split(r"[?#]", url.strip())[0]
    if not clean.lower().startswith(("http://", "https://")):
        return clean.lstrip("/") or None
    repo = re.escape(DEFAULT_REPO)
    match = re.match(
        rf"https?://(?:"
        rf"raw\.githubusercontent\.com/{repo}/(?:refs/heads/)?[^/]+/"
        rf"|api\.github\.com/repos/{repo}/contents/"
        rf"|github\.com/{repo}/(?:raw|blob)/(?:refs/heads/)?[^/]+/"
        rf"|cdn\.jsdelivr\.net/gh/{repo}(?:@[^/]+)?/"
        rf")(.+)$",
        clean,
        re.IGNORECASE,
    )
    return match.group(1) if match else None


def _sources(url: str) -> list[tuple[str, dict[str, str]]]:
    """Every address the same file can be fetched from, best first."""
    path = _repo_path(url)
    if path is None:
        return [(url, {})]
    return [
        (f"https://raw.githubusercontent.com/{DEFAULT_REPO}/main/{path}", {}),
        (f"https://api.github.com/repos/{DEFAULT_REPO}/contents/{path}", _RAW_HEADERS),
        (f"https://cdn.jsdelivr.net/gh/{DEFAULT_REPO}@main/{path}", {}),
        (f"https://github.com/{DEFAULT_REPO}/raw/main/{path}", {}),
    ]


async def _fetch_version(client: httpx.AsyncClient) -> dict[str, Any]:
    """GET version.json from the first source that answers with an object."""
    last_exc: Exception = ValueError("version.json 读取失败")
    for url, headers in _sources("version.json"):
        try:
            response = await client.get(f"{url}?t={int(time.time())}", headers=headers)
            response.raise_for_status()
            data = response.json()
            if isinstance(data, dict) and data.get("versionName"):
                return data
            last_exc = ValueError("version.json 内容不完整")
        except Exception as exc:
            logger.info("version.json 源不可用 %s: %s", url.split("/")[2], type(exc).__name__)
            last_exc = exc
    raise last_exc


def _intact(path: Path) -> bool:
    """A complete APK: big enough and a readable ZIP (a cut-off file has no directory)."""
    return path.is_file() and path.stat().st_size >= _MIN_APK_BYTES and zipfile.is_zipfile(path)


async def _download(client: httpx.AsyncClient, url: str, part: Path) -> bool:
    """Fetch the package into ``part``, resuming across sources.

    Args:
        client: shared HTTP client.
        url: apkUrl from version.json.
        part: temporary file; whatever is already there is continued.

    Returns:
        bool: True when a complete package is on disk.
    """
    for source, headers in _sources(url) * 2:
        have = part.stat().st_size if part.exists() else 0
        ranged = {**headers, "Range": f"bytes={have}-"} if have else headers
        try:
            async with client.stream("GET", source, headers=ranged) as response:
                response.raise_for_status()
                resumed = have > 0 and response.status_code == 206
                with part.open("ab" if resumed else "wb") as handle:
                    async for chunk in response.aiter_bytes():
                        handle.write(chunk)
        except Exception as exc:
            logger.info("APK 源中断 %s: %s", source.split("/")[2], type(exc).__name__)
            continue
        if _intact(part):
            return True
        # 下完了却不是安装包（错误页、JSON 说明、续传错位）：丢掉，换下一个源重来。
        part.unlink(missing_ok=True)
    return False


def _acquire(lock: Path) -> bool:
    """One download at a time across the web and worker processes."""
    if lock.exists() and time.time() - lock.stat().st_mtime > _LOCK_STALE_SECONDS:
        lock.unlink(missing_ok=True)
    try:
        os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError:
        return False
    return True


async def check_and_sync(
    session: AsyncSession,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Scan the GitHub repo and mirror a newer APK onto this server.

    Args:
        session: database session (caller commits config writes).
        force: True（后台手动检查、用户点下载）时忽略镜像开关；同版且本地包完好
            时两种情况都跳过，不重复下载。

    Returns:
        dict[str, Any]: 前端 ApkCheckOut 形状
        ``{latest_version, current_version, update_available, message}``，
        成功镜像时另带 ``filename``。**任何失败都不抛**，message 给人话。
    """
    from app.services.config_service import get_config, set_many

    enabled = await get_config(session, "apk_mirror_enabled", default=True)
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
    directory = apk_dir()
    lock = directory / "sync.lock"
    held = False
    try:
        async with httpx.AsyncClient(
            trust_env=False, timeout=_HTTP_TIMEOUT, follow_redirects=True
        ) as client:
            data = await _fetch_version(client)
            version = str(data.get("versionName") or "").strip()
            apk_url = str(data.get("apkUrl") or "").strip()
            if not version or not apk_url:
                result["message"] = "检查更新失败：远端版本信息不完整"
                return result
            result["latest_version"] = version
            filename = _filename_from_url(apk_url, version)
            target = directory / filename
            if version == stored_version and stored_filename == filename and _intact(target):
                result["message"] = f"已是最新版 v{version}"
                return result
            directory.mkdir(parents=True, exist_ok=True)
            held = _acquire(lock)
            if not held:
                result["pending"] = True
                result["message"] = f"正在下载 v{version}，完成后自动切换"
                return result
            part = directory / (filename + ".part")
            if not await _download(client, apk_url, part):
                result["message"] = (
                    f"检查更新失败：v{version} 安装包没有下载完整，已保留进度，稍后会自动续传"
                    if part.exists()
                    else f"检查更新失败：v{version} 安装包不完整，各下载源都试过了"
                )
                return result
            part.replace(target)
    except Exception:
        logger.warning("APK 镜像巡检失败 repo=%s", DEFAULT_REPO, exc_info=True)
        result["message"] = "检查更新失败：连不上 GitHub 及备用源，请稍后重试"
        return result
    finally:
        if held:
            lock.unlink(missing_ok=True)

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


#: 后台点「检查更新」触发的下载；页面超时或离开都不会中断它。
_running: asyncio.Task[dict[str, Any]] | None = None


async def _sync_alone() -> dict[str, Any]:
    from app.db.session import get_session_factory

    async with get_session_factory()() as session:
        result = await check_and_sync(session, force=True)
        await session.commit()
    return result


async def sync_with_patience(seconds: float = 20.0) -> dict[str, Any]:
    """Start (or join) a sync and wait a little; slow downloads finish on their own.

    后台请求 30 秒就超时，而慢网下 13MB 要几分钟：以前页面报失败，其实还在下。

    Args:
        seconds: how long the caller can afford to wait.

    Returns:
        dict[str, Any]: the finished result, or one with ``pending: True``.
    """
    global _running
    if _running is None or _running.done():
        _running = asyncio.create_task(_sync_alone())
    done, _ = await asyncio.wait({_running}, timeout=seconds)
    if done:
        return _running.result()
    return {
        "latest_version": None,
        "current_version": None,
        "update_available": False,
        "pending": True,
        "message": "正在后台下载安装包，网络较慢时需要几分钟，可以离开本页",
    }
