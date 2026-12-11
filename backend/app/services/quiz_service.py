"""E 组命题模式的核心服务层：压缩出题提示（D1/D5）、契约校验（E6/E2）与上下文组装.

与 :mod:`app.services.rag_context` 的分工
----------------------------------------
那一层服务**对话**：query + 6 轮历史 + 画像。命题模式是**一次性生成**：没有历史
轮次，资料的形状也不同（对话只要「命中处 ±120 字」的片段就够回答一个问题，出题
却要从一整章正文里凑出 4 道有出处的题）。所以组装逻辑在这里独立实现，只复用它的
:func:`app.services.rag_context.estimate_tokens`（同一保守估算，裁剪决策专用，与
C7 的「埋点取响应体 usage」不冲突）。

压缩提示（D2/D5）从哪来
--------------------
逐句对应 ``docs/转写对照表_tutor测验.md``（2026-11-13 已获确认）。D4 的四项保护
——恰好 4 题 / 零提示铁律 / 题型配比 / 薄弱概念换新情境重考——全部保留在本提示里；
原文面向人类读者的段落（前置知识 / 实战项目 / 后置知识）与所有文件系统动作
（D3：检索 StudyVault 目录 / 写 concepts 文件 / 更新看板文件）已按对照表改写为
数据库动作或删除。改提示必须先改对照表再经确认，这是 D2 的硬顺序。

E6 的校验为什么做成本地纯函数
--------------------------
「恰好 4 题 / 4 选项 / correct_index 越界 / 泄题特征」是可以逐项证伪的规则，放进
纯函数才能在测试里构造每一种坏输入（缺一道题、5 个选项、越界下标、选项里带
「（推荐）」……）并断言逐条被抓。泄题特征检测是**启发式**（选项里的推荐标记、
「答案：」前缀、题干整句引用长选项、correct_index 恒同），它不承诺抓住一切泄露
——E3 自己说「防误看不防审查元素」，三层防线各管一段：提示词管模型的自觉，这里
管机器可检的特征，前端 DOM 管渲染层。
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from app.services.rag_context import estimate_tokens

__all__ = [
    "COMPREHENSIVE_RULES",
    "QUIZ_CONTRACT_GUARD",
    "QUIZ_PROMPT_VERSION",
    "SESSION_TYPES",
    "SESSION_TYPE_LABELS",
    "QuizParseFailure",
    "QuizQuestion",
    "assemble_quiz_messages",
    "is_exercise_page",
    "is_meta_page",
    "parse_quiz_payload",
]

#: 压缩出题提示的版本（D1：版本可追溯）。改提示内容必须同步 +1 并更新对照表。
#: 1.2 换版（T42–T47）：重点概念按 🔴>🟡 优先级注入、🟡 题干要求讲全。
#: 1.6 换版（v1.6 需求2）：只针对选定章节正文的知识点命题，禁止书籍结构类水问题。
QUIZ_PROMPT_VERSION: Final[int] = 4

#: 合法的会话类型（D3：前端控件注入的参数，模型不得向用户追问）。
SESSION_TYPES: Final[tuple[str, ...]] = ("diagnostic", "specialized", "review")

#: 会话类型的中文名（注入 prompt 供模型选取难度配比；也是浮窗前置条的展示文案）。
SESSION_TYPE_LABELS: Final[dict[str, str]] = {
    "diagnostic": "诊断测验",
    "specialized": "专项训练",
    "review": "复习回顾",
}

#: 压缩版出题 system 提示（D5 的教学骨架）。逐句出处见对照表 T05/T14-T25/N01-N04。
_SYSTEM_PROMPT_QUIZ: Final[str] = (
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
    "给【量化权重】时按权重分配题量：高权重多考换情境，已过关降权少考，擅长偶尔巩固最多一题。"
    "5. 资料不足以支撑某道题时，改用资料内其他知识点，不得编造书外内容。"
    "6. 只针对【书内资料】所载章节正文的知识点命题：考定义、定理、公式、方法、"
    "性质、计算与概念辨析；严禁考书籍本身的结构或元信息（如资料范围、正文共几章、"
    "目录编排、习题答案位置、本书结构），也不得考与正文知识无关的前言或说明文字。"
    "【输出契约】只输出一个 JSON 对象，不输出任何其他文字："
    '{"questions":[{"stem":"题干","options":["选项1","选项2","选项3","选项4"],'
    '"correct_index":0,"explain":"正确项为何对、其余选项错在哪","concept_name":"考察的概念名",'
    '"difficulty":"easy|medium|hard"}]}；'
    "questions 恰好 4 项；correct_index 是 0 到 3 的整数。"
    "全程使用用户消息的语言。"
)

#: v1.7 需求6：综合测试附加规则（仅 comprehensive 模式追加到 system 提示）。
#: 单章模式不追加，旧提示词逐字不变（零回归）。
COMPREHENSIVE_RULES: Final[str] = (
    "【综合测试模式】本轮跨多个章节命题：每题必须带 chapter 字段，取值限于【综合章节】列表；"
    "4 题须覆盖至少 min(4, 章节数) 个不同章节；优先跨章联系概念（前置/后继/对比），"
    "不得全部集中同一章。"
)

#: v1.2.6 需求4：输出契约的受保护后缀。提示词正文后台可配
#: （ai_quiz_system_prompt），但 JSON 契约是校验器的硬依赖，代码恒追加
#: 在 system 末尾——管理员把正文改成什么都删不掉它。
QUIZ_CONTRACT_GUARD: Final[str] = (
    "【系统保护·输出契约，不可删除】"
    "只输出一个 JSON 对象，无其他文字。结构："
    '{"questions":[{"stem":"题干","options":["A","B","C","D"],'
    '"correct_index":0,"explain":"解析","concept_name":"考察的概念",'
    '"difficulty":"easy|medium|hard"}]}；'
    "questions 恰好 4 项，每题 4 个选项，correct_index 是 0 到 3 的整数。"
)

#: 一道已通过校验的题。
@dataclass(frozen=True, slots=True)
class QuizQuestion:
    """One validated quiz question (E2 contract).

    Attributes:
        stem: 题干。
        options: 恰好 4 个选项。
        correct_index: 正确项下标（0-3）。**只存内存与提交后的讲解渲染，绝不进
            提交前的 DOM**（E3 第二层）。
        explain: 讲解。提交后才渲染（E3 第三层）。
        concept_name: 考察的概念名（C8 掌握度聚合的键）。
        difficulty: 归一化后的难度（easy/medium/hard）。
    """

    stem: str
    options: tuple[str, str, str, str]
    correct_index: int
    explain: str
    concept_name: str
    difficulty: str
    #: v1.7 需求6：综合测试时题目归属章节（∈ 请求 chapters）；单章模式为 None。
    chapter: str | None = None


@dataclass(frozen=True, slots=True)
class QuizParseFailure:
    """一次校验失败的机器可读原因（喂给重生成的纠正提示与日志）。

    Attributes:
        reason: 人话原因（K4：不暴露原始异常）。
    """

    reason: str


#: 校验结果：成功给题，失败给原因。
ParseOutcome = QuizQuestion | QuizParseFailure

#: 选项里的「推荐」类标记（对照表 T18：原文「任何选项上不得出现『（推荐）』之类的
#: 标记」，同时是 E6 泄题特征检测项）。只匹配标记形态，不匹配「推荐系统」这类
#: 真实概念词。
_RECOMMEND_MARK_RE: Final[re.Pattern[str]] = re.compile(
    r"（推荐）|\(推荐\)|【推荐】|\[推荐\]|〔推荐〕"
)

#: 选项文字以「答案/提示」类标签开头 —— 出题者把答案写在选项里了。
_ANSWER_LABEL_RE: Final[re.Pattern[str]] = re.compile(
    r"^\s*(正确答案|答案|正确选项|提示|答案解析)\s*[:：]"
)

#: 题干或选项里出现的 JSON 字段名（模型把契约键名回显进了题面）。
_FIELD_NAME_RE: Final[re.Pattern[str]] = re.compile(
    r"correct_index|\"explain\"|\"options\"|\"concept_name\""
)

#: 难度同义词 → 归一化值。模型可能无视字段说明写中文（提示词钉过仍会漂），归一化
#: 而不是直接拒绝，避免一次无谓的重生成。
_DIFFICULTY_ALIASES: Final[dict[str, str]] = {
    "easy": "easy",
    "容易": "easy",
    "简单": "easy",
    "medium": "medium",
    "中等": "medium",
    "一般": "medium",
    "hard": "hard",
    "困难": "hard",
    "较难": "hard",
    "难": "hard",
}

#: 各字段长度上限（payload 落 JSONB，C6 单用户单书 300 条，字段必须收口）。
_STEM_MAX: Final[int] = 1000
_OPTION_MAX: Final[int] = 300
_EXPLAIN_MAX: Final[int] = 2000
_CONCEPT_MAX: Final[int] = 200

#: 选项文本长于这个值才参与「题干整句引用选项」检查：短选项（如「0」「对」）作为
#: 子串出现在任何题干里都是正常现象，检查它们只会误杀。
_QUOTE_CHECK_MIN_LEN: Final[int] = 8

#: 题面泄题特征的聚合描述（给重生成的纠正提示用）。
_LEAK_HINT: Final[str] = "题面含有泄题特征（推荐类标记、答案标签或题干引用选项）"

#: 水问题特征（v1.6 需求2）：考书籍结构/元信息而非正文知识点。题干命中即拒，
#: 与提示词规则 6 双保险。只匹配「问书本身」的形态，不匹配正文知识问法。
_WATER_STEM_RE: Final[re.Pattern[str]] = re.compile(
    r"(这本|本书|该书|本资料|该资料|这份资料|资料).{0,12}(结构|范围|组成|编排|目录)"
    r"|正文.{0,8}(共有|一共|总共|多少|几)\s*章"
    r"|(共有|一共|总共|多少|几)\s*章\s*正文"
    r"|书末.{0,12}(答案|提示|习题)"
    r"|(部分习题|习题).{0,8}(参考答案|答案或提示)"
)

#: 水问题失败原因（人话，喂重生成纠正提示）。
_WATER_REASON: Final[str] = "题干考的是书籍结构或元信息（水问题），必须改考章节正文知识点"


def normalize_difficulty(value: object) -> str | None:
    """Map a model-emitted difficulty to the wire enum, ``None`` when unknown.

    Args:
        value: ``difficulty`` 字段的原始值（可能是英文、中文或干脆不是字符串）。

    Returns:
        str | None: ``easy`` / ``medium`` / ``hard``，无法归一时 ``None``。
    """
    if not isinstance(value, str):
        return None
    return _DIFFICULTY_ALIASES.get(value.strip().lower(), _DIFFICULTY_ALIASES.get(value.strip()))


def _extract_json(text: str) -> object | None:
    """Pull the JSON object out of a model reply, tolerating prose and fences.

    模型即使被钉了「只输出 JSON」也可能包一层 `` ```json `` 围栏或前后各说一句话。
    取第一个 ``{`` 到最后一个 ``}`` 之间来解析 —— 比严格解析宽容，坏 JSON 由
    :func:`json.loads` 自己报。

    Args:
        text: 上游输出的全部增量文本。

    Returns:
        object | None: 解析出的对象；找不到 JSON 时 ``None``。
    """
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        parsed: object = json.loads(text[start : end + 1])
    except (ValueError, TypeError):
        return None
    return parsed


def _validate_question(
    item: object,
    position: int,
    chapters: Sequence[str] | None = None,
) -> QuizQuestion | QuizParseFailure:
    """Validate one question dict against the E2 contract and E6 leak features.

    Args:
        item: ``questions`` 数组里的一项。
        position: 题号（1 起），用于人话报错。
        chapters: 综合测试的章节白名单；非 None 时每题必须带合法 chapter。

    Returns:
        QuizQuestion | QuizParseFailure: 校验后的题，或失败原因。
    """
    label = f"第 {position} 题"
    if not isinstance(item, dict):
        return QuizParseFailure(reason=f"{label}不是对象")
    stem = item.get("stem")
    if not isinstance(stem, str) or not stem.strip():
        return QuizParseFailure(reason=f"{label}缺少题干")
    if len(stem) > _STEM_MAX:
        return QuizParseFailure(reason=f"{label}题干超长")
    options = item.get("options")
    if not isinstance(options, list) or len(options) != 4:
        return QuizParseFailure(reason=f"{label}选项不是恰好 4 个")
    cleaned: list[str] = []
    for option in options:
        if not isinstance(option, str) or not option.strip():
            return QuizParseFailure(reason=f"{label}存在空选项")
        if len(option) > _OPTION_MAX:
            return QuizParseFailure(reason=f"{label}选项超长")
        cleaned.append(option.strip())
    if len(set(cleaned)) != 4:
        return QuizParseFailure(reason=f"{label}存在重复选项")
    correct_index = item.get("correct_index")
    if not isinstance(correct_index, int) or isinstance(correct_index, bool):
        return QuizParseFailure(reason=f"{label}correct_index 不是整数")
    if not 0 <= correct_index <= 3:
        return QuizParseFailure(reason=f"{label}correct_index 越界")
    explain = item.get("explain")
    if not isinstance(explain, str) or not explain.strip():
        return QuizParseFailure(reason=f"{label}缺少讲解（explain）")
    if len(explain) > _EXPLAIN_MAX:
        return QuizParseFailure(reason=f"{label}讲解超长")
    concept_name = item.get("concept_name")
    if not isinstance(concept_name, str) or not concept_name.strip():
        return QuizParseFailure(reason=f"{label}缺少概念名")
    if len(concept_name) > _CONCEPT_MAX:
        return QuizParseFailure(reason=f"{label}概念名超长")
    difficulty = normalize_difficulty(item.get("difficulty"))
    if difficulty is None:
        return QuizParseFailure(reason=f"{label}难度不是 easy/medium/hard")

    # ---- E6 泄题特征（启发式，抓机器可检的那部分） ----
    for option in cleaned:
        if _RECOMMEND_MARK_RE.search(option):
            return QuizParseFailure(reason=f"{label}选项出现推荐类标记（{_LEAK_HINT}）")
        if _ANSWER_LABEL_RE.match(option):
            return QuizParseFailure(reason=f"{label}选项以答案/提示标签开头（{_LEAK_HINT}）")
    if _FIELD_NAME_RE.search(stem):
        return QuizParseFailure(reason=f"{label}题干出现契约字段名")
    if _WATER_STEM_RE.search(stem):
        return QuizParseFailure(reason=f"{label}{_WATER_REASON}")
    for option in cleaned:
        if len(option) >= _QUOTE_CHECK_MIN_LEN and option in stem:
            return QuizParseFailure(reason=f"{label}题干整句引用了选项（{_LEAK_HINT}）")

    chapter: str | None = None
    if chapters is not None:
        raw_chapter = item.get("chapter")
        if not isinstance(raw_chapter, str) or raw_chapter not in chapters:
            return QuizParseFailure(reason=f"{label}缺少合法 chapter（综合测试须标注来源章）")
        chapter = raw_chapter

    return QuizQuestion(
        stem=stem.strip(),
        options=(cleaned[0], cleaned[1], cleaned[2], cleaned[3]),
        correct_index=correct_index,
        explain=explain.strip(),
        concept_name=concept_name.strip(),
        difficulty=difficulty,
        chapter=chapter,
    )


def parse_quiz_payload(
    text: str,
    chapters: Sequence[str] | None = None,
) -> tuple[list[QuizQuestion], None] | tuple[None, str]:
    """Parse and validate a model reply into the E2 question contract (E6).

    Args:
        text: 上游输出的全部增量文本（已累积成完整一段）。
        chapters: 综合测试章节白名单；非 None 时每题须带合法 chapter 且覆盖达标。

    Returns:
        tuple: ``(questions, None)`` 或 ``(None, 失败原因)``。四条结构校验
        （恰好 4 题 / 每题 4 选项 / correct_index 越界 / 泄题特征）之外还检查
        correct_index 的**跨题分布**：四道题全落同一位置违反原文 T19
        「不能总在第一个或最后一个」，同样是可机检的泄题特征。
    """
    payload = _extract_json(text)
    if not isinstance(payload, dict):
        return None, "输出不是合法 JSON"
    raw_questions = payload.get("questions")
    if not isinstance(raw_questions, list):
        return None, "缺少 questions 数组"
    if len(raw_questions) != 4:
        return None, f"题目数不是恰好 4（实际 {len(raw_questions)}）"
    questions: list[QuizQuestion] = []
    for position, item in enumerate(raw_questions, start=1):
        outcome = _validate_question(item, position, chapters)
        if isinstance(outcome, QuizParseFailure):
            return None, outcome.reason
        questions.append(outcome)
    if len({q.correct_index for q in questions}) == 1:
        return None, "correct_index 全部相同，未随机化"
    if chapters is not None:
        covered = {q.chapter for q in questions if q.chapter}
        need = min(4, len(chapters))
        if len(covered) < need:
            return None, f"综合测试须覆盖至少 {need} 个章节（实际 {len(covered)}）"
    return questions, None


#: 非正文元信息页的标题模式（v1.6 需求2/13 同一口径）：学习地图、看板、错因、
#: 组卷/自测卷、内容地图、快速参考、篇幅核验等。命题资料必须排除它们。
_META_TITLE_RE: Final[re.Pattern[str]] = re.compile(
    r"学习地图|学习路径图|看板|dashboard|错因|易错陷阱|组卷|自测卷|测试卷"
    r"|内容地图|快速参考|篇幅地图|来源核验",
    re.IGNORECASE,
)


def is_meta_page(title: str, path: str) -> bool:
    """Whether a node is a non-body study-guide / test page (v1.6).

    两条判据：路径落在 ``00-Dashboard`` 类文件夹下，或标题命中元信息模式。
    命题检索兜底与目录分组共用这一口径。

    Args:
        title: 节点标题。
        path: 节点路径（可空串）。

    Returns:
        bool: True 表示非正文页，命题不得取其内容。
    """
    if "00-Dashboard" in path:
        return True
    return bool(_META_TITLE_RE.search(title))


#: 习题章节判定（1.2.1 任务二，与前端 utils/metaPage.isExercisePage 同口径）。
#: 真实语料的习题形态：每章一份「NN-章名练习.md」（微积分上），以及
#: 「习题/练习/practice」命名的册子。数字前缀本身不是习题特征
#: （concepts/05-不定积分.md 是正文），只认「练习/习题/practice」字样。
_EXERCISE_RE: Final[re.Pattern[str]] = re.compile(r"练习|习题|practice", re.IGNORECASE)


def is_exercise_page(title: str, path: str) -> bool:
    """Whether a node is an exercise chapter (1.2.1 task 2).

    费曼与命题都不得以习题章节为对象：标题或路径命中「练习/习题/practice」
    即判为习题。与元信息页判定分开——习题是正文的一种，但只能练不能讲/命题。

    Args:
        title: 节点标题。
        path: 节点路径（可空串）。

    Returns:
        bool: True 表示习题章节。
    """
    return bool(_EXERCISE_RE.search(title) or _EXERCISE_RE.search(path))


class _QuizStreamValidator:
    """Incremental per-question validator over the growing ``questions`` array.

    上游 DELTA 累积过程中，每当数组里多出一个**完整**题目对象就立即校验并产出，
    让端点能逐题发帧（v1.6 需求1 的「正在命制第 xx 题」进度）。坏题只产出失败、
    不产出题；跨题分布检查在 :meth:`finish` 收口。
    """

    def __init__(self, chapters: Sequence[str] | None = None) -> None:
        """Start with an empty buffer.

        Args:
            chapters: 综合测试章节白名单；非 None 时收口检查章节覆盖数。
        """
        self._buffer = ""
        self._array_start: int | None = None
        self._pos = 0
        self._emitted = 0
        self._correct: list[int] = []
        self._chapters = chapters
        self._covered: set[str] = set()

    def feed(self, text: str) -> list[QuizQuestion | QuizParseFailure]:
        """Append delta text and yield outcomes for newly completed questions.

        Args:
            text: 上游新增量文本。

        Returns:
            list: 新完成题目的校验结果（按题号顺序）。
        """
        self._buffer += text
        if self._array_start is None:
            match = re.search(r'"questions"\s*:\s*\[', self._buffer)
            if match is None:
                return []
            self._array_start = match.end()
            self._pos = self._array_start
        outcomes: list[QuizQuestion | QuizParseFailure] = []
        while True:
            outcome, next_pos = self._next_item()
            if outcome is None:
                break
            self._pos = next_pos
            self._emitted += 1
            if isinstance(outcome, QuizQuestion):
                self._correct.append(outcome.correct_index)
                if outcome.chapter:
                    self._covered.add(outcome.chapter)
            outcomes.append(outcome)
        return outcomes

    def _next_item(self) -> tuple[QuizQuestion | QuizParseFailure | None, int]:
        """Try to read one complete question object at the cursor.

        Returns:
            tuple: ``(校验结果或 None, 新游标)``；对象未收完整时返回 ``(None, 原游标)``。
        """
        buf = self._buffer
        i = self._pos
        while i < len(buf) and buf[i] in " \t\r\n,":
            i += 1
        if i >= len(buf) or buf[i] != "{":
            return None, self._pos
        depth = 0
        in_string = False
        escaped = False
        end = -1
        for j in range(i, len(buf)):
            char = buf[j]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    end = j
                    break
        if end < 0:
            return None, self._pos
        raw = buf[i : end + 1]
        try:
            item: object = json.loads(raw)
        except ValueError:
            return QuizParseFailure(reason=f"第 {self._emitted + 1} 题不是合法 JSON"), end + 1
        return _validate_question(item, self._emitted + 1, self._chapters), end + 1

    def finish(self) -> str | None:
        """Final whole-payload checks once the upstream stream ended.

        Returns:
            str | None: 失败原因；全部通过时 ``None``。
        """
        payload = _extract_json(self._buffer)
        if not isinstance(payload, dict):
            return "输出不是合法 JSON"
        raw_questions = payload.get("questions")
        if not isinstance(raw_questions, list):
            return "缺少 questions 数组"
        if len(raw_questions) != 4:
            return f"题目数不是恰好 4（实际 {len(raw_questions)}）"
        if self._emitted != 4:
            return f"题目数不是恰好 4（实际 {self._emitted}）"
        if len(self._correct) == 4 and len(set(self._correct)) == 1:
            return "correct_index 全部相同，未随机化"
        if self._chapters is not None:
            need = min(4, len(self._chapters))
            if len(self._covered) < need:
                return f"综合测试须覆盖至少 {need} 个章节（实际 {len(self._covered)}）"
        return None


def assemble_quiz_messages(
    *,
    session_type: str,
    material: Sequence[tuple[str, str]],
    focus_concepts: Sequence[str] = (),
    recent_stems: Sequence[str] = (),
    profile: str = "",
    weight_block: str = "",
    budget: int,
    system_prompt: str = _SYSTEM_PROMPT_QUIZ,
    comprehensive: bool = False,
    chapters: Sequence[str] = (),
) -> list[dict[str, str]]:
    """Assemble the quiz generation request, trimmed to the quiz budget.

    结构是 ``[system]`` + **一条** user 消息（命题是一次性生成，没有对话历史可带）。
    user 消息的分块优先级（预算不够时从后往前丢）：资料 → 重点概念 → 最近原题 →
    学习画像；system 与【会话类型】永不裁。

    Args:
        session_type: 合法会话类型（决定难度配比）。
        material: ``(标题, 正文)`` 列表——该章正文（或检索片段），已按相关度排好。
        focus_concepts: 重点概念（专项训练时来自 learning_entries 聚合，T14）。
        recent_stems: 这些概念最近的旧题干（注入后配合规则 4「不得照搬」，让
            「换新情境重考」在机制上可验证，而不是只靠模型自觉）。
        profile: 学习画像文本（T07：薄弱概念 + 最近错因，影响选题与干扰项设计）。
        weight_block: 量化权重块（v1.7 需求5：全量记录驱动的题量分配，可空）。
        budget: 总 token 预算（A13：来自环境变量）。
        system_prompt: 压缩出题提示。
        comprehensive: 综合测试模式（追加跨章规则，默认 False 保持旧行为）。
        chapters: 综合测试章节列表（进【综合章节】块）。

    Returns:
        list[dict[str, str]]: ``[{"role": "system", ...}, {"role": "user", ...}]``。
    """
    heading = f"【会话类型】{SESSION_TYPE_LABELS.get(session_type, session_type)}"
    if comprehensive:
        system_prompt = system_prompt + COMPREHENSIVE_RULES
        heading += "（综合测试）"

    # 先给「重点概念 + 最近原题 + 画像」留出固定上限（小体量高价值信息），剩下的
    # 全部给资料块。
    # v1.7 需求5：量化权重块加入后辅助上限 220→320，权重信息不被裁光。
    ancillary_budget = 320
    ancillary_lines: list[str] = []
    if comprehensive and chapters:
        ancillary_lines.append("【综合章节】" + "、".join(chapters))
    if weight_block:
        ancillary_lines.append(weight_block)
    if focus_concepts:
        ancillary_lines.append("【重点概念】" + "、".join(focus_concepts[:6]))
    if recent_stems:
        listed = "\n".join(
            f"{index}. {stem}" for index, stem in enumerate(recent_stems[:4], start=1)
        )
        ancillary_lines.append(f"【最近原题】（重考相关概念时不得照搬这些题）\n{listed}")
    if profile:
        ancillary_lines.append(f"【学习画像】{profile}")
    ancillary = "\n\n".join(ancillary_lines)
    if estimate_tokens(ancillary) > ancillary_budget:
        ancillary = _clip(ancillary, ancillary_budget)

    fixed = estimate_tokens(system_prompt) + estimate_tokens(heading) + estimate_tokens(ancillary)
    # v1.2.4：资料块标题与 body_parts 之间的 "\n\n" 分隔符也占 token，此前未记账
    # 导致组装结果可超预算 1-2 token。这里显式扣除（标题 + 至多两个分隔符）。
    material_overhead = estimate_tokens("【书内资料】\n") + 2 * estimate_tokens("\n\n")
    material_room = max(0, budget - fixed - material_overhead - 4)
    material_lines: list[str] = []
    used = 0
    for index, (title, text) in enumerate(material, start=1):
        prefix = f"{index}. 《{title}》"
        room = material_room - used - estimate_tokens(prefix) - 1
        if room <= 20:
            break
        material_lines.append(prefix + _clip(text, room))
        used += estimate_tokens(prefix) + estimate_tokens(_clip(text, room)) + 1

    body_parts = [heading]
    if material_lines:
        body_parts.append("【书内资料】\n" + "\n".join(material_lines))
    if ancillary:
        body_parts.append(ancillary)
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": "\n\n".join(body_parts)},
    ]


#: 采样片段之间的省略标记（ASCII 3 字符，估算 1 token）。
_SAMPLE_GAP: Final[str] = "\n…\n"

#: 多段落采样时每个样本的目标 token 体量（约一句话），决定样本数上限。
_SAMPLE_TARGET: Final[int] = 24

#: 单段长文按等长窗口采样时的窗口数上限。
_WINDOW_COUNT: Final[int] = 8


def _prefix_within(text: str, max_tokens: int) -> str:
    """Longest prefix of ``text`` whose estimate fits ``max_tokens`` (bisection).

    Args:
        text: 原文。
        max_tokens: token 上限。

    Returns:
        str: 塞得下的最长前缀；上限不足一个字符时为空串。
    """
    if max_tokens <= 0 or not text:
        return ""
    if estimate_tokens(text) <= max_tokens:
        return text
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if estimate_tokens(text[:mid]) <= max_tokens:
            low = mid
        else:
            high = mid - 1
    return text[:low]


def _clip(text: str, max_tokens: int) -> str:
    r"""Sample ``text`` uniformly across the WHOLE chapter within ``max_tokens``.

    v1.2.4：旧实现只保留「塞得下的最长前缀」，章节后部（如能斯特方程/正负极/
    电动势）永远进不了出题上下文，命题片面。新策略在**同样预算**内全章分段采样：

    * 按空行分段；段落数 >= 2 时均匀挑选至多 ``max_tokens // 24`` 段（首段与
      末段必取），每段取均分预算内的最长前缀；
    * 单段长文退化为等长窗口（至多 8 窗）跨全文取样，每窗取窗口前缀；
    * 样本按原文顺序以 ``\\n…\\n`` 拼接，标示省略。

    总 token 不超 ``max_tokens``：逐段记账（CJK 逐字可加、ASCII 向上取整在拼接
    后只会更小），预算极小时自动减少样本数。函数签名与调用方契约不变。

    Args:
        text: 原文。
        max_tokens: token 上限（含省略标记）。

    Returns:
        str: 原文（塞得下时逐字不变）或跨章采样拼接的结果；上限过小时为空串。
    """
    if max_tokens <= 0 or not text:
        return ""
    if estimate_tokens(text) <= max_tokens:
        return text

    paragraphs = [p for p in text.split("\n\n") if p.strip()]
    if len(paragraphs) >= 2:
        segments = paragraphs
        wanted = max(2, max_tokens // _SAMPLE_TARGET)
    else:
        # 单段长文：等长窗口。窗口数随预算收缩，保证每窗分到的前缀有意义。
        wanted = min(_WINDOW_COUNT, max(2, max_tokens // 12))
        size = len(text)
        segments = [
            text[i * size // wanted : (i + 1) * size // wanted] for i in range(wanted)
        ]
    count = min(len(segments), wanted)
    gap_cost = estimate_tokens(_SAMPLE_GAP)
    # 每样本均分预算；不足 1 token 时减少样本数（极小预算只保章首）。
    while count > 1 and (max_tokens - (count - 1) * gap_cost) // count < 1:
        count -= 1
    per_share = (max_tokens - (count - 1) * gap_cost) // count
    if count == 1:
        return _prefix_within(segments[0], max_tokens)
    # 均匀索引：首尾必取，中间等距（四舍五入到段下标，保持原文顺序）。
    last = len(segments) - 1
    indices = sorted({round(j * last / (count - 1)) for j in range(count)})
    samples = [_prefix_within(segments[i], per_share) for i in indices]
    return _SAMPLE_GAP.join(s for s in samples if s)
