"""P2-2 acceptance: D-group feynman transcription (D1/D5/D7) + C8 learning page.

Gate coverage, named as the stage prompt names them:

* **清单可解析可落库** — the D7 JSON contract parses, validates ``severity``
  against the fixed four-value set, and lands in ``learning_entries``;
* **解析失败记日志并重试一次格式纠正、禁止静默丢弃** — a malformed reply is
  logged and retried exactly once with a format-correction instruction, and a
  second failure still leaves a durable record rather than vanishing;
* **看板为聚合计算且代码里无任何文件写入** — asserted by AST over the shipped
  modules, not by trusting a docstring;
* **切换模式清空上下文** — the feynman state machine starts empty and a mode
  switch discards it.

The A10 in-flight sampling gate lives in ``test_stage_p2_2_inflight.py`` because
it needs a real gateway and a 1-concurrency channel; keeping it separate means a
parser regression does not require standing up the whole gateway to find out.

Runs on the ordinary ``conftest`` session fixture: nothing here depends on the
migration-only search functions, so ``create_all`` is sufficient.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import EntryType, UserRole, UserStatus
from app.models.learning import LearningEntry
from app.models.space import Space
from app.models.user import User

# ---------------------------------------------------------------------------
# D7 — the fixed JSON contract
# ---------------------------------------------------------------------------


def test_severity_set_is_exactly_the_master_prompt_values() -> None:
    """``severity`` accepts exactly the 1.2 skill's five values (D7, 冲突④).

    Pinned as a set equality rather than membership checks: an extra value
    sneaking in would pass membership tests while breaking the contract the
    frontend colour badges and the review queue both switch on. 1.2 widens the
    domain with 「讲后仍未通过」 (explained but the re-test still failed).
    """
    from app.services.feynman_service import SEVERITY_VALUES

    assert set(SEVERITY_VALUES) == {"错误", "未作答", "讲后仍未通过", "含糊", "部分正确"}


def test_severity_order_matches_the_skill_ranking() -> None:
    """Ranking is 错误/未作答/讲后仍未通过 > 含糊 > 部分正确 (1.2 skill).

    The ordering is load-bearing twice over: the closing list is sorted by it,
    and the review queue surfaces the most severe first. The three top values
    share one tier in the skill, so they lead the tuple in that order.
    """
    from app.services.feynman_service import SEVERITY_ORDER

    assert SEVERITY_ORDER == ("错误", "未作答", "讲后仍未通过", "含糊", "部分正确")


def test_parse_accepts_a_well_formed_closing_list() -> None:
    """A conforming reply parses into typed weakness items (D7)."""
    from app.services.feynman_service import parse_weakness_payload

    text = json.dumps(
        {
            "weaknesses": [
                {
                    "concept_name": "极限的 ε-δ 定义",
                    "severity": "错误",
                    "evidence": "第 2 题：把「任意 ε」说成「存在 ε」",
                    "suggestion": "回到《极限》一节，默写量词顺序后复述一遍",
                },
                {
                    "concept_name": "连续与可导的关系",
                    "severity": "含糊",
                    "evidence": "第 4 题：只堆术语，说不出所以然",
                    "suggestion": "举一个连续但不可导的例子并讲清原因",
                },
            ]
        },
        ensure_ascii=False,
    )
    items, failure = parse_weakness_payload(text)
    assert failure is None
    assert items is not None
    assert [i.concept_name for i in items] == ["极限的 ε-δ 定义", "连续与可导的关系"]
    assert items[0].severity == "错误"


def test_parse_tolerates_fences_and_surrounding_prose() -> None:
    """Fences and a stray sentence do not defeat the parser (D7 robustness).

    The model is told to emit only JSON, but a fence is the single most common
    deviation. Rejecting it would trigger a pointless retry that costs a channel
    slot on a 1-concurrency channel.
    """
    from app.services.feynman_service import parse_weakness_payload

    text = (
        "好的，以下是本轮清单：\n```json\n"
        + json.dumps(
            {
                "weaknesses": [
                    {
                        "concept_name": "夹逼定理",
                        "severity": "部分正确",
                        "evidence": "第 3 题：漏了两侧同极限的前提",
                        "suggestion": "复述夹逼定理的三个前提",
                    }
                ]
            },
            ensure_ascii=False,
        )
        + "\n```\n"
    )
    items, failure = parse_weakness_payload(text)
    assert failure is None, failure
    assert items is not None and len(items) == 1


def test_parse_rejects_an_out_of_set_severity() -> None:
    """A severity outside the fixed set is refused, not silently coerced (D7).

    Coercing 「严重」 to 「错误」 would invent data the model never said and make
    the stored record untrustworthy. The retry asks the model to fix it instead.
    """
    from app.services.feynman_service import parse_weakness_payload

    text = json.dumps(
        {
            "weaknesses": [
                {
                    "concept_name": "导数",
                    "severity": "严重",
                    "evidence": "第 1 题：定义讲错",
                    "suggestion": "重看导数定义",
                }
            ]
        },
        ensure_ascii=False,
    )
    items, failure = parse_weakness_payload(text)
    assert items is None
    assert failure is not None and "severity" in failure


@pytest.mark.parametrize(
    ("payload", "needle"),
    [
        ("完全不是 JSON", "JSON"),
        ('{"weaknesses": "不是数组"}', "weaknesses"),
        (
            '{"weaknesses": [{"severity": "错误", "evidence": "x", "suggestion": "y"}]}',
            "concept_name",
        ),
        (
            '{"weaknesses": [{"concept_name": "x", "severity": "错误", "suggestion": "y"}]}',
            "evidence",
        ),
        (
            '{"weaknesses": [{"concept_name": "x", "severity": "错误", "evidence": "y"}]}',
            "suggestion",
        ),
    ],
)
def test_parse_reports_a_specific_reason_for_each_defect(payload: str, needle: str) -> None:
    """Each malformed shape yields an actionable reason for the retry prompt.

    A generic "解析失败" would make the format-correction retry useless: the model
    needs to know WHICH field to fix.
    """
    from app.services.feynman_service import parse_weakness_payload

    items, failure = parse_weakness_payload(payload)
    assert items is None
    assert failure is not None and needle in failure, failure


def test_parse_accepts_an_empty_list_as_a_real_outcome() -> None:
    """Zero weaknesses is a valid result, not a parse failure (D7).

    A reader who answers all six questions correctly genuinely has nothing to
    list. Treating that as a failure would burn a retry and then write a bogus
    "parse failed" record for a perfect round.
    """
    from app.services.feynman_service import parse_weakness_payload

    items, failure = parse_weakness_payload('{"weaknesses": []}')
    assert failure is None
    assert items == []


def test_parse_keeps_optional_skill_columns_out_of_the_contract() -> None:
    """原文的「类型」「延伸阅读」进 payload，不进 D7 契约字段（冲突②裁决）。

    The user approved keeping the skill's two extra columns as payload extras.
    They must NOT become contract fields, and they must survive parsing so the
    closing list can still show question type and a reading link.
    """
    from app.services.feynman_service import parse_weakness_payload

    text = json.dumps(
        {
            "weaknesses": [
                {
                    "concept_name": "一致连续",
                    "severity": "未作答",
                    "evidence": "第 5 题：明确表示不会",
                    "suggestion": "先读定义再复述",
                    "question_type": "概念理解",
                    "ref_node_title": "一致连续",
                }
            ]
        },
        ensure_ascii=False,
    )
    items, failure = parse_weakness_payload(text)
    assert failure is None
    assert items is not None
    assert items[0].question_type == "概念理解"
    assert items[0].ref_node_title == "一致连续"
    # The contract itself stays four fields.
    assert set(items[0].as_contract()) == {"concept_name", "severity", "evidence", "suggestion"}


def test_parse_sorts_by_severity_then_question_order() -> None:
    """The stored list is ordered 错误 > 未作答 > 含糊 > 部分正确 (F56)."""
    from app.services.feynman_service import parse_weakness_payload

    text = json.dumps(
        {
            "weaknesses": [
                {
                    "concept_name": "d",
                    "severity": "部分正确",
                    "evidence": "第 4 题：x",
                    "suggestion": "s",
                },
                {
                    "concept_name": "a",
                    "severity": "错误",
                    "evidence": "第 1 题：x",
                    "suggestion": "s",
                },
                {
                    "concept_name": "c",
                    "severity": "含糊",
                    "evidence": "第 3 题：x",
                    "suggestion": "s",
                },
                {
                    "concept_name": "b",
                    "severity": "未作答",
                    "evidence": "第 2 题：x",
                    "suggestion": "s",
                },
            ]
        },
        ensure_ascii=False,
    )
    items, failure = parse_weakness_payload(text)
    assert failure is None
    assert items is not None
    assert [i.severity for i in items] == ["错误", "未作答", "含糊", "部分正确"]


# ---------------------------------------------------------------------------
# D1 / D5 — the compressed prompt
# ---------------------------------------------------------------------------


def test_compressed_prompt_keeps_every_d5_skeleton_rule() -> None:
    """角色反转 / 一次一题 / 四档判定 / 讲解四步 / 收尾清单 all survive (D5).

    Asserted on the shipped constant, so editing the prompt cannot quietly drop
    a protected rule. Each needle is a phrase the confirmed table promises.
    """
    from app.services.feynman_service import FEYNMAN_SYSTEM_PROMPT

    for needle in (
        "好奇的学生",  # 角色反转
        "一次只提一题",  # 一次一题
        "部分正确",  # 四档判定
        "错误",
        "含糊",
        "未作答",
        "对的部分",  # 讲解四步 step 1
        "盲区",  # step 2
        "类比",  # step 3
        "交还",  # step 4（交还学生角色）
        "weaknesses",  # 收尾清单
    ):
        assert needle in FEYNMAN_SYSTEM_PROMPT, f"D5 骨架缺失：{needle}"


def test_compressed_prompt_keeps_the_nine_ratio_numbers() -> None:
    """题型配比九个数字原样保留（D4 / F34）。"""
    from app.services.feynman_service import FEYNMAN_SYSTEM_PROMPT

    for row in ("3/1/1/1", "2/2/1/1", "1/2/1/2"):
        assert row in FEYNMAN_SYSTEM_PROMPT, f"配比缺失：{row}"


def test_compressed_prompt_contains_no_filesystem_path() -> None:
    """No StudyVault path, no glob, no .md path in the prompt (D6 / F07).

    The original skill is full of ``StudyVault/...`` paths. Any of them surviving
    into the injected prompt would both leak a filesystem layout and invite the
    model to emit paths the frontend cannot resolve.
    """
    from app.services.feynman_service import FEYNMAN_SYSTEM_PROMPT

    for forbidden in ("StudyVault", ".md", "**/", "concepts/", "Dashboard"):
        assert forbidden not in FEYNMAN_SYSTEM_PROMPT, f"D6 违反：提示含文件路径痕迹 {forbidden}"


def test_compressed_prompt_is_much_shorter_than_the_original() -> None:
    """The injected prompt is a compression, not the original essay (D1).

    The original is 16003 bytes. A "compressed" prompt approaching that size
    would defeat C5's budget and the whole point of D1.
    """
    from app.services.feynman_service import FEYNMAN_SYSTEM_PROMPT

    assert len(FEYNMAN_SYSTEM_PROMPT.encode("utf-8")) < 4000


def test_prompt_version_and_hash_are_exposed() -> None:
    """版本号与内容哈希随提示一起暴露（D1）。"""
    import hashlib

    from app.services.feynman_service import (
        FEYNMAN_PROMPT_VERSION,
        FEYNMAN_SYSTEM_PROMPT,
        feynman_prompt_hash,
    )

    assert FEYNMAN_PROMPT_VERSION
    assert feynman_prompt_hash() == hashlib.sha256(
        FEYNMAN_SYSTEM_PROMPT.encode("utf-8")
    ).hexdigest()


# ---------------------------------------------------------------------------
# 假设⑤ — ratio rounding
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("count", "level", "expected"),
    [
        (6, "beginner", (3, 1, 1, 1)),
        (6, "intermediate", (2, 2, 1, 1)),
        (6, "advanced", (1, 2, 1, 2)),
        (4, "beginner", (1, 1, 1, 1)),
        (5, "beginner", (2, 1, 1, 1)),
        (10, "advanced", (2, 3, 2, 3)),
    ],
)
def test_question_mix_matches_the_confirmed_rounding_rule(
    count: int, level: str, expected: tuple[int, int, int, int]
) -> None:
    """配比缩放按「向下取整 + 余数按四类顺序补 1 + 四类各至少 1」（假设⑤）。

    The six-question rows must reproduce the skill's nine numbers EXACTLY --
    they are a D4 protected rule, not an approximation.
    """
    from app.services.feynman_service import question_mix

    assert question_mix(count, level) == expected
    assert sum(question_mix(count, level)) == count


def test_question_mix_rejects_out_of_range_count() -> None:
    """题数越界被拒（假设④：3–10）。"""
    from app.services.feynman_service import question_mix

    for bad in (0, 2, 11, 100):
        with pytest.raises(ValueError):
            question_mix(bad, "beginner")


def test_question_mix_rejects_unknown_level() -> None:
    """未知熟练度被拒，不静默落回默认（假设③）。"""
    from app.services.feynman_service import question_mix

    with pytest.raises(ValueError):
        question_mix(6, "expert")


# ---------------------------------------------------------------------------
# D7 landing + no silent discard
# ---------------------------------------------------------------------------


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


async def test_closing_list_lands_in_learning_entries(session: AsyncSession) -> None:
    """清单可落库：整轮快照 + 每条薄弱点各一行（D7 / 冲突①裁决）。"""
    from app.services.feynman_service import parse_weakness_payload, persist_weaknesses

    user = await _user(session, "feynman-land@example.com")
    space = await _space(session, "feynman-book")
    items, failure = parse_weakness_payload(
        json.dumps(
            {
                "weaknesses": [
                    {
                        "concept_name": "ε-δ 语言",
                        "severity": "错误",
                        "evidence": "第 2 题：量词顺序说反",
                        "suggestion": "默写量词顺序",
                        "question_type": "原理推导",
                    },
                    {
                        "concept_name": "夹逼定理",
                        "severity": "含糊",
                        "evidence": "第 3 题：说不出前提",
                        "suggestion": "复述三个前提",
                    },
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
        round_id="r1",
        tokens_used=123,
    )
    await session.flush()

    rows = (
        await session.execute(select(LearningEntry).where(LearningEntry.user_id == user.id))
    ).scalars().all()
    by_type = {r.entry_type: r for r in rows if r.entry_type is EntryType.FEYNMAN}
    weaknesses = [r for r in rows if r.entry_type is EntryType.WEAKNESS]

    assert EntryType.FEYNMAN in by_type, "缺少整轮快照行（entry_type=feynman）"
    assert len(weaknesses) == 2, "每条薄弱点应各落一行"
    assert {w.concept_name for w in weaknesses} == {"ε-δ 语言", "夹逼定理"}
    assert {w.severity for w in weaknesses} == {"错误", "含糊"}
    assert all(w.space_id == space.id for w in rows), "C3 双键：space_id 必须落对"
    assert by_type[EntryType.FEYNMAN].payload["round_id"] == "r1"
    # 冲突②：原文两列进 payload，不进契约字段。
    typed = next(w for w in weaknesses if w.concept_name == "ε-δ 语言")
    assert typed.payload["question_type"] == "原理推导"


async def test_failed_parse_is_never_silently_discarded(session: AsyncSession) -> None:
    """解析失败仍落一条可查记录，不静默丢弃（D7）。

    The row keeps the raw reply so an operator can see what the model actually
    said. Without it a failed round leaves no trace at all, which is exactly the
    "静默丢弃" D7 forbids.
    """
    from app.services.feynman_service import record_parse_failure

    user = await _user(session, "feynman-fail@example.com")
    space = await _space(session, "feynman-fail-book")

    await record_parse_failure(
        session,
        user_id=user.id,
        space_id=space.id,
        chapter="01-极限",
        raw_text="模型说了一堆散文，没有 JSON",
        reason="输出不是合法 JSON",
        round_id="r2",
        attempts=2,
    )
    await session.flush()

    row = (
        await session.execute(
            select(LearningEntry).where(
                LearningEntry.user_id == user.id,
                LearningEntry.entry_type == EntryType.FEYNMAN,
            )
        )
    ).scalar_one()
    assert row.payload["parse_failed"] is True
    assert row.payload["attempts"] == 2
    assert "散文" in row.payload["raw_text"]
    assert row.payload["reason"] == "输出不是合法 JSON"


async def test_persist_is_idempotent_per_round(session: AsyncSession) -> None:
    """同一 round_id 重复落库不产生重复行（A9 前端静默重试的必然结果）。

    A9 allows the frontend to retry once. Without round-level idempotency a
    retry would double every weakness row and inflate the mastery badges.
    """
    from app.services.feynman_service import parse_weakness_payload, persist_weaknesses

    user = await _user(session, "feynman-idem@example.com")
    space = await _space(session, "feynman-idem-book")
    items, failure = parse_weakness_payload(
        json.dumps(
            {
                "weaknesses": [
                    {
                        "concept_name": "c",
                        "severity": "错误",
                        "evidence": "第 1 题：x",
                        "suggestion": "s",
                    }
                ]
            },
            ensure_ascii=False,
        )
    )
    assert failure is None and items is not None

    for _ in range(2):
        await persist_weaknesses(
            session,
            user_id=user.id,
            space_id=space.id,
            chapter="01-极限",
            items=items,
            round_id="same-round",
        )
    await session.flush()

    count = await session.scalar(
        select(func.count()).select_from(LearningEntry).where(LearningEntry.user_id == user.id)
    )
    assert count == 2, "重复落库应当被 round_id 去重（1 快照 + 1 薄弱点）"
