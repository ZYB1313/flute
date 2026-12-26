"""Student-facing views of a micro: field-by-field allow-lists.

这里是「答案不出服务端」的唯一闸口。写法是**列出能给的**，而不是删掉不能给的：
内容格式以后加字段时，忘了改这里的后果是学生少看到一个字段，而不是多看到答案。

卡片与选项的 id 也要换掉：内容作者写 ``decoy-1`` / ``right`` 这种 id 很自然，原样
下发就等于把答案写在了属性里。公开 id 由 (code, 原 id) 散列得到，展示顺序按它
排序，因此稳定、可复现、且与作者书写顺序无关。
"""

from __future__ import annotations

import hashlib
from typing import Any

__all__ = ["answer_view", "private_ids", "public_id", "sim_face", "step_view", "thread_view"]


def public_id(code: str, scope: str, raw_id: str) -> str:
    """Opaque, stable id for one authored card or option."""
    return hashlib.sha256(f"{code}|{scope}|{raw_id}".encode()).hexdigest()[:10]


def private_ids(code: str, scope: str, raw_ids: list[str]) -> dict[str, str]:
    """Reverse map ``public id -> authored id``."""
    return {public_id(code, scope, raw): raw for raw in raw_ids}


def thread_view(code: str, thread: dict[str, Any]) -> dict[str, Any]:
    """Cards in a shuffled but stable order, decoys indistinguishable."""
    cards = [
        {
            "id": public_id(code, "thread", card["id"]),
            "title": card["title"],
            "detail": card["detail"],
        }
        for card in [*thread["blocks"], *thread["decoys"]]
    ]
    cards.sort(key=lambda c: c["id"])
    return {"intro": thread["intro"], "cards": cards}


def step_view(code: str, step: dict[str, Any], *, block_title: str) -> dict[str, Any]:
    """One step without anything that gives its answer away."""
    base: dict[str, Any] = {
        "id": step["id"],
        "kind": step["kind"],
        "title": step["title"],
        "prompt_md": step["prompt_md"],
        "block_title": block_title,
        "hint_levels": len(step["hints"]),
    }
    kind = step["kind"]
    if kind == "choice":
        options = [
            {"id": public_id(code, step["id"], o["id"]), "text": o["text"]} for o in step["options"]
        ]
        options.sort(key=lambda o: o["id"])
        base["options"] = options
        base["multi"] = step["multi"]
    elif kind == "numeric":
        base["fields"] = [
            {"id": f["id"], "label": f["label"], "unit": f["unit"]} for f in step["fields"]
        ]
    elif kind == "formula":
        base["prefix"] = step["prefix"]
        base["symbols"] = [{"latex": s["latex"], "label": s["label"]} for s in step["symbols"]]
    elif kind == "table":
        base["corner"] = step["corner"]
        base["columns"] = step["columns"]
        base["rows"] = [
            {
                "label": row["label"],
                "cells": [
                    {"blank": True} if "answer" in cell else {"given": cell["given"]}
                    for cell in row["cells"]
                ],
            }
            for row in step["rows"]
        ]
    elif kind == "plot":
        base["x"], base["y"] = step["x"], step["y"]
        base["series"] = [
            {"label": s["label"], "style": s["style"], "points": s["points"]}
            for s in step["series"]
        ]
        base["connect"] = step["connect"]
        base["handles"] = [
            {"id": h["id"], "label": h["label"], "start": h["start"], "lock": h["lock"]}
            for h in step["handles"]
        ]
    elif kind == "sim":
        base.update(sim_face(step))
        if step.get("intent"):
            intent = step["intent"]
            options = [
                {
                    "id": public_id(code, f"{step['id']}.intent", o["id"]),
                    "text": o["text"],
                    # 先想后调不阻塞：选完就给反馈，好坏都说。
                    "good": o["correct"],
                    "feedback": o["feedback"],
                }
                for o in intent["options"]
            ]
            options.sort(key=lambda o: o["id"])
            base["intent"] = {"prompt_md": intent["prompt_md"], "options": options}
    elif kind in ("explain", "calc_verify", "diagnose", "predict", "formula_sim", "fit"):
        from app.services.pbl import kinds_v4

        base.update(kinds_v4.view(code, step))
        if kind == "predict":
            base["placeholder"] = step["placeholder"]
    else:
        base["placeholder"] = step["placeholder"]
    if step.get("optional"):
        base["optional"] = True
    if step.get("clip"):
        clip = step["clip"]
        base["clip"] = {
            "model": clip["model"],
            "fixed": clip["fixed"],
            "frames": clip["frames"],
            **({"spec": clip["spec"]} if clip["model"] == "formula" else {}),
        }
    return base


