"""V4.0.0 AI 课程工作室：JSON Patch、流水线（大纲 → 全文 → 自检失败 → 自动修复 → 修改 → 模拟学生 → 保存）.

模型调用用脚本化网关；Celery 入队被替换成就地执行，走的是同一个 ``studio.run_job``。
"""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest
from sqlalchemy import func, select

from app.api.v1.admin import pbl_studio as studio_api
from app.models.log import AuditLog
from app.models.pbl import PblAuthoringRevision, PblMicro
from app.services.pbl import admin_ops, studio
from app.services.pbl.studio import PatchError, apply_patch
from tests import test_pbl_v230 as base
from tests.test_pbl_v230 import Gateway, client_for, new_user

migrated_url = base.migrated_url
factory = base.factory

GOOD = copy.deepcopy(next(m for m in admin_ops.bundled_pack("robotics_v2")["micros"] if m["code"] == "robot-pid-2-calc"))
GOOD["code"] = "studio-pid-demo"


def broken() -> dict[str, Any]:
    pack = copy.deepcopy(GOOD)
    pack["steps"][2]["reference"] = {"kp": 5, "kd": 0}  # 自检：题目做不出来
    return pack


# ---------------------------------------------------------------------------
# JSON Patch
# ---------------------------------------------------------------------------


def test_patch_supports_the_rfc_operations_without_touching_the_input() -> None:
    doc = {"a": {"b": [1, 2, 3]}, "c": "x"}
    out = apply_patch(doc, [
        {"op": "replace", "path": "/c", "value": "y"},
        {"op": "add", "path": "/a/b/-", "value": 4},
        {"op": "add", "path": "/a/b/0", "value": 0},
        {"op": "remove", "path": "/a/b/1"},
        {"op": "copy", "from": "/c", "path": "/d"},
        {"op": "move", "from": "/d", "path": "/e~1f"},
        {"op": "test", "path": "/c", "value": "y"},
    ])
    assert out == {"a": {"b": [0, 2, 3, 4]}, "c": "y", "e/f": "y"}
    assert doc == {"a": {"b": [1, 2, 3]}, "c": "x"}


@pytest.mark.parametrize(
    "ops",
    [
        [],
        "nope",
        [{"op": "replace", "path": "/missing", "value": 1}],
        [{"op": "add", "path": "/a/b/9", "value": 1}],
        [{"op": "test", "path": "/c", "value": "other"}],
        [{"op": "explode", "path": "/c"}],
        [{"op": "replace", "path": "", "value": {}}],
        [{"op": "add", "path": "/a/b/01", "value": 1}],
    ],
)
def test_bad_patches_raise_and_apply_nothing(ops: Any) -> None:
    with pytest.raises(PatchError):
        apply_patch({"a": {"b": [1]}, "c": "x"}, ops)


def test_contract_names_every_kind_model_and_layer() -> None:
    text = studio.contract_text()
    for word in ("explain", "calc_verify", "diagnose", "predict", "formula_sim", "fit", "gimbal_pid",
                 "control_law", "pid_terms", "表达式语言"):
        assert word in text


def test_simulated_student_never_sees_answers() -> None:
    views = json.dumps(studio.student_projection(GOOD), ensure_ascii=False)
    for secret in ('"reference"', '"reference_expr"', '"correct"', '"sample"', '"truth"'):
        assert secret not in views


# ---------------------------------------------------------------------------
# 流水线
# ---------------------------------------------------------------------------


@pytest.fixture
def inline(monkeypatch: pytest.MonkeyPatch, factory: Any) -> dict[str, Any]:
    """Run queued jobs immediately with a scripted gateway set by the test."""
    box: dict[str, Any] = {"gateway": Gateway(available=False), "jobs": []}

    def enqueue(session_id: Any, job: str, payload: dict[str, Any] | None = None) -> None:
        box["jobs"].append((session_id, job, payload or {}))

    monkeypatch.setattr(studio_api.pbl_studio_tasks, "enqueue", enqueue)
    return box


