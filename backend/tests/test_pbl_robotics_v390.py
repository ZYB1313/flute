"""V3.9.0 机器人互动课：仿真模型、互动实验题型、内容包与 PBL 闭环.

两层：纯函数部分（模型、校验、判题、投影、单位）不连库；闭环部分跑在真迁移库上，
用内容自带的参考参数把 8 节课从头走到交付，并验证教练拿到的是服务器复算的结果。
"""

from __future__ import annotations

import copy
import json
import time
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.v1.pbl import _sim_facts
from app.models.pbl import PblMicro
from app.services.pbl import admin_ops, judge
from app.services.pbl.projection import answer_view, public_id, step_view
from app.services.pbl.prompts import COACH_GUARD, coach_prompt, guard_for, load_prompt
from app.services.pbl.schema import domain_of, parse_number, validate_micro
from app.services.pbl.sim import MODELS, evaluate, values_for
from app.services.pbl.sim.core import Lcg
from tests import test_pbl_v230 as base
from tests.test_pbl_v230 import Gateway, client_for, new_user, open_run

# 同一套迁移库与清表夹具：pytest 按名字找夹具，这里把它们挂到本模块。
migrated_url = base.migrated_url
factory = base.factory

ROOT = Path(__file__).resolve().parents[2]
PACK = admin_ops.bundled_pack("robotics")
BY_CODE = {m["code"]: m for m in PACK["micros"]}
VECTORS = ROOT / "frontend" / "src" / "sim" / "__fixtures__" / "sim_vectors.json"


def normal(code: str) -> dict[str, Any]:
    """Normalised content of one robotics micro."""
    draft, report = validate_micro(BY_CODE[code])
    assert draft is not None and report.ok, report.errors
    return draft.content


def sim_steps() -> list[tuple[str, dict[str, Any]]]:
    """Every experiment step in the pack."""
    return [
        (code, step)
        for code in BY_CODE
        for step in normal(code)["steps"]
        if step["kind"] == "sim"
    ]


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


def test_eight_models_are_registered_with_finite_fast_results() -> None:
    """Each model answers its declared metrics, finitely, in milliseconds."""
    assert set(MODELS) == {
        "gimbal_pid",
        "flywheel",
        "ballistics",
        "armor_ranging",
        "predict_shot",
        "mecanum",
        "power_limit",
        "spin_top",
    }
    for model in MODELS.values():
        for values in (model.defaults(), {i.id: i.low for i in model.inputs},
                       {i.id: i.high for i in model.inputs}):
            started = time.perf_counter()
            metrics = model.run(values)
            spent = time.perf_counter() - started
            assert set(metrics) == {m.id for m in model.metrics}, model.id
            assert all(v == v and abs(v) < 1e12 for v in metrics.values()), (model.id, metrics)
            assert spent < 0.2, (model.id, spent)


def test_models_are_deterministic() -> None:
    """Same inputs, same numbers: the server's verdict must be reproducible."""
    for model in MODELS.values():
        values = model.defaults()
        assert model.run(dict(values)) == model.run(dict(values)), model.id


def test_lcg_matches_its_documented_sequence() -> None:
    """The noise generator is the one the TypeScript side reimplements bit for bit."""
    rng = Lcg(7)
    assert rng.state == 7
    first = rng.uniform()
    assert rng.state == (1664525 * 7 + 1013904223) & 0xFFFFFFFF
    assert first == (rng.state + 0.5) / 4294967296.0


def test_physics_sanity() -> None:
    """A few textbook cross-checks, so the models teach the right thing."""
    ball = MODELS["ballistics"]
    vacuum = ball.run({**ball.defaults(), "k_drag": 0.0})
    # 平射 6 m、25 m/s、无阻力：t = 0.24 s，下坠 ½gt² ≈ 28.2 cm。
    assert vacuum["flight_s"] == pytest.approx(0.24, abs=1e-3)
    assert vacuum["miss_cm"] == pytest.approx(-28.22, abs=0.1)
    assert ball.run(ball.defaults())["miss_cm"] < vacuum["miss_cm"]  # 阻力让落点更低

    mec = MODELS["mecanum"]
    strafe = mec.run({**mec.defaults(), "w1": -60, "w2": 60, "w3": 60, "w4": -60})
    assert abs(strafe["end_x"]) < 1e-9 and strafe["end_y"] > 0.9  # 纯左移
    assert strafe["heading_err_deg"] < 1e-9

    rng = MODELS["armor_ranging"]
    exact = rng.run({**rng.defaults(), "top_px": 0.0, "bottom_px": 1000 * 0.125 / 3.5})
    assert exact["err_pct"] == pytest.approx(0.0, abs=1e-9)

    spin = MODELS["spin_top"]
    feedback = spin.run({**spin.defaults(), "kp": 60, "kff": 0})
    both = spin.run({**spin.defaults(), "kp": 60, "kff": 1})
    assert both["max_err_deg"] < feedback["max_err_deg"] / 5  # 前馈把误差压下一个量级