def sim_face(step: dict[str, Any]) -> dict[str, Any]:
    """What a learner may see of an experiment: everything except ``reference``.

    目标本身就是任务，必须给；常量是情境里的事实，也给。能达标的那组参数只在学生确认
    「看答案」后经 :func:`answer_view` 出现。
    """
    from app.services.pbl.sim import model_for

    model = model_for(step)
    face: dict[str, Any] = {
        "model": step["model"],
        "fixed": dict(step["fixed"]),
        "params": [
            {
                "id": p["id"],
                "label": p["label"],
                "unit": p["unit"],
                "min": p["min"],
                "max": p["max"],
                "step": p["step"],
                "start": p["start"],
            }
            for p in step["params"]
        ],
        "goals": [
            {
                "id": g["id"],
                "metric": g["metric"],
                "op": g["op"],
                "value": g["value"],
                "label": g["label"],
            }
            for g in step["goals"]
        ],
        "metrics": [{"id": m.id, "label": m.label, "unit": m.unit} for m in model.metrics],
        "min_trials": step["min_trials"],
        "layers": list(step.get("layers", [])),
    }
    if step["model"] == "formula":
        face["spec"] = step["spec"]
    if step.get("fixed_from"):
        from app.services.pbl.kinds_v4 import carried_face

        face["carried"] = carried_face(step)
    return face


def _number(value: Any) -> str:
    """Render a numeric reference without noisy trailing zeroes."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def answer_view(code: str, step: dict[str, Any]) -> str:
    """Human-readable reference answer for one unlocked step.

    Only called after the learner confirms the reveal. The output is limited to
    authored answers and never includes internal traps or judging state.
    """
    kind = step["kind"]
    if kind == "choice":
        right = [str(o["text"]) for o in step["options"] if o.get("correct")]
        return "**正确答案**\n\n" + "\n".join(f"- {text}" for text in right)
    if kind == "numeric":
        rows = []
        for field in step["fields"]:
            label = field.get("label") or field["id"]
            unit = field.get("unit") or ""
            rows.append(f"- {label}：{_number(field['answer'])}{unit}")
        return "**参考答案**\n\n" + "\n".join(rows)
    if kind == "formula":
        value = str(step["answer"]).strip()
        rendered = value if "$" in value else f"${value}$"
        return f"**参考式**\n\n{rendered}"
    if kind == "table":
        columns = " | ".join(str(col) for col in step["columns"])
        divider = "| --- | " + " | ".join("---" for _ in step["columns"]) + " |"
        lines = [f"| {step['corner']} | {columns} |", divider]
        for row in step["rows"]:
            cells = []
            for cell in row["cells"]:
                if "answer" in cell:
                    cells.append(_number(cell["answer"]))
                else:
                    cells.append(str(cell.get("given", "")))
            lines.append(f"| {row['label']} | " + " | ".join(cells) + " |")
        return "**参考答案**\n\n" + "\n".join(lines)
    if kind == "plot":
        rows = []
        for handle in step["handles"]:
            point = handle["answer"]
            rows.append(
                f"- {handle['label']}：({_number(point[0])}, {_number(point[1])})"
            )
        return "**参考答案**\n\n" + "\n".join(rows)
    if kind == "sim":
        rows = [
            f"- {p['label']}：{_number(step['reference'][p['id']])}{p['unit']}"
            for p in step["params"]
            if p["id"] in step["reference"]
        ]
        return (
            "**一组能达标的参数**\n\n"
            + "\n".join(rows)
            + "\n\n能达标的参数不止这一组。把它填进去看看曲线，再想想它为什么能过。"
        )
    if kind in ("explain", "calc_verify", "diagnose", "predict", "formula_sim", "fit"):
        from app.services.pbl import kinds_v4

        return kinds_v4.answer_md(step)
    sample = str(step.get("sample") or "").strip()
    if sample:
        return f"**参考说法**\n\n{sample}"
    groups = [" / ".join(str(word) for word in group[:4]) for group in step.get("keywords", [])]
    fallback = "按题目要求说清方法与依据。"
    return "**参考要点**\n\n" + ("\n".join(f"- {group}" for group in groups) or fallback)