async def drain(factory: Any, box: dict[str, Any]) -> None:
    while box["jobs"]:
        session_id, job, payload = box["jobs"].pop(0)
        async with factory() as db:
            await studio.run_job(db, box["gateway"], session_id, job, payload)


def studio_client(factory: Any, user: Any) -> Any:
    client = client_for(factory, user)
    client._transport.app.include_router(studio_api.router, prefix="/api/v1/admin")  # type: ignore[attr-defined]
    return client


OUTLINE = json.dumps({
    "title": "用算的整定云台", "level": "算出", "objectives": ["会算 ζ"], "misconceptions": ["只会试"],
    "knowledge": ["二阶系统"], "steps": [{"kind": "calc_verify", "goal": "算 Kp Kd", "output": "参数"}],
    "reply": "大纲好了",
}, ensure_ascii=False)


async def test_full_pipeline_with_repair_patch_and_save(factory: Any, inline: dict[str, Any]) -> None:
    admin = await new_user(factory, admin=True)
    repair = json.dumps({"patch": [{"op": "replace", "path": "/steps/2/reference", "value": {"kp": 41.8, "kd": 1.56}}],
                         "reply": "参考参数改成能达标的一组"}, ensure_ascii=False)
    change = json.dumps({"patch": [{"op": "replace", "path": "/title", "value": "一次算出 Kp 与 Kd"}],
                         "reply": "标题改了"}, ensure_ascii=False)
    inline["gateway"] = Gateway(
        OUTLINE,
        json.dumps({"pack": broken(), "reply": "第一版"}, ensure_ascii=False),
        repair,
        change,
        "第 3 步我没看懂 ζωn 是什么。",
    )
    async with studio_client(factory, admin) as client:
        await client.post("/api/v1/admin/pbl/starter-pack?pack=robotics")  # 登记内容源 robomaster-univ
        made = (await client.post("/api/v1/admin/pbl/studio/sessions", json={"brief": "教大学生用阻尼比一次算出云台 PID 参数"})).json()["data"]
        sid = made["id"]
        assert made["busy"] is True
        await drain(factory, inline)
        view = (await client.get(f"/api/v1/admin/pbl/studio/sessions/{sid}")).json()["data"]
        assert view["status"] == "outline" and view["outline"]["level"] == "算出" and not view["busy"]

        await client.post(f"/api/v1/admin/pbl/studio/sessions/{sid}/outline", json={"outline": view["outline"]})
        await drain(factory, inline)
        view = (await client.get(f"/api/v1/admin/pbl/studio/sessions/{sid}")).json()["data"]
        assert view["status"] == "ready" and view["report"]["ok"], view["report"]
        assert [r["source"] for r in view["revisions"]] == ["ai", "repair"]
        assert view["revisions"][0]["ok"] is False

        async with factory() as db:
            studio_micros = select(func.count()).select_from(PblMicro).where(PblMicro.origin == "studio")
            assert await db.scalar(studio_micros) == 0, "保存前不写微项目"

        await client.post(f"/api/v1/admin/pbl/studio/sessions/{sid}/messages", json={"text": "标题更直白一点"})
        await drain(factory, inline)
        view = (await client.get(f"/api/v1/admin/pbl/studio/sessions/{sid}")).json()["data"]
        assert view["pack"]["title"] == "一次算出 Kp 与 Kd" and view["current_revision"] == 3

        await client.post(f"/api/v1/admin/pbl/studio/sessions/{sid}/simulate")
        await drain(factory, inline)
        view = (await client.get(f"/api/v1/admin/pbl/studio/sessions/{sid}")).json()["data"]
        assert any(m["role"] == "student" and "ζωn" in m["content"] for m in view["messages"])
        student_call = inline["gateway"].calls[-1][1]["content"]
        assert '"reference"' not in student_call and '"reference_expr"' not in student_call

        reply = await client.post(f"/api/v1/admin/pbl/studio/sessions/{sid}/save")
        assert reply.status_code == 200, reply.text
        saved = reply.json()["data"]
        assert saved["session"]["status"] == "saved"

    async with factory() as db:
        micro = await db.get(PblMicro, __import__("uuid").UUID(saved["micro_id"]))
        assert micro is not None and micro.origin == "studio" and micro.status.value == "pending"
        verbs = (await db.execute(select(AuditLog.detail_json).where(AuditLog.action == "pbl_studio"))).scalars().all()
        actions = {(d or {}).get("action") for d in verbs}
        assert {"create", "confirm_outline", "message", "simulate_student", "save"} <= actions


