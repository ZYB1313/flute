"""V4.0.0 机器人深化课：六种新题型、挑战步、课内 / 跨课传值、深化内容包与闭环.

纯函数部分不连库；闭环部分在真迁移库上装载「机器人互动课」+「深化课」，用内容自带的答案把
6 节新课从头走到交付，验证拟合出的值确实带进了后面的步骤。
"""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services.pbl import admin_ops, judge, kinds_v4
from app.services.pbl.projection import answer_view, public_id, step_view
from app.services.pbl.schema import publish_blockers, validate_micro
from app.services.pbl.sim import resolve_carry
from app.services.pbl.sim.layers import LAYERS
from tests import test_pbl_v230 as base
from tests.test_pbl_robotics_v390 import install_robotics
from tests.test_pbl_v230 import client_for, new_user, open_run

migrated_url = base.migrated_url
factory = base.factory

PACK = admin_ops.bundled_pack("robotics_v2")
BY_CODE = {m["code"]: m for m in PACK["micros"]}
NEW_KINDS = set(kinds_v4.NEW_KINDS)


def normal(code: str) -> dict[str, Any]:
    draft, report = validate_micro(BY_CODE[code])
    assert draft is not None and report.ok, report.errors
    return draft.content


def step_of(code: str, step_id: str) -> dict[str, Any]:
    return next(s for s in normal(code)["steps"] if s["id"] == step_id)


# ---------------------------------------------------------------------------
# 内容包
# ---------------------------------------------------------------------------


def test_deepening_pack_is_clean_and_meets_the_lesson_rules() -> None:
    assert list(BY_CODE) == [
        "robot-pid-1-see", "robot-pid-2-calc", "robot-pid-3-real",
        "robot-ball-1-see", "robot-ball-2-calc", "robot-ball-3-real",
    ]
    # 学生产出：调出的参数（sim）、算出的数、写出的式子、拟合值、诊断结论。
    outputs = {"sim", "calc_verify", "formula_sim", "fit", "diagnose", "numeric"}
    for code, raw in BY_CODE.items():
        draft, report = validate_micro(raw)
        assert draft is not None and not report.errors and not report.warnings, (code, report)
        assert draft.minutes <= 30 and len(draft.scenario_md) <= 700
        assert draft.source_code == "robomaster-univ" and "教学示意值" in draft.scenario_md
        steps = draft.content["steps"]
        assert all(len(s["hints"]) == 4 for s in steps), code
        assert {s["kind"] for s in steps} & outputs, f"{code} 没有学生产出"
        if code.endswith("-see"):
            assert steps[0]["kind"] == "explain", "第①级第一步就是动画，2 分钟内能动手"
    kinds = {s["kind"] for code in BY_CODE for s in normal(code)["steps"]}
    assert NEW_KINDS <= kinds, NEW_KINDS - kinds


def test_paths_point_at_the_new_lessons() -> None:
    paths = {p["code"]: p["items"] for p in PACK["paths"]}
    assert paths["path-robot-pid"] == ["robot-pid-1-see", "robot-pid-2-calc", "robot-pid-3-real"]
    assert paths["path-robot-ball"] == ["robot-ball-1-see", "robot-ball-2-calc", "robot-ball-3-real"]
    for code in ("path-robot-aim", "path-robot-chassis"):
        assert "robot-gimbal-pid" not in paths[code] and "robot-ballistics" not in paths[code]
    assert "robot-pid-1-see" in paths["path-robot-chassis"]
    v1 = admin_ops.bundled_pack("robotics")
    assert len(v1["micros"]) == 8, "v3.9.0 的包原样保留"


def test_layers_catalogue_matches_the_browser() -> None:
    from pathlib import Path

    ts = (Path(__file__).resolve().parents[2] / "frontend/src/sim/layers.ts").read_text(encoding="utf-8")
    for model, table in LAYERS.items():
        assert f"{model}:" in ts
        for layer, label in table.items():
            assert f"{layer}: \"{label}\"" in ts, (model, layer)


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------


