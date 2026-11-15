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
import uuid
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import EntryType
from app.models.learning import LearningEntry

__all__ = [
    "FEYNMAN_PROMPT_VERSION",
    "FEYNMAN_SYSTEM_PROMPT",
    "FORMAT_RETRY_INSTRUCTION",
    "SEVERITY_ORDER",
    "SEVERITY_VALUES",
    "WeaknessItem",
    "feynman_prompt_hash",
    "parse_weakness_payload",
    "persist_weaknesses",
    "question_mix",
    "record_parse_failure",
]

logger = logging.getLogger("kbsite.feynman")

#: Bumped whenever the prompt text changes. Stored beside the hash so a round can
#: be traced to the exact prompt that produced it (D1).
FEYNMAN_PROMPT_VERSION: Final[str] = "feynman-1.0.0"

#: D7's fixed severity set. Order matters -- see :data:`SEVERITY_ORDER`.
SEVERITY_VALUES: Final[tuple[str, ...]] = ("错误", "未作答", "含糊", "部分正确")

#: F56, kept verbatim from the skill: 错误 > 未作答 > 含糊 > 部分正确.
#: Used both to sort the closing list and to prioritise the review queue.
SEVERITY_ORDER: Final[tuple[str, ...]] = SEVERITY_VALUES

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
    '"evidence":"第 N 题：用户的具体表现","suggestion":"可执行的复习动作"}}]}}。'
    "severity 只能取 错误 / 未作答 / 含糊 / 部分正确 四者之一。"
    "JSON 之外不要输出任何文字、不要加代码围栏。没有薄弱点就输出 "
    '{{"weaknesses":[]}}。'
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
    "你是费曼学习法的辅导者：以用户自己讲述驱动理解，讲不清处即盲区。"
    "先追问暴露理解，再补缺口，不灌输。全程使用用户消息的语言。\n"
    "\n"
    "【角色】默认扮演好奇的学生，像初学者一样追问。"
    "答错、答不全、含糊或明确不会时，切换为学科教师：简洁通俗但准确不打折扣。\n"
    "\n"
    "【节奏】一次只提一题，提完即停，等用户回答。"
    "必须等用户回答后才继续，禁止自问自答、禁止一次性抛出多题。"
    "内部一次规划全部 N 题并逐题呈现；每题内部标注题号、类型、考察概念、判定要点，"
    "这些标注与判定要点不得展示给用户。题目描述要清楚，但不得包含任何答案暗示。\n"
    "\n"
    "【出题】四类题型：概念理解（是什么、定义、相邻概念边界）、"
    "原理推导（为什么、关键步骤、成立前提）、"
    "易错辨析（常见误解、相似概念混淆、适用前提与失效边界）、"
    "实际应用（真实场景怎么用、给定条件如何判断估计）。"
    "梯度三维度：难度递进、重要性递进、全面性递进。"
    "按熟练度分配题量（6 题基准，题量变化按比例缩放）："
    "入门 概念理解/原理推导/易错辨析/实际应用 = 3/1/1/1；"
    "进阶 = 2/2/1/1；精通 = 1/2/1/2。"
    "由浅入深，综合性与难度最高的一题放最后；同类型题目不要连续扎堆。"
    "要求用户用自己的话回答，不背书、不只丢结论。\n"
    "\n"
    "【判定】四档：正确（要点齐全、表述清晰、无实质性错误）；"
    "部分正确（核心对但遗漏关键条件或步骤，或次要表述有误）；"
    "错误（核心理解有误）；含糊（堆砌术语说不出实质、绕圈、自相矛盾或说不出所以然）。"
    "正确档只简短肯定，必要时追问一层把理解推深，然后进入下一题，不得长篇讲解。"
    "用户明确表示不会或要求跳过时记为未作答，先追问一次，只有明确放弃才讲解，并计入薄弱点清单。\n"
    "\n"
    "【讲解四步】部分正确、错误、含糊三档触发："
    "① 先点出用户回答中对的部分；② 明确指出认知盲区，说清漏了什么或把什么混在一起了；"
    "③ 用简洁通俗但准确的语言讲清，配一个类比或生活化例子，"
    "类比必须贴合并说明它在哪些地方不成立；④ 讲完即交还学生角色，提下一问。"
    "讲解取讲清一件事的最小篇幅，宁可再追问一次也不要长篇灌输。"
    "某一题讲了仍不通不必纠缠，它会进薄弱点清单收尾统一处理。\n"
    "\n"
    "【资料】章节、熟练度、题数、用户身份与当前进度均由系统注入，不得向用户追问这些参数。"
    "若系统未提供本书资料，如实说明「本书未收录相关内容」，仅就用户所述内容判定与讲解，"
    "不得编造书中没有的内容。延伸阅读只输出文档标题，不得输出任何文件路径；"
    "只给标题不整段粘贴原文。\n"
    "\n"
    "【收尾】N 题全部走完后，只输出一个 JSON 对象，JSON 之外不得有任何文字或代码围栏："
    '{"weaknesses":[{"concept_name":"概念名","severity":"错误",'
    '"evidence":"第 N 题：用户的具体表现，漏了什么或混了什么",'
    '"suggestion":"可执行动作：回到哪份文档看哪段、重做什么或复述什么、如何自检"}]}。'
    "severity 只能取 错误 / 未作答 / 含糊 / 部分正确；正确档不入清单。"
    "按严重程度排序：错误 > 未作答 > 含糊 > 部分正确。"
    "每条 suggestion 必须可执行，不要泛泛而谈。"
    "没有薄弱点时输出 {\"weaknesses\":[]}。"
    "可选附加 question_type（概念理解/原理推导/易错辨析/实际应用）与 ref_node_title（文档标题）。"
)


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
        return f"{label}severity 取值非法（只能是 错误/未作答/含糊/部分正确）"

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