async def test_patch_falls_back_to_a_full_pack_and_revert_branch_edit(factory: Any, inline: dict[str, Any]) -> None:
    admin = await new_user(factory, admin=True)
    fallback = copy.deepcopy(GOOD)
    fallback["title"] = "整包替换"
    inline["gateway"] = Gateway(
        json.dumps({"patch": [{"op": "replace", "path": "/nope", "value": 1}], "pack": fallback}, ensure_ascii=False)
    )
    async with studio_client(factory, admin) as client:
        sid = (await client.post("/api/v1/admin/pbl/studio/import", json={"pack": GOOD})).json()["data"]["id"]
        await client.post(f"/api/v1/admin/pbl/studio/sessions/{sid}/messages", json={"text": "整体换个标题"})
        await drain(factory, inline)
        view = (await client.get(f"/api/v1/admin/pbl/studio/sessions/{sid}")).json()["data"]
        assert view["pack"]["title"] == "整包替换" and "整包" in view["revisions"][-1]["note"]

        await client.post(f"/api/v1/admin/pbl/studio/sessions/{sid}/edit",
                          json={"block_from": 1, "block_path": "/title"})
        view = (await client.get(f"/api/v1/admin/pbl/studio/sessions/{sid}")).json()["data"]
        assert view["pack"]["title"] == GOOD["title"] and view["revisions"][-1]["source"] == "operator"

        await client.post(f"/api/v1/admin/pbl/studio/sessions/{sid}/revert", json={"n": 2})
        view = (await client.get(f"/api/v1/admin/pbl/studio/sessions/{sid}")).json()["data"]
        assert view["pack"]["title"] == "整包替换" and view["current_revision"] == 4

        fork = (await client.post(f"/api/v1/admin/pbl/studio/sessions/{sid}/branch", json={"n": 1})).json()["data"]
        assert fork["id"] != sid and fork["pack"]["title"] == GOOD["title"] and fork["current_revision"] == 1


async def test_timeouts_and_bad_replies_clear_busy_and_say_so(factory: Any, inline: dict[str, Any]) -> None:
    admin = await new_user(factory, admin=True)
    inline["gateway"] = Gateway(None)
    async with studio_client(factory, admin) as client:
        sid = (await client.post("/api/v1/admin/pbl/studio/sessions", json={"brief": "做一节麦轮底盘的互动课吧"})).json()["data"]["id"]
        busy = await client.post(f"/api/v1/admin/pbl/studio/sessions/{sid}/outline", json={})
        assert busy.status_code == 409
        await drain(factory, inline)
        view = (await client.get(f"/api/v1/admin/pbl/studio/sessions/{sid}")).json()["data"]
        assert not view["busy"] and any("大纲没有生成出来" in m["content"] for m in view["messages"])
        assert view["current_revision"] == 0
        cant_save = await client.post(f"/api/v1/admin/pbl/studio/sessions/{sid}/save")
        assert cant_save.status_code == 400
    async with factory() as db:
        assert await db.scalar(select(func.count()).select_from(PblAuthoringRevision)) == 0