def _with_step(code: str, index: int, patch: dict[str, Any]) -> dict[str, Any]:
    raw = copy.deepcopy(BY_CODE[code])
    raw["steps"][index].update(patch)
    return raw


@pytest.mark.parametrize(
    ("code", "index", "patch", "needle"),
    [
        ("robot-pid-1-see", 0, {"frames": [{"caption_md": "只有一帧", "values": {}}]}, "2~12 帧"),
        ("robot-pid-1-see", 0, {"frames": [{"caption_md": "a", "layers": ["nope"]}, {"caption_md": "b"}]}, "不是模型"),
        ("robot-pid-1-see", 0, {"frames": [{"caption_md": "a", "values": {"kp": 999}}, {"caption_md": "b"}]}, "超出模型允许的范围"),
        ("robot-pid-2-calc", 2, {"reference": {"kp": 5, "kd": 0}}, "题目会做不出来"),
        ("robot-pid-2-calc", 3, {"reference_expr": "kp*e"}, "没有达标"),
        ("robot-pid-2-calc", 3, {"variables": ["e", "nope"]}, "不是钩子的输入"),
        ("robot-pid-2-calc", 3, {"reference_expr": "kp*e + __import__"}, "参考式有误"),
        ("robot-pid-3-real", 0, {"tolerance": {"rmse": 0.001}}, "用真实参数都达不到"),
        ("robot-pid-3-real", 0, {"params": [{"id": "K", "min": 0, "max": 600, "start": 300},
                                            {"id": "tau", "min": 0.01, "max": 0.3, "start": 0.12}]},
         "起始参数已经达标"),
        ("robot-pid-3-real", 1, {"fixed": {"tau": {"from": "nope", "default": 0.12}}}, "不是前面任何一步"),
        ("robot-pid-3-real", 2, {"fixes": [{"text": "a", "apply": {"kp": 120}}, {"text": "b", "apply": {"kd": 3}}]},
         "没有一个修法"),
        ("robot-pid-3-real", 2, {"fixed": {"kp": 60, "ki": 0, "kd": 2.5, "u_max": 250, "tau": 0.12,
                                           "target_deg": 90, "load": 20, "duration": 2}}, "已经达标"),
        ("robot-ball-1-see", 2, {"mode": "curve", "curve_x": [0.1, 0.2, 0.3]}, "只支持"),
        ("robot-pid-1-see", 2, {"layers": ["drag_vector"]}, "不是模型"),
    ],
)
def test_validator_catches_broken_new_steps(code: str, index: int, patch: dict[str, Any], needle: str) -> None:
    _draft, report = validate_micro(_with_step(code, index, patch))
    assert any(needle in e for e in report.errors), report.errors


def test_formula_models_validate_and_block_publishing_until_reviewed() -> None:
    raw = copy.deepcopy(BY_CODE["robot-ball-1-see"])
    raw["steps"][3] = {
        "id": "s4", "block": "aim", "kind": "sim", "title": "公式模型实验",
        "prompt_md": "调 k 让终值不超过 1。", "model": "formula",
        "spec": {
            "states": [{"id": "w", "init": "0"}],
            "params": [{"id": "K", "label": "终值", "default": 3, "low": 0, "high": 5}],
            "derivatives": {"w": "(K-w)/0.1"},
            "outputs": [{"id": "w", "label": "转速", "expr": "w"}],
            "metrics": [{"id": "end", "label": "终值", "of": "w", "kind": "final"}],
            "dt": 0.001, "duration": 1,
        },
        "params": [{"id": "K", "min": 0, "max": 5, "step": 0.1, "start": 3}],
        "goals": [{"metric": "end", "op": "<=", "value": 1}],
        "reference": {"K": 0.5},
        "hints": ["a", "b", "c", "d"],
    }
    draft, report = validate_micro(raw)
    assert draft is not None and not report.errors, report.errors
    reasons = publish_blockers(draft, source_status="approved", source_url="https://x")
    assert any("AI 自建的公式模型" in r for r in reasons)
    raw["steps"][3]["spec_reviewed"] = True
    draft, _ = validate_micro(raw)
    assert draft is not None
    assert not publish_blockers(draft, source_status="approved", source_url="https://x")
    view = step_view("robot-ball-1-see", draft.content["steps"][3], block_title="")
    assert view["model"] == "formula" and view["spec"]["outputs"][0]["id"] == "w"


