"""One-click site update: the web side of the host updater (v4.0.1).

网站容器从不直接操作服务器。它和宿主机上的「一键更新执行器」
（deploy/updater/flute-updater.sh，systemd 常驻）只通过一个共享目录交换文件::

    /data/updater/requests/   网站可写：放一张申请单 <id>.json（action + id + 发起人）
    /data/updater/state/      只读：status / check / history / version / heartbeat（均为 .json）
    /data/updater/logs/       只读：每个任务的完整日志 <id>.log

执行器只接受 check / update / rollback / cleanup 四种动作，更新目标永远是 GitHub 上
main 分支的最新提交——网站这一侧即使被攻破，也无法让服务器部署别的东西。
"""

from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
import time
from pathlib import Path
from typing import Any, Final

from app.core.errors import BadRequest, Conflict, ServiceUnavailable

__all__ = ["ACTIONS", "overview", "read_log", "submit", "updater_root"]

ACTIONS: Final[frozenset[str]] = frozenset({"check", "update", "rollback", "cleanup"})
#: 心跳超过这么多秒没更新，就认为执行器离线（执行器每 3 秒一次，长任务期间每 20 秒一次）。
HEARTBEAT_STALE_SECONDS: Final[int] = 90
_JOB_ID = re.compile(r"[a-z0-9\-]{8,40}")
_LOG_TAIL_LINES: Final[int] = 400


def updater_root() -> Path:
    """Where the shared directory is mounted inside the container."""
    return Path(os.environ.get("FLUTE_UPDATER_MOUNT", "/data/updater"))


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _heartbeat(root: Path) -> dict[str, Any]:
    beat = _read_json(root / "state" / "heartbeat.json", None)
    if not isinstance(beat, dict) or not isinstance(beat.get("at"), int | float):
        return {"installed": (root / "requests").is_dir() and (root / "state").is_dir(),
                "online": False, "age_seconds": None, "version": None}
    age = max(0, int(time.time() - beat["at"]))
    return {"installed": True, "online": age <= HEARTBEAT_STALE_SECONDS,
            "age_seconds": age, "version": beat.get("version")}


def _pending(root: Path) -> list[str]:
    try:
        return sorted(p.stem for p in (root / "requests").glob("*.json"))
    except OSError:
        return []


def overview() -> dict[str, Any]:
    """Everything the admin page renders, in one read."""
    root = updater_root()
    status = _read_json(root / "state" / "status.json", None)
    history = _read_json(root / "state" / "history.json", [])
    return {
        "executor": _heartbeat(root),
        "status": status if isinstance(status, dict) else None,
        "check": _read_json(root / "state" / "check.json", None),
        "version": _read_json(root / "state" / "version.json", None),
        "history": history[:20] if isinstance(history, list) else [],
        "pending": _pending(root),
        "build_sha": os.environ.get("BUILD_SHA") or None,
    }


def _busy(view: dict[str, Any]) -> bool:
    status = view.get("status") or {}
    return bool(view["pending"]) or status.get("state") == "running"


def submit(action: str, *, requested_by: str) -> str:
    """Drop one request file for the host updater; returns the job id.

    Raises:
        BadRequest: unknown action.
        ServiceUnavailable: the updater is not installed or not running.
        Conflict: a job is already queued or running.
    """
    if action not in ACTIONS:
        raise BadRequest("不支持的操作")
    root = updater_root()
    view = overview()
    executor = view["executor"]
    if not executor["installed"]:
        raise ServiceUnavailable("服务器上还没有安装一键更新执行器，请按上线操作单安装后再试")
    if not executor["online"]:
        raise ServiceUnavailable(
            "一键更新执行器没有响应（可能服务器刚重启或执行器已停止）。"
            "请在服务器上执行：sudo bash scripts/install_updater.sh --status"
        )
    if _busy(view):
        raise Conflict("已有任务在排队或执行中，请等它结束后再操作")

    job_id = f"{action[:3]}-{time.strftime('%m%d%H%M%S')}-{secrets.token_hex(3)}"
    assert _JOB_ID.fullmatch(job_id)
    who = re.sub(r"[^\w@.\-]", "", requested_by)[:80] or "-"
    body = json.dumps({"id": job_id, "action": action, "requested_by": who,
                       "requested_at": int(time.time())}, ensure_ascii=False)
    requests_dir = root / "requests"
    # 先写 .tmp 再改名：执行器只认 *.json，永远读不到写了一半的申请单。
    fd, tmp = tempfile.mkstemp(dir=requests_dir, prefix=".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
        os.chmod(tmp, 0o644)
        os.replace(tmp, requests_dir / f"{job_id}.json")
    except OSError as exc:
        Path(tmp).unlink(missing_ok=True)
        raise ServiceUnavailable(f"无法提交申请（共享目录不可写）：{exc.strerror or exc}") from exc
    return job_id


def read_log(job_id: str) -> str:
    """The tail of one job's full log; empty when it does not exist."""
    if not _JOB_ID.fullmatch(job_id):
        raise BadRequest("任务编号格式不对")
    path = updater_root() / "logs" / f"{job_id}.log"
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(lines[-_LOG_TAIL_LINES:])
