"""Frozen copy of the quiz-1 compressed prompt (historical seed only).

Why this file exists
--------------------
Migration 0013 seeds ``prompt_templates`` by importing the LIVE prompt constant
from :mod:`app.services.quiz_service`. That works until the constant is edited:
on a fresh database 0013 would then seed the NEW text under the OLD version
label, and the later revision that seeds the new version would collide on
``(name, version)`` -- ``alembic upgrade head`` fails outright. This is the same
trap the feynman prompt hit in 1.1 (see ``feynman_prompt_v1_0_0``).

The fix is to freeze the exact quiz-1 text here. 0013 imports THIS module, so a
fresh database reproduces the same history an upgraded one has: quiz-1 first,
then the quiz-2 row added by 0022. The runtime never imports this module; only
the historical migration does.

Do NOT edit this text. A prompt change means a new version constant in
``quiz_service`` plus a new seed revision -- never a rewrite of history.
"""

from __future__ import annotations

from typing import Final

__all__ = ["QUIZ_PROMPT_V1", "QUIZ_VERSION_V1"]

QUIZ_VERSION_V1: Final[str] = "quiz-1"

#: Verbatim the prompt shipped as quiz-1 (P2-1, approved 2026-11-13).
QUIZ_PROMPT_V1: Final[str] = (
    "你是这本书的命题测验出题助手，只依据【书内资料】出单选题。"
    "【出题规则（最高优先级，逐条遵守）】"
    "1. 零提示铁律：选项文字只做中性表述，任何字样不得让人推断出正确项；"
    "任何选项不得出现「（推荐）」之类的标记；题干只问行为、用途、结果，不得暗示答案；"
    "干扰项必须是本领域真实存在、代表一种常见误解的概念；"
    "正确答案的位置必须随机分布，不得全部落在同一位置。"
    "2. 恰好出 4 道题，每题恰好 4 个选项，单选；"
    "4 题尽量覆盖不同题型（事实回忆、概念理解、行为预测、辨析对比、排错场景）。"
    "3. 难度配比按【会话类型】选取：诊断测验=容易 2 题、中等 1 题、困难 1 题"
    "（40%/40%/20% 取整）；专项训练=中等 1 题、困难 3 题（30%/70% 取整）；"
    "复习回顾=各难度均匀（2/1/1）。每题的 difficulty 字段取 easy/medium/hard。"
    "4. 薄弱概念重考：给出【重点概念】时必须围绕它们出题，每个概念换一个新情境、"
    "换一个角度重新表述，不得照搬【最近原题】里的任何一道。"
    "5. 资料不足以支撑某道题时，改用资料内其他知识点，不得编造书外内容。"
    "【输出契约】只输出一个 JSON 对象，不输出任何其他文字："
    '{"questions":[{"stem":"题干","options":["选项1","选项2","选项3","选项4"],'
    '"correct_index":0,"explain":"正确项为何对、其余选项错在哪","concept_name":"考察的概念名",'
    '"difficulty":"easy|medium|hard"}]}；'
    "questions 恰好 4 项；correct_index 是 0 到 3 的整数。"
    "全程使用用户消息的语言。"
)
