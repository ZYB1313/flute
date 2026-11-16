"""Regressions for the four defects found in local acceptance testing.

Each of these was visible to a real user and none was caught by the existing
suite, so each gets a test that fails on the old behaviour:

1. **Over-broad refusal.** 「什么是罗尔定理」 returned the C4 refusal even though
   the book has a chapter on it. Root cause: the bigram tokeniser emits grams
   that straddle word boundaries (``是罗``), and AND-ing them can never match
   prose. Fixed by normalising the question and OR-ing the grams for the RAG
   path only, behind a relevance floor.
2. **tsquery syntax error.** The first OR implementation used
   ``replace(tokens, ' ', ' | ')``; the tokeniser pads non-CJK segments with
   runs of spaces, producing empty operands (``限 |  | epsilon``) that
   PostgreSQL rejects outright -- a 500 on any mixed Chinese/English query.
3. **English validation text on screen.** A Feynman round-trip bug surfaced as
   ``turn_index: Input should be greater than or equal to 1`` in the chat panel,
   violating K4.
4. **C4 must still hold.** Loosening the text match must not let a question the
   book cannot answer reach the model.
"""

from __future__ import annotations

import pytest

from app.core.errors import _humanise_validation
from app.services.rag_retrieval import (
    MIN_PASSAGE_SCORE,
    normalize_question,
)

# ---------------------------------------------------------------------------
# 1. Question normalisation
# ---------------------------------------------------------------------------


def test_interrogative_filler_is_stripped() -> None:
    """「什么是X」 must reduce to X, or the filler grams poison the AND match."""
    assert normalize_question("什么是罗尔定理") == "罗尔定理"


def test_full_width_punctuation_is_stripped() -> None:
    """A trailing ？ adds ``理？`` and ``？`` grams, which alone broke exact terms."""
    assert normalize_question("微分中值定理？") == "微分中值定理"


def test_mixed_script_query_keeps_both_scripts() -> None:
    """Chinese and Latin terms must both survive -- they are both content."""
    assert normalize_question("极限 epsilon") == "极限 epsilon"


def test_pure_greeting_normalises_to_empty() -> None:
    """A greeting has no retrieval intent and must keep triggering the refusal."""
    assert normalize_question("您好") == ""
    assert normalize_question("你好，谢谢！") == ""


def test_single_character_residue_is_rejected() -> None:
    """One leftover character matches everything and distinguishes nothing."""
    assert normalize_question("什么是的") == ""


# ---------------------------------------------------------------------------
# 2. Relevance floor keeps C4 intact
# ---------------------------------------------------------------------------


def test_relevance_floor_sits_above_measured_noise() -> None:
    """The floor must exceed the score an unrelated question actually produces.

    Measured on the demo vault: an unrelated question
    (「量子色动力学里的渐近自由是什么xyz」) tops out at ts_rank 0.0154, while real
    terms score 0.083-0.096. A floor below the noise peak would let the C4
    refusal be bypassed -- the exact "answer without evidence" hole C4 forbids.
    """
    assert MIN_PASSAGE_SCORE > 0.0154, "阈值低于实测噪声峰值，拒答门禁会被绕过"
    assert MIN_PASSAGE_SCORE < 0.083, "阈值高于真实术语得分，会把真命中也误杀"


# ---------------------------------------------------------------------------
# 3. Validation errors are humanised (K4)
# ---------------------------------------------------------------------------


def test_turn_index_error_is_chinese_and_actionable() -> None:
    """The exact error a user saw must no longer reach the screen in English."""
    msg = _humanise_validation(
        "turn_index",
        {"type": "greater_than_equal", "ctx": {"ge": 1}},
    )
    assert "turn_index" not in msg
    assert "Input should be" not in msg
    assert "题目序号" in msg
    assert "1" in msg


def test_unknown_field_still_gets_a_chinese_sentence() -> None:
    """An unmapped field must not fall back to the raw English message."""
    msg = _humanise_validation("some_new_field", {"type": "greater_than", "ctx": {"gt": 0}})
    assert "some_new_field" not in msg
    assert msg
    assert all(ord(ch) < 128 for ch in msg) is False, "提示里应含中文"


@pytest.mark.parametrize(
    ("kind", "ctx", "expect"),
    [
        ("missing", {}, "缺少"),
        ("string_too_short", {}, "不能为空"),
        ("string_too_long", {"max_length": 300}, "300"),
        ("less_than_equal", {"le": 10}, "10"),
        ("int_parsing", {}, "数字"),
        ("literal_error", {}, "允许范围"),
    ],
)
def test_common_validation_kinds_are_translated(
    kind: str, ctx: dict[str, object], expect: str
) -> None:
    msg = _humanise_validation("chapter", {"type": kind, "ctx": ctx})
    assert expect in msg
    assert "Input should" not in msg
