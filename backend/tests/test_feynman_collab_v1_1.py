"""1.1 feynman regressions: the closing turn keeps its evidence, and the
dashboard shows where each weakness came from.

Root cause of the reported bug ("有概率显示本章无薄弱点"): the feynman endpoint
reused the CHAT assembler whose C5 budget is 400 tokens -- smaller than the
feynman system prompt alone. ``remaining = max(0, 400 - fixed)`` was therefore
always 0, so history, passages and profile were ALL trimmed away. The closing
turn saw only "N 题已走完，请输出清单" with zero answer evidence and
probabilistically emitted ``{"weaknesses":[]}``.

These tests pin the fix at three layers:
* the assembler keeps the round's Q&A history under the feynman budget;
* the chat assembler's 400-token shape is UNCHANGED (C5 / gate 3);
* the dashboard returns ``source`` so feynman and quiz weaknesses are
  distinguishable, and the prompt carries the new closing constraints.
"""

from __future__ import annotations

import json

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import EntryType, UserRole, UserStatus
from app.models.learning import LearningEntry
from app.models.space import Space
from app.models.user import User
from app.services.feynman_service import (
    FEYNMAN_PROMPT_VERSION,
    FEYNMAN_SYSTEM_PROMPT,
    parse_weakness_payload,
    persist_weaknesses,
)
from app.services.rag_context import (
    CONTEXT_BUDGET_TOKENS,
    Passage,
    assemble_feynman_messages,
    assemble_messages,
    estimate_tokens,
)


def _round_history(turns: int) -> list[dict[str, str]]:
    """A plausible feynman round: one question + one answer per turn."""
    out: list[dict[str, str]] = []
    for i in range(1, turns + 1):
        out.append(
            {
                "role": "assistant",
                "content": (
                    f"第 {i} 题：请用自己的话讲讲这个概念的核心前提，以及它在什么情况下会失效。"
                ),
            }
        )
        out.append(
            {
                "role": "user",
                "content": (
                    f"我的回答 {i}：我觉得核心前提是条件成立，但具体哪几条我说不上来，"
                    "可能把两个相近概念混在一起了。"
                ),
            }
        )
    return out


def test_feynman_closing_keeps_the_round_history() -> None:
    """The closing turn must still see the Q&A evidence (the root-cause fix)."""
    history = _round_history(6)
    messages = assemble_feynman_messages(
        query="本轮 6 题已全部走完。请逐题核对上下文中的本轮问答记录，输出收尾 JSON 清单。",
        passages=[Passage(title="极限", text="数列极限的定义与 epsilon 论证。", score=0.5)],
        history=history,
        profile="薄弱概念：ε-δ 语言",
        system_prompt=FEYNMAN_SYSTEM_PROMPT,
        budget=2600,
        history_turns=6,
    )
    roles = [m["role"] for m in messages]
    # system + the round window + the closing instruction. The window is
    # turn-aligned (a leading assistant question is dropped), so all six ANSWERS
    # survive even though the first question's text is trimmed.
    assert roles.count("user") >= 7, f"收尾轮历史被裁光：{roles}"
    assert roles.count("assistant") >= 5
    joined = "\n".join(m["content"] for m in messages)
    for i in range(1, 7):
        assert f"我的回答 {i}" in joined, f"第 {i} 题的作答证据丢失"
    total = sum(estimate_tokens(m["content"]) for m in messages)
    assert total <= 2600, "费曼预算自身也要守住"


def test_feynman_history_first_trimming_drops_oldest_turns() -> None:
    """Over budget, the OLDEST turns go first -- recent evidence survives."""
    history = _round_history(12)
    # The system prompt alone is ~1300 tokens; 12 turns add ~970. A 1600 budget
    # leaves ~300 for history, so the oldest turns must be dropped.
    messages = assemble_feynman_messages(
        query="收尾",
        passages=[],
        history=history,
        profile="",
        system_prompt=FEYNMAN_SYSTEM_PROMPT,
        budget=1600,
        history_turns=12,
    )
    joined = "\n".join(m["content"] for m in messages)
    assert "我的回答 12：" in joined, "最近的作答证据必须保留"
    # 带冒号边界：「我的回答 1」是「我的回答 12」的前缀，裸子串会假阳性。
    assert "我的回答 1：" not in joined, "超预算时应丢最旧一轮"
    total = sum(estimate_tokens(m["content"]) for m in messages)
    assert total <= 1600


