"""v4.0.1 一键更新：网站一侧只提交申请、读进度，并对重启类操作二次确认。

宿主机执行器本身的流程测试在 deploy/updater/tests/run.sh（用假 docker 真跑一遍）。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_admin_context
from app.api.v1.admin import updates as updates_api
from app.core.deps import get_db
from app.core.errors import BadRequest, Conflict, ServiceUnavailable, register_exception_handlers
from app.core.security import hash_password
from app.services import site_update
from tests import test_pbl_v230 as base
from tests.test_pbl_v230 import new_user
from tests.test_stage_p1_4_rag import _auth_context

migrated_url = base.migrated_url
factory = base.factory


def client_for(factory: Any, user: Any) -> AsyncClient:
    """An ASGI client acting as ``user`` against just the updates routes."""
    app = FastAPI()
    register_exception_handlers(app)

    async def _db() -> Any:
        async with factory() as session:
            yield session

    auth = _auth_context(user)
    app.dependency_overrides[get_admin_context] = lambda: auth
    app.dependency_overrides[get_db] = _db
    app.include_router(updates_api.router, prefix="/api/v1/admin")
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("FLUTE_UPDATER_MOUNT", str(tmp_path))
    for sub in ("requests", "state", "logs"):
        (tmp_path / sub).mkdir()
    return tmp_path


def _beat(box: Path, age: int = 0) -> None:
    beat = {"at": int(time.time()) - age, "version": "4.0.1"}
    (box / "state" / "heartbeat.json").write_text(json.dumps(beat))


def _status(box: Path, **fields: Any) -> None:
    body = {"id": "upd-1", "action": "update", **fields}
    (box / "state" / "status.json").write_text(json.dumps(body))


def test_not_installed_and_offline_are_reported_plainly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLUTE_UPDATER_MOUNT", str(tmp_path / "missing"))
    assert site_update.overview()["executor"] == {
        "installed": False, "online": False, "age_seconds": None, "version": None
    }
    with pytest.raises(ServiceUnavailable, match="还没有安装"):
        site_update.submit("check", requested_by="a@b.c")

    monkeypatch.setenv("FLUTE_UPDATER_MOUNT", str(tmp_path))
    for sub in ("requests", "state", "logs"):
        (tmp_path / sub).mkdir()
    _beat(tmp_path, age=600)
    view = site_update.overview()["executor"]
    assert view["installed"] and not view["online"]
    with pytest.raises(ServiceUnavailable, match="没有响应"):
        site_update.submit("check", requested_by="a@b.c")


def test_submit_writes_one_whitelisted_request_and_refuses_while_busy(box: Path) -> None:
    _beat(box)
    with pytest.raises(BadRequest):
        site_update.submit("deploy", requested_by="a@b.c")
    job_id = site_update.submit("update", requested_by="ad<min>@example.com; rm -rf /")
    files = list((box / "requests").iterdir())
    assert [f.name for f in files] == [f"{job_id}.json"], "只留下一张 .json，没有残留临时文件"
    body = json.loads(files[0].read_text(encoding="utf-8"))
    assert body["action"] == "update" and body["id"] == job_id
    assert body["requested_by"] == "admin@example.comrm-rf", "发起人只保留安全字符"
    with pytest.raises(Conflict):
        site_update.submit("check", requested_by="a@b.c")

    files[0].unlink()
    _status(box, state="running")
    with pytest.raises(Conflict):
        site_update.submit("check", requested_by="a@b.c")
    _status(box, state="failed")
    assert site_update.submit("check", requested_by="a@b.c").startswith("che-")


def test_log_reading_rejects_path_tricks(box: Path) -> None:
    (box / "logs" / "upd-0000000001.log").write_text("\n".join(f"line {i}" for i in range(1000)))
    text = site_update.read_log("upd-0000000001")
    assert text.splitlines()[0] == "line 600" and text.splitlines()[-1] == "line 999"
    assert site_update.read_log("upd-does-not-exist") == ""
    for evil in ("../../etc/passwd", "upd-1/../../x", "UPD-0000000001"):
        with pytest.raises(BadRequest):
            site_update.read_log(evil)


async def test_update_needs_the_password_and_never_answers_401(factory: Any, box: Path) -> None:
    _beat(box)
    admin = await new_user(factory, admin=True)
    admin.password_hash = hash_password("correct horse battery")
    async with client_for(factory, admin) as client:
        view = (await client.get("/api/v1/admin/updates")).json()["data"]
        assert view["executor"]["online"] and view["confirm_with"] == "password"

        wrong = await client.post("/api/v1/admin/updates/update", json={"password": "nope"})
        assert wrong.status_code == 400, "密码错用 400：401 会让后台前端当成登录失效踢人"
        assert "密码不正确" in wrong.json()["msg"]
        assert not list((box / "requests").iterdir())

        right = await client.post(
            "/api/v1/admin/updates/update", json={"password": "correct horse battery"}
        )
        assert right.status_code == 200, right.text
        assert list((box / "requests").iterdir())

        again = await client.post("/api/v1/admin/updates/check")
        assert again.status_code == 409

        (box / "logs" / f"{right.json()['data']['job_id']}.log").write_text("构建 app …")
        log = await client.get(f"/api/v1/admin/updates/logs/{right.json()['data']['job_id']}")
        assert log.json()["data"]["text"] == "构建 app …"


async def test_check_and_cleanup_need_no_confirmation(factory: Any, box: Path) -> None:
    _beat(box)
    admin = await new_user(factory, admin=True)
    async with client_for(factory, admin) as client:
        made = await client.post("/api/v1/admin/updates/check")
        assert made.status_code == 200 and made.json()["data"]["job_id"].startswith("che-")
        for f in (box / "requests").iterdir():
            f.unlink()
        made = await client.post("/api/v1/admin/updates/cleanup")
        assert made.status_code == 200