def test_shared_vectors_are_current() -> None:
    """The TS preview is checked against this file; a stale file would check nothing."""
    vectors = json.loads(VECTORS.read_text(encoding="utf-8"))
    assert len(vectors) > 100
    for case in vectors:
        fresh = MODELS[case["model"]].run(case["values"])
        for key, value in case["metrics"].items():
            assert fresh[key] == pytest.approx(value, rel=1e-9, abs=1e-9), (case["why"], key)
    covered = {case["why"].split()[0] for case in vectors if "/" in case["why"]}
    assert covered == {f"{code}/{step['id']}" for code, step in sim_steps()}


# ---------------------------------------------------------------------------
# 内容包
# ---------------------------------------------------------------------------


def test_robotics_pack_validates_clean_and_is_interactive() -> None:
    """Eight micros, no warnings, at least two experiments each, every hint ladder full."""
    assert len(PACK["micros"]) == 8
    for raw in PACK["micros"]:
        draft, report = validate_micro(raw)
        assert draft is not None and report.ok, (raw["code"], report.errors)
        assert not report.warnings, (raw["code"], report.warnings)
        assert draft.subject == "机器人工程" and domain_of(draft.subject) == "engineering"
        assert draft.demo_md and draft.source_ref
        steps = draft.content["steps"]
        assert sum(s["kind"] == "sim" for s in steps) >= 2, raw["code"]
        assert all(len(s["hints"]) == 4 for s in steps)
    assert {p["code"] for p in PACK["paths"]} == {"path-robot-aim", "path-robot-chassis"}
    assert all(set(p["items"]) <= set(BY_CODE) for p in PACK["paths"])


@pytest.mark.parametrize(
    ("code", "step"), sim_steps(), ids=lambda v: v if isinstance(v, str) else v["id"]
)
def test_every_experiment_is_solvable_and_not_trivial(code: str, step: dict[str, Any]) -> None:
    """Reference passes, the starting position does not."""
    _metrics, missed = evaluate(step, step["reference"])
    assert missed == [], (code, step["id"])
    _start, start_missed = evaluate(step, None)
    assert start_missed, (code, step["id"])


def test_hints_never_quote_the_correct_option() -> None:
    """Same discipline as the maths pack."""
    for code in BY_CODE:
        for step in normal(code)["steps"]:
            for option in step.get("options", []):
                if option["correct"]:
                    assert all(option["text"] not in h for h in step["hints"]), (code, step["id"])


# ---------------------------------------------------------------------------
# 校验器：互动实验的内容自检
# ---------------------------------------------------------------------------


def _micro_with(step_patch: dict[str, Any]) -> dict[str, Any]:
    raw = copy.deepcopy(BY_CODE["robot-gimbal-pid"])
    raw["steps"][1] = {**raw["steps"][1], **step_patch}
    return raw


@pytest.mark.parametrize(
    ("patch", "needle"),
    [
        ({"model": "warp_drive"}, "已注册的仿真模型"),
        ({"reference": {"kp": 40, "kd": 0}}, "题目会做不出来"),
        (
            {
                "params": [
                    {"id": "kp", "min": 0, "max": 60, "step": 0.5, "start": 25},
                    {"id": "kd", "min": 0, "max": 4, "step": 0.05, "start": 1.25},
                ]
            },
            "起始参数已经全部达标",
        ),
        ({"params": [{"id": "kp", "min": 0, "max": 999, "start": 5}]}, "超出模型允许的范围"),
        ({"fixed": {"ki": 0, "kp": 3}}, "不能同时让学生调"),
        (
            {"goals": [{"metric": "happiness", "op": "<=", "value": 1}]},
            "应为模型「gimbal_pid」的指标之一",
        ),
        ({"goals": [{"metric": "overshoot_pct", "op": "==", "value": 1}]}, "应为 <= / >= / < / >"),
        ({"min_trials": 0}, "min_trials"),
        ({"reference": None}, "reference"),
    ],
)
def test_validator_catches_broken_experiments(patch: dict[str, Any], needle: str) -> None:
    """Content mistakes surface in the console, not in front of a learner."""
    _draft, report = validate_micro(_micro_with(patch))
    assert any(needle in e for e in report.errors), report.errors