async def test_authored_lessons_round_trip_through_the_studio(factory: Any, inline: dict[str, Any]) -> None:
    """Every v2 lesson imports, self-checks clean, and saves (proves the studio knows all kinds)."""
    admin = await new_user(factory, admin=True)
    async with studio_client(factory, admin) as client:
        await client.post("/api/v1/admin/pbl/starter-pack?pack=robotics")
        for raw in admin_ops.bundled_pack("robotics_v2")["micros"]:
            pack = {**copy.deepcopy(raw), "code": f"{raw['code']}-s"}
            view = (await client.post("/api/v1/admin/pbl/studio/import", json={"pack": pack})).json()["data"]
            assert view["report"]["ok"] and not view["report"]["warnings"], (raw["code"], view["report"])
            saved = await client.post(f"/api/v1/admin/pbl/studio/sessions/{view['id']}/save")
            assert saved.status_code == 200, saved.text


async def test_truncated_full_text_is_retried_once_and_lands(factory: Any, inline: dict[str, Any]) -> None:
    """v4.0.1：整节课的 JSON 被截断时带纠正提示自动再问一次，而不是直接报「格式不对」。"""
    admin = await new_user(factory, admin=True)
    good = json.dumps({"pack": GOOD, "reply": "写好了"}, ensure_ascii=False)
    inline["gateway"] = Gateway(OUTLINE, good[: len(good) // 2], good)
    async with studio_client(factory, admin) as client:
        sid = (await client.post("/api/v1/admin/pbl/studio/sessions", json={"brief": "教大学生用阻尼比一次算出云台 PID 参数"})).json()["data"]["id"]
        await drain(factory, inline)
        view = (await client.get(f"/api/v1/admin/pbl/studio/sessions/{sid}")).json()["data"]
        await client.post(f"/api/v1/admin/pbl/studio/sessions/{sid}/outline", json={"outline": view["outline"]})
        await drain(factory, inline)
        view = (await client.get(f"/api/v1/admin/pbl/studio/sessions/{sid}")).json()["data"]
        assert view["status"] == "ready" and view["current_revision"] == 1, view["messages"]
    retry_prompt = inline["gateway"].calls[2][1]["content"]
    assert "无法解析成完整 JSON" in retry_prompt


async def test_full_text_failure_names_the_reason_and_keeps_the_outline(factory: Any, inline: dict[str, Any]) -> None:
    admin = await new_user(factory, admin=True)
    inline["gateway"] = Gateway(OUTLINE, "我先想想……", "还是没有 JSON")
    async with studio_client(factory, admin) as client:
        sid = (await client.post("/api/v1/admin/pbl/studio/sessions", json={"brief": "教大学生用阻尼比一次算出云台 PID 参数"})).json()["data"]["id"]
        await drain(factory, inline)
        view = (await client.get(f"/api/v1/admin/pbl/studio/sessions/{sid}")).json()["data"]
        await client.post(f"/api/v1/admin/pbl/studio/sessions/{sid}/outline", json={"outline": view["outline"]})
        await drain(factory, inline)
        view = (await client.get(f"/api/v1/admin/pbl/studio/sessions/{sid}")).json()["data"]
        assert view["status"] == "outline" and view["outline"] and not view["busy"]
        last = view["messages"][-1]["content"]
        assert "全文没有生成出来" in last and "截断或格式不对" in last


def test_json_parse_survives_code_fences_inside_values() -> None:
    raw = json.dumps({"pack": {"scenario_md": "示例：\n```python\nprint(1)\n```\n"}, "reply": "ok"}, ensure_ascii=False)
    assert studio._json(raw)["pack"]["scenario_md"].startswith("示例")


def test_studio_worker_uses_a_long_timeout_policy() -> None:
    from app.tasks import pbl_studio_tasks

    policy = pbl_studio_tasks._studio_policy(None)
    assert policy.total >= 300 and policy.first_byte >= 60
    assert studio._TIMEOUT > policy.total