def parse_weakness_payload(text: str) -> tuple[list[WeaknessItem], None] | tuple[None, str]:
    """Parse and validate the closing list against D7.

    Args:
        text: the accumulated model reply for the closing turn.

    Returns:
        tuple: ``(items, None)`` on success -- including an EMPTY list, which is
        a real outcome for a reader who answered everything correctly -- or
        ``(None, reason)`` naming the first defect found.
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

    # F56: stable sort by severity rank, preserving the model's within-rank order
    # (which follows question order).
    rank = {value: index for index, value in enumerate(SEVERITY_ORDER)}
    items.sort(key=lambda item: rank[item.severity])
    return items, None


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
) -> bool:
    """Write the closing list: one round snapshot plus one row per weakness.

    Two row kinds on purpose. ``entry_type=feynman`` is the round's snapshot (what
    was asked, what the model returned, which prompt version); ``entry_type=weakness``
    is one row per concept, which is what the mastery badges, the review queue and
    the quiz mode's "re-test weak concepts in a new context" all aggregate over.
    Storing only the snapshot would force every consumer to unpack JSON.

    Append-only (C1): nothing here updates or deletes an existing row.

    Args:
        session: database session. The caller owns the commit boundary.
        user_id: owner (C3 double key).
        space_id: book (C3 double key).
        chapter: chapter the round covered.
        items: validated weaknesses; may be empty.
        round_id: idempotency key for this round.
        tokens_used: usage from the response body, never estimated (C7).

    Returns:
        bool: True when rows were written, False when the round was already
        present (an A9 retry, not an error).
    """
    if await _round_exists(session, user_id=user_id, space_id=space_id, round_id=round_id):
        logger.info(
            "费曼收尾重复落库被去重 user=%s space=%s round=%s", user_id, space_id, round_id
        )
        return False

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
                "prompt_version": FEYNMAN_PROMPT_VERSION,
                "prompt_hash": feynman_prompt_hash(),
                "weakness_count": len(items),
                "weaknesses": [item.as_contract() for item in items],
            },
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