# ---------------------------------------------------------------------------
# 判题（纯函数）
# ---------------------------------------------------------------------------


def test_explain_needs_every_frame_and_the_check() -> None:
    step = step_of("robot-pid-1-see", "s1")
    right = [o["id"] for o in step["check"]["options"] if o["correct"]]
    wrong = [o["id"] for o in step["check"]["options"] if not o["correct"]][:1]
    assert judge.check_step(step, {"seen": 2})["verdict"] == judge.UNREADABLE
    assert judge.check_step(step, {"seen": 5})["verdict"] == judge.UNREADABLE
    out = judge.check_step(step, {"seen": 5, "check": wrong})
    assert out["verdict"] == judge.INCORRECT and out["ask"]
    assert judge.check_step(step, {"seen": 5, "check": right})["verdict"] == judge.CORRECT


def test_calc_verify_accepts_any_correct_derivation_and_reports_the_result() -> None:
    step = step_of("robot-pid-2-calc", "s3")
    assert judge.check_step(step, {"values": {"kp": "41.8", "kd": "1.56"}})["verdict"] == judge.CORRECT
    # 另一条同样正确的推导（ζ 略大、ts 更短）也能过：判的是目标，不是精确值。
    assert judge.check_step(step, {"values": {"kp": "50", "kd": "1.9"}})["verdict"] == judge.CORRECT
    miss = judge.check_step(step, {"values": {"kp": "41.8", "kd": "0"}})
    assert miss["verdict"] == judge.INCORRECT and "模型跑出来" in miss["ask"]
    assert miss["replay"]["values"] == {"kp": 41.8, "kd": 0.0}
    assert "按你算的" in miss["ask"] and "1.56" not in miss["ask"]
    assert judge.check_step(step, {"values": {"kp": "500", "kd": "1"}})["verdict"] == judge.UNREADABLE
    assert judge.check_step(step, {"values": {"kp": "abc", "kd": "1"}})["verdict"] == judge.UNREADABLE


def test_diagnose_recomputes_the_chosen_fix() -> None:
    step = step_of("robot-pid-3-real", "s3")
    cause = [o["id"] for o in step["causes"] if o["correct"]]
    good = next(f["id"] for f in step["fixes"] if f["apply"] == {"ki": 0.0})
    bad = next(f["id"] for f in step["fixes"] if f["apply"] == {"kp": 120.0})
    out = judge.check_step(step, {"cause": cause, "fix": [bad]})
    assert out["verdict"] == judge.INCORRECT and "还是没达到" in out["ask"]
    assert out["replay"]["values"]["kp"] == 120.0
    assert judge.check_step(step, {"cause": cause, "fix": [good]})["verdict"] == judge.CORRECT
    wrong_cause = [o["id"] for o in step["causes"] if not o["correct"]][:1]
    out = judge.check_step(step, {"cause": wrong_cause, "fix": [good]})
    assert out["verdict"] == judge.INCORRECT and "修法本身是管用的" in out["ask"]


def test_formula_sim_runs_every_case_and_explains_the_failure() -> None:
    step = step_of("robot-pid-2-calc", "s4")
    assert judge.check_step(step, {"exprs": ["kp*e + ki*ie - kd*w"]})["verdict"] == judge.CORRECT
    assert judge.check_step(step, {"exprs": ["kp*e-kd*w+ki*ie"]})["verdict"] == judge.CORRECT
    pd = judge.check_step(step, {"exprs": ["kp*e - kd*w"]})
    assert pd["verdict"] == judge.INCORRECT and "大负载" in pd["ask"] and "你的式子给出" in pd["ask"]
    sign = judge.check_step(step, {"exprs": ["kp*e + kd*w"]})
    assert sign["verdict"] == judge.INCORRECT
    zero = judge.check_step(step, {"exprs": ["kp*e/(e-e)"]})
    assert zero["verdict"] == judge.INCORRECT and "算不出数" in zero["ask"]
    bad = judge.check_step(step, {"exprs": ["kp*x"]})
    assert bad["verdict"] == judge.UNREADABLE and "不认识变量" in bad["ask"]
    assert judge.check_step(step, {"exprs": ["__import__('os')"]})["verdict"] == judge.UNREADABLE


