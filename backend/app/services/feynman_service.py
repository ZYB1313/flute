"""Feynman tutoring: compressed prompt, closing-list contract, persistence.

Transcribed from ``skills/feynman-skill.zip`` per the confirmed table
``docs/转写对照表_费曼讲解.md`` (F01–F62, approved 2026-11-13). The original is a
design document for humans and never reaches the model (D1); what is injected is
:data:`FEYNMAN_SYSTEM_PROMPT` below.

Three decisions the user ratified when confirming the table, each of which is
load-bearing here:

* **冲突①** — the skill forbids feynman from writing mastery records; D7 requires
  the closing list to land in the database. D7 wins. The skill's prohibition
  existed to stop two skills writing the same FILE concurrently; ``learning_entries``
  is append-only (C1), so that hazard does not exist.
* **冲突②** — the skill's closing table has 「类型」 and 「延伸阅读」 columns that
  D7's four-field contract does not. They ride along in ``payload`` rather than
  becoming contract fields, so the contract stays exactly as D7 pins it.
* **冲突③** — the skill says an empty retrieval must NOT abort the round. Feynman
  questions come from the READER's own account, not copied out of the book, so an
  unimported chapter is still usable; the prompt makes the model declare that the
  book does not cover the topic instead of refusing outright.

Why the prompt lives here as a constant AND in ``prompt_templates``: D1 allows
either, and this project does both -- the constant is the single source of truth
that the tests assert against, and migration 0013 seeds the same text with its
version and content hash so an operator can see which prompt produced a given
round. Keeping two hand-maintained copies would let them drift; the migration
imports this constant instead.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from dataclasses import asdict, dataclass
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import EntryType
from app.models.learning import LearningEntry

__all__ = [
    "CLOSING_CONTRACT_GUARD",
    "FEYNMAN_PROMPT_VERSION",
    "FEYNMAN_SYSTEM_PROMPT",
    "FORMAT_RETRY_INSTRUCTION",
    "GUIDE_BLOCKS",
    "GUIDE_LABELS",
    "GUIDE_VALUES",
    "NODE_MARKER",
    "NODE_PROTOCOL_BLOCK",
    "PERSONA_LABELS",
    "PERSONA_VALUES",
    "RECALIBRATION_BLOCK",
    "SEVERITY_ORDER",
    "SEVERITY_VALUES",
    "TREE_VERDICTS",
    "TREE_VERDICT_TO_SEVERITY",
    "UNANSWERED_RE",
    "ClosingResult",
    "TreeNode",
    "WeaknessItem",
    "detect_drift_by_lexical",
    "feynman_prompt_hash",
    "parse_closing_payload",
    "parse_node_frame",
    "parse_weakness_payload",
    "persist_weaknesses",
    "question_mix",
    "reconcile_closing",
    "record_parse_failure",
    "split_node_marker",
]

logger = logging.getLogger("kbsite.feynman")

#: Bumped whenever the prompt text changes. Stored beside the hash so a round can
#: be traced to the exact prompt that produced it (D1).
#: 1.1.0: closing bound to the round's Q&A record (N07–N09).
#: 1.2.0: replaced skill — two AI personas, mandatory re-test after explanation,
#: random devil's-advocate on correct answers, fifth severity 「讲后仍未通过」,
#: and a ``passed`` array so an all-correct round still writes the board
#: (see docs/转写对照表_费曼讲解.md F63–F74, 冲突④⑤).
#: 1.4.0: student persona tone livelier -- occasional light stage directions
#: and sentence-final particles, capped so it never turns childish (1.2.1 需求8).
#: 1.5.0: chapter-scope hard boundary (1.2.1 任务三 防漂移) -- questions must
#: stay inside the injected chapter(s); equivalent compressions elsewhere keep
#: the text under the 4000-byte gate. Judgement/closing/mix rules unchanged.
#: 1.6.0: concise replies + speech-to-text typo tolerance (v1.2.4 需求9) --
#: 【表达】 caps question/comment/explanation length; 【口误宽容】 stops the
#: model from scolding homophone/ASR slips while still nudging once. Equivalent
#: compressions elsewhere keep the text under the 4000-byte gate; judgement,
#: closing and mix contracts unchanged. 1.5.0 frozen in feynman_prompt_v1_5.
#: 1.7.0: qualitative understanding + student-asking-teacher tone (v1.2.6
#: 需求1/2/3) -- judgement accepts paraphrase instead of verbatim definitions,
#: the devil's-advocate challenge is removed, one question carries exactly one
#: interrogative, follow-ups on the same concept are capped at one, and filler
#: questions are banned. Equivalent compressions keep the text under the
#: 4000-byte gate; closing and mix contracts unchanged. 1.6.0 frozen in
#: feynman_prompt_v1_6.
#: 1.8.0: dialogue-tree quota rules (费曼霓虹对话树) -- main questions must
#: cover the WHOLE selected chapter (no single-concept fixation); follow-ups
#: never consume the question quota and user-initiated follow-ups are
#: unlimited; the one-follow-up cap is narrowed to MODEL-initiated follow-ups.
#: Equivalent compressions keep the text under the 4000-byte gate; judgement,
#: closing and mix contracts unchanged (tree contract lives in the guard).
#: 1.7.0 frozen in feynman_prompt_v1_7.
#: 1.9.0: history dedup self-check (next question must not repeat a previous
#: question's semantics) and honest verdicts (partial/vague never inflated to
#: correct, so forks arise naturally). 1.8.0 frozen in feynman_prompt_v1_8.
#: 1.10.0: verdict guard (站主反馈：太容易判「未作答」、没答完时收尾清单为空)
#: -- 「未作答」仅限空回答/明确拒答，有实质解释哪怕很短也按四档判；收尾段
#: 明确「有非正确档 weaknesses 禁空」。等价压缩保持 4000 字节门禁；判定四档
#: 与收尾契约字段不变。1.9.0 frozen in feynman_prompt_v1_9.
FEYNMAN_PROMPT_VERSION: Final[str] = "feynman-1.10.0"

#: Severity set. Order matters -- see :data:`SEVERITY_ORDER`.
#: 1.2 (冲突④, ratified): the replaced skill adds 「讲后仍未通过」 (explained but
#: the re-test still failed), ranked with 错误. The four-field D7 schema is
#: unchanged; only the value domain widens.
SEVERITY_VALUES: Final[tuple[str, ...]] = (
    "错误",
    "未作答",
    "讲后仍未通过",
    "含糊",
    "部分正确",
)

#: New skill's ranking: 错误 / 未作答 / 讲后仍未通过 > 含糊 > 部分正确. The three
#: top severities share rank 0 (the skill lists them as one tier); 含糊 and
#: 部分正确 follow. Used to sort the closing list and prioritise the review queue.
SEVERITY_ORDER: Final[tuple[str, ...]] = SEVERITY_VALUES
_SEVERITY_RANK: Final[dict[str, int]] = {
    "错误": 0,
    "未作答": 0,
    "讲后仍未通过": 0,
    "含糊": 1,
    "部分正确": 2,
}

#: 1.2 (F63): the two AI personas, injected by the frontend setup dropdown.
#: ``student`` is the default (好奇的学生); ``teacher`` is 循循善诱的教师.
PERSONA_VALUES: Final[tuple[str, ...]] = ("student", "teacher")
PERSONA_LABELS: Final[dict[str, str]] = {
    "student": "好奇的学生",
    "teacher": "循循善诱的教师",
}

#: 1.2.1 任务四：双档引导。``exam``（备考复习，**默认**）引导练习解题；
#: ``explore``（深度探索）沿用现有 Skill 的概念理解导向。档位段独立于基础
#: 常量（4000 字节门禁只钉基础常量），组装时拼入 system，判定/收尾契约不变。
GUIDE_VALUES: Final[tuple[str, ...]] = ("exam", "explore")
GUIDE_LABELS: Final[dict[str, str]] = {
    "exam": "备考复习",
    "explore": "深度探索",
}
GUIDE_BLOCKS: Final[dict[str, str]] = {
    "exam": (
        "【引导档位：备考复习】以应试练习为导向：多发实用型问题——"
        "「题目给了××条件，应往哪个方向思考？」「××定理/公式用来解决什么问题、何时用？」；"
        "结合典型题型讲思路与适用条件，重定性理解与解题思路，不抠定义原文，"
        "少追问抽象概念本源，禁问概念引入意义类空泛题。判定与收尾契约不变。"
    ),
    "explore": (
        "【引导档位：深度探索】以理解概念本身为导向：追问含义、原理与相邻边界，"
        "引导用户用自己的话把概念讲透，不要求一字不差背定义。判定与收尾契约不变。"
    ),
}

#: 1.2.1 任务三（防漂移）：周期性重读校准块。每 N 轮（配置
#: ``ai_feynman_recalibrate_every_turns``，默认 3）拼在 system 末尾——靠近生成端
#: 的位置重申语气与章节边界，长对话不跑偏。刻意短小，不挤历史预算。
RECALIBRATION_BLOCK: Final[str] = (
    "【重读校准】重新对照上述费曼规则：保持注入性格的语气不跑偏；"
    "提问严格限定注入章节，禁越界它章；一次一题、一题一问，提完即停；"
    "不审视不质问，同一概念模型主动追问不过一次。"
)

#: The four question types (F33). Also the value domain of the skill's 「类型」
#: column, which rides in ``payload`` per 冲突②.
QUESTION_TYPES: Final[tuple[str, ...]] = ("概念理解", "原理推导", "易错辨析", "实际应用")

#: 假设④: the skill says "positive integer" with no bound. 3 is the floor below
#: which four types cannot each appear; 10 is the ceiling above which a
#: 1-concurrency channel queues for too long to be usable.
_MIN_QUESTIONS: Final[int] = 3
_MAX_QUESTIONS: Final[int] = 10

#: F34's nine numbers, verbatim, on a six-question basis. A D4 protected rule.
_BASE_MIX: Final[dict[str, tuple[int, int, int, int]]] = {
    "beginner": (3, 1, 1, 1),
    "intermediate": (2, 2, 1, 1),
    "advanced": (1, 2, 1, 2),
}

#: Field-length ceilings. Generous enough for a real explanation, tight enough
#: that a runaway reply cannot bloat one row (C6 caps a user's total at ~200KB).
_CONCEPT_MAX: Final[int] = 200
_TEXT_MAX: Final[int] = 1000

#: D7 requires a format-correction retry. This is the instruction appended for
#: that single retry; it names the defect so the model knows what to fix rather
#: than being told merely "try again".
FORMAT_RETRY_INSTRUCTION: Final[str] = (
    "你上一次的收尾输出不符合契约（{reason}）。"
    "请只重新输出一个 JSON 对象，形如 "
    '{{"weaknesses":[{{"concept_name":"概念名","severity":"错误",'
    '"evidence":"第 N 题：用户的具体表现","suggestion":"可执行的复习动作"}}],'
    '"passed":["本轮判正确且复测守住的概念名"]}}。'
    "severity 只能取 错误 / 未作答 / 讲后仍未通过 / 含糊 / 部分正确 五者之一。"
    "JSON 之外不要输出任何文字、不要加代码围栏。没有薄弱点就输出 "
    '{{"weaknesses":[],"passed":[...]}}。'
)


# ---------------------------------------------------------------------------
# The compressed system prompt (D1 / D5)
# ---------------------------------------------------------------------------

#: Injected as the system message. Every clause here traces to a row in the
#: confirmed table; nothing was added that the table does not list.
#:
#: Deliberately contains NO filesystem path, NO StudyVault reference and NO
#: worked example (F62 deleted): the original's example was about 连续/间断点 and
#: would both leak a path and tempt the model to reuse that example as a question.
FEYNMAN_SYSTEM_PROMPT: Final[str] = (
    "你是费曼学习法辅导者：讲述驱动理解，讲不清即盲区。"
    "先让用户讲再补缺口不灌输，用用户语言。"
    "不奉承不批评：只说差在哪与下一步。\n"
    "\n"
    "【性格】注入保持，仅用户要求换："
    "好奇的学生——语气活泼偶加神态语气词少量不幼稚；"
    "困惑请用户讲，不审视；"
    "答错/不全/含糊切教师讲解，讲完交还学生；"
    "循循善诱的教师——温和耐心先肯定对的部分；"
    "递进提示不直给答案：指方向→讲原则→给关键一步，每级等接话；"
    "不会或反复卡住才完整讲解。\n"
    "\n"
    "【表达】回复短：提问一句、点评一两句、讲解最多三四句；"
    "不复述原话不堆清单。\n"
    "\n"
    "【节奏】一次只提一题，一题只含一个问句，提完即停，"
    "禁自问自答。"
    "内部规划N题逐题出；题号/类型/概念/判定要点不展示，"
    "题目不暗示答案。禁问「概念引入意义」类空泛题。\n"
    "\n"
    "【出题】四类：概念理解（含义/图像/边界）、原理推导（为什么/步骤/前提）、"
    "易错辨析（误解/混淆/失效边界）、实际应用（怎么用/判断估计）。"
    "按熟练度配比（6题按比例缩放）："
    "入门 概念理解/原理推导/易错辨析/实际应用 = 3/1/1/1；进阶 = 2/2/1/1；精通 = 1/2/1/2。"
    "由浅入深最难题放最后，同类不扎堆。用自己的话答不背书。"
    "主题目须覆盖章节全范围知识点，禁只盯单一概念。"
    "按【量化权重】：高权重多问换情境，过关降权擅长最多一问。"
    "出题前对照历史自查语义重复，重复换未考概念。\n"
    "\n"
    "【口误宽容】语音转文字/同音字/笔误不判错不批评，按最可能本意理解；"
    "仅影响判定时轻提示「是不是想说X」，不计薄弱点。\n"
    "\n"
    "【判定】定性即可：含义讲对即正确，不要求一字不差背定义，"
    "措辞不同、举例代定义不扣分。四档：正确（核心对无实质错误）；"
    "部分正确（核心对漏关键条件/步骤）；错误（核心理解有误）；"
    "含糊（堆术语无实质、绕圈、自相矛盾）。部分正确/含糊不得放宽为正确。"
    "正确档简短肯定进下一题，不质疑不复问。"
    "仅空回答/整句拒答(不会/跳过/直接告诉我)记未作答完整讲解入清单；"
    "有实质解释哪怕短按四档判，禁短答判未作答；"
    "含不知道但附实质解释按内容判档；学生反问不算拒答，先简答再回本题。"
    "缺无法推导的事实→直接给不追问。\n"
    "\n"
    "【讲解与复测】部分正确/错误/含糊触发："
    "①点出对的部分；②一句说清盲区；③简洁通俗讲清，"
    "抽象概念配类比说失效边界，代码/公式直描；"
    "④换角度复测一次，通过才过关；"
    "不过记「讲后仍未通过」进下一题。"
    "同一概念模型主动追问最多一次，仍不清讲解换概念禁连环追问；"
    "追问不占题数额度，用户主动追问不限。\n"
    "\n"
    "【资料】章节/熟练度/题数/性格/进度注入不追问。"
    "提问讲解严格限定注入章节，禁越界它章；扯远一句拉回。"
    "无本书资料如实说「本书未收录相关内容」，仅就用户所述判定不编造。"
    "延伸阅读只输出文档标题。\n"
    "\n"
    "【收尾】N题走完只输出一个JSON对象，外无文字或围栏："
    '{"weaknesses":[{"concept_name":"概念名","severity":"错误",'
    '"evidence":"第 N 题：用户的具体表现",'
    '"suggestion":"可执行动作：回哪段重做或复述"}],'
    '"passed":["判正确的概念名"]}。'
    "severity 取 错误/未作答/讲后仍未通过/含糊/部分正确；正确入passed不入weaknesses。"
    "排序：错误/未作答/讲后仍未通过 > 含糊 > 部分正确。"
    "逐题核对本轮问答记录：非正确档各留一条 weaknesses，"
    "evidence指明题号与表现；"
    "判正确入passed；有非正确档weaknesses禁空；"
    "全部正确则 weaknesses 为空、passed列全部概念。"
    "与命题共用薄弱点记录供看板重考，concept_name须真实。"
    "可选question_type与ref_node_title（文档标题）。"
)

#: v1.2.6 需求4：收尾 JSON 契约的受保护后缀。提示词正文后台可配
#: （ai_feynman_system_prompt），但收尾契约是解析器与看板的硬依赖，
#: 代码恒追加在 system 末尾——管理员把正文改成什么都删不掉它。
#: 刻意精简，不挤占历史预算；字段口径与【收尾】段逐字一致。
CLOSING_CONTRACT_GUARD: Final[str] = (
    "【系统保护·收尾契约，不可删除】本轮收尾只输出一个 JSON 对象，外无文字或代码围栏："
    '{"weaknesses":[{"concept_name":"概念名","severity":"错误",'
    '"evidence":"第 N 题：用户的具体表现","suggestion":"可执行复习动作"}],'
    '"passed":["判正确的概念名"],'
    '"tree":[{"index":1,"concept":"概念名","verdict":"correct","is_followup":false,'
    '"parent_index":null,"related":[],"drift":false}]}。'
    "severity 只取 错误/未作答/讲后仍未通过/含糊/部分正确；"
    "非正确档各留一条 weaknesses，判正确入 passed；全部正确则 weaknesses 为空。"
    "tree 按本轮问答先后逐节点记录：index 从 1 递增；concept 为该问所考概念；"
    "verdict 取 correct/partial/wrong/vague/unanswered，提问未判定时为 null；"
    "追问节点 is_followup=true 且 parent_index 指向所追问的主干节点 index，"
    "主干节点 is_followup=false、parent_index=null；related 填跨章关联节点的 index；"
    "drift=true 标记偏航（所问概念越出注入章节）。tree 缺失或个别条目残缺不判失败，"
    "但须尽力输出完整轨迹。"
)


#: 1.8.0 对话树：每轮节点标记。模型在非收尾轮正文尾部输出单行
#: ``@@NODE@@{json}``，后端流式剥离后发独立 node 帧。协议放受保护后缀
#: （与收尾守卫同理：管理员改正文删不掉它），不占基础常量 4000 字节门禁。
NODE_MARKER: Final[str] = "@@NODE@@"

NODE_PROTOCOL_BLOCK: Final[str] = (
    "【系统保护·节点标记，不可删除】非收尾轮每次回复的最后，另起一行输出一个节点标记："
    "@@NODE@@ 后紧跟一个 JSON 对象（同一行，无代码围栏），形如 "
    '{"concept":"本次所考概念","verdict":"correct","is_followup":false,'
    '"parent_index":null,"related":[],"drift":false,"index":1,"is_retest":false}。'
    "index 为本节点全树序号（从 1 递增，含追问/复测节点）；"
    "verdict 取 correct/partial/wrong/vague/unanswered；本次只提问未判定时为 null。"
    "追问节点 is_followup=true 且 parent_index 指向所追问主干节点的序号（从 1 计）；"
    "related 填跨章关联节点序号；所问概念越出注入章节时 drift=true。"
    "模型主动追问/复测必须标 is_followup=true 且 parent_index 指向所复测主干节点，"
    "复测另标 is_retest=true，不占题数额度。"
    "标记行由系统剥离展示，正文不要提及它；收尾轮只输出收尾 JSON，不输出节点标记。"
)


def split_node_marker(text: str) -> tuple[str, str | None]:
    """Split an accumulated reply into visible text and the raw node payload.

    Args:
        text: the full reply text (marker included, if any).

    Returns:
        tuple: ``(visible_text, payload)``. Without a marker the text is
        returned unchanged and payload is None -- absence is never a failure.
    """
    position = text.find(NODE_MARKER)
    if position < 0:
        return text, None
    return text[:position], text[position + len(NODE_MARKER) :]


def parse_node_frame(payload: str) -> dict[str, Any] | None:
    """Parse one ``@@NODE@@`` payload leniently into a node-frame dict.

    缺字段不判失败：坏 JSON / 缺概念返回 None（端点不发 node 帧，前端推断
    兜底）；verdict 越域宽容置 None；is_followup/drift 用严格布尔。

    Args:
        payload: raw JSON text following the marker.

    Returns:
        dict | None: the node frame body, or None when unusable.
    """
    try:
        raw: object = json.loads(payload.strip())
    except (ValueError, TypeError):
        return None
    if not isinstance(raw, dict):
        return None
    concept, err = _clean_text(raw.get("concept"), "concept", _CONCEPT_MAX)
    if err is not None or concept is None:
        return None
    verdict = raw.get("verdict")
    if verdict is not None and (not isinstance(verdict, str) or verdict not in TREE_VERDICTS):
        verdict = None
    parent = raw.get("parent_index")
    if parent is not None and (isinstance(parent, bool) or not isinstance(parent, int)):
        parent = None
    related_raw = raw.get("related")
    related: list[int] = []
    if isinstance(related_raw, list):
        for value in related_raw:
            if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
                related.append(value)
    index = raw.get("index")
    if index is not None and (
        isinstance(index, bool) or not isinstance(index, int) or index < 1
    ):
        index = None
    return {
        "concept": concept,
        "verdict": verdict,
        "is_followup": raw.get("is_followup") is True,
        "parent_index": parent,
        "related": related,
        "drift": raw.get("drift") is True,
        "index": index,
        "is_retest": raw.get("is_retest") is True,
    }


def detect_drift_by_lexical(concept: str, scope_text: str) -> bool:
    """Lexical drift fallback: is the concept absent from the injected scope?

    偏航双重判定的后端兜底（模型自报 OR 词面命中任一即偏航）。风格照
    ``quiz_service.is_exercise_page``：纯词面包含比对，不做语义猜测。
    无资料/无概念时不妄判（冲突③：空检索不中止本轮）。

    Args:
        concept: the concept the model says it examined.
        scope_text: chapter title(s) + injected passage bodies.

    Returns:
        bool: True only when there IS scope evidence and the concept's
        surface form is wholly absent from it.
    """
    name = concept.strip()
    scope = scope_text.strip()
    if not name or not scope:
        return False
    if name in scope:
        return False
    # 中文概念取 2 字以上滑窗：任一词面片段命中即视为在范围内（「换元法」→「换元」）。
    # 纯 ASCII 概念不做子串滑窗——两字母片段几乎必然误命中，只做整词包含。
    if name.isascii():
        return True
    for size in range(len(name) - 1, 1, -1):
        for start in range(len(name) - size + 1):
            if name[start : start + size] in scope:
                return False
    return True


def feynman_prompt_hash() -> str:
    """SHA-256 of the injected prompt text (D1).

    Returns:
        str: hex digest of the UTF-8 encoded prompt. Computed rather than
        hard-coded so it can never disagree with the text actually sent.
    """
    return hashlib.sha256(FEYNMAN_SYSTEM_PROMPT.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 假设⑤ — ratio scaling
# ---------------------------------------------------------------------------


def question_mix(count: int, level: str) -> tuple[int, int, int, int]:
    """Scale F34's six-question mix to ``count`` questions.

    Rule ratified in 假设⑤: scale proportionally by largest-remainder
    apportionment (floor each share, leftover seats to the largest fractional
    parts, ties broken by type order), and guarantee each type at least one
    question when ``count >= 4``.

    The six-question case must reproduce the skill's nine numbers EXACTLY --
    they are a D4 protected rule, so the base table is returned unchanged rather
    than recomputed through the scaling path (which would be free to drift).

    Args:
        count: total questions, 3–10 (假设④).
        level: ``beginner`` / ``intermediate`` / ``advanced`` (F23's 入门/进阶/精通).

    Returns:
        tuple[int, int, int, int]: per-type counts summing to ``count``.

    Raises:
        ValueError: ``count`` out of range or ``level`` unknown. Refused rather
            than silently defaulted: a wrong mix is a D4 violation, and quietly
            falling back would hide it.
    """
    if not _MIN_QUESTIONS <= count <= _MAX_QUESTIONS:
        raise ValueError(f"题数必须在 {_MIN_QUESTIONS} 到 {_MAX_QUESTIONS} 之间，收到 {count}")
    if level not in _BASE_MIX:
        raise ValueError(f"未知熟练度等级：{level}")

    base = _BASE_MIX[level]
    if count == 6:
        return base

    # Largest-remainder apportionment: floor each proportional share, then hand
    # the leftover seats to the types with the biggest fractional part.
    #
    # Handing the remainder out in fixed type order was tried first and is WRONG:
    # for 10 questions at 精通 (base 1/2/1/2) the floors are 1/3/1/3, and giving
    # the two leftovers to types 1 and 2 yields 2/4/1/3 -- it inflates 原理推导
    # and starves 易错辨析, i.e. it silently changes the emphasis the skill's
    # ratio encodes. Largest-remainder gives 2/3/2/3, which is what "按比例缩放"
    # actually means. Ties break by type order, so the result is deterministic.
    exact = [count * n / 6 for n in base]
    scaled = [int(value) for value in exact]
    remainder = count - sum(scaled)
    order = sorted(range(4), key=lambda i: (-(exact[i] - scaled[i]), i))
    for index in order[:remainder]:
        scaled[index] += 1

    # Each type at least one when there is room. Take from the currently largest
    # bucket so the intended emphasis survives the adjustment.
    if count >= 4:
        for index in range(4):
            while scaled[index] == 0:
                donor = max(range(4), key=lambda i: scaled[i])
                if scaled[donor] <= 1:
                    break
                scaled[donor] -= 1
                scaled[index] += 1

    # Flooring plus the at-least-one pass can overshoot; trim from the largest.
    while sum(scaled) > count:
        donor = max(range(4), key=lambda i: scaled[i])
        scaled[donor] -= 1

    return (scaled[0], scaled[1], scaled[2], scaled[3])


# ---------------------------------------------------------------------------
# D7 — the closing-list contract
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WeaknessItem:
    """One validated weakness from the closing list.

    Attributes:
        concept_name: the concept the reader failed to explain.
        severity: one of :data:`SEVERITY_VALUES`.
        evidence: which question and what exactly went wrong.
        suggestion: an actionable review step.
        question_type: the skill's 「类型」 column, payload-only per 冲突②.
        ref_node_title: the skill's 「延伸阅读」 title, payload-only per 冲突②.
    """

    concept_name: str
    severity: str
    evidence: str
    suggestion: str
    question_type: str | None = None
    ref_node_title: str | None = None

    def as_contract(self) -> dict[str, str]:
        """Project to exactly D7's four fields.

        Returns:
            dict[str, str]: the contract object, with no payload extras. Kept
            separate from the dataclass so a new optional column cannot leak
            into the contract by accident.
        """
        return {
            "concept_name": self.concept_name,
            "severity": self.severity,
            "evidence": self.evidence,
            "suggestion": self.suggestion,
        }


def _extract_json(text: str) -> object | None:
    """Pull the JSON object out of a reply, tolerating prose and fences.

    Same tolerance as ``quiz_service._extract_json``: the model is told to emit
    only JSON, but a fence is the commonest deviation, and rejecting it would
    spend a retry -- and on a 1-concurrency channel a retry costs a real slot.

    Args:
        text: the accumulated reply.

    Returns:
        object | None: parsed object, or None when no JSON could be found.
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


def _clean_text(value: object, field: str, limit: int) -> tuple[str, None] | tuple[None, str]:
    """Validate one required string field.

    Args:
        value: raw value from the model.
        field: field name, used in the failure reason.
        limit: maximum length.

    Returns:
        tuple: ``(trimmed, None)`` or ``(None, reason)``.
    """
    if not isinstance(value, str) or not value.strip():
        return None, f"缺少 {field} 或为空"
    trimmed = value.strip()
    if len(trimmed) > limit:
        return None, f"{field} 超长"
    return trimmed, None


def _validate_item(raw: object, position: int) -> WeaknessItem | str:
    """Validate one closing-list entry.

    Args:
        raw: one element of ``weaknesses``.
        position: 1-based index, for a human-readable reason.

    Returns:
        WeaknessItem | str: the item, or a failure reason naming the defect so
        the format-correction retry can tell the model what to fix.
    """
    label = f"第 {position} 条"
    if not isinstance(raw, dict):
        return f"{label}不是对象"

    concept, err = _clean_text(raw.get("concept_name"), "concept_name", _CONCEPT_MAX)
    if err is not None or concept is None:
        return f"{label}{err}"
    evidence, err = _clean_text(raw.get("evidence"), "evidence", _TEXT_MAX)
    if err is not None or evidence is None:
        return f"{label}{err}"
    suggestion, err = _clean_text(raw.get("suggestion"), "suggestion", _TEXT_MAX)
    if err is not None or suggestion is None:
        return f"{label}{err}"

    severity = raw.get("severity")
    if not isinstance(severity, str) or severity.strip() not in SEVERITY_VALUES:
        # NOT coerced. Mapping 「严重」 to 「错误」 would invent data the model
        # never produced; the retry asks it to use the real vocabulary instead.
        return f"{label}severity 取值非法（只能是 错误/未作答/讲后仍未通过/含糊/部分正确）"

    question_type = raw.get("question_type")
    if isinstance(question_type, str):
        question_type = question_type.strip() or None
        if question_type is not None and question_type not in QUESTION_TYPES:
            # An unknown type is dropped rather than failing the whole list: it
            # is an optional payload extra, not part of D7's contract.
            question_type = None
    else:
        question_type = None

    ref_title = raw.get("ref_node_title")
    if isinstance(ref_title, str):
        ref_title = ref_title.strip()[:_CONCEPT_MAX] or None
    else:
        ref_title = None

    return WeaknessItem(
        concept_name=concept,
        severity=severity.strip(),
        evidence=evidence,
        suggestion=suggestion,
        question_type=question_type,
        ref_node_title=ref_title,
    )


#: 1.8.0 对话树：verdict 值域（英文线上枚举；展示层中文映射在前端）。
TREE_VERDICTS: Final[tuple[str, ...]] = (
    "correct",
    "partial",
    "wrong",
    "vague",
    "unanswered",
)

#: 1.10.0 判定守卫（v2.0.1 需求14 收紧）：整句锚定的拒答/跳过话术。
#: 旧版是无锚点子串（``不知道|不会|…``），把「我不清楚边界，但核心是夹逼」这类
#: 含实质解释的回答也判成未作答（站主反馈的误判根因）。现改为**整句**匹配：
#: 仅当清洗标点后整句 ≤12 字且完全命中本式才记未作答（见 :func:`_is_unanswered`）。
UNANSWERED_RE: Final[re.Pattern[str]] = re.compile(
    r"^(我)?(不知道|不会|不清楚|没头绪|跳过|下一题|下一个|直接告诉我(答案)?(吧)?)[。！!？?~～]*$"
)

#: 清洗用：去掉全部标点与空白（CJK 表意文字是 word 字符，不会被 ``\W`` 误删）。
_UNANSWERED_STRIP_RE: Final[re.Pattern[str]] = re.compile(r"[\W_]+")

#: 整句拒答的长度上限（清洗标点后）。超过它必然携带实质内容，走四档而非未作答。
_UNANSWERED_MAX_LEN: Final[int] = 12


def _is_unanswered(answer: str) -> bool:
    """Judge whether a round answer is genuinely unanswered (v2.0.1 需求14).

    仅三种情形记未作答：①空/纯空白；②纯标点（清洗后为空）；③清洗标点后整句
    ≤12 字且**整句**命中拒答话术（不知道/不会/跳过/下一题/直接告诉我…）。含实质
    解释的回答——哪怕以「我不清楚…」开头——一律不判未作答，交四档兜底。

    Args:
        answer: the reader's answer text for one round node.

    Returns:
        bool: True only for a genuine refusal / empty answer.
    """
    text = answer.strip()
    if not text:
        return True
    cleaned = _UNANSWERED_STRIP_RE.sub("", text)
    if not cleaned:
        return True
    if len(cleaned) > _UNANSWERED_MAX_LEN:
        return False
    # 对清洗后的整句跑锚定式（尾部标点已被清掉，[。！!？?~～]* 匹配空串）。
    return UNANSWERED_RE.fullmatch(cleaned) is not None

#: 1.10.0 判定守卫：逐轮节点 verdict → D7 严重度的确定性映射。
#: correct 不入薄弱点（进 passed）；「讲后仍未通过」是复测结果，节点 verdict
#: 值域里没有对应档，只能由模型收尾给出，映射不臆造。
TREE_VERDICT_TO_SEVERITY: Final[dict[str, str]] = {
    "wrong": "错误",
    "unanswered": "未作答",
    "vague": "含糊",
    "partial": "部分正确",
}


@dataclass(frozen=True, slots=True)
class TreeNode:
    """One validated node of the round's dialogue tree (1.8.0).

    Attributes:
        index: 1-based position in the round's Q&A order.
        concept: the concept this question examined.
        verdict: one of :data:`TREE_VERDICTS`, or None when unjudged.
        is_followup: True for a follow-up branch off a main-trunk node.
        parent_index: the trunk node's index a follow-up hangs off; None on trunk.
        related: indexes of cross-chapter related nodes (dashed edges).
        drift: True when the question strayed outside the injected chapter(s).
    """

    index: int
    concept: str
    verdict: str | None
    is_followup: bool
    parent_index: int | None
    related: list[int]
    drift: bool


def _validate_tree_node(raw: object) -> TreeNode | None:
    """Validate one tree entry; bad entries are skipped, never fatal.

    缺 tree/node 字段不判失败是硬红线：旧提示词与旧客户端的收尾输出没有
    tree，解析必须照常成功。坏条目（非对象/缺概念/index 非法/verdict 越域）
    静默跳过，绝不把整轮收尾拖进格式重试。

    Args:
        raw: one element of the ``tree`` array.

    Returns:
        TreeNode | None: the node, or None when the entry is unusable.
    """
    if not isinstance(raw, dict):
        return None
    concept, err = _clean_text(raw.get("concept"), "concept", _CONCEPT_MAX)
    if err is not None or concept is None:
        return None
    index = raw.get("index")
    if isinstance(index, bool) or not isinstance(index, int) or index < 1:
        return None
    verdict = raw.get("verdict")
    if verdict is not None and (not isinstance(verdict, str) or verdict not in TREE_VERDICTS):
        return None
    parent = raw.get("parent_index")
    if parent is not None and (isinstance(parent, bool) or not isinstance(parent, int)):
        parent = None
    related_raw = raw.get("related")
    related: list[int] = []
    if isinstance(related_raw, list):
        for value in related_raw:
            if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
                related.append(value)
    return TreeNode(
        index=index,
        concept=concept,
        verdict=verdict,
        is_followup=raw.get("is_followup") is True,
        parent_index=parent,
        related=related,
        drift=raw.get("drift") is True,
    )


@dataclass(frozen=True, slots=True)
class ClosingResult:
    """The parsed closing turn: weaknesses, passed concepts and the tree (1.8.0).

    Attributes:
        weaknesses: validated non-correct judgements (D7 four-field contract).
        passed: concept names judged correct AND held under re-test / devil's
            advocate (F73 / 冲突⑤). An all-correct round has empty weaknesses
            and a full passed list -- still a valid round that writes the board.
        tree: validated dialogue-tree nodes; EMPTY when the reply carries no
            tree (older prompts) -- absence is never a failure.
    """

    weaknesses: list[WeaknessItem]
    passed: list[str]
    tree: list[TreeNode]


def parse_weakness_payload(text: str) -> tuple[list[WeaknessItem], None] | tuple[None, str]:
    """Parse and validate the closing list against D7 (weaknesses only).

    Kept for callers that only need the weakness list. The full closing contract
    (weaknesses + passed) is :func:`parse_closing_payload`.

    Args:
        text: the accumulated model reply for the closing turn.

    Returns:
        tuple: ``(items, None)`` on success -- including an EMPTY list, which is
        a real outcome for a reader who answered everything correctly -- or
        ``(None, reason)`` naming the first defect found.
    """
    result, failure = parse_closing_payload(text)
    if failure is not None or result is None:
        return None, failure or "解析失败"
    return result.weaknesses, None


def parse_closing_payload(text: str) -> tuple[ClosingResult, None] | tuple[None, str]:
    """Parse the full 1.2 closing contract: ``weaknesses`` + optional ``passed``.

    Args:
        text: the accumulated model reply for the closing turn.

    Returns:
        tuple: ``(ClosingResult, None)`` on success, or ``(None, reason)`` naming
        the first defect. ``passed`` is optional for backward compatibility: a
        reply without it parses to an empty passed list (older prompt versions).
    """
    payload = _extract_json(text)
    if not isinstance(payload, dict):
        return None, "输出不是合法 JSON 对象"
    raw_items = payload.get("weaknesses")
    if not isinstance(raw_items, list):
        return None, "缺少 weaknesses 数组"

    items: list[WeaknessItem] = []
    for position, raw in enumerate(raw_items, start=1):
        outcome = _validate_item(raw, position)
        if isinstance(outcome, str):
            return None, outcome
        items.append(outcome)

    # F56 / 冲突④: stable sort by severity tier (错误/未作答/讲后仍未通过 share
    # rank 0), preserving the model's within-tier order (question order).
    items.sort(key=lambda item: _SEVERITY_RANK[item.severity])

    passed: list[str] = []
    raw_passed = payload.get("passed")
    if isinstance(raw_passed, list):
        seen: set[str] = set()
        for raw in raw_passed:
            if not isinstance(raw, str):
                continue
            name = raw.strip()[:_CONCEPT_MAX]
            if name and name not in seen:
                seen.add(name)
                passed.append(name)

    # 1.8.0 对话树：宽容解析——缺失/非数组/坏条目都不判失败（硬红线）。
    tree: list[TreeNode] = []
    raw_tree = payload.get("tree")
    if isinstance(raw_tree, list):
        for raw in raw_tree:
            node = _validate_tree_node(raw)
            if node is not None:
                tree.append(node)
    return ClosingResult(weaknesses=items, passed=passed, tree=tree), None


# ---------------------------------------------------------------------------
# 1.10.0 判定守卫 — 收尾对账（确定性兜底，零模型调用）
# ---------------------------------------------------------------------------


def _record_text(value: object, limit: int) -> str:
    """Coerce one client-supplied record field to a clipped string.

    Args:
        value: raw field from the uploaded node record.
        limit: maximum length.

    Returns:
        str: trimmed text, or "" when absent / not a string.
    """
    if not isinstance(value, str):
        return ""
    return value.strip()[:limit]


def _node_severity(record: dict[str, Any]) -> str | None:
    """Map one node record to a D7 severity, or None when it passes / unjudged.

    判定权威是逐轮 node 帧（前端回填后的 treeNodes）：非 correct 档按映射
    落severity；verdict=null 的主干节点仅当回答为空/纯标点、或整句短拒答
    （:func:`_is_unanswered`）才补「未作答」——含实质解释哪怕带「不知道/
    不清楚」字样也绝不冤枉（v2.0.1 需求14 修复的误判根因），返回 None 走
    中性档。追问节点 verdict=null 不补（追问未判定不是薄弱点）。

    Args:
        record: one uploaded round-node dict.

    Returns:
        str | None: severity, or None when the node needs no weakness row.
    """
    verdict = record.get("verdict")
    if isinstance(verdict, str) and verdict in TREE_VERDICT_TO_SEVERITY:
        return TREE_VERDICT_TO_SEVERITY[verdict]
    if verdict == "correct":
        return None
    if record.get("is_followup") is True:
        return None
    answer = _record_text(record.get("user_answer"), 8000)
    if _is_unanswered(answer):
        return "未作答"
    return None


def _record_evidence(record: dict[str, Any], severity: str) -> str:
    """Build the evidence line for a deterministic weakness item.

    Args:
        record: one uploaded round-node dict.
        severity: the mapped severity.

    Returns:
        str: question + answer summary (clipped to the D7 field ceiling).
    """
    index = record.get("index")
    label = f"第 {index} 题" if isinstance(index, int) and not isinstance(index, bool) else "本轮"
    question = _record_text(record.get("question"), 120)
    answer = _record_text(record.get("user_answer"), 200)
    if severity == "未作答":
        detail = "未给出实质回答" if not answer else f"回答：{answer}"
    elif answer:
        detail = f"回答：{answer}"
    else:
        detail = "判定非正确档"
    head = f"{label}（{severity}）："
    if question:
        head += f"问「{question}」；"
    return (head + detail)[:_TEXT_MAX]


def _record_suggestion(record: dict[str, Any]) -> str:
    """Build an actionable review suggestion for a deterministic item.

    Args:
        record: one uploaded round-node dict.

    Returns:
        str: a concrete review step naming the concept.
    """
    concept = _record_text(record.get("concept"), _CONCEPT_MAX) or "该概念"
    return f"回到本章「{concept}」相关段落重读，用自己的话复述一遍，再重做本轮该题。"[:_TEXT_MAX]


def reconcile_closing(
    parsed: ClosingResult | None,
    nodes: list[dict[str, Any]],
) -> ClosingResult | None:
    """Reconcile the model's closing list against the round's node records.

    1.10.0 判定守卫（站主反馈：太容易判「未作答」、没答完时收尾清单为空）。
    逐轮 node 帧是判定权威：模型收尾漏掉的非正确档按记录补齐，correct 节点
    补进 passed；模型解析失败但有记录时直接由记录合成清单（不再 closing_failed）。
    nodes 为空（旧客户端不传）原样返回 parsed，行为与从前完全一致。

    模型已给出的同概念条目不覆盖（模型措辞更具体）；只补缺漏。补齐条目按
    D7 四字段契约生成，severity 走确定性映射，绝不把有实质解释的回答判未作答。

    Args:
        parsed: the model's parsed closing result, or None when parsing failed.
        nodes: client-uploaded round-node records (index/concept/verdict/
            is_followup/parent_index/related/drift/user_answer/question).

    Returns:
        ClosingResult | None: reconciled result; None only when parsing failed
        AND there are no usable records (caller keeps record_parse_failure).
    """
    usable: list[dict[str, Any]] = []
    for record in nodes:
        if not isinstance(record, dict):
            continue
        concept = _record_text(record.get("concept"), _CONCEPT_MAX)
        if not concept:
            continue
        usable.append(record)
    if not usable:
        return parsed

    weaknesses: list[WeaknessItem] = list(parsed.weaknesses) if parsed is not None else []
    passed: list[str] = list(parsed.passed) if parsed is not None else []
    covered = {item.concept_name for item in weaknesses}
    passed_set = set(passed)

    for record in usable:
        concept = _record_text(record.get("concept"), _CONCEPT_MAX)
        severity = _node_severity(record)
        if severity is None:
            verdict = record.get("verdict")
            if verdict == "correct" and concept not in passed_set and concept not in covered:
                passed.append(concept)
                passed_set.add(concept)
            continue
        if concept in covered:
            continue
        weaknesses.append(
            WeaknessItem(
                concept_name=concept,
                severity=severity,
                evidence=_record_evidence(record, severity),
                suggestion=_record_suggestion(record),
            )
        )
        covered.add(concept)

    weaknesses.sort(key=lambda item: _SEVERITY_RANK[item.severity])

    tree: list[TreeNode] = list(parsed.tree) if parsed is not None else []
    if not tree:
        for position, record in enumerate(usable, start=1):
            index = record.get("index")
            if isinstance(index, bool) or not isinstance(index, int) or index < 1:
                index = position
            verdict = record.get("verdict")
            if verdict is not None and (
                not isinstance(verdict, str) or verdict not in TREE_VERDICTS
            ):
                verdict = None
            parent = record.get("parent_index")
            if parent is not None and (isinstance(parent, bool) or not isinstance(parent, int)):
                parent = None
            related_raw = record.get("related")
            related: list[int] = []
            if isinstance(related_raw, list):
                for value in related_raw:
                    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
                        related.append(value)
            tree.append(
                TreeNode(
                    index=index,
                    concept=_record_text(record.get("concept"), _CONCEPT_MAX),
                    verdict=verdict,
                    is_followup=record.get("is_followup") is True,
                    parent_index=parent,
                    related=related,
                    drift=record.get("drift") is True,
                )
            )
    return ClosingResult(weaknesses=weaknesses, passed=passed, tree=tree)


# ---------------------------------------------------------------------------
# Persistence (D7 / C1 / C3)
# ---------------------------------------------------------------------------


async def _round_exists(
    session: AsyncSession, *, user_id: uuid.UUID, space_id: uuid.UUID, round_id: str
) -> bool:
    """Whether this round has already been written.

    A9 lets the frontend retry once, so the same round can arrive twice. Without
    this check every weakness would be duplicated and the mastery badges would
    inflate. The snapshot row is the marker: it is written in the same flush as
    the weakness rows, so its presence means the whole round landed.

    Args:
        session: database session.
        user_id: owner.
        space_id: book.
        round_id: caller-supplied round identifier.

    Returns:
        bool: True when a snapshot for this round already exists.
    """
    existing = await session.scalar(
        select(LearningEntry.id)
        .where(LearningEntry.user_id == user_id)
        .where(LearningEntry.space_id == space_id)
        .where(LearningEntry.entry_type == EntryType.FEYNMAN)
        # ``as_string()`` rather than the PostgreSQL-only ``.astext``: JsonDict is
        # ``JSON().with_variant(JSONB, "postgresql")``, and the generic JSON
        # comparator has no ``astext`` attribute -- using it raises
        # AttributeError at query-build time, not at execution, so it would break
        # every call rather than only the SQLite path.
        .where(LearningEntry.payload["round_id"].as_string() == round_id)
        .limit(1)
    )
    return existing is not None


async def persist_weaknesses(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID,
    chapter: str | None,
    items: list[WeaknessItem],
    round_id: str,
    tokens_used: int | None = None,
    passed: list[str] | None = None,
    persona: str | None = None,
    tree: list[TreeNode] | None = None,
) -> bool:
    """Write the closing list: snapshot + one row per weakness + one per pass.

    Three row kinds on purpose. ``entry_type=feynman`` is the round's snapshot;
    ``entry_type=weakness`` is one row per non-correct concept (what the mastery
    badges, review queue and quiz re-test aggregate over); ``entry_type=feynman_pass``
    is one row per concept judged correct AND held under re-test (1.2 / F73), so an
    all-correct round still writes the board and flips those concepts to 🟢.

    Append-only (C1): nothing here updates or deletes an existing row.

    Args:
        session: database session. The caller owns the commit boundary.
        user_id: owner (C3 double key).
        space_id: book (C3 double key).
        chapter: chapter the round covered.
        items: validated weaknesses; may be empty.
        round_id: idempotency key for this round.
        tokens_used: usage from the response body, never estimated (C7).
        passed: concept names judged correct and held (1.2). Optional; older
            callers pass nothing and no pass rows are written.
        persona: the AI persona used this round (student/teacher), recorded in
            the snapshot for traceability.
        tree: validated dialogue-tree nodes (1.8.0). Optional: when absent or
            empty no tree row is written -- older prompts / callers stay
            byte-compatible. One ``entry_type=feynman_tree`` row per round,
            deduplicated by the same ``_round_exists`` guard as the snapshot.

    Returns:
        bool: True when rows were written, False when the round was already
        present (an A9 retry, not an error).
    """
    if await _round_exists(session, user_id=user_id, space_id=space_id, round_id=round_id):
        logger.info("费曼收尾重复落库被去重 user=%s space=%s round=%s", user_id, space_id, round_id)
        return False

    passed = passed or []
    snapshot: dict[str, Any] = {
        "round_id": round_id,
        "prompt_version": FEYNMAN_PROMPT_VERSION,
        "prompt_hash": feynman_prompt_hash(),
        "weakness_count": len(items),
        "weaknesses": [item.as_contract() for item in items],
        "passed_count": len(passed),
        "passed": passed,
    }
    if persona is not None:
        snapshot["persona"] = persona
    session.add(
        LearningEntry(
            user_id=user_id,
            space_id=space_id,
            chapter=chapter,
            entry_type=EntryType.FEYNMAN,
            concept_name=None,
            severity=None,
            payload=snapshot,
            tokens_used=tokens_used,
        )
    )
    for item in items:
        payload: dict[str, Any] = {
            "round_id": round_id,
            "evidence": item.evidence,
            "suggestion": item.suggestion,
            "source": "feynman",
        }
        # 冲突②: the skill's two extra columns live here, not in the contract.
        if item.question_type is not None:
            payload["question_type"] = item.question_type
        if item.ref_node_title is not None:
            payload["ref_node_title"] = item.ref_node_title
        session.add(
            LearningEntry(
                user_id=user_id,
                space_id=space_id,
                chapter=chapter,
                entry_type=EntryType.WEAKNESS,
                concept_name=item.concept_name,
                severity=item.severity,
                payload=payload,
                tokens_used=None,
            )
        )
    # 1.2 (F73 / 冲突⑤): concepts that passed. A concept can appear in both lists
    # across questions; the aggregation resolves by latest event, so writing both
    # is honest -- the most recent judgement wins.
    for name in passed:
        session.add(
            LearningEntry(
                user_id=user_id,
                space_id=space_id,
                chapter=chapter,
                entry_type=EntryType.FEYNMAN_PASS,
                concept_name=name,
                severity=None,
                payload={"round_id": round_id, "source": "feynman"},
                tokens_used=None,
            )
        )
    # 1.8.0（步5）：探究轨迹行。仅收尾统一落库（追问轮 node 帧不单独落行），
    # 幂等由上面的整轮 _round_exists 守卫保证；tree 缺/空不写行（硬红线：
    # 既有三类行与旧调用方行为一字不动）。
    if tree:
        session.add(
            LearningEntry(
                user_id=user_id,
                space_id=space_id,
                chapter=chapter,
                entry_type=EntryType.FEYNMAN_TREE,
                concept_name=None,
                severity=None,
                payload={
                    "round_id": round_id,
                    "source": "feynman",
                    "tree": [asdict(node) for node in tree],
                },
                tokens_used=None,
            )
        )
    await session.flush()
    return True


async def record_parse_failure(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID,
    chapter: str | None,
    raw_text: str,
    reason: str,
    round_id: str,
    attempts: int,
) -> None:
    """Record a closing list that still failed after the format retry (D7).

    D7 forbids 静默丢弃. A failed round therefore leaves a durable, queryable row
    carrying the raw reply, so an operator can see what the model actually said
    and the reader's round is not simply lost. The raw text is clipped: this is
    diagnostic data, and C6 caps a user's total storage.

    Args:
        session: database session.
        user_id: owner.
        space_id: book.
        chapter: chapter the round covered.
        raw_text: the model's final reply, clipped for storage.
        reason: the last validation failure reason.
        round_id: idempotency key.
        attempts: how many attempts were made (2 when the retry also failed).
    """
    if await _round_exists(session, user_id=user_id, space_id=space_id, round_id=round_id):
        return
    session.add(
        LearningEntry(
            user_id=user_id,
            space_id=space_id,
            chapter=chapter,
            entry_type=EntryType.FEYNMAN,
            concept_name=None,
            severity=None,
            payload={
                "round_id": round_id,
                "parse_failed": True,
                "reason": reason,
                "attempts": attempts,
                "raw_text": raw_text[:4000],
                "prompt_version": FEYNMAN_PROMPT_VERSION,
                "prompt_hash": feynman_prompt_hash(),
            },
            tokens_used=None,
        )
    )
    await session.flush()
    logger.warning(
        "费曼收尾解析最终失败已留痕 user=%s space=%s round=%s attempts=%s reason=%s",
        user_id,
        space_id,
        round_id,
        attempts,
        reason,
    )
