"""The console's side of the disk cleaner (v3.7.0).

占空间的旧备份和 Docker 构建缓存都在宿主机上，容器碰不到，也不该给它这个权限。这里只往
共享卷里放一张申请、读回结果；真正动手的是宿主机上的 ``scripts/disk_cleaner.sh``，
它做的事写死在脚本里。
"""

from __future__ import annotations

import os
import time
import uuid
from pathlib import Path
from typing import Any, Final, Literal

from app.core.config import get_settings
from app.core.errors import BadRequest, Conflict

__all__ = ["Action", "cleanup_state", "request_cleanup"]

Action = Literal["preview", "clean"]

#: 清理程序每分钟报到一次；超过这个时间没动静，就当没装或停了。
_ALIVE_SECONDS: Final[int] = 200
#: 与脚本一致：超过十分钟没人取的申请作废。
_REQUEST_SECONDS: Final[int] = 600
_RUNNING_SECONDS: Final[int] = 1800
#: 清理只能基于刚看过的检查结果。
_PREVIEW_SECONDS: Final[int] = 1800
_MAX_BYTES: Final[int] = 200_000


def _box() -> Path:
    return Path(get_settings().storage_local_root) / ".ops"


def _read(name: str) -> str:
    try:
        with (_box() / name).open(encoding="utf-8", errors="replace") as handle:
            return handle.read(_MAX_BYTES)
    except OSError:
        return ""


def _int(raw: str) -> int:
    return int(raw) if raw.strip().isdigit() else 0


def _result() -> dict[str, Any] | None:
    out: dict[str, Any] = {"items": [], "files": [], "checks": [], "before": None, "after": None}
    for line in _read("result").splitlines():
        key, *rest = line.split("\t")
        if key in ("id", "action", "state") and rest:
            out[key] = rest[0]
        elif key == "at" and rest:
            out["at"] = _int(rest[0])
        elif key in ("before", "after") and len(rest) == 2:
            out[key] = {"used": _int(rest[0]), "total": _int(rest[1])}
        elif key == "item" and len(rest) == 4:
            name, state, size, note = rest
            out["items"].append({"key": name, "state": state, "bytes": _int(size), "note": note})
        elif key == "file" and len(rest) == 2:
            out["files"].append({"name": rest[0], "bytes": _int(rest[1])})
        elif key == "check" and len(rest) == 2:
            out["checks"].append({"key": rest[0], "ok": rest[1] == "ok"})
    if not all(out.get(k) for k in ("id", "action", "state", "at")):
        return None
    if out["state"] == "running" and time.time() - out["at"] > _RUNNING_SECONDS:
        out["state"] = "lost"
    return out


def cleanup_state() -> dict[str, Any]:
    """What the console shows: is the cleaner alive, is it busy, what it last reported."""
    now = time.time()
    waiting = _read("request").split()
    pending = len(waiting) == 3 and now - _int(waiting[2]) <= _REQUEST_SECONDS
    result = _result()
    return {
        "online": now - _int(_read("heartbeat").strip()) <= _ALIVE_SECONDS,
        "busy": pending or (result is not None and result["state"] == "running"),
        "pending": waiting[1] if pending else None,
        "result": result,
    }


def request_cleanup(action: Action, preview_id: str | None = None) -> str:
    """Leave one request for the cleaner.

    Args:
        action: ``preview`` only measures; ``clean`` deletes.
        preview_id: for ``clean``, the preview the operator has just read.

    Returns:
        str: the request id.

    Raises:
        Conflict: the cleaner is not installed, or is busy.
        BadRequest: ``clean`` without a recent matching preview.
    """
    state = cleanup_state()
    if not state["online"]:
        raise Conflict("服务器上的清理程序还没有装好，或者已经停了")
    if state["busy"]:
        raise Conflict("正在处理上一次的请求，请稍等")
    if action == "clean":
        last = state["result"]
        if (
            last is None
            or last["id"] != preview_id
            or (last["action"], last["state"]) != ("preview", "done")
            or time.time() - last["at"] > _PREVIEW_SECONDS
        ):
            raise BadRequest("检查结果已经过期，请重新检查一次再清理")
    request_id = uuid.uuid4().hex
    box = _box()
    box.mkdir(parents=True, exist_ok=True)
    temp = box / f"request.{request_id}"
    temp.write_text(f"{request_id} {action} {int(time.time())}\n", encoding="utf-8")
    os.replace(temp, box / "request")
    return request_id