def test_fit_judges_against_the_hidden_truth_and_saves_the_value() -> None:
    step = step_of("robot-pid-3-real", "s1")
    assert len(step["data"]) == 14
    out = judge.check_step(step, {"values": {"K": 300, "tau": 0.115}})
    assert out["verdict"] == judge.CORRECT and out["save"] == {"tau": 0.115}
    assert judge.check_step(step, {"values": {"K": 300, "tau": 0.05}})["verdict"] == judge.INCORRECT
    view = step_view("robot-pid-3-real", step, block_title="")
    assert "truth" not in view and "0.12" not in json.dumps(view["fit_params"])
    assert "0.12" in answer_view("robot-pid-3-real", step)


def test_predict_reveal_scores_choice_and_curve() -> None:
    choice = step_of("robot-ball-1-see", "s3")
    right = [o["id"] for o in choice["options"] if o["correct"]]
    reveal = kinds_v4.predict_reveal(choice, right)
    assert reveal is not None and reveal["prediction_ok"] is True
    assert reveal["metrics_after"]["miss_cm"] < reveal["metrics_before"]["miss_cm"]
    curve = step_of("robot-pid-1-see", "s2")
    actual = kinds_v4._sample_curve(curve, {**curve["fixed"], **curve["change"]}, curve["curve_x"])
    assert actual is not None
    ok = kinds_v4.predict_reveal(curve, [[x, y] for x, y in zip(curve["curve_x"], actual, strict=True)])
    flat = kinds_v4.predict_reveal(curve, [0, 0, 0, 0])
    assert ok and ok["prediction_ok"] and flat and not flat["prediction_ok"]
    assert kinds_v4.predict_reveal(curve, [1, 2]) is None


def test_intent_is_required_but_never_blocks() -> None:
    step = step_of("robot-pid-1-see", "s3")
    values = {"values": step["reference"], "trials": 3}
    assert judge.check_step(step, values)["verdict"] == judge.UNREADABLE
    wrong = next(o["id"] for o in step["intent"]["options"] if not o["correct"])
    assert judge.check_step(step, {**values, "intent": [wrong]})["verdict"] == judge.CORRECT


def test_views_never_carry_answers() -> None:
    for code in BY_CODE:
        for step in normal(code)["steps"]:
            view = json.dumps(step_view(code, step, block_title=""), ensure_ascii=False)
            for secret in ('"reference"', '"truth"', '"correct"', '"reference_expr"', '"keywords"', '"sample"'):
                assert secret not in view, (code, step["id"], secret)
            if step["kind"] == "diagnose":
                assert '"apply"' not in view


def test_carry_values_replace_linked_constants() -> None:
    step = step_of("robot-pid-3-real", "s2")
    assert step["fixed"]["tau"] == 0.12 and step["fixed_from"] == {"tau": "tau"}
    assert resolve_carry(step, {"tau": 0.1})["fixed"]["tau"] == 0.1
    assert resolve_carry(step, {})["fixed"]["tau"] == 0.12


def test_normalised_content_round_trips() -> None:
    """Stored content is re-validated on publish: the validator must accept its own output."""
    for code, raw in BY_CODE.items():
        first, report = validate_micro(raw)
        assert first is not None and report.ok
        again = {**raw, "thread": first.content["thread"], "steps": first.content["steps"]}
        second, report2 = validate_micro(again)
        assert second is not None and report2.ok, (code, report2.errors)
        assert second.content["steps"] == first.content["steps"], code