def test_chat_assembler_shape_is_unchanged() -> None:
    """C5's 400-token chat budget and passage-first order are untouched."""
    assert CONTEXT_BUDGET_TOKENS == 400
    # interleave assistants so turns are well-formed
    full: list[dict[str, str]] = []
    for i in range(20):
        full.append({"role": "user", "content": f"第{i}个问题" + "补充" * 40})
        full.append({"role": "assistant", "content": f"第{i}个回答" + "解释" * 40})
    messages = assemble_messages(
        query="epsilon 是什么",
        passages=[Passage(title="极限", text="epsilon 论证。", score=0.9)],
        history=full,
        profile="",
        system_prompt="你是助手。",
    )
    total = sum(estimate_tokens(m["content"]) for m in messages)
    assert total <= 400
    # At most 6 turns survive the chat window.
    assert sum(1 for m in messages if m["role"] == "user") <= 7


def test_feynman_prompt_carries_the_new_closing_constraints() -> None:
    """The 1.2 prompt binds the list to the round record and adds passed."""
    assert FEYNMAN_PROMPT_VERSION == "feynman-1.10.0"
    # v1.2.4 需求9：简洁表达 + 口误宽容进入提示词。
    assert "【表达】" in FEYNMAN_SYSTEM_PROMPT
    assert "讲解最多三四句" in FEYNMAN_SYSTEM_PROMPT
    assert "【口误宽容】" in FEYNMAN_SYSTEM_PROMPT
    assert "不判错不批评" in FEYNMAN_SYSTEM_PROMPT
    assert "不计薄弱点" in FEYNMAN_SYSTEM_PROMPT
    # 1.2.1 任务三：章节边界硬约束进入提示词（防漂移）。
    assert "严格限定注入章节" in FEYNMAN_SYSTEM_PROMPT
    assert "禁越界它章" in FEYNMAN_SYSTEM_PROMPT
    # v1.2.1 需求8：学生语气活泼化进入提示词，且带「少量/不幼稚」约束。
    assert "语气活泼" in FEYNMAN_SYSTEM_PROMPT
    assert "不幼稚" in FEYNMAN_SYSTEM_PROMPT
    assert "偶加神态语气词少量" in FEYNMAN_SYSTEM_PROMPT
    # v1.7 需求5：量化权重规则进入提示词。
    assert "【量化权重】" in FEYNMAN_SYSTEM_PROMPT
    assert "逐题核对本轮问答记录" in FEYNMAN_SYSTEM_PROMPT
    assert "全部正确则 weaknesses 为空" in FEYNMAN_SYSTEM_PROMPT
    assert "共用薄弱点记录" in FEYNMAN_SYSTEM_PROMPT
    # 1.2: correct-and-held concepts go to `passed`, not weaknesses (F73).
    assert "passed" in FEYNMAN_SYSTEM_PROMPT
    assert "讲后仍未通过" in FEYNMAN_SYSTEM_PROMPT
    # Still a compression, not the original essay (D1 gate).
    assert len(FEYNMAN_SYSTEM_PROMPT.encode("utf-8")) < 4000


def test_frozen_v1_3_prompt_matches_historical_seed() -> None:
    """0029 必须播冻结的 1.3.0 原文，而不是随活常量漂移（1.2.1 冻结纪律）。"""
    from app.services.feynman_prompt_v1_3 import FEYNMAN_SYSTEM_PROMPT_V1_3

    # 1.3.0 的性格块不含 1.4.0 的语气活泼化措辞。
    assert "语气活泼轻快" not in FEYNMAN_SYSTEM_PROMPT_V1_3
    assert "【量化权重】" in FEYNMAN_SYSTEM_PROMPT_V1_3
    assert "好奇的学生——像初学者好奇追问，答错/答不全/含糊时切学科教师讲解" in (
        FEYNMAN_SYSTEM_PROMPT_V1_3
    )


def test_frozen_v1_4_prompt_matches_historical_seed() -> None:
    """0031 必须播冻结的 1.4.0 原文（1.2.1 任务三冻结纪律）。"""
    import hashlib

    from app.services.feynman_prompt_v1_4 import FEYNMAN_SYSTEM_PROMPT_V1_4

    # 冻结原文哈希与升级前生产常量逐字一致（升级时实测记录）。
    assert hashlib.sha256(FEYNMAN_SYSTEM_PROMPT_V1_4.encode("utf-8")).hexdigest() == (
        "6106bccf60c3ab42a11859a874f4bbe6a00b9251e10040b727db809f02448f3f"
    )
    # 1.4.0 不含 1.5.0 的章节边界条款；活常量含。
    assert "禁越界它章" not in FEYNMAN_SYSTEM_PROMPT_V1_4
    assert "禁越界它章" in FEYNMAN_SYSTEM_PROMPT


