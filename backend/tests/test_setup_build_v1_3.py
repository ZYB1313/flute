"""v1.3 self-built library: the build contract and its machine checks.

Why these checks live in tests rather than in the prompt
-------------------------------------------------------
The original skill gated every stage on "show it to the user, wait for approval".
A one-click pipeline has no conversation channel, so 冲突① moved those gates into
:func:`validate_build_payload`. That only works if each check can actually fail —
so every rule below is paired with a deliberately broken payload, and the clean
payload is asserted to produce **zero** findings (the positive control: a checker
that always complains is as useless as one that never does).

The 60-line cap and the practice ratios are also the operator's main cost levers,
which makes a silently-broken check expensive in money, not just in quality.
"""

from __future__ import annotations

import json

from app.services.setup_service import (
    IMAGE_DECOR_REPEAT,
    IMAGE_RULE_MIN_SIDE,
    NOTE_BODY_LINE_CAP,
    PRACTICE_MIN_QUESTIONS,
    SETUP_PROMPT_VERSION,
    SETUP_SYSTEM_PROMPT,
    assemble_setup_messages,
    coarse_image_filter,
    parse_build_payload,
    setup_prompt_hash,
    validate_build_payload,
)


def _note(body_lines: int = 10, *, frontmatter: bool = True) -> str:
    """A concept note that satisfies every checkable rule."""
    fm = (
        "---\nsource_pdf: 教材.pdf\npart: 1\nkeywords: 极限, 数列\n---\n\n"
        if frontmatter
        else ""
    )
    body = "\n".join(f"- 要点 {i}：**关键**内容" for i in range(body_lines))
    return (
        f"{fm}# 数列极限\n\n#数学-极限 #数学\n\n"
        "| 项目 | 要点 |\n|---|---|\n| A | 定义 |\n\n"
        f"{body}\n\n"
        "> [!warning] 例外\n> 边界情况说明。\n\n"
        "## 相关笔记\n- [[极限练习]]\n"
    )


def _practice(count: int = 10, *, collapsed: bool = True, ratios: bool = True) -> str:
    """A practice file with the required题型配比 and folded answers."""
    if ratios:
        kinds = ["[回忆]"] * 6 + ["[应用]"] * 2 + ["[分析]"] * 2
    else:
        kinds = ["[应用]"] * count
    dash = "-" if collapsed else ""
    blocks = []
    for i in range(count):
        kind = kinds[i] if i < len(kinds) else "[回忆]"
        blocks.append(
            f"## 第 {i + 1} 题 — 小标签 {kind}\n> 一行题干\n\n"
            f"> [!answer]{dash} 查看答案\n> 答案与讲解。\n"
        )
    return (
        "---\nsource_pdf: 教材.pdf\npart: 1\nkeywords: 练习, 极限\n---\n\n"
        "# 极限练习\n\n#练习 #数学-极限\n\n"
        "## 相关概念\n- [[数列极限]]\n\n"
        "> [!hint]- 核心套路\n> 先看定义。\n\n" + "\n".join(blocks)
    )


def _dashboard() -> list[dict[str, str]]:
    return [
        {
            "path": "00-Dashboard/内容地图.md",
            "content": (
                "---\nsource_pdf: 教材.pdf\npart: all\nkeywords: 内容地图\n---\n"
                "# 内容地图\n\n## 主题地图\n- [[数列极限]]\n## 练习笔记\n- [[极限练习]]\n"
                "## 学习工具\n- [[快速参考]] [[易错陷阱]]\n"
                "## 标签索引\n| 标签 | 规则 |\n|---|---|\n| #数学 | 顶层 |\n"
                "## 薄弱区\n- [[数列极限]] → [[易错陷阱]]\n"
                "## 非核心内容处理策略\n| 来源 | 处理 |\n|---|---|\n| 广告页 | 排除 |\n"
            ),
        },
        {
            "path": "00-Dashboard/快速参考.md",
            "content": (
                "---\nsource_pdf: 教材.pdf\npart: all\nkeywords: 快速参考\n---\n"
                "# 快速参考\n\n## 极限定义 → [[数列极限]]\n公式在此。\n"
            ),
        },
        {
            "path": "00-Dashboard/易错陷阱.md",
            "content": (
                "---\nsource_pdf: 教材.pdf\npart: all\nkeywords: 易错陷阱\n---\n"
                "# 易错陷阱\n\n## 极限\n> [!danger]- 陷阱：混淆有定义与有极限\n"
                "> [[数列极限]]\n"
            ),
        },
    ]