def test_optional_steps_and_clips_validate() -> None:
    raw = copy.deepcopy(BY_CODE["robot-pid-2-calc"])
    raw["steps"][2]["clip"] = {
        "model": "gimbal_pid", "fixed": {"ki": 0},
        "frames": [{"caption_md": "先看 ζ", "values": {"kp": 40}}, {"caption_md": "再看 Kd", "values": {"kd": 1.5}}],
    }
    draft, report = validate_micro(raw)
    assert draft is not None and not report.errors, report.errors
    steps = draft.content["steps"]
    assert steps[4]["optional"] is True and steps[2]["clip"]["frames"][1]["values"] == {"kp": 40, "kd": 1.5}
    view = step_view("robot-pid-2-calc", steps[2], block_title="")
    assert view["clip"]["model"] == "gimbal_pid"
    for s in raw["steps"]:
        s["optional"] = True
    _d, report = validate_micro(raw)
    assert any("不能每一步都是挑战步" in e for e in report.errors)


# ---------------------------------------------------------------------------
# 闭环
# ---------------------------------------------------------------------------


def _pub(code: str, step: dict[str, Any], scope: str, ids: list[str]) -> list[str]:
    return [public_id(code, f"{step['id']}.{scope}", i) for i in ids]


def answers_of(code: str, step: dict[str, Any]) -> list[Any]:
    """The authored answer(s), shaped like the browser's requests (predict needs two)."""
    kind = step["kind"]
    if kind == "choice":
        return [[public_id(code, step["id"], o["id"]) for o in step["options"] if o["correct"]]]
    if kind == "numeric":
        return [{f["id"]: str(f["answer"]) for f in step["fields"]}]
    if kind == "sim":
        answer: dict[str, Any] = {"values": step["reference"], "trials": step["min_trials"]}
        if step.get("intent"):
            good = [o["id"] for o in step["intent"]["options"] if o["correct"]][:1]
            answer["intent"] = _pub(code, step, "intent", good)
        return [answer]
    if kind == "explain":
        out: dict[str, Any] = {"seen": len(step["frames"])}
        if step["check"]:
            out["check"] = _pub(code, step, "check", [o["id"] for o in step["check"]["options"] if o["correct"]])
        return [out]
    if kind == "calc_verify":
        return [{"values": {k: str(v) for k, v in step["reference"].items()}}]
    if kind == "diagnose":
        good = next(f["id"] for f in step["fixes"] if not kinds_v4._fix_run(step, f)[1])
        cause = [o["id"] for o in step["causes"] if o["correct"]]
        return [{"cause": _pub(code, step, "cause", cause), "fix": _pub(code, step, "fix", [good])}]
    if kind == "formula_sim":
        return [{"exprs": step["reference_expr"]}]
    if kind == "fit":
        return [{"values": step["truth"]}]
    if kind == "predict":
        if step["mode"] == "choice":
            pred: Any = _pub(code, step, "prediction", [o["id"] for o in step["options"] if o["correct"]])
        else:
            pred = kinds_v4._sample_curve(step, {**step["fixed"], **step["change"]}, step["curve_x"])
        return [{"prediction": pred}, {"prediction": pred, "explain": step["sample"]}]
    raise AssertionError(kind)


async def install_deepening(client: AsyncClient) -> None:
    await install_robotics(client)
    report = (await client.post("/api/v1/admin/pbl/starter-pack?pack=robotics_v2")).json()["data"]
    assert report["summary"]["invalid"] == 0, report
    rows = (await client.get("/api/v1/admin/pbl/micros?size=100")).json()["data"]["items"]
    fresh = [r["id"] for r in rows if r["code"] in BY_CODE]
    assert len(fresh) == 6
    result = await client.post("/api/v1/admin/pbl/micros/review", json={"ids": fresh, "action": "publish"})
    assert result.json()["data"]["blocked"] == 0, result.text


@pytest.fixture
async def deep(factory: async_sessionmaker[AsyncSession]) -> Any:
    admin = await new_user(factory, admin=True)
    async with client_for(factory, admin) as console:
        await install_deepening(console)
    return await new_user(factory)


