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
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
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
    monkeypatch.setattr(studio, "_PART_RETRY_PAUSE", 0.0)  # v4.9.0 自动再试不在测试里干等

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
    "knowledge": ["二阶系统"], "steps": [{"kind": s["kind"], "goal": s["title"], "output": "参数"} for s in GOOD["steps"]],
    "reply": "大纲好了",
}, ensure_ascii=False)


FRAME = json.dumps({"pack": {k: v for k, v in GOOD.items() if k != "steps"}, "reply": "框架好了"}, ensure_ascii=False)


def step_replies(pack: dict[str, Any], fix: dict[int, Any] | None = None) -> list[str]:
    """One scripted reply per step; ``fix[i]`` is the extra rewrite asked for after a failed self-check."""
    out: list[str] = []
    for index, step in enumerate(pack["steps"]):
        out.append(json.dumps({"step": step}, ensure_ascii=False))
        if fix and index in fix:
            out.append(json.dumps({"step": fix[index]}, ensure_ascii=False))
    return out


class Upstream(Gateway):
    """Scripted like the real gateway: ERROR events carry ``text``; a reply may break half-way."""

    def __init__(self, *replies: Any, reject_above: int | None = None) -> None:
        super().__init__(*replies)
        self.reject_above = reject_above
        self.limits: list[int | None] = []

    async def stream(self, *, messages: Any, max_tokens: int | None = None, **_: Any) -> Any:
        self.limits.append(max_tokens)
        if self.reject_above is not None and (max_tokens or 0) > self.reject_above:
            yield GatewayEvent(kind=GatewayEventKind.ERROR, text="AI 服务暂时不可用，请稍后再试")
            return
        self.calls.append(list(messages))
        reply = self.replies.pop(0) if self.replies else None
        if reply is None:
            yield GatewayEvent(kind=GatewayEventKind.ERROR, text="AI 服务暂时不可用，请稍后再试")
            return
        broken_off = isinstance(reply, tuple)
        yield GatewayEvent(kind=GatewayEventKind.DELTA, text=reply[0] if broken_off else reply)
        if broken_off:
            yield GatewayEvent(kind=GatewayEventKind.ERROR, text="回答中断，请点击重试")
        else:
            yield GatewayEvent(kind=GatewayEventKind.DONE)


async def write_lesson(factory: Any, inline: dict[str, Any], client: Any) -> tuple[str, dict[str, Any]]:
    """Brief → outline → confirm; returns the session id and its view."""
    made = await client.post("/api/v1/admin/pbl/studio/sessions", json={"brief": "教大学生用阻尼比一次算出云台 PID 参数"})
    sid = made.json()["data"]["id"]
    await drain(factory, inline)
    return sid, await confirm(factory, inline, client, sid)


async def confirm(factory: Any, inline: dict[str, Any], client: Any, sid: str) -> dict[str, Any]:
    url = f"/api/v1/admin/pbl/studio/sessions/{sid}"
    outline = (await client.get(url)).json()["data"]["outline"]
    await client.post(f"{url}/outline", json={"outline": outline})
    await drain(factory, inline)
    return (await client.get(url)).json()["data"]


