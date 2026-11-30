"""Frozen copy of the quiz-2 compressed prompt (historical seed only).

Why this file exists
--------------------
Migration 0022 seeded ``quiz-2`` by importing the LIVE prompt constant from
:mod:`app.services.quiz_service`. v1.6 edits that constant (adds rule 6: only
body-content knowledge questions, no book-structure "water" questions) and
bumps the version to quiz-3. Without freezing, a fresh database would seed the
NEW text under the OLD ``quiz-2`` label in 0022 and then collide on
``(name, version)`` when 0026 inserts quiz-3. Same trap as quiz-1 / feynman.

0022 now imports THIS module; 0026 imports the live constant for quiz-3. The
runtime never imports this module; only the historical migration does.

Do NOT edit this text. A prompt change means a new version constant in
``quiz_service`` plus a new seed revision -- never a rewrite of history.
"""

from __future__ import annotations

from typing import Final

__all__ = ["QUIZ_PROMPT_V2", "QUIZ_VERSION_V2"]

QUIZ_VERSION_V2: Final[str] = "quiz-2"

#: Verbatim the prompt shipped as quiz-2 (1.2, T42-T47, approved 2026-11-22).
QUIZ_PROMPT_V2: Final[str] = (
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
    "重点概念按优先级排序：标🔴（未掌握）的优先换情境重考；标🟡（半掌握，核心对但讲不全）的次之，"
    "其题干与干扰项须围绕「把此前漏掉的条件、步骤或边界补完整」设计，逼用户讲全而非再猜一次。"
    "5. 资料不足以支撑某道题时，改用资料内其他知识点，不得编造书外内容。"
    "【输出契约】只输出一个 JSON 对象，不输出任何其他文字："
    '{"questions":[{"stem":"题干","options":["选项1","选项2","选项3","选项4"],'
    '"correct_index":0,"explain":"正确项为何对、其余选项错在哪","concept_name":"考察的概念名",'
    '"difficulty":"easy|medium|hard"}]}；'
    "questions 恰好 4 项；correct_index 是 0 到 3 的整数。"
    "全程使用用户消息的语言。"
)
