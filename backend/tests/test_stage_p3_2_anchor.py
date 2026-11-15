"""I2 锚点回找算法的纯函数门禁（P3-2）。

为什么这一组不需要数据库
------------------------
回找是**纯文本算法**：给定锚点四要素与当前正文，输出 active/mismatch 与命中位置。
把它做成纯函数而不是查询，是为了能在不建库的情况下把「同一句话在一章里出现多次」
「原文被改写」「公式换了写法」这些真正会出错的分支逐条钉死。数据库那一半（固化
chapter_path、状态翻转、越权）由 ``test_stage_p3_2_highlights_api.py`` 覆盖。

这些用例对应总纲 I2 的三段式：
    精确匹配 → 用前后上下文做编辑距离消歧 → 仍无唯一命中则 mismatch

以及一条否定约束：**禁止使用字符位置与 DOM 坐标**。所以本文件里没有任何一个用例
传入偏移量或选择器，全部只传文本。
"""

from __future__ import annotations

import pytest

from app.services.anchor_service import (
    CONTEXT_CHARS,
    build_anchor,
    normalize_anchor,
    resolve_anchor,
)

# ---------------------------------------------------------------------------
# 归一化：必须与前端 useAnchor.ts 逐字同口径
# ---------------------------------------------------------------------------


def test_normalize_collapses_whitespace_and_zero_width() -> None:
    """零宽字符、不换行空格与连续空白必须收敛，否则精确匹配会假失配。"""
    raw = "极限\u200b的\u00a0定义   与\n\n连续"
    assert normalize_anchor(raw) == "极限的 定义 与 连续"


def test_normalize_converges_equivalent_latex() -> None:
    r"""`\dfrac` / `\tfrac` / `\left` / 间距命令是同一公式的不同写法。

    F6 要求「LaTeX 源码归一化后参与匹配」，所以这两种写法必须落到同一个锚点，
    否则作者把 ``\frac`` 改成 ``\dfrac`` 就会让整章画线全部标灰。
    """
    a = normalize_anchor(r"当 $\dfrac{1}{x}$ 时")
    b = normalize_anchor(r"当 $\frac{1}{x}$ 时")
    assert a == b
    assert normalize_anchor(r"$\left( x \right)$") == normalize_anchor(r"$( x )$")
    assert normalize_anchor(r"$a\,b$") == normalize_anchor(r"$ab$")


def test_normalize_is_idempotent() -> None:
    """归一化必须幂等：落库前归一化一次、回找时再归一化一次，结果要一致。"""
    once = normalize_anchor("  极限\u200b  与   连续  ")
    assert normalize_anchor(once) == once


# ---------------------------------------------------------------------------
# 建锚：前后各 50 字上下文
# ---------------------------------------------------------------------------


def test_build_anchor_takes_fifty_chars_each_side() -> None:
    """I2 明写「前后各 50 字」，多取或少取都会改变消歧能力。"""
    body = ("前" * 120) + "被划中的句子" + ("后" * 120)
    start = body.index("被划中的句子")
    anchor = build_anchor(body, start=start, end=start + len("被划中的句子"))

    assert anchor.anchor_text == "被划中的句子"
    assert anchor.context_before == "前" * CONTEXT_CHARS
    assert anchor.context_after == "后" * CONTEXT_CHARS
    assert CONTEXT_CHARS == 50


def test_build_anchor_at_document_edges_is_not_padded() -> None:
    """句首/句尾没有上下文时留空，不能补空格凑长度——补出来的字符是伪造的原文。"""
    body = "开头的句子"
    anchor = build_anchor(body, start=0, end=len(body))
    assert anchor.context_before == ""
    assert anchor.context_after == ""


def test_build_anchor_keeps_display_text_separate() -> None:
    """``highlighted_text`` 存原样、``anchor_text`` 存归一化（两列职责不同）。

    I4 导出的「语句」必须是用户看到的原样文本；回找用的锚点必须是归一化文本。
    合成一列就会二选一地丢掉其中一个能力。
    """
    body = "前言 极限  的\n定义 后记"
    start = body.index("极限")
    end = body.index("定义") + len("定义")
    anchor = build_anchor(body, start=start, end=end)
    assert anchor.highlighted_text == "极限  的\n定义"
    assert anchor.anchor_text == "极限 的 定义"


# ---------------------------------------------------------------------------
# 回找第一段：精确匹配
# ---------------------------------------------------------------------------


def test_resolve_exact_hit_is_active() -> None:
    """原文没变时必须 active，且命中位置正确。"""
    body = "数列极限的定义与 epsilon 论证。"
    hit = resolve_anchor(anchor_text="epsilon 论证", haystack=body)
    assert hit.status == "active"
    assert body[hit.index : hit.index + len("epsilon 论证")] == "epsilon 论证"


def test_resolve_empty_anchor_is_mismatch() -> None:
    """空锚点不能匹配到位置 0——那会把批注挂到文档开头，是最坏的假命中。"""
    assert resolve_anchor(anchor_text="", haystack="任意正文").status == "mismatch"


def test_resolve_missing_text_is_mismatch_with_negative_index() -> None:
    """原文被删掉后必须 mismatch，且 index=-1（前端据此标灰而不是滚到开头）。"""
    hit = resolve_anchor(anchor_text="已经不存在的句子", haystack="完全不同的正文")
    assert hit.status == "mismatch"
    assert hit.index == -1


# ---------------------------------------------------------------------------
# 回找第二段：上下文编辑距离消歧
# ---------------------------------------------------------------------------


