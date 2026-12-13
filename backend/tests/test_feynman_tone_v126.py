"""Feynman 1.7.0 tone rework (v1.2.6 需求1/2/3).

钉死：定性理解即可不抠定义背书、学生向老师请教口吻替代审视唱反调、
一题只含一个问句、同一概念追问限深、禁空泛水题；1.6.0 原文逐字冻结。
"""

from __future__ import annotations

import hashlib

from app.api.v1.feynman import FeynmanTurnRequest, _turn_instruction
from app.services.feynman_service import (
    FEYNMAN_PROMPT_VERSION,
    FEYNMAN_SYSTEM_PROMPT,
    GUIDE_BLOCKS,
    RECALIBRATION_BLOCK,
)


def test_prompt_version_bumped_to_1_8_0() -> None:
    """提示词改版必须 bump 版本号（冻结纪律）。1.10.0 判定守卫沿用该门禁。"""
    assert FEYNMAN_PROMPT_VERSION == "feynman-1.10.0"


def test_prompt_requires_qualitative_understanding_not_recitation() -> None:
    """需求1：概念含义定性讲对即可，不要求一字不差背定义。"""
    assert "定性" in FEYNMAN_SYSTEM_PROMPT
    assert "不要求一字不差" in FEYNMAN_SYSTEM_PROMPT


def test_prompt_keeps_student_tone_without_interrogation() -> None:
    """需求2：学生请教口吻，删「你确定吗」式审视唱反调。"""
    assert "不审视" in FEYNMAN_SYSTEM_PROMPT
    assert "你确定吗" not in FEYNMAN_SYSTEM_PROMPT
    assert "唱反调" not in FEYNMAN_SYSTEM_PROMPT


def test_prompt_caps_followups_and_bans_filler_questions() -> None:
    """需求2/3：单问句、追问限深、禁水问题。"""
    assert "一题只含一个问句" in FEYNMAN_SYSTEM_PROMPT
    assert "模型主动追问最多一次" in FEYNMAN_SYSTEM_PROMPT
    assert "空泛" in FEYNMAN_SYSTEM_PROMPT


def test_exam_guide_block_bans_definition_nitpicking() -> None:
    """备考档不抠定义原文、禁空泛题（保留 应试/方向/定理 钉死串）。"""
    assert "定性" in GUIDE_BLOCKS["exam"]
    assert "空泛" in GUIDE_BLOCKS["exam"]
    assert "应试" in GUIDE_BLOCKS["exam"]
    assert "方向" in GUIDE_BLOCKS["exam"]
    assert "定理" in GUIDE_BLOCKS["exam"]


def test_recalibration_block_restates_single_question_and_depth_cap() -> None:
    """校准块重申单问题与追问限深（长对话不跑偏）。"""
    assert "一题一问" in RECALIBRATION_BLOCK
    assert "追问" in RECALIBRATION_BLOCK


def test_later_turn_instruction_single_question_no_devil_advocate() -> None:
    """后续轮指令：单问题+限深，不再要求唱反调；章节钉死串保留。"""
    body = FeynmanTurnRequest(chapter="05-不定积分", turn_index=4, user_text="我的讲述")
    instr = _turn_instruction(body, (3, 1, 1, 1))
    assert "一题只问一个问题" in instr
    assert "同一概念最多追问一次" in instr
    assert "唱反调" not in instr
    # 1.2.1 任务三钉死串保留。
    assert "章节限定：05-不定积分" in instr
    assert "不得越出上述章节" in instr
    assert "提完即停" in instr


def test_closing_instruction_drops_devil_advocate_wording() -> None:
    """收尾指令不再提「唱反调守住」，passed 契约保留。"""
    body = FeynmanTurnRequest(chapter="05-不定积分", turn_index=6, closing=True)
    instr = _turn_instruction(body, (3, 1, 1, 1))
    assert "唱反调" not in instr
    assert "passed" in instr


def test_frozen_v1_6_prompt_matches_historical_seed() -> None:
    """1.6.0 原文逐字冻结（0034 播种时的生产常量），哈希钉死。"""
    from app.services.feynman_prompt_v1_6 import FEYNMAN_SYSTEM_PROMPT_V1_6

    assert hashlib.sha256(FEYNMAN_SYSTEM_PROMPT_V1_6.encode("utf-8")).hexdigest() == (
        "e1e29662d50d3706176507ebefc4fb09584403e096efd8211a094741f4d3fd5e"
    )
    # 1.6.0 仍含唱反调条款；活常量已删。
    assert "唱反调" in FEYNMAN_SYSTEM_PROMPT_V1_6
    assert "唱反调" not in FEYNMAN_SYSTEM_PROMPT