def test_normalised_sim_step_round_trips() -> None:
    """Export re-validates the stored form; it must not drift."""
    content = normal("robot-armor-range")
    raw = copy.deepcopy(BY_CODE["robot-armor-range"])
    raw["steps"] = content["steps"]
    draft, report = validate_micro(raw)
    assert draft is not None and report.ok, report.errors
    assert draft.content["steps"] == content["steps"]


# ---------------------------------------------------------------------------
# 判题与投影
# ---------------------------------------------------------------------------


def test_judge_recomputes_on_the_server_and_reports_own_result() -> None:
    """Correct, incorrect with the learner's own number, unreadable, and the trial gate."""
    step = normal("robot-gimbal-pid")["steps"][1]
    ok = judge.check_step(step, {"values": step["reference"], "trials": 3})
    assert ok["verdict"] == judge.CORRECT

    start = {p["id"]: p["start"] for p in step["params"]}
    bad = judge.check_step(step, {"values": start, "trials": 3})
    assert bad["verdict"] == judge.INCORRECT
    assert bad["wrong"] == ["g1", "g2"]
    assert "你这次是" in bad["ask"] and "%" in bad["ask"]
    assert str(step["reference"]["kd"]) not in bad["ask"]

    few = judge.check_step(step, {"values": step["reference"], "trials": 1})
    assert few["verdict"] == judge.UNREADABLE and "至少试 3 组" in few["ask"]

    for broken in (None, {}, {"values": {"kp": 25}}, {"values": {"kp": 25, "kd": 99}, "trials": 9}):
        assert judge.check_step(step, broken)["verdict"] == judge.UNREADABLE


def test_a_forged_browser_verdict_changes_nothing() -> None:
    """Extra fields the browser might send (its own 'passed' flag) are ignored."""
    step = normal("robot-power-limit")["steps"][2]
    start = {p["id"]: p["start"] for p in step["params"]}
    forged = {"values": start, "trials": 5, "passed": True, "metrics": {"min_buffer_j": 60}}
    assert judge.check_step(step, forged)["verdict"] == judge.INCORRECT


def test_student_view_hides_the_reference_until_revealed() -> None:
    """Goals and constants are the task; the reference parameters are the answer."""
    step = normal("robot-mecanum")["steps"][1]
    face = step_view("robot-mecanum", step, block_title="x")
    flat = json.dumps(face, ensure_ascii=False)
    assert "reference" not in face and "ask" not in json.dumps(face["goals"])
    assert face["model"] == "mecanum" and face["min_trials"] == 3
    assert [p["id"] for p in face["params"]] == ["w1", "w2", "w3", "w4"]
    assert {m["id"] for m in face["metrics"]} >= {"pos_err_m", "heading_err_deg"}
    assert "-63" not in flat
    revealed = answer_view("robot-mecanum", step)
    assert "左前轮：-63rpm" in revealed and "不止这一组" in revealed


def test_coach_facts_carry_the_recomputed_result_not_the_reference() -> None:
    """The coach sees the learner's own numbers, computed on the server."""
    step = normal("robot-spin-top")["steps"][3]
    facts = _sim_facts(step, {"kp": 60, "kff": 0.5})
    assert "前馈比例=0.5" in facts and "服务器算出的结果" in facts
    assert "还没达标：最大指向误差不超过 1°" in facts
    assert "前馈比例=1" not in facts
    assert "他现在的参数" not in _sim_facts(step, None)
    assert "他现在的参数" not in _sim_facts(step, {"kp": 60, "kff": 9})  # 越界不复算