def test_resolve_uses_context_to_disambiguate_repeated_sentence() -> None:
    """同一句话出现两次时，靠前后上下文选中正确的那一处。

    这是 I2 消歧存在的**唯一理由**：没有上下文就只能取第一个，而取错会把批注
    挂到别的段落上——比找不到更糟。
    """
    body = (
        "第一章介绍导数的背景。"
        "导数刻画变化率。"
        "本节给出几何解释与切线。"
        "第二章讨论积分。"
        "导数刻画变化率。"
        "此处强调物理意义与速度。"
    )
    target = "导数刻画变化率。"
    second = body.rindex(target)

    hit = resolve_anchor(
        anchor_text=target,
        haystack=body,
        context_before="第二章讨论积分。",
        context_after="此处强调物理意义与速度。",
    )
    assert hit.status == "active"
    assert hit.index == second


def test_resolve_unique_hit_needs_no_context() -> None:
    """只有一个候选时，即便不给上下文也应 active（不能因为缺上下文就误判失配）。"""
    body = "唯一的一句话在这里。"
    hit = resolve_anchor(anchor_text="唯一的一句话", haystack=body)
    assert hit.status == "active"
    assert hit.index == body.index("唯一的一句话")


def test_resolve_ambiguous_without_context_is_mismatch() -> None:
    """多个候选且没有上下文可区分 → mismatch。

    「无唯一命中则 mismatch」是 I2 的硬要求。猜第一个会让用户看到批注挂在
    错误位置，且他无从察觉——这正是总纲说的「不假装在原位」。
    """
    body = "重复的句子。中间隔了很多别的内容。重复的句子。"
    hit = resolve_anchor(anchor_text="重复的句子。", haystack=body)
    assert hit.status == "mismatch"
    assert hit.index == -1


def test_resolve_tolerates_small_edit_in_context() -> None:
    """上下文被小幅改写（错别字修订）仍应靠编辑距离认出正确位置。

    I2 明写「用前后上下文做**编辑距离**消歧」，而不是要求上下文逐字相等——
    作者改一个标点就让整章画线标灰是不可接受的。
    """
    body = (
        "第一章介绍导数的背景。"
        "导数刻画变化率。"
        "本节给出几何解释。"
        "第二章讨论积分。"
        "导数刻画变化率。"
        "此处强调物理意义。"
    )
    target = "导数刻画变化率。"
    hit = resolve_anchor(
        anchor_text=target,
        haystack=body,
        context_before="第二章讨论积分!",  # 落库时是句号，现在改成叹号
        context_after="此处强调物理意义",
    )
    assert hit.status == "active"
    assert hit.index == body.rindex(target)


def test_resolve_does_not_force_a_hit_when_all_candidates_far() -> None:
    """所有候选的上下文都差得很远时必须 mismatch，不能强行挑一个「最像的」。

    编辑距离是**消歧**手段，不是「总能找到点什么」的兜底。没有阈值下限的话，
    文档被整章替换后仍然会返回 active，用户以为批注还在原位。
    """
    body = "甲段落。重复的句子。乙段落。丙段落。重复的句子。丁段落。"
    hit = resolve_anchor(
        anchor_text="重复的句子。",
        haystack=body,
        context_before="这是一段完全不相干的历史上下文内容",
        context_after="另一段完全不相干的历史上下文内容",
    )
    assert hit.status == "mismatch"


def test_resolve_tie_between_two_equal_candidates_is_mismatch() -> None:
    """两个候选的上下文得分完全相同 → 无唯一命中 → mismatch（不许取第一个）。"""
    body = "同样的前文。重复句。同样的后文。同样的前文。重复句。同样的后文。"
    hit = resolve_anchor(
        anchor_text="重复句。",
        haystack=body,
        context_before="同样的前文。",
        context_after="同样的后文。",
    )
    assert hit.status == "mismatch"


# ---------------------------------------------------------------------------
# 回找第三段：公式与写法漂移
# ---------------------------------------------------------------------------


def test_resolve_matches_after_latex_rewrite() -> None:
    r"""作者把 `\frac` 改成 `\dfrac` 后，锚点仍应命中（F6 + I2 联合要求）。"""
    stored = normalize_anchor(r"由 $\frac{a}{b}$ 可得结论")
    current = normalize_anchor(r"由 $\dfrac{a}{b}$ 可得结论")
    assert resolve_anchor(anchor_text=stored, haystack=current).status == "active"


def test_resolve_normalises_haystack_too() -> None:
    """调用方传入未归一化的正文时也要能匹配（两侧同口径，不依赖调用方自觉）。"""
    hit = resolve_anchor(anchor_text="极限 的 定义", haystack="极限\u00a0的   定义")
    assert hit.status == "active"


# ---------------------------------------------------------------------------
# 边界：不得越界、不得抛异常
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "end"),
    [(-5, 3), (3, 1), (0, 999), (999, 1000)],
)
def test_build_anchor_clamps_out_of_range_offsets(start: int, end: int) -> None:
    """越界偏移必须被夹住而不是抛异常。

    前端选区可能跨越被组件替换掉的节点，算出的偏移未必落在正文范围内。
    抛异常会让「画线」这个高频操作变成 500，而夹紧只是少取一点上下文。
    """
    anchor = build_anchor("一段正文", start=start, end=end)
    assert isinstance(anchor.anchor_text, str)
    assert len(anchor.context_before) <= CONTEXT_CHARS
    assert len(anchor.context_after) <= CONTEXT_CHARS