async def test_full_pipeline_with_repair_patch_and_save(factory: Any, inline: dict[str, Any]) -> None:
    admin = await new_user(factory, admin=True)
    repair = json.dumps({"patch": [{"op": "replace", "path": "/steps/2/reference", "value": {"kp": 41.8, "kd": 1.56}}],
                         "reply": "参考参数改成能达标的一组"}, ensure_ascii=False)
    change = json.dumps({"patch": [{"op": "replace", "path": "/title", "value": "一次算出 Kp 与 Kd"}],
                         "reply": "标题改了"}, ensure_ascii=False)
    inline["gateway"] = Gateway(
        OUTLINE,
        FRAME,
        *step_replies(broken(), fix={2: broken()["steps"][2]}),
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


async def test_every_reply_cut_off_by_a_small_output_limit_still_lands(factory: Any, inline: dict[str, Any]) -> None:
    """客户报的问题：模型单次输出上限小，每次都断在半路。断了就接着写，不从头再来。"""
    admin = await new_user(factory, admin=True)
    replies: list[str] = []
    for whole in [OUTLINE, FRAME, *step_replies(GOOD)]:
        third = len(whole) // 3
        # 三种接法都要能接上：原样接、重复几个字再接、带代码块围栏接。
        replies += [whole[:third], whole[third - 12 : 2 * third], "```json\n" + whole[2 * third :]]
    inline["gateway"] = Upstream(*replies)
    async with studio_client(factory, admin) as client:
        _sid, view = await write_lesson(factory, inline, client)
    assert view["status"] == "ready" and view["report"]["ok"], view["messages"]
    assert view["pack"]["steps"] == GOOD["steps"] and view["pack"]["scenario_md"] == GOOD["scenario_md"]
    assert inline["gateway"].calls[1][2]["role"] == "assistant"


async def test_a_failure_half_way_keeps_finished_steps_and_resumes(factory: Any, inline: dict[str, Any]) -> None:
    admin = await new_user(factory, admin=True)
    steps = step_replies(GOOD)
    # 第 3 步：写到一半断线，续写、重问全部失败。
    inline["gateway"] = Upstream(OUTLINE, FRAME, *steps[:2], (steps[2][:80],))
    async with studio_client(factory, admin) as client:
        sid, view = await write_lesson(factory, inline, client)
        assert view["status"] == "outline" and not view["busy"] and view["current_revision"] == 0
        assert "写到第 3 步时停下了" in view["messages"][-1]["content"]
        assert "截断" not in view["messages"][-1]["content"], "断线不能再说成格式不对"
        assert "draft" not in view["progress"]

        inline["gateway"] = Upstream(*steps[2:])
        view = await confirm(factory, inline, client, sid)
    assert view["status"] == "ready" and view["pack"]["steps"] == GOOD["steps"], view["messages"]
    assert len(inline["gateway"].calls) == len(steps) - 2, "前两步不重写"


async def test_the_output_ceiling_steps_down_once_per_job(factory: Any, inline: dict[str, Any]) -> None:
    admin = await new_user(factory, admin=True)
    inline["gateway"] = Upstream(OUTLINE, FRAME, *step_replies(GOOD), reject_above=8000)
    async with studio_client(factory, admin) as client:
        _sid, view = await write_lesson(factory, inline, client)
    assert view["status"] == "ready", view["messages"]
    # 大纲、全文两个任务各撞一次 16000，之后都直接用 8000。
    assert inline["gateway"].limits.count(16000) == 2


async def test_a_killed_worker_does_not_lock_the_session(factory: Any, inline: dict[str, Any]) -> None:
    admin = await new_user(factory, admin=True)
    inline["gateway"] = Upstream(OUTLINE)
    async with studio_client(factory, admin) as client:
        made = await client.post("/api/v1/admin/pbl/studio/sessions", json={"brief": "教大学生用阻尼比一次算出云台 PID 参数"})
        sid = made.json()["data"]["id"]
        await drain(factory, inline)
        url = f"/api/v1/admin/pbl/studio/sessions/{sid}"
        await client.post(f"{url}/outline", json={})
        assert (await client.get(url)).json()["data"]["busy"] is True
        async with factory() as db:
            row = await studio._session(db, __import__("uuid").UUID(sid))
            row.progress = {**row.progress, "at": "2020-01-01T00:00:00+00:00"}
            await db.commit()
        view = (await client.get(url)).json()["data"]
        assert view["busy"] is False and view["status"] == "outline"
        assert (await client.post(f"{url}/outline", json={})).status_code == 200


async def test_full_text_failure_names_the_reason_and_keeps_the_outline(
    factory: Any, inline: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = await new_user(factory, admin=True)
    monkeypatch.setattr(studio, "_PART_RETRY_PAUSE", 0.0)
    # v4.9.0：格式重试 2 次 × 整段自动再试 1 次 = 6 次都拿不到 JSON 才放弃。
    bad = ["我先想想……"] + ["还是没有 JSON"] * 5
    inline["gateway"] = Gateway(OUTLINE, *bad)
    async with studio_client(factory, admin) as client:
        sid = (await client.post("/api/v1/admin/pbl/studio/sessions", json={"brief": "教大学生用阻尼比一次算出云台 PID 参数"})).json()["data"]["id"]
        await drain(factory, inline)
        view = (await client.get(f"/api/v1/admin/pbl/studio/sessions/{sid}")).json()["data"]
        await client.post(f"/api/v1/admin/pbl/studio/sessions/{sid}/outline", json={"outline": view["outline"]})
        await drain(factory, inline)
        view = (await client.get(f"/api/v1/admin/pbl/studio/sessions/{sid}")).json()["data"]
        assert view["status"] == "outline" and view["outline"] and not view["busy"]
        last = view["messages"][-1]["content"]
        assert "全文没有生成出来" in last and "不完整或格式不对" in last
        assert not inline["gateway"].replies  # 六次都用上了


@pytest.mark.asyncio
async def test_frame_failure_is_retried_once_automatically(
    factory: Any, inline: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """v4.9.0：框架整轮失败后自动再来一轮，第二轮写成了就接着写步骤，不用运营再点。"""
    admin = await new_user(factory, admin=True)
    monkeypatch.setattr(studio, "_PART_RETRY_PAUSE", 0.0)
    calls: list[str] = []
    real = studio._write_frame

    async def flaky(db: Any, gateway: Any, row: Any) -> tuple[dict[str, Any], str]:
        calls.append("frame")
        if len(calls) == 1:
            return {}, "truncated"
        return await real(db, gateway, row)

    monkeypatch.setattr(studio, "_write_frame", flaky)
    inline["gateway"] = Gateway(OUTLINE, "没有 JSON")  # 第二轮起的回复用完后报错，只看框架是否被重试
    async with studio_client(factory, admin) as client:
        sid = (await client.post("/api/v1/admin/pbl/studio/sessions", json={"brief": "教大学生用阻尼比一次算出云台 PID 参数"})).json()["data"]["id"]
        await drain(factory, inline)
        view = (await client.get(f"/api/v1/admin/pbl/studio/sessions/{sid}")).json()["data"]
        await client.post(f"/api/v1/admin/pbl/studio/sessions/{sid}/outline", json={"outline": view["outline"]})
        await drain(factory, inline)
    assert calls == ["frame", "frame"]


def test_json_parse_tolerates_raw_newlines_latex_and_trailing_commas() -> None:
    assert studio._json('{"a":"第一行\n第二行",}') == {"a": "第一行\n第二行"}
    assert studio._json('{"a":"$\\frac{1}{2}$\n$\\zeta$"}')["a"] == "$\\frac{1}{2}$\n$\\zeta$"


def test_json_parse_survives_code_fences_inside_values() -> None:
    raw = json.dumps({"pack": {"scenario_md": "示例：\n```python\nprint(1)\n```\n"}, "reply": "ok"}, ensure_ascii=False)
    assert studio._json(raw)["pack"]["scenario_md"].startswith("示例")


def test_studio_worker_uses_a_long_timeout_policy() -> None:
    from app.tasks import pbl_studio_tasks

    policy = pbl_studio_tasks._studio_policy(None)
    assert policy.total >= 300 and policy.first_byte >= 60
    assert studio._TIMEOUT > policy.total


async def test_long_author_job_relays_in_segments(
    factory: Any, inline: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """v4.9.0：写得太久时存好进度、重新排队接着写；每段至少写成一块，最后是完整的一版。"""
    admin = await new_user(factory, admin=True)
    monkeypatch.setattr(studio, "_JOB_BUDGET_SECONDS", -1.0)  # 每写成一块就接力一次
    # 框架省掉了 pack 外壳：也要认得出来。
    bare_frame = json.dumps({k: v for k, v in GOOD.items() if k != "steps"}, ensure_ascii=False)
    inline["gateway"] = Gateway(OUTLINE, bare_frame, *step_replies(GOOD))
    jobs: list[str] = []
    async with studio_client(factory, admin) as client:
        sid = (await client.post("/api/v1/admin/pbl/studio/sessions", json={"brief": "教大学生用阻尼比一次算出云台 PID 参数"})).json()["data"]["id"]
        await drain(factory, inline)
        view = (await client.get(f"/api/v1/admin/pbl/studio/sessions/{sid}")).json()["data"]
        await client.post(f"/api/v1/admin/pbl/studio/sessions/{sid}/outline", json={"outline": view["outline"]})
        while inline["jobs"]:
            session_id, job, payload = inline["jobs"].pop(0)
            jobs.append(job)
            async with factory() as db:
                await studio.run_job(db, inline["gateway"], session_id, job, payload)
        view = (await client.get(f"/api/v1/admin/pbl/studio/sessions/{sid}")).json()["data"]
    assert jobs == ["author"] * (len(GOOD["steps"]) + 1)  # 框架一段 + 每步一段
    assert view["status"] == "ready" and not view["busy"]
    assert len(view["pack"]["steps"]) == len(GOOD["steps"])