# ---------------------------------------------------------------------------
# 地基：单位、极小数值、工程教练
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "unit", "value"),
    [
        ("30°", "°", 30.0),
        ("30度", "°", 30.0),
        ("0.6MPa", "MPa", 0.6),
        ("4.7k", "", 4700.0),
        ("4.7kΩ", "Ω", 4700.0),
        ("100nF", "F", 1e-7),
        ("15m/s", "m/s", 15.0),
        ("126 rpm", "rpm", 126.0),
        ("25%", "%", 0.25),
        ("3m", "", None),
        ("abc", "°", None),
    ],
)
def test_numbers_accept_units_and_prefixes(text: str, unit: str, value: float | None) -> None:
    """Students write units; the old meaning of % is kept."""
    parsed = parse_number(text, unit)
    if value is None:
        assert parsed is None
    else:
        assert parsed == pytest.approx(value)


def test_tiny_answers_are_not_matched_by_zero() -> None:
    """A 0.1 nF answer with 5 % tolerance must not accept 0."""
    assert not judge.within(0.0, 1e-10, 0.05, "rel")
    assert judge.within(1.02e-10, 1e-10, 0.05, "rel")
    assert judge.within(0.30000000000000004, 0.3, 0.0, "abs")


async def test_engineering_subjects_get_engineering_coaches(factory: Any) -> None:
    """Same personas, engineering voice; the guard is still appended."""
    assert coach_prompt("solving", "机器人工程") == "pbl_coach_eng_solving"
    assert coach_prompt("solving", "高等数学") == "pbl_coach_solving"
    assert guard_for("pbl_coach_eng_modeling") == COACH_GUARD
    async with factory() as session:
        text, version = await load_prompt(session, "pbl_coach_eng_solving")
    assert "调试教练" in text and text.endswith(COACH_GUARD) and version == "1.0.0"


# ---------------------------------------------------------------------------
# 闭环：在真迁移库上把 8 节课走完
# ---------------------------------------------------------------------------


def answer_of(code: str, step: dict[str, Any]) -> Any:
    """The authored answer, shaped like the browser's request."""
    kind = step["kind"]
    if kind == "choice":
        return [public_id(code, step["id"], o["id"]) for o in step["options"] if o["correct"]]
    if kind == "numeric":
        return {f["id"]: str(f["answer"]) for f in step["fields"]}
    if kind == "sim":
        log = [{"values": step["reference"]}] * step["min_trials"]
        return {"values": step["reference"], "trials": step["min_trials"], "log": log}
    raise AssertionError(kind)


async def install_robotics(client: AsyncClient) -> None:
    """Load the robotics pack through the console and publish it."""
    report = (await client.post("/api/v1/admin/pbl/starter-pack?pack=robotics")).json()["data"]
    assert report["summary"]["invalid"] == 0, report
    for source in (await client.get("/api/v1/admin/pbl/sources")).json()["data"]["items"]:
        await client.post(
            f"/api/v1/admin/pbl/sources/{source['id']}/review", json={"action": "approve"}
        )
    rows = (await client.get("/api/v1/admin/pbl/micros?size=100")).json()["data"]["items"]
    assert len(rows) == 8
    result = await client.post(
        "/api/v1/admin/pbl/micros/review",
        json={"ids": [r["id"] for r in rows], "action": "publish"},
    )
    assert result.json()["data"]["blocked"] == 0, result.text


@pytest.fixture
async def robots(factory: async_sessionmaker[AsyncSession]) -> Any:
    """Published robotics library plus one learner."""
    admin = await new_user(factory, admin=True)
    async with client_for(factory, admin) as console:
        await install_robotics(console)
    return await new_user(factory)


async def walk(client: AsyncClient, code: str) -> dict[str, Any]:
    """Start, lay out the thread, run every experiment, deliver."""
    run = await open_run(client, code)
    thread = normal(code)["thread"]
    body = {
        "placed": [public_id(code, "thread", b["id"]) for b in thread["blocks"]],
        "excluded": [public_id(code, "thread", d["id"]) for d in thread["decoys"]],
    }
    reply = await client.post(f"/api/v1/pbl/sessions/{run['id']}/thread/check", json=body)
    assert reply.json()["data"]["passed"], reply.text
    for step in normal(code)["steps"]:
        reply = await client.post(
            f"/api/v1/pbl/sessions/{run['id']}/steps/{step['id']}/check",
            json={"answer": answer_of(code, step)},
        )
        data = reply.json()["data"]
        assert data["passed"] and data["verdict"] == "correct", (code, step["id"], data)
    reply = await client.post(
        f"/api/v1/pbl/sessions/{run['id']}/deliver",
        json={"text": normal(code)["delivery"]["sample"]},
    )
    data = reply.json()["data"]
    assert data["completed"], (code, data)
    return dict(data)


