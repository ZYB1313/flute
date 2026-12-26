#!/usr/bin/env python3
"""Flute 一键更新执行器的状态文件工具（v4.0.1）。

只用 Python 标准库，由 flute-updater.sh 调用。所有写入都是「写临时文件再改名」，
后台页面任何时刻读到的都是一份完整的 JSON，不会读到写了一半的内容。

文件（都在 $FLUTE_UPDATER_DIR/state/ 下，网站容器只读）：
    status.json   当前/最近一次任务的逐步进度、错误说明
    check.json    最近一次「检查更新」的结果（落后几个提交、更新日志、迁移）
    history.json  最近 30 次任务的摘要
    version.json  当前线上版本（提交号、说明、上线时间）
    heartbeat     执行器心跳（后台据此判断执行器是否在线）

用法：
    state.py begin <id> <action> <requested_by>
    state.py step <key> <running|done|failed|skipped> [说明]
    state.py log <一行文字>
    state.py fail <code> <step> [细节]
    state.py finish <done|failed|rolled_back|noop> [给运营看的结论]
    state.py scan <repo> <当前提交> [目标提交] [错误]   生成 check.json
    state.py field <字段> <值>
    state.py version <sha> <subject> <date>
    state.py heartbeat <执行器版本>
    state.py get <字段>              打印 status.json 的某个字段
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(os.environ.get("FLUTE_UPDATER_DIR", "/opt/flute-updater"))
STATE = ROOT / "state"

#: 更新任务的步骤：key、标题、给零基础运营看的一句话说明。
UPDATE_STEPS = [
    ("preflight", "体检", "检查磁盘空间、Docker 和配置文件是否正常。"),
    ("fetch", "获取新代码信息", "从 GitHub 读取最新版本，确认是正常的向前更新。"),
    ("backup", "备份数据", "备份数据库、上传的附件和配置文件，并验证备份可以读取。"),
    ("snapshot", "保存当前版本", "把正在运行的版本留一份，万一新版本有问题可以一键退回。"),
    ("checkout", "下载新代码", "只替换程序文件；数据库、附件、密钥都不在这里，不会被改动。"),
    ("build", "构建新版本", "在服务器上编译新版本，大约 10–25 分钟。这期间网站照常运行。"),
    ("wait_tasks", "等待后台任务", "等正在进行的自建库、课程生成等任务结束，避免中途打断。"),
    ("migrate", "升级数据库结构", "只新增表和字段，不删除数据；失败会整体撤销。网站照常运行。"),
    ("switch", "切换到新版本", "重启网站程序，网站会短暂显示“升级中”约 15–40 秒。"),
    ("verify", "验收", "检查网站能否正常访问，并核对数据条数。"),
]

ROLLBACK_STEPS = [
    ("restore_images", "换回上一版本程序", "把上一版本的程序重新设为当前版本。"),
    ("restore_code", "换回上一版本代码", "代码退回到上一版本。"),
    ("switch", "重启网站", "重启网站程序，网站会短暂显示“升级中”。"),
    ("verify", "验收", "检查网站能否正常访问。"),
]

CHECK_STEPS = [("fetch", "检查 GitHub 上的新版本", "读取最新提交和更新内容，不会改动网站。")]

CLEANUP_STEPS = [("cleanup", "清理构建缓存", "删除编译时留下的临时文件，释放磁盘空间；不涉及任何数据。")]

STEPS_BY_ACTION = {
    "update": UPDATE_STEPS,
    "rollback": ROLLBACK_STEPS,
    "check": CHECK_STEPS,
    "cleanup": CLEANUP_STEPS,
}

#: 错误代码 → 给运营看的标题与建议。site_ok 表示「此时网站是否仍正常运行」。
ERRORS = {
    "busy": ("已有任务在执行", "等当前任务结束后再试。", True),
    "disk": ("服务器磁盘空间不足", "点「清理构建缓存」释放空间后，再点「重试」。", True),
    "docker": ("Docker 没有正常运行", "请联系技术人员检查服务器上的 Docker 服务。", True),
    "config": ("服务器配置文件缺失或有误", "请联系技术人员检查 .env 和 deploy 目录。", True),
    "network": ("连不上 GitHub", "多半是网络暂时不稳定，过几分钟点「重试」即可。", True),
    "history": (
        "GitHub 上的代码历史被改写过",
        "为安全起见已停止，网站未受任何影响。请联系开发者确认后再更新。",
        True,
    ),
    "backup": ("数据备份没有成功", "为安全起见已停止更新，网站未受影响。点「重试」；仍失败请检查磁盘空间。", True),
    "build": ("新版本构建失败", "网站仍是旧版本、正常运行。可以点「重试」；多次失败请把日志发给开发者。", True),
    "migrate": (
        "数据库升级失败",
        "数据库已自动撤销这次升级，网站已恢复到旧版本、数据完好。请把日志发给开发者。",
        True,
    ),
    "nginx": ("新版本的网关配置检查不通过", "已停止切换，网站仍是旧版本、正常运行。请把日志发给开发者。", True),
    "health": (
        "新版本启动后验收不通过",
        "已自动退回旧版本，数据完好。可以点「重试」；多次失败请把日志发给开发者。",
        True,
    ),
    "rollback": (
        "自动退回旧版本时也遇到问题",
        "请立即联系技术人员按操作单处理。数据库备份在 /opt/backups 中。",
        False,
    ),
    "no_previous": ("没有可退回的上一版本", "只有通过一键更新上线过至少一次，才能退回。", True),
    "unknown": ("出现了未预料的错误", "可以点「重试」；仍失败请把日志发给开发者。", True),
}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _read(name: str, default: object) -> object:
    try:
        return json.loads((STATE / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(name: str, data: object) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=STATE, prefix=".tmp-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o644)
    os.replace(tmp, STATE / name)


def _status() -> dict:
    data = _read("status.json", {})
    return data if isinstance(data, dict) else {}


def begin(job_id: str, action: str, requested_by: str) -> None:
    steps = STEPS_BY_ACTION.get(action, [])
    _write(
        "status.json",
        {
            "id": job_id,
            "action": action,
            "state": "running",
            "requested_by": requested_by,
            "started_at": _now(),
            "finished_at": None,
            "current_step": steps[0][0] if steps else None,
            "steps": [
                {"key": k, "label": label, "hint": hint, "status": "pending",
                 "started_at": None, "finished_at": None, "note": ""}
                for k, label, hint in steps
            ],
            "recent_log": [],
            "error": None,
            "conclusion": "",
        },
    )


def step(key: str, status: str, note: str = "") -> None:
    data = _status()
    for item in data.get("steps", []):
        if item["key"] == key:
            item["status"] = status
            if status == "running":
                item["started_at"] = _now()
                data["current_step"] = key
            else:
                item["finished_at"] = _now()
            if note:
                item["note"] = note[:300]
    _write("status.json", data)


def log(line: str) -> None:
    data = _status()
    recent = data.get("recent_log", [])
    recent.append(f"{time.strftime('%H:%M:%S')} {line[:400]}")
    data["recent_log"] = recent[-40:]
    _write("status.json", data)


def fail(code: str, step_key: str, detail: str = "") -> None:
    title, advice, site_ok = ERRORS.get(code, ERRORS["unknown"])
    data = _status()
    data["error"] = {
        "code": code,
        "step": step_key,
        "title": title,
        "advice": advice,
        "site_ok": site_ok,
        "detail": detail[-2000:],
        "retryable": code not in ("history", "no_previous", "rollback"),
    }
    _write("status.json", data)


def finish(state: str, conclusion: str = "") -> None:
    data = _status()
    data["state"] = state
    data["finished_at"] = _now()
    data["conclusion"] = conclusion
    for item in data.get("steps", []):
        if item["status"] == "running":
            item["status"] = "failed" if state in ("failed", "rolled_back") else "done"
    _write("status.json", data)
    history = _read("history.json", [])
    if not isinstance(history, list):
        history = []
    history.insert(
        0,
        {
            "id": data.get("id"),
            "action": data.get("action"),
            "state": state,
            "requested_by": data.get("requested_by"),
            "started_at": data.get("started_at"),
            "finished_at": data["finished_at"],
            "conclusion": conclusion,
            "error": (data.get("error") or {}).get("title"),
            "from_sha": data.get("from_sha"),
            "to_sha": data.get("to_sha"),
        },
    )
    _write("history.json", history[:30])


def _git(repo: str, *args: str) -> str:
    import subprocess

    return subprocess.run(
        ["git", "-C", repo, *args], check=True, capture_output=True, timeout=60,
        # 显式 UTF-8：服务器的 locale 可能是 C/POSIX，提交说明里的中文不能因此读坏。
        encoding="utf-8", errors="replace"
    ).stdout


#: 这些路径变了，说明更新涉及服务器层面的配置，页面上要特别提示。
_INFRA_HINTS = [
    ("deploy/docker-compose", "容器编排配置有变化"),
    ("deploy/nginx/", "网关（nginx）配置有变化"),
    ("deploy/postgres/", "数据库容器配置有变化：执行器不会自动重启数据库，需要技术人员按操作单处理"),
    ("deploy/updater/", "一键更新执行器自身有更新，完成后会自动换用新版执行器"),
    (".env.example", "配置项模板有变化：新功能可能需要在 .env 中补充配置"),
]


def scan(repo: str, current: str, target: str, error: str = "") -> None:
    """Write check.json: what an update from ``current`` to ``target`` would bring."""
    result: dict = {"checked_at": _now(), "error": error or None}
    try:
        result["current"] = _commit(repo, current)
        if target:
            result["latest"] = _commit(repo, target)
            log_out = _git(repo, "log", "--format=%H%x1f%s%x1f%cI%x1f%an", f"{current}..{target}")
            commits = [line.split("\x1f") for line in log_out.splitlines() if line]
            result["behind"] = len(commits)
            result["commits"] = [
                {"sha": c[0], "short": c[0][:7], "subject": c[1], "date": c[2], "author": c[3]}
                for c in commits[:100]
            ]
            added = _git(repo, "diff", "--name-only", "--diff-filter=A", current, target,
                         "--", "backend/alembic/versions")
            result["migrations"] = [Path(p).stem for p in added.splitlines() if p.endswith(".py")]
            changed = _git(repo, "diff", "--name-only", current, target).splitlines()
            result["notices"] = sorted({hint for prefix, hint in _INFRA_HINTS
                                        if any(p.startswith(prefix) for p in changed)})
            result["files_changed"] = len(changed)
    except Exception as exc:  # 检查失败不能把执行器带崩
        result["error"] = result["error"] or f"读取版本信息失败：{exc}"
    _write("check.json", result)


def _commit(repo: str, sha: str) -> dict:
    out = _git(repo, "log", "-1", "--format=%H%x1f%s%x1f%cI", sha).strip().split("\x1f")
    return {"sha": out[0], "short": out[0][:7], "subject": out[1], "date": out[2]}


def set_field(key: str, value: str) -> None:
    data = _status()
    data[key] = value
    _write("status.json", data)


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    cmd, args = argv[0], argv[1:]
    if cmd == "begin":
        begin(args[0], args[1], args[2] if len(args) > 2 else "")
    elif cmd == "step":
        step(args[0], args[1], args[2] if len(args) > 2 else "")
    elif cmd == "log":
        log(" ".join(args))
    elif cmd == "fail":
        fail(args[0], args[1], args[2] if len(args) > 2 else "")
    elif cmd == "finish":
        finish(args[0], args[1] if len(args) > 1 else "")
    elif cmd == "field":
        set_field(args[0], args[1])
    elif cmd == "scan":
        scan(args[0], args[1], args[2] if len(args) > 2 else "", args[3] if len(args) > 3 else "")
    elif cmd == "version":
        _write("version.json", {"sha": args[0], "short": args[0][:7], "subject": args[1],
                                "committed_at": args[2], "deployed_at": _now()})
    elif cmd == "heartbeat":
        STATE.mkdir(parents=True, exist_ok=True)
        _write("heartbeat.json", {"at": int(time.time()), "version": args[0] if args else ""})
    elif cmd == "get":
        value = _status().get(args[0])
        print("" if value is None else value)
    else:
        print(f"unknown command: {cmd}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