def _clean_payload() -> dict:
    return {
        "files": [
            {"path": "01-极限/数列极限.md", "content": _note()},
            {"path": "01-极限/极限练习.md", "content": _practice()},
            *_dashboard(),
        ],
        "tags": ["数学", "数学-极限", "练习"],
        "image_decisions": [
            {"name": "fig1.png", "keep": True, "category": "原理图", "reason": "机制示意"},
            {"name": "logo.png", "keep": False, "category": "", "reason": "页眉装饰"},
        ],
        "source_map": [{"topic": "数列极限", "pages": "12-18"}],
        "excluded": [{"item": "广告页", "reason": "非学习内容"}],
    }


def _codes(payload_dict: dict) -> set[str]:
    parsed, err = parse_build_payload(json.dumps(payload_dict, ensure_ascii=False))
    assert err is None, err
    assert parsed is not None
    return {f["code"] for f in validate_build_payload(parsed)}


# ---------------------------------------------------------------------------
# Prompt discipline (D1/D2)
# ---------------------------------------------------------------------------


def test_prompt_version_and_hash_are_stable() -> None:
    """D1: the version label and the hash of the text actually sent."""
    import hashlib

    assert SETUP_PROMPT_VERSION == "setup-1.0.0"
    assert setup_prompt_hash() == hashlib.sha256(
        SETUP_SYSTEM_PROMPT.encode("utf-8")
    ).hexdigest()
    # A compression, not the 43KB original essay.
    assert len(SETUP_SYSTEM_PROMPT.encode("utf-8")) < 4000


def test_prompt_carries_the_load_bearing_rules() -> None:
    """The D4-protected rules must survive the compression."""
    for fragment in (
        "60 行",  # S50 篇幅红线
        "至少 8 题",  # S52 练习下限
        "[!answer]-",  # S53 答案折叠
        "回忆题≥60%",  # S55 配比
        "不许孤图",  # S49
        "图片不进知识图谱",  # S19
        "原文未提供",  # 冲突② C4 收窄
        "不得凭文件名",  # S16
    ):
        assert fragment in SETUP_SYSTEM_PROMPT, fragment
    # D6: no filesystem path may appear in the prompt.
    assert "StudyVault" not in SETUP_SYSTEM_PROMPT
    assert "C:\\" not in SETUP_SYSTEM_PROMPT


def test_prompt_drops_the_codebase_mode() -> None:
    """冲突③: users upload PDFs, so the source-code链路 must not be here."""
    assert "package.json" not in SETUP_SYSTEM_PROMPT
    assert "入职" not in SETUP_SYSTEM_PROMPT


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def test_parse_accepts_a_well_formed_payload() -> None:
    parsed, err = parse_build_payload(json.dumps(_clean_payload(), ensure_ascii=False))
    assert err is None
    assert parsed is not None
    assert len(parsed.files) == 5
    assert parsed.image_decisions[0].keep is True
    assert parsed.image_decisions[1].keep is False
    assert parsed.source_map and parsed.excluded


def test_parse_tolerates_a_code_fence() -> None:
    """Models add fences despite being told not to; that is not a failure."""
    text = "```json\n" + json.dumps(_clean_payload(), ensure_ascii=False) + "\n```"
    parsed, err = parse_build_payload(text)
    assert err is None and parsed is not None


def test_parse_rejects_non_json_and_empty_files() -> None:
    assert parse_build_payload("这不是 JSON")[1] is not None
    assert parse_build_payload('{"files":[]}')[1] is not None
    assert parse_build_payload('{"nope":1}')[1] is not None


def test_parse_rejects_absolute_and_traversal_paths() -> None:
    """N04/D6: library-relative only — traversal and drive letters refused."""
    for bad in ("/etc/passwd.md", "C:/win/x.md", "../escape.md", "a\\b.md", "~/x.md"):
        payload = _clean_payload()
        payload["files"][0]["path"] = bad
        parsed, err = parse_build_payload(json.dumps(payload, ensure_ascii=False))
        assert parsed is None and err is not None, bad


def test_parse_rejects_duplicate_paths_and_non_markdown() -> None:
    payload = _clean_payload()
    payload["files"][1]["path"] = payload["files"][0]["path"]
    assert parse_build_payload(json.dumps(payload, ensure_ascii=False))[1] is not None

    payload = _clean_payload()
    payload["files"][0]["path"] = "01-极限/图.png"
    assert parse_build_payload(json.dumps(payload, ensure_ascii=False))[1] is not None


# ---------------------------------------------------------------------------
# Machine checks — each paired with a mutation
# ---------------------------------------------------------------------------