async def test_all_eight_lessons_complete_without_any_model(factory: Any, robots: Any) -> None:
    """The robotics library runs end to end with the AI down, and both paths complete."""
    async with client_for(factory, robots) as client:
        for code in BY_CODE:
            done = await walk(client, code)
            assert done["grade"] == "green", (code, done)
        paths = (await client.get("/api/v1/pbl/paths")).json()["data"]["items"]
        assert {p["code"] for p in paths} == {"path-robot-aim", "path-robot-chassis"}
        assert all(p["completed"] for p in paths)


async def test_experiment_payload_and_failed_attempt(factory: Any, robots: Any) -> None:
    """The open experiment reaches the browser without its reference; a miss counts an attempt."""
    code = "robot-ballistics"
    async with client_for(factory, robots) as client:
        detail = (await client.get(f"/api/v1/pbl/micros/{code}")).text
        assert '"reference"' not in detail
        run = await open_run(client, code)
        thread = normal(code)["thread"]
        await client.post(
            f"/api/v1/pbl/sessions/{run['id']}/thread/check",
            json={
                "placed": [public_id(code, "thread", b["id"]) for b in thread["blocks"]],
                "excluded": [public_id(code, "thread", d["id"]) for d in thread["decoys"]],
            },
        )
        steps = normal(code)["steps"]
        for step in steps[:3]:
            await client.post(
                f"/api/v1/pbl/sessions/{run['id']}/steps/{step['id']}/check",
                json={"answer": answer_of(code, step)},
            )
        session = (await client.get(f"/api/v1/pbl/sessions/{run['id']}")).json()["data"]
        open_step = next(s for s in session["steps"] if not s["locked"] and s["status"] == "open")
        assert open_step["kind"] == "sim" and open_step["model"] == "ballistics"
        assert "reference" not in open_step
        miss = await client.post(
            f"/api/v1/pbl/sessions/{run['id']}/steps/s4/check",
            json={"answer": {"values": {"pitch_deg": 0}, "trials": 2}},
        )
        data = miss.json()["data"]
        assert data["verdict"] == "incorrect" and "你这次是" in data["ask"], data
        assert data["wrong"] == ["g1"]