def test_frozen_v1_5_prompt_matches_historical_seed() -> None:
    """0032 必须播冻结的 1.5.0 原文（v1.2.4 冻结纪律）。"""
    import hashlib

    from app.services.feynman_prompt_v1_5 import FEYNMAN_SYSTEM_PROMPT_V1_5

    # 冻结原文哈希与升级前生产常量逐字一致（升级时实测记录）。
    assert hashlib.sha256(FEYNMAN_SYSTEM_PROMPT_V1_5.encode("utf-8")).hexdigest() == (
        "9cbc6bba08ede6bfa5495e221a42b72334119246f93cd462076af4396e4d3ab5"
    )
    # 1.5.0 不含 1.6.0 的简洁/口误条款；活常量含。
    assert "【口误宽容】" not in FEYNMAN_SYSTEM_PROMPT_V1_5
    assert "【表达】" not in FEYNMAN_SYSTEM_PROMPT_V1_5
    assert "【口误宽容】" in FEYNMAN_SYSTEM_PROMPT
    assert "【表达】" in FEYNMAN_SYSTEM_PROMPT


async def _user(session: AsyncSession, email: str) -> User:
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    return user


async def _space(session: AsyncSession, slug: str) -> Space:
    from app.models.enums import SpaceVisibility

    space = Space(name=slug, slug=slug, visibility=SpaceVisibility.LICENSED)
    session.add(space)
    await session.flush()
    return space


async def test_dashboard_weaknesses_carry_their_source(session: AsyncSession) -> None:
    """Feynman and quiz-review weaknesses are distinguishable on the board."""
    from app.services.mastery_service import add_to_review_queue, compute_dashboard

    user = await _user(session, "collab@example.com")
    space = await _space(session, "collab-book")

    items, failure = parse_weakness_payload(
        json.dumps(
            {
                "weaknesses": [
                    {
                        "concept_name": "ε-δ 语言",
                        "severity": "错误",
                        "evidence": "第 2 题：量词顺序说反",
                        "suggestion": "默写量词顺序",
                    }
                ]
            },
            ensure_ascii=False,
        )
    )
    assert failure is None and items is not None
    await persist_weaknesses(
        session,
        user_id=user.id,
        space_id=space.id,
        chapter="01-极限",
        items=items,
        round_id="collab-r1",
    )
    await add_to_review_queue(
        session,
        user_id=user.id,
        space_id=space.id,
        concept_name="夹逼定理",
        chapter="01-极限",
    )
    await session.flush()

    board = await compute_dashboard(session, user_id=user.id, space_id=space.id)
    by_concept = {w["concept_name"]: w for w in board["weaknesses"]}
    assert by_concept["ε-δ 语言"]["source"] == "feynman"
    assert by_concept["夹逼定理"]["source"] == "quiz_review_queue"
    assert board["stats"]["feynman_rounds"] == 1
    # Both modes feed the same weakness data plane the quiz re-test reads.
    assert {c["concept_name"] for c in board["review_queue"]} >= {"ε-δ 语言", "夹逼定理"}


async def test_weakness_rows_are_visible_to_the_quiz_retest_source(
    session: AsyncSession,
) -> None:
    """The feynman rows use entry_type=weakness, which the quiz focus reads."""
    from sqlalchemy import select

    user = await _user(session, "retest@example.com")
    space = await _space(session, "retest-book")
    items, _ = parse_weakness_payload(
        json.dumps(
            {
                "weaknesses": [
                    {
                        "concept_name": "导数定义",
                        "severity": "含糊",
                        "evidence": "第 1 题：说不出极限形式",
                        "suggestion": "复述导数的极限定义",
                    }
                ]
            },
            ensure_ascii=False,
        )
    )
    assert items is not None
    await persist_weaknesses(
        session,
        user_id=user.id,
        space_id=space.id,
        chapter="02-导数",
        items=items,
        round_id="retest-r1",
    )
    await session.flush()

    rows = (
        (
            await session.execute(
                select(LearningEntry).where(
                    LearningEntry.user_id == user.id,
                    LearningEntry.entry_type == EntryType.WEAKNESS,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].payload["source"] == "feynman"