def test_clean_payload_produces_no_findings() -> None:
    """Positive control: a checker that always complains is useless."""
    assert _codes(_clean_payload()) == set()


def test_over_length_note_is_caught() -> None:
    payload = _clean_payload()
    payload["files"][0]["content"] = _note(body_lines=NOTE_BODY_LINE_CAP + 20)
    assert "note_too_long" in _codes(payload)


def test_callout_interior_does_not_count_against_the_cap() -> None:
    """S50 excludes折叠块内部 — otherwise folded answers would blow the cap."""
    long_callout = "\n".join(f"> 折叠内部第 {i} 行" for i in range(120))
    payload = _clean_payload()
    payload["files"][0]["content"] = _note(10) + f"\n> [!tip]- 细节\n{long_callout}\n"
    assert "note_too_long" not in _codes(payload)


def test_missing_frontmatter_field_is_caught() -> None:
    payload = _clean_payload()
    payload["files"][0]["content"] = _note().replace("part: 1\n", "")
    assert "frontmatter_field" in _codes(payload)

    payload = _clean_payload()
    payload["files"][0]["content"] = _note(frontmatter=False)
    assert "missing_frontmatter" in _codes(payload)


def test_missing_practice_file_is_caught() -> None:
    payload = _clean_payload()
    payload["files"] = [f for f in payload["files"] if "练习" not in f["path"]]
    assert "missing_practice" in _codes(payload)


def test_too_few_practice_questions_is_caught() -> None:
    payload = _clean_payload()
    payload["files"][1]["content"] = _practice(count=PRACTICE_MIN_QUESTIONS - 3)
    assert "practice_too_few" in _codes(payload)


def test_unfolded_answer_is_caught() -> None:
    """S53: an answer visible without clicking destroys the exercise."""
    payload = _clean_payload()
    payload["files"][1]["content"] = _practice(collapsed=False)
    assert "answer_not_collapsed" in _codes(payload)


def test_wrong_question_ratios_are_caught() -> None:
    payload = _clean_payload()
    payload["files"][1]["content"] = _practice(ratios=False)
    assert "practice_ratio" in _codes(payload)


def test_practice_without_concept_links_is_caught() -> None:
    payload = _clean_payload()
    payload["files"][1]["content"] = _practice().replace("## 相关概念", "## 别的")
    assert "practice_links" in _codes(payload)


def test_missing_dashboard_page_is_caught() -> None:
    payload = _clean_payload()
    payload["files"] = [f for f in payload["files"] if "易错陷阱" not in f["path"]]
    assert "dashboard_missing" in _codes(payload)


def test_embed_of_a_dropped_image_is_caught() -> None:
    """S30: dropping a picture must delete its reference, else the reader sees a gap."""
    payload = _clean_payload()
    payload["files"][0]["content"] = _note() + "\n如下图所示。\n\n![[logo.png]]\n"
    assert "image_dead_embed" in _codes(payload)


def test_residue_markdown_image_of_dropped_picture_is_caught() -> None:
    payload = _clean_payload()
    payload["files"][0]["content"] = _note() + "\n![](images/logo.png)\n"
    assert "image_dead_link" in _codes(payload)


def test_wikilink_pointing_at_a_picture_is_caught() -> None:
    """S19: pictures must never become graph vertices via a wikilink."""
    payload = _clean_payload()
    payload["files"][0]["content"] = _note() + "\n参见 [[fig1.png]]。\n"
    assert "image_wikilink" in _codes(payload)


def test_kept_image_embed_passes() -> None:
    """Positive control for the image checks: a kept, referenced picture is fine."""
    payload = _clean_payload()
    payload["files"][0]["content"] = _note() + "\n如下图所示，机制成立。\n\n![[fig1.png]]\n"
    assert _codes(payload) == set()