async def test_coach_on_an_experiment_gets_engineering_voice_and_live_result(
    factory: Any, robots: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The coach request may carry the learner's sliders; the server recomputes the result."""
    monkeypatch.setattr("app.db.session.get_session_factory", lambda: factory)
    code = "robot-spin-top"
    gateway = Gateway("先看前馈比例。")
    async with client_for(factory, robots, gateway) as client:
        run = await open_run(client, code)
        thread = normal(code)["thread"]
        await client.post(
            f"/api/v1/pbl/sessions/{run['id']}/thread/check",
            json={
                "placed": [public_id(code, "thread", b["id"]) for b in thread["blocks"]],
                "excluded": [public_id(code, "thread", d["id"]) for d in thread["decoys"]],
            },
        )
        await client.post(
            f"/api/v1/pbl/sessions/{run['id']}/steps/s1/check",
            json={"answer": answer_of(code, normal(code)["steps"][0])},
        )
        reply = await client.post(
            f"/api/v1/pbl/sessions/{run['id']}/coach",
            json={"question": "为什么误差消不掉？", "sim_values": {"kp": 30}},
        )
        assert reply.status_code == 200, reply.text
    system = gateway.calls[0][0]["content"]
    assert "调试教练" in system
    assert "反馈增益 Kp=30" in system and "服务器算出的结果" in system
    assert "一组能达标的参数" not in system and "前馈比例=1" not in system


async def test_admin_lists_engineering_prompts_separately(factory: Any) -> None:
    """The maths list is unchanged; the engineering coaches have their own tab."""
    admin = await new_user(factory, admin=True)
    async with client_for(factory, admin) as console:
        math = (await console.get("/api/v1/admin/pbl/prompts")).json()["data"]["items"]
        eng = (await console.get("/api/v1/admin/pbl/prompts?domain=engineering")).json()["data"]
        url = "/api/v1/admin/pbl/prompts/pbl_coach_eng_solving"
        body = {
            "version": "1.1.0",
            "content": "新的调试教练说明：先问学生现在哪一条没达标，再问该动哪个参数。",
        }
        created = await console.post(url, json=body)
    assert "pbl_coach_eng_solving" not in {i["name"] for i in math}
    assert {i["name"] for i in eng["items"]} == {
        "pbl_coach_eng_modeling",
        "pbl_coach_eng_solving",
        "pbl_coach_eng_expression",
        "pbl_card_draft_eng",
    }
    assert "pbl_card_draft_eng" not in {i["name"] for i in math}
    guards = {i["name"]: i["guard"] for i in eng["items"]}
    assert all("守则" in g for n, g in guards.items() if n.startswith("pbl_coach_eng_"))
    assert '{"items"' in guards["pbl_card_draft_eng"]
    assert created.status_code == 200, created.text


def test_values_for_layers_defaults_fixed_and_learner() -> None:
    """Defaults < author's fixed < learner's choice; untouched params use their start."""
    step = normal("robot-flywheel-speed")["steps"][3]
    model = MODELS[step["model"]]
    values = values_for(model, step, {"kp": 3})
    assert values["kp"] == 3 and values["tau"] == 0.15 and values["setpoint"] == 24
    assert values["friction"] == model.defaults()["friction"]


async def test_console_lists_sim_models(factory: Any) -> None:
    """Authors see every model's inputs, bounds and metrics, straight from the registry."""
    admin = await new_user(factory, admin=True)
    async with client_for(factory, admin) as console:
        items = (await console.get("/api/v1/admin/pbl/sim-models")).json()["data"]["items"]
    assert {m["id"] for m in items} == set(MODELS)
    gimbal = next(m for m in items if m["id"] == "gimbal_pid")
    kp = next(i for i in gimbal["inputs"] if i["id"] == "kp")
    expected = {"id": "kp", "label": "比例 Kp", "unit": ""}
    expected |= {"default": 5.0, "low": 0.0, "high": 120.0}
    assert kp == expected
    assert {"id": "overshoot_pct", "label": "超调", "unit": "%"} in gimbal["metrics"]


async def test_engineering_drafts_use_the_catalog_and_are_self_checked(factory: Any) -> None:
    """Engineering drafts get the engineering prompt, the model catalog and a robotics example;
    a draft whose reference cannot pass comes back flagged, and nothing is stored."""
    admin = await new_user(factory, admin=True)
    good = copy.deepcopy(BY_CODE["robot-ballistics"])
    good["code"] = "draft-robot-one"
    bad = copy.deepcopy(BY_CODE["robot-ballistics"])
    bad["code"] = "draft-robot-two"
    bad["steps"][3]["reference"] = {"pitch_deg": 12}
    gateway = Gateway(json.dumps({"items": [good, bad]}, ensure_ascii=False))
    brief = "机器人发射机构打远处装甲板总是偏低的真实技术问题。" * 3
    body = {"brief": brief, "count": 2, "domain": "engineering"}
    async with client_for(factory, admin, gateway) as console:
        data = (await console.post("/api/v1/admin/pbl/drafts", json=body)).json()["data"]
    assert [bool(i["errors"]) for i in data["items"]] == [False, True]
    assert any("题目会做不出来" in e for e in data["items"][1]["errors"])
    system, user = gateway.calls[0][0]["content"], gateway.calls[0][1]["content"]
    assert "工程课程设计者" in system and "kind 为 sim" in system
    assert "可用的仿真模型" in user and "gimbal_pid" in user and "overshoot_pct" in user
    assert '"model": "gimbal_pid"' in user  # 示例取机器人包，模型照着学 sim 的字段
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(PblMicro)) == 0


async def test_math_drafts_are_unchanged(factory: Any) -> None:
    """Without a domain the old prompt and the maths example are used."""
    admin = await new_user(factory, admin=True)
    gateway = Gateway(json.dumps({"items": []}))
    body = {"brief": "一个关于检测误报的真实问题。" * 4, "count": 1}
    async with client_for(factory, admin, gateway) as console:
        await console.post("/api/v1/admin/pbl/drafts", json=body)
    system, user = gateway.calls[0][0]["content"], gateway.calls[0][1]["content"]
    assert "大学数学知识点" in system and "可用的仿真模型" not in user