async def _thread(client: AsyncClient, code: str, run_id: str) -> None:
    thread = normal(code)["thread"]
    body = {
        "placed": [public_id(code, "thread", b["id"]) for b in thread["blocks"]],
        "excluded": [public_id(code, "thread", d["id"]) for d in thread["decoys"]],
    }
    reply = await client.post(f"/api/v1/pbl/sessions/{run_id}/thread/check", json=body)
    assert reply.json()["data"]["passed"], reply.text


async def walk(client: AsyncClient, code: str, *, skip_optional: bool = False) -> dict[str, Any]:
    run = await open_run(client, code)
    await _thread(client, code, run["id"])
    for step in normal(code)["steps"]:
        if skip_optional and step.get("optional"):
            reply = await client.post(f"/api/v1/pbl/sessions/{run['id']}/steps/{step['id']}/skip")
            assert reply.status_code == 200, reply.text
            continue
        data: dict[str, Any] = {}
        for answer in answers_of(code, step):
            reply = await client.post(
                f"/api/v1/pbl/sessions/{run['id']}/steps/{step['id']}/check", json={"answer": answer}
            )
            data = reply.json()["data"]
        assert data["passed"] and data["verdict"] == "correct", (code, step["id"], data)
    reply = await client.post(
        f"/api/v1/pbl/sessions/{run['id']}/deliver", json={"text": normal(code)["delivery"]["sample"]}
    )
    data = reply.json()["data"]
    assert data["completed"], (code, data)
    return dict(data)


async def test_all_six_deepened_lessons_complete_without_any_model(factory: Any, deep: Any) -> None:
    async with client_for(factory, deep) as client:
        for code in BY_CODE:
            done = await walk(client, code)
            assert done["grade"] == "green", (code, done)
        paths = {p["code"]: p for p in (await client.get("/api/v1/pbl/paths")).json()["data"]["items"]}
        assert paths["path-robot-pid"]["completed"] and paths["path-robot-ball"]["completed"]


async def test_skipping_a_challenge_keeps_the_grade(factory: Any, deep: Any) -> None:
    async with client_for(factory, deep) as client:
        done = await walk(client, "robot-pid-2-calc", skip_optional=True)
        assert done["grade"] == "green"
        run = await open_run(client, "robot-pid-1-see")
        bad = await client.post(f"/api/v1/pbl/sessions/{run['id']}/steps/s1/skip")
        assert bad.status_code in (400, 409)


async def test_fitted_value_flows_into_the_next_step(factory: Any, deep: Any) -> None:
    code = "robot-pid-3-real"
    async with client_for(factory, deep) as client:
        run = await open_run(client, code)
        await _thread(client, code, run["id"])
        reply = await client.post(
            f"/api/v1/pbl/sessions/{run['id']}/steps/s1/check",
            json={"answer": {"values": {"K": 300, "tau": 0.11}}},
        )
        assert reply.json()["data"]["passed"], reply.text
        session = (await client.get(f"/api/v1/pbl/sessions/{run['id']}")).json()["data"]
        s2 = next(s for s in session["steps"] if s["id"] == "s2")
        assert s2["fixed"]["tau"] == 0.11
        assert s2["carried"] == [{"key": "tau", "label": "电机响应时间常数", "unit": "s", "value": 0.11}]


async def test_predict_reveals_first_then_judges_the_sentence(factory: Any, deep: Any) -> None:
    code = "robot-ball-1-see"
    async with client_for(factory, deep) as client:
        run = await open_run(client, code)
        await _thread(client, code, run["id"])
        for step in normal(code)["steps"][:2]:
            for answer in answers_of(code, step):
                await client.post(f"/api/v1/pbl/sessions/{run['id']}/steps/{step['id']}/check", json={"answer": answer})
        step = step_of(code, "s3")
        wrong = _pub(code, step, "prediction", [o["id"] for o in step["options"] if not o["correct"]][:1])
        first = (await client.post(
            f"/api/v1/pbl/sessions/{run['id']}/steps/s3/check", json={"answer": {"prediction": wrong}}
        )).json()["data"]
        assert first["verdict"] == "unreadable" and first["reveal"]["prediction_ok"] is False
        assert "解释" in first["ask"]
        # 看过真实结果再改预测：仍记第一次。
        right = _pub(code, step, "prediction", [o["id"] for o in step["options"] if o["correct"]])
        vague = (await client.post(
            f"/api/v1/pbl/sessions/{run['id']}/steps/s3/check",
            json={"answer": {"prediction": right, "explain": "因为会这样"}},
        )).json()["data"]
        assert vague["verdict"] == "incorrect" and not vague["passed"]
        session = (await client.get(f"/api/v1/pbl/sessions/{run['id']}")).json()["data"]
        s3 = next(s for s in session["steps"] if s["id"] == "s3")
        assert s3["prediction"] == wrong and s3["prediction_ok"] is False
        ok = (await client.post(
            f"/api/v1/pbl/sessions/{run['id']}/steps/s3/check",
            json={"answer": {"prediction": right, "explain": step["sample"]}},
        )).json()["data"]
        assert ok["passed"], ok


