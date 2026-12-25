"""v3.7.0 后台一键清理：申请的把关，以及宿主机脚本在假 docker 下真跑一遍。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.core.errors import BadRequest, Conflict
from app.services import disk_cleanup

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "disk_cleaner.sh"


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    class _Settings:
        storage_local_root = str(tmp_path)

    monkeypatch.setattr(disk_cleanup, "get_settings", _Settings)
    path = tmp_path / ".ops"
    path.mkdir()
    return path


def _report(box: Path, action: str, state: str, at: float, extra: str = "") -> None:
    (box / "result").write_text(
        f"id\t{'a' * 32}\naction\t{action}\nstate\t{state}\nat\t{int(at)}\n{extra}",
        encoding="utf-8",
    )


def test_a_clean_needs_a_live_cleaner_and_the_preview_just_read(box: Path) -> None:
    now = time.time()
    with pytest.raises(Conflict):
        disk_cleanup.request_cleanup("preview")
    (box / "heartbeat").write_text(str(int(now)))
    for action, state, at, preview in (
        ("preview", "done", now, "b" * 32),
        ("preview", "done", now - 3600, "a" * 32),
        ("clean", "done", now, "a" * 32),
    ):
        _report(box, action, state, at)
        with pytest.raises(BadRequest):
            disk_cleanup.request_cleanup("clean", preview)
    _report(box, "preview", "running", now)
    with pytest.raises(Conflict):
        disk_cleanup.request_cleanup("clean", "a" * 32)

    _report(box, "preview", "done", now, "item\tbackups\tok\t42\t说明\nbefore\t5\t9\n坏行\n")
    result = disk_cleanup.cleanup_state()["result"]
    assert result["items"] == [{"key": "backups", "state": "ok", "bytes": 42, "note": "说明"}]
    assert result["before"] == {"used": 5, "total": 9}
    request_id = disk_cleanup.request_cleanup("clean", "a" * 32)
    assert (box / "request").read_text().split()[:2] == [request_id, "clean"]
    assert disk_cleanup.cleanup_state()["pending"] == "clean"
    with pytest.raises(Conflict):
        disk_cleanup.request_cleanup("preview")


_FAKE_DOCKER = r"""#!/bin/bash
echo "$*" >> "$FAKE/calls"
case "$*" in
  "exec -i kbsite-app sh -c "*) sh -c "${6//\/data\/storage/$FAKE\/storage}" ;;
  "exec -i kbsite-postgres pg_restore --list") cat > /dev/null; [ ! -f "$FAKE/bad_dump" ] ;;
  "exec kbsite-postgres"*) echo 7 ;;
  "builder prune -f"|"image prune -f") printf 'x\nTotal:\t1.5GB\n' ;;
  "system df"*) printf 'Images|9GB (50%%)\nBuild Cache|10.5GB\n' ;;
  "images -f"*) printf 'a\nb\n' ;;
  "exec kbsite-nginx nginx -t"|"exec kbsite-app curl"*) ;;
  *) exit 9 ;;
esac
"""


@pytest.mark.skipif(sys.platform == "win32" or not shutil.which("flock"), reason="需要 Linux")
def test_the_host_script_deletes_only_what_it_should(tmp_path: Path) -> None:
    bin_dir, backups, ops = tmp_path / "bin", tmp_path / "backups", tmp_path / "storage" / ".ops"
    for path in (bin_dir, backups / "stray", ops):
        path.mkdir(parents=True)
    (bin_dir / "docker").write_text(_FAKE_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    script = tmp_path / "disk_cleaner.sh"
    # 只为测试把假 docker 放到最前面；其余照原样执行。
    script.write_text(SCRIPT.read_text("utf-8").replace("export PATH=", f"export PATH={bin_dir}:"))
    shutil.copy(SCRIPT.with_name("prune_server_backups.sh"), tmp_path)
    for n in range(5):
        dump = backups / f"db_2026010{n}.dump"
        dump.write_bytes(b"PGDMP" + b"0" * 2_000_000)
        os.utime(dump, (1_700_000_000 + n * 86400,) * 2)
    (backups / "stray" / "keep.dump").write_text("x")
    (backups / "MANIFEST.txt").write_text("x")
    env = {**os.environ, "FAKE": str(tmp_path), "KBSITE_BACKUPS": str(backups),
           "KBSITE_LOCK": str(tmp_path / "lock")}

    def run(line: str) -> str:
        (ops / "request").write_text(line)
        (ops / "result").unlink(missing_ok=True)
        subprocess.run(["bash", str(script)], env=env, check=True, timeout=60)  # noqa: S603, S607
        assert not (ops / "request").exists()
        return (ops / "result").read_text("utf-8") if (ops / "result").exists() else ""

    def left() -> list[str]:
        return sorted(p.name for p in backups.glob("*.dump"))

    now, uid = int(time.time()), "c" * 32
    for bad in (
        f"{uid} rm {now}",
        f"{uid} clean {now - 900}",
        f"x;id clean {now}",
        f"{uid} clean {now};id",
    ):
        assert run(bad) == ""
    assert len(left()) == 5

    preview = run(f"{uid} preview {now}")
    assert "state\tdone" in preview and "file\tdb_20260100.dump" in preview
    assert "item\tcache\tok\t10500000000" in preview
    assert len(left()) == 5
    assert "prune" not in (tmp_path / "calls").read_text()

    # 最新备份还原不了：一份都不删。
    (tmp_path / "bad_dump").touch()
    assert "item\tbackups\tfail" in run(f"{uid} clean {now}")
    assert len(left()) == 5
    (tmp_path / "bad_dump").unlink()

    cleaned = run(f"{uid} clean {now}")
    assert left() == ["db_20260102.dump", "db_20260103.dump", "db_20260104.dump"]
    assert (backups / "stray" / "keep.dump").exists() and (backups / "MANIFEST.txt").exists()
    assert "item\tcache\tok\t1500000000" in cleaned
    assert [line for line in cleaned.splitlines() if line.startswith("check")] == [
        "check\tdatabase\tok", "check\tcertificate\tok", "check\tsite\tok",
    ]
    calls = (tmp_path / "calls").read_text()
    assert not any(word in calls for word in ("volume", "system prune", "prune -a", "down"))