def test_folded_question_style_is_recognised() -> None:
    """真实端到端跑出来的写法：`> [!question]- 1. 题干`。

    初版检测只认 `## 第 N 题`，把一份实有 9 题的练习判成「0 题」。这里用真实产物的
    形状钉住：题目数、答案折叠、按分节的题型配比都要被正确识别。
    """
    blocks = []
    for i in range(6):
        blocks.append(f"> [!question]- {i + 1}. 回忆题干？\n> 答案。")
    for i in range(2):
        blocks.append(f"> [!question]- {i + 7}. 应用题干？\n> 答案。")
    for i in range(2):
        blocks.append(f"> [!question]- {i + 9}. 分析题干？\n> 答案。")
    body = (
        "---\nsource_pdf: 教材.pdf\npart: 1\nkeywords: 练习\n---\n\n"
        "# 练习\n\n## 相关概念\n- [[数列极限]]\n\n"
        "## 回忆题\n" + "\n\n".join(blocks[:6]) + "\n\n"
        "## 应用题\n" + "\n\n".join(blocks[6:8]) + "\n\n"
        "## 分析题\n" + "\n\n".join(blocks[8:]) + "\n"
    )
    payload = _clean_payload()
    payload["files"][1]["content"] = body
    codes = _codes(payload)
    assert "practice_too_few" not in codes, codes
    assert "answer_not_collapsed" not in codes, codes
    assert "practice_ratio" not in codes, codes


def test_unfolded_question_callout_is_still_caught() -> None:
    """折叠写法的正对照：去掉 `-` 必须仍被判为答案可见。"""
    payload = _clean_payload()
    payload["files"][1]["content"] = (
        "---\nsource_pdf: 教材.pdf\npart: 1\nkeywords: 练习\n---\n\n"
        "# 练习\n\n## 相关概念\n- [[数列极限]]\n\n## 回忆题\n"
        + "\n\n".join(f"> [!question] {i + 1}. 题干？\n> 答案直接可见。" for i in range(10))
    )
    assert "answer_not_collapsed" in _codes(payload)


def test_unregistered_tag_is_caught() -> None:
    payload = _clean_payload()
    payload["files"][0]["content"] = _note() + "\n#物理-量子\n"
    assert "tag_unregistered" in _codes(payload)


# ---------------------------------------------------------------------------
# Coarse image funnel (zero model cost)
# ---------------------------------------------------------------------------


def test_coarse_filter_drops_tiny_and_repeated_images() -> None:
    images = [
        {"name": "big.png", "width": 800, "height": 600, "repeat": 1},
        {"name": "tiny.png", "width": 40, "height": 40, "repeat": 1},
        {"name": "header.png", "width": 900, "height": 400, "repeat": IMAGE_DECOR_REPEAT},
        # A 4px-tall divider is below the model's own 10px floor, so it can never
        # be sent for visual review — rule-drop is the only correct outcome.
        {"name": "rule.png", "width": 1200, "height": 4, "repeat": 1},
        {"name": "unreviewable.png", "width": 8, "height": 8, "repeat": 1},
        # Extreme ratio but still reviewable: goes to the visual pass, not dropped.
        {"name": "banner.png", "width": 1600, "height": 100, "repeat": 1},
    ]
    important, decoration, review = coarse_image_filter(images)
    assert important == ["big.png"]
    assert set(decoration) == {"unreviewable.png", "rule.png"}
    assert set(review) == {"tiny.png", "header.png", "banner.png"}


def test_coarse_filter_keeps_images_with_prose_hints() -> None:
    """S23: 「如图所示」 is a strong zero-cost signal, even for a small picture."""
    images = [
        {"name": "small_but_referenced.png", "width": 100, "height": 100, "context_hint": True},
    ]
    important, _decoration, review = coarse_image_filter(images)
    assert important == ["small_but_referenced.png"]
    assert review == []


def test_coarse_filter_threshold_is_the_documented_number() -> None:
    """The 250px threshold is load-bearing (S20), so pin it with a literal."""
    assert IMAGE_RULE_MIN_SIDE == 250
    images = [{"name": "edge.png", "width": 249, "height": 900, "repeat": 1}]
    _important, _decoration, review = coarse_image_filter(images)
    assert review == ["edge.png"]


# ---------------------------------------------------------------------------
# Message assembly
# ---------------------------------------------------------------------------


def test_assembly_injects_system_parameters_and_no_history() -> None:
    messages = assemble_setup_messages(
        book_title="高等数学",
        material="# 第一章\n正文",
        image_names=["fig1.png"],
        page_range="1-40",
        tags_hint=["数学"],
    )
    assert [m["role"] for m in messages] == ["system", "user"]
    user = messages[1]["content"]
    assert "高等数学" in user and "1-40" in user
    assert "fig1.png" in user and "数学" in user
    assert "# 第一章" in user
    # N05: parameters are injected, the model must not ask the user.
    assert "不得向用户追问" in messages[0]["content"]


def test_assembly_carries_the_repair_instruction() -> None:
    messages = assemble_setup_messages(
        book_title="书",
        material="正文",
        image_names=[],
        extra_instruction="上次校验未过：正文超行，请压缩。",
    )
    assert "请压缩" in messages[1]["content"]
