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

__all__ = ["private_ids", "public_id", "step_view", "thread_view"]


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
    else:
        base["placeholder"] = step["placeholder"]
    return base
