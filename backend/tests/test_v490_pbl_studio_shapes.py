"""v4.9.0：课程工作室认得出省掉外壳的框架/步骤，剥掉思考标签；PBL 专属通道池的配置清洗。"""

from __future__ import annotations

from app.services.pbl import studio
from app.services.pbl.settings import clean_pool


def test_frame_without_pack_wrapper_is_accepted() -> None:
    raw = '{"title":"云台","scenario":"情境","knowledge":[],"reply":"好了"}'
    payload = studio._as_frame(studio._json(raw))
    assert payload["pack"]["scenario"] == "情境"
    assert "reply" not in payload["pack"]
    assert payload["reply"] == "好了"


def test_frame_with_wrapper_is_untouched() -> None:
    payload = studio._as_frame(studio._json('{"pack":{"title":"x"},"reply":"r"}'))
    assert payload == {"pack": {"title": "x"}, "reply": "r"}


def test_step_shapes() -> None:
    assert studio._as_step({"kind": "sim", "prompt_md": "p"}) == {"step": {"kind": "sim", "prompt_md": "p"}}
    assert studio._as_step({"steps": [{"kind": "choice"}]}) == {"step": {"kind": "choice"}}
    assert studio._as_step({"step": {"kind": "x"}}) == {"step": {"kind": "x"}}
    assert studio._as_step({"foo": 1}) == {"foo": 1}


def test_think_tags_are_stripped_before_parsing() -> None:
    raw = '<think>先想想 {"不是": "答案"}</think>\n{"step":{"kind":"sim"}}'
    assert studio._json(raw) == {"step": {"kind": "sim"}}
    assert studio._strip_think("<think>还在想，被截断") == ""


def test_clean_pool() -> None:
    assert clean_pool([" a ", "b", "a", "", None]) == ["a", "b"]
    assert clean_pool([], "legacy") == ["legacy"]
    assert clean_pool(["a"], "legacy") == ["a"]
    assert clean_pool("bad", "") == []