async def test_coach_sees_the_new_step_without_answers(factory: Any, deep: Any) -> None:
    from app.api.v1.pbl import _stage_facts
    from app.services.pbl import sessions

    code = "robot-pid-2-calc"
    async with client_for(factory, deep) as client:
        run = await open_run(client, code)
        await _thread(client, code, run["id"])
        for step in normal(code)["steps"][:2]:
            for answer in answers_of(code, step):
                await client.post(f"/api/v1/pbl/sessions/{run['id']}/steps/{step['id']}/check", json={"answer": answer})
    async with factory() as session:
        import uuid

        loaded = await sessions.load_session(session, deep.id, uuid.UUID(run["id"]))
        bundle = await sessions.load_bundle(session, code=code)
        facts = _stage_facts(loaded, bundle)
    assert "先算再验" in facts["current"] and "41.8" not in facts["current"]


async def test_carry_in_brings_a_value_from_an_earlier_lesson(factory: Any, deep: Any) -> None:
    """A lesson may start from the learner's own fitted value of an earlier lesson (else the default)."""
    admin = await new_user(factory, admin=True)
    follow = copy.deepcopy(BY_CODE["robot-pid-2-calc"])
    follow["code"] = "robot-pid-carry-demo"
    follow["carry_in"] = {"tau": {"from_micro": "robot-pid-3-real", "from_key": "tau", "default": 0.08, "label": "你测的 τ"}}
    follow["steps"][2]["fixed"]["tau"] = {"from": "tau", "default": 0.08}
    async with client_for(factory, admin) as console:
        made = (await console.post("/api/v1/admin/pbl/micros", json={"pack": follow})).json()["data"]
        assert made["ok"], made
        await console.post("/api/v1/admin/pbl/micros/review", json={"ids": [made["id"]], "action": "publish"})
    async with client_for(factory, deep) as client:
        early = await open_run(client, "robot-pid-carry-demo")
        assert early["carry"]["tau"] == {"value": 0.08, "from_default": True, "label": "你测的 τ"}
        run = await open_run(client, "robot-pid-3-real")
        await _thread(client, "robot-pid-3-real", run["id"])
        await client.post(f"/api/v1/pbl/sessions/{run['id']}/steps/s1/check", json={"answer": {"values": {"K": 300, "tau": 0.11}}})
        for step in normal("robot-pid-3-real")["steps"][1:]:
            if step.get("optional"):
                await client.post(f"/api/v1/pbl/sessions/{run['id']}/steps/{step['id']}/skip")
                continue
            for answer in answers_of("robot-pid-3-real", step):
                await client.post(f"/api/v1/pbl/sessions/{run['id']}/steps/{step['id']}/check", json={"answer": answer})
        done = await client.post(f"/api/v1/pbl/sessions/{run['id']}/deliver",
                                 json={"text": normal("robot-pid-3-real")["delivery"]["sample"]})
        assert done.json()["data"]["completed"], done.text
        fresh = (await client.post("/api/v1/pbl/micros/robot-pid-carry-demo/sessions", json={"restart": True})).json()["data"]
        assert fresh["carry"]["tau"]["value"] == 0.11 and fresh["carry"]["tau"]["from_default"] is False
