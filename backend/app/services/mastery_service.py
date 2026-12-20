"""掌握度聚合与命题作答落库（E4 / T33 / T34；C3 / C6 / C8）。

三条边界纪律，全部是总纲明令、不是风格偏好：

* **只追加**（C1）：落库一律经 :class:`app.services.isolation.UserScopedRepository`
  走 INSERT，绝不 UPDATE/DELETE。原文第 6 章「🔴 翻盘改 🟢、🟢 答错改回 🔴」的
  翻转语义在这里实现为**聚合推导**——最新一次 quiz 作答决定状态，weakness 记录
  只在它比最近一次答对更晚时才把状态压回「未掌握」。历史错因天然保留在历次
  payload 里（对照表 T33：「保留错因轨迹」）。
* **双键过滤**（C3）：所有查询经 ``scope_select`` 把 ``user_id`` 钉死在构造时；
  ``space_id`` 由路由 slug 服务端注入（H1），请求体传进来也没用。
* **服务端重算对错**：前端本地判分（E4，零 token）的结果只是**展示**；落库的
  ``is_correct`` 由后端按 ``selected_index == correct_index`` 重算。前端伪造的
  「我全对」在这里会被纠正——掌握度是用户自己的数据，但它是后续专项训练选重点
  概念的依据，脏了会让整个重考闭环失真。
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import datetime
from typing import Any, Final, cast

from sqlalchemy import delete, func, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import EntryType
from app.models.highlight import Highlight
from app.models.learning import LearningEntry
from app.services.isolation import UserScopedRepository

logger = logging.getLogger("kbsite.mastery")

__all__ = [
    "add_to_review_queue",
    "compute_dashboard",
    "compute_mastery",
    "compute_review_due",
    "export_learning_data",
    "purge_learning_data",
    "record_quiz_submission",
]

#: 五档掌握等级（对照表 T34：原文「🟥 薄弱（0–39%）· 🟨 一般（40–69%）·
#: 🟩 良好（70–89%）· 🟦 精通（90–100%）」的阈值数字原样采纳；总纲 C8 只定义
#: 五色未定义阈值，这里填补空白）。
_LEVEL_WEAK: Final[str] = "weak"
_LEVEL_FAIR: Final[str] = "fair"
_LEVEL_GOOD: Final[str] = "good"
_LEVEL_MASTERED: Final[str] = "mastered"

#: 概念状态（T33 的 🔴/🟢 的 wire 值；1.2 T43 增 🟡 半掌握）。
_CONCEPT_WEAK: Final[str] = "weak"
_CONCEPT_HALF: Final[str] = "half"
_CONCEPT_MASTERED: Final[str] = "mastered"


def _level_for(accuracy_pct: float) -> str:
    """Map an accuracy percentage to one of the five mastery levels.

    Args:
        accuracy_pct: 正确率百分数（0-100）。

    Returns:
        str: ``mastered`` / ``good`` / ``fair`` / ``weak``（未测不在此列：没有
        作答记录的章节根本不会出现在聚合结果里）。
    """
    if accuracy_pct >= 90:
        return _LEVEL_MASTERED
    if accuracy_pct >= 70:
        return _LEVEL_GOOD
    if accuracy_pct >= 40:
        return _LEVEL_FAIR
    return _LEVEL_WEAK


async def record_quiz_submission(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID,
    chapter: str | None,
    session_type: str,
    answers: Sequence[Mapping[str, Any]],
    submission_id: str | None = None,
) -> list[uuid.UUID]:
    """Persist one quiz round as append-only ``quiz`` entries, one per question (E4 / C1).

    Args:
        session: database session（调用方负责 commit/rollback）。
        user_id: 作答者（C3 双键第一半）。
        space_id: 书（服务端从 slug 注入，C3 双键第二半 / H1）。
        chapter: 会话章节（服务端固化的阅读上下文，对照表 T31）。
        session_type: 本轮会话类型（进 payload，供后续分析）。
        answers: 每题一条作答，字段契约见 API 层的 ``QuizAnswer``。
        submission_id: 客户端本轮标识；同一个值重复提交时返回**已有**的 id，
            不再新增。``None`` 表示不做去重（老客户端）。

    Returns:
        list[uuid.UUID]: 各条记录的 id（按题号顺序）——新建的，或此前已落库的。

    Raises:
        ValueError: 题号重复或不连续（契约层已挡大多数，这里是双保险）。

    幂等为什么必要：提交走的是普通 POST，网络抖动后前端会重试，而 C1 规定
    learning_entries **只追加**。没有这个键，一次重试就把同一轮作答再写四条，
    正确率与掌握度被稀释，且用户看不出发生了什么。

    去重键落在 payload 里而不是新增列：C1 的只追加语义与既有迁移都不该为此改动，
    而 ``payload`` 本就是 JSONB。查得到就复用，查不到才插入。
    """
    indices = [int(answer["question_index"]) for answer in answers]
    if not indices or sorted(indices) != list(range(1, len(indices) + 1)):
        raise ValueError("作答记录必须每题一条、题号从 1 起连续")

    repo = UserScopedRepository(session, LearningEntry, user_id=user_id)

    if submission_id:
        existing = (
            await session.execute(
                repo.scope_select(
                    select(LearningEntry.id, LearningEntry.payload).where(
                        LearningEntry.space_id == space_id,
                        LearningEntry.entry_type == EntryType.QUIZ,
                        LearningEntry.payload["submission_id"].as_string() == submission_id,
                    )
                )
            )
        ).all()
        if existing:
            # Order by question_index so the retry returns the same sequence the
            # first call did -- the caller renders against this order.
            ordered = sorted(
                existing,
                key=lambda row: int((row[1] or {}).get("question_index", 0)),
            )
            return [uuid.UUID(str(row[0])) for row in ordered]

    ids: list[uuid.UUID] = []
    for answer in answers:
        selected = answer.get("selected_index")
        correct_index = int(answer["correct_index"])
        # 服务端重算：E4 的本地判分只管展示；落库的对错以这里的比较为准。
        is_correct = selected is not None and int(selected) == correct_index
        # v1.7 需求6：综合测试按题级章节落库（题帧带回），会话级章节兜底。
        answer_chapter = answer.get("chapter")
        entry_id = await repo.insert(
            space_id=space_id,
            chapter=str(answer_chapter) if answer_chapter else chapter,
            entry_type=EntryType.QUIZ,
            concept_name=str(answer["concept_name"]),
            severity=None,
            payload={
                "stem": str(answer["stem"]),
                "question_index": int(answer["question_index"]),
                "selected_index": None if selected is None else int(selected),
                "correct_index": correct_index,
                "is_correct": is_correct,
                "difficulty": str(answer["difficulty"]),
                "session_type": session_type,
                # Only present when the client sent one; absent means "not
                # deduplicated", which is what an older client gets.
                **({"submission_id": submission_id} if submission_id else {}),
            },
            tokens_used=None,
        )
        ids.append(entry_id)
    return ids


async def add_to_review_queue(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID,
    concept_name: str,
    chapter: str | None,
) -> uuid.UUID:
    """Append one ``weakness`` entry: the E5 "加入复习队列" button (假设清单⑨).

    复习队列不新建表：weakness 记录本来就是画像与重考闭环的数据源
    （:func:`app.services.rag_retrieval._weak_concepts` 按 ``entry_type='weakness'``
    聚合），一条按钮记录让该概念在下一轮专项训练里被优先重考。

    Args:
        session: database session。
        user_id: 归属用户。
        space_id: 归属书（服务端注入）。
        concept_name: 答错题的概念名。
        chapter: 会话章节，可空。

    Returns:
        uuid.UUID: 新记录 id。
    """
    repo = UserScopedRepository(session, LearningEntry, user_id=user_id)
    return await repo.insert(
        space_id=space_id,
        chapter=chapter,
        entry_type=EntryType.WEAKNESS,
        concept_name=concept_name,
        # D7 的 severity 取值域 {错误, 未作答, 含糊, 部分正确}：这里一定是
        # 「错误」——只有答错的题才出现这个按钮。
        severity="错误",
        payload={"source": "quiz_review_queue"},
        tokens_used=None,
    )


async def compute_mastery(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID,
) -> dict[str, Any]:
    """Aggregate one user's mastery in one book, live from append-only rows (C8/T34).

    量级安全：C6 说单用户单书上限 300 条，把这两类行捞进内存聚合是廉价的；SQL 里
    做 JSONB 聚合反而要面对 SQLite（测试双轨）与 PG 的方言分叉。

    Args:
        session: database session。
        user_id: 归属用户（双键第一半）。
        space_id: 归属书（双键第二半）。

    Returns:
        dict[str, Any]: ``chapters`` / ``concepts`` / ``stats`` / ``review_queue``
        四块，形状即前端「看板刷新」要的数据。
    """
    repo = UserScopedRepository(session, LearningEntry, user_id=user_id)

    quiz_rows = (
        await session.execute(
            repo.scope_select(
                select(
                    LearningEntry.concept_name,
                    LearningEntry.chapter,
                    LearningEntry.payload,
                    LearningEntry.created_at,
                )
                .where(LearningEntry.space_id == space_id)
                .where(LearningEntry.entry_type == EntryType.QUIZ)
                .order_by(LearningEntry.created_at.asc())
            )
        )
    ).all()
    weakness_rows = (
        await session.execute(
            repo.scope_select(
                select(
                    LearningEntry.concept_name,
                    LearningEntry.chapter,
                    LearningEntry.severity,
                    LearningEntry.created_at,
                )
                .where(LearningEntry.space_id == space_id)
                .where(LearningEntry.entry_type == EntryType.WEAKNESS)
                .order_by(LearningEntry.created_at.asc())
            )
        )
    ).all()
    # 1.2 (F73): feynman concepts judged correct and held under re-test. They
    # count as one correct attempt and flip the concept to 🟢, so an all-correct
    # feynman round writes the board just like a quiz round does.
    pass_rows = (
        await session.execute(
            repo.scope_select(
                select(
                    LearningEntry.concept_name,
                    LearningEntry.chapter,
                    LearningEntry.created_at,
                )
                .where(LearningEntry.space_id == space_id)
                .where(LearningEntry.entry_type == EntryType.FEYNMAN_PASS)
                .order_by(LearningEntry.created_at.asc())
            )
        )
    ).all()

    # ---- 概念级聚合（T33：最新一次事件定状态） ----
    # 每个概念维护 attempts/correct/half 三个计数与「最新一次判定」。判定来源有
    # 三类：quiz 作答（对/错）、feynman_pass（对）、weakness（错或半对）。状态由
    # 时间最新的那条决定，与来源无关 —— 这就是「🔴 翻 🟢、🟢 答错翻回 🔴」的聚合落地。
    concepts: dict[str, dict[str, Any]] = {}
    chapters: dict[str, dict[str, Any]] = {}

    def _bucket(name: str, chapter: str | None) -> dict[str, Any]:
        return concepts.setdefault(
            name,
            {
                "concept_name": name,
                "chapter": chapter,
                "attempts": 0,
                "correct": 0,
                "half": 0,
                "last_at": None,
                "last_correct": False,
                "last_outcome": "wrong",
            },
        )

    def _chapter(chapter: str | None) -> dict[str, Any]:
        return chapters.setdefault(
            chapter if chapter else "未分章",
            {"attempts": 0, "correct": 0, "half": 0},
        )

    def _record(name: str, chapter: str | None, created_at: datetime, *, outcome: str) -> None:
        """Record one judgement. outcome: correct / half / wrong."""
        b = _bucket(name, chapter)
        ch = _chapter(chapter)
        b["attempts"] += 1
        ch["attempts"] += 1
        if outcome == "correct":
            b["correct"] += 1
            ch["correct"] += 1
        elif outcome == "half":
            b["half"] += 1
            ch["half"] += 1
        if b["last_at"] is None or created_at >= b["last_at"]:
            b["last_at"] = created_at
            b["last_correct"] = outcome == "correct"
            b["last_outcome"] = outcome
            if chapter:
                b["chapter"] = chapter

    # 处理次序 weakness → pass → quiz，配合 _record 的 `>=` 让**同一时刻**的
    # quiz 作答优先于 weakness/pass（now() 在单事务内恒定，必须给并列一个确定
    # 胜者；这与旧聚合「答对压过同时刻复习队列」的口径一致）。时间不同则严格按
    # 时间先后，最新事件定状态。
    for concept_name, chapter, severity, created_at in weakness_rows:
        if not concept_name:
            continue
        # 部分正确 / 含糊 = 半掌握（🟡，半对）；其余 = 未掌握（🔴）。
        half = severity in ("部分正确", "含糊")
        _record(str(concept_name), chapter, created_at, outcome="half" if half else "wrong")

    for concept_name, chapter, created_at in pass_rows:
        if not concept_name:
            continue
        _record(str(concept_name), chapter, created_at, outcome="correct")

    for concept_name, chapter, payload, created_at in quiz_rows:
        if not concept_name:
            continue
        is_correct = bool(isinstance(payload, dict) and payload.get("is_correct"))
        _record(
            str(concept_name), chapter, created_at, outcome="correct" if is_correct else "wrong"
        )

    concept_items: list[dict[str, Any]] = []
    for name, bucket in concepts.items():
        # 1.2（T43）：最新一次判定定三态 —— correct=🟢、half=🟡、wrong=🔴。
        if bucket["attempts"] == 0:
            status = _CONCEPT_WEAK
        elif bucket["last_outcome"] == "correct":
            status = _CONCEPT_MASTERED
        elif bucket["last_outcome"] == "half":
            status = _CONCEPT_HALF
        else:
            status = _CONCEPT_WEAK
        last_activity = bucket["last_at"]
        concept_items.append(
            {
                "concept_name": name,
                "chapter": bucket["chapter"],
                "attempts": bucket["attempts"],
                "correct": bucket["correct"],
                "status": status,
                "last_activity_at": last_activity.isoformat() if last_activity else None,
            }
        )
    # 🔴 在前、🟡 次之、🟢 最后；同级按作答次数降序；同名并列按名字定序保证可复现。
    _status_rank = {_CONCEPT_WEAK: 0, _CONCEPT_HALF: 1, _CONCEPT_MASTERED: 2}
    concept_items.sort(
        key=lambda c: (
            _status_rank[c["status"]],
            -c["attempts"],
            c["concept_name"],
        )
    )

    def _accuracy(agg: dict[str, Any]) -> float:
        # 新 skill（F74/T42）：正确率 = (答对 + 0.5×半对) ÷ 尝试。半对计入正确率
        # 但不计入答对数。纯 quiz 数据 half=0，退化为旧公式，既有口径不变。
        if not agg["attempts"]:
            return 0.0
        return round((agg["correct"] + 0.5 * agg["half"]) / agg["attempts"] * 100, 1)

    chapter_items: list[dict[str, Any]] = []
    for chapter_key, agg in chapters.items():
        accuracy = _accuracy(agg)
        chapter_items.append(
            {
                "chapter": chapter_key,
                "attempts": agg["attempts"],
                "correct": agg["correct"],
                "accuracy": accuracy,
                "level": _level_for(accuracy),
            }
        )
    # 最弱的章节排最前（正确率升序，并列按名字）。
    chapter_items.sort(key=lambda c: (c["accuracy"], c["chapter"]))

    total_attempts = sum(c["attempts"] for c in chapters.values())
    total_correct = sum(c["correct"] for c in chapters.values())
    total_half = sum(c["half"] for c in chapters.values())
    overall = (
        round((total_correct + 0.5 * total_half) / total_attempts * 100, 1)
        if total_attempts
        else None
    )
    ranked = [c for c in chapter_items if c["attempts"] > 0]
    stats = {
        "total_attempts": total_attempts,
        "total_correct": total_correct,
        "accuracy": overall,
        "weak_concept_count": sum(1 for c in concept_items if c["status"] == _CONCEPT_WEAK),
        # 1.2（T47）：半掌握概念数（🟡），与 🔴/🟢 并列展示。
        "half_concept_count": sum(1 for c in concept_items if c["status"] == _CONCEPT_HALF),
        "mastered_concept_count": sum(1 for c in concept_items if c["status"] == _CONCEPT_MASTERED),
        "weakest_chapter": ranked[0]["chapter"] if ranked else None,
        "strongest_chapter": ranked[-1]["chapter"] if ranked else None,
    }

    # 复习队列含 🔴 与 🟡（T45：🔴 优先、🟡 次之，排序已在 concept_items 定好）。
    review_queue = [
        {
            "concept_name": c["concept_name"],
            "chapter": c["chapter"],
            "last_activity_at": c["last_activity_at"],
        }
        for c in concept_items
        if c["status"] in (_CONCEPT_WEAK, _CONCEPT_HALF)
    ]

    return {
        "chapters": chapter_items,
        "concepts": concept_items,
        "stats": stats,
        "review_queue": review_queue,
    }


# ---------------------------------------------------------------------------
# C8 「我的学习」页：看板汇总 / 今日待复习 / 导出 / 一键清空
#
# 四个函数都**不落文件**（C2 / C8 / D6 / J1）。看板每次调用重新聚合，导出分块
# 产出交给 StreamingResponse，清空是用户主动行使删除权。
# ---------------------------------------------------------------------------


async def _feynman_tree_blocks(
    session: AsyncSession,
    *,
    repo: UserScopedRepository,
    space_id: uuid.UUID,
) -> dict[str, Any]:
    """1.8.0 步5：从 append-only 行实时聚合费曼树四板块（C8，不新增表）。

    数据源只有两类行：``feynman``（轮次快照，定轮次清单与顺序）与
    ``feynman_tree``（轨迹节点）。旧轮次没有 tree 行 → ``has_trace=False``、
    ``tree=[]``，前端显示「该轮无轨迹记录」，绝不报错（硬红线）。

    Args:
        session: database session。
        repo: 已按 user_id 钉死双键第一半的仓储（C3）。
        space_id: 归属书（双键第二半）。

    Returns:
        dict[str, Any]: ``feynman_tracks`` / ``followup_hotspots`` /
        ``drift_stats`` / ``concept_network`` 四键。
    """
    snapshot_rows = (
        await session.execute(
            repo.scope_select(
                select(LearningEntry.chapter, LearningEntry.payload, LearningEntry.created_at)
                .where(LearningEntry.space_id == space_id)
                .where(LearningEntry.entry_type == EntryType.FEYNMAN)
                .order_by(LearningEntry.created_at.desc())
            )
        )
    ).all()
    tree_rows = (
        await session.execute(
            repo.scope_select(
                select(LearningEntry.chapter, LearningEntry.payload, LearningEntry.created_at)
                .where(LearningEntry.space_id == space_id)
                .where(LearningEntry.entry_type == EntryType.FEYNMAN_TREE)
                .order_by(LearningEntry.created_at.asc())
            )
        )
    ).all()

    # round_id → (nodes, chapter, created_at)。同轮多行（理论上被幂等挡住）取最新。
    trees_by_round: dict[str, tuple[list[dict[str, Any]], str | None, Any]] = {}
    for chapter, payload, created_at in tree_rows:
        data = payload if isinstance(payload, dict) else {}
        round_id = data.get("round_id")
        nodes = data.get("tree")
        if not isinstance(round_id, str) or not isinstance(nodes, list):
            continue
        clean = [node for node in nodes if isinstance(node, dict) and node.get("concept")]
        trees_by_round[round_id] = (clean, chapter, created_at)

    # ---- 探究轨迹：按快照轮列（最新在前，上限 20）；解析失败轮不算探究 ----
    tracks: list[dict[str, Any]] = []
    for chapter, payload, created_at in snapshot_rows:
        data = payload if isinstance(payload, dict) else {}
        if data.get("parse_failed"):
            continue
        round_id = data.get("round_id")
        if not isinstance(round_id, str):
            continue
        entry = trees_by_round.get(round_id)
        raw_passed = data.get("passed")
        tracks.append(
            {
                "round_id": round_id,
                "chapter": chapter,
                "created_at": created_at.isoformat() if created_at else None,
                "tree": entry[0] if entry else [],
                "has_trace": entry is not None,
                # 该轮最终通过清单：探究深度维度（一次/追问后/讲解后通过）要用。
                "passed": [name for name in raw_passed if isinstance(name, str)]
                if isinstance(raw_passed, list)
                else [],
            }
        )
        if len(tracks) >= 20:
            break

    # ---- 跨轮聚合：热点 / 偏航 / 概念网络（时间升序，最新章覆盖节点章） ----
    followup_counts: dict[str, int] = {}
    drift_counts: dict[str, int] = {}
    total_drifts = 0
    mainline_total = 0
    mainline_judged = 0
    net_nodes: dict[str, str | None] = {}
    edge_pairs: set[frozenset[str]] = set()
    drift_per_round: list[dict[str, Any]] = []
    for round_id, (nodes, chapter, _created) in trees_by_round.items():
        per_round_drift = 0
        index_to_concept: dict[int, str] = {}
        for node in nodes:
            concept = str(node["concept"])
            index = node.get("index")
            if isinstance(index, int) and not isinstance(index, bool):
                index_to_concept[index] = concept
            net_nodes[concept] = chapter
            if node.get("is_followup") is True:
                followup_counts[concept] = followup_counts.get(concept, 0) + 1
            else:
                mainline_total += 1
                if node.get("verdict") is not None:
                    mainline_judged += 1
            if node.get("drift") is True:
                total_drifts += 1
                per_round_drift += 1
                drift_counts[concept] = drift_counts.get(concept, 0) + 1
        for node in nodes:
            related = node.get("related")
            if not isinstance(related, list):
                continue
            source = str(node["concept"])
            for target_index in related:
                if isinstance(target_index, bool) or not isinstance(target_index, int):
                    continue
                target = index_to_concept.get(target_index)
                if target is None or target == source:
                    continue  # 悬空引用与自环跳过
                edge_pairs.add(frozenset((source, target)))
        if per_round_drift:
            drift_per_round.append({"round_id": round_id, "drift_count": per_round_drift})

    def _ranked(counts: dict[str, int], limit: int) -> list[dict[str, Any]]:
        return [
            {"concept": concept, "count": count}
            for concept, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
        ]

    return {
        "feynman_tracks": tracks,
        "followup_hotspots": _ranked(followup_counts, 10),
        "drift_stats": {
            "total_drifts": total_drifts,
            "top_concepts": _ranked(drift_counts, 5),
            "per_round": drift_per_round,
            # 主线完成率口径：全部主线节点中已判定（verdict 非空）的占比。
            "mainline_completion_pct": (
                round(mainline_judged / mainline_total * 100, 1) if mainline_total else 0.0
            ),
        },
        "concept_network": {
            "nodes": [
                {"concept": concept, "chapter": chapter} for concept, chapter in net_nodes.items()
            ],
            "edges": [
                {"from": pair[0], "to": pair[1]}
                for pair in sorted(tuple(sorted(p)) for p in edge_pairs)
            ],
        },
    }


async def compute_dashboard(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID,
) -> dict[str, Any]:
    """Aggregate the whole 「我的学习」 dashboard, live, on every call (C8).

    Reuses :func:`compute_mastery` rather than reimplementing its concept/chapter
    maths -- two aggregation implementations would drift, and the mastery rules
    (T33's "latest quiz decides, a later weakness pushes it back") are subtle
    enough that a second copy would eventually disagree.

    What this adds on top is the feynman side: the weakness list with its D7
    severity and evidence, and a count of feynman rounds. ``accuracy_pct`` is
    always a number (0.0 when untested) because the frontend renders it directly;
    ``compute_mastery`` returns ``None`` there, which is right for its own
    contract but would make the page print "null%".

    Args:
        session: database session.
        user_id: owner (C3 double key).
        space_id: book (C3 double key).

    Returns:
        dict[str, Any]: ``chapters`` / ``concepts`` / ``stats`` / ``weaknesses``
        / ``review_queue``. Nothing is cached and nothing is written.
    """
    base = await compute_mastery(session, user_id=user_id, space_id=space_id)
    repo = UserScopedRepository(session, LearningEntry, user_id=user_id)

    weakness_rows = (
        await session.execute(
            repo.scope_select(
                select(
                    LearningEntry.concept_name,
                    LearningEntry.chapter,
                    LearningEntry.severity,
                    LearningEntry.payload,
                    LearningEntry.created_at,
                )
                .where(LearningEntry.space_id == space_id)
                .where(LearningEntry.entry_type == EntryType.WEAKNESS)
                .order_by(LearningEntry.created_at.desc())
            )
        )
    ).all()

    feynman_rounds = int(
        await session.scalar(
            repo.scope_select(
                select(func.count())
                .select_from(LearningEntry)
                .where(LearningEntry.space_id == space_id)
                .where(LearningEntry.entry_type == EntryType.FEYNMAN)
            )
        )
        or 0
    )

    # Import here rather than at module scope: mastery_service is imported by the
    # quiz path, and pulling feynman_service in at top level would make every
    # quiz request load the feynman prompt constants for no reason.
    from app.services.feynman_service import SEVERITY_ORDER

    rank = {value: index for index, value in enumerate(SEVERITY_ORDER)}
    weaknesses: list[dict[str, Any]] = []
    seen: set[str] = set()
    for concept_name, chapter, severity, payload, created_at in weakness_rows:
        if not concept_name or str(concept_name) in seen:
            # Latest row per concept: the list is a CURRENT state view, not a
            # history dump. The history stays in the table (C1).
            continue
        seen.add(str(concept_name))
        data = payload if isinstance(payload, dict) else {}
        weaknesses.append(
            {
                "concept_name": str(concept_name),
                "chapter": chapter,
                "severity": severity,
                "evidence": data.get("evidence"),
                "suggestion": data.get("suggestion"),
                "question_type": data.get("question_type"),
                "ref_node_title": data.get("ref_node_title"),
                # 1.1 (N08): which mode produced this weakness. Feynman rows
                # carry source="feynman"; the quiz E5 button writes
                # "quiz_review_queue". Older rows may lack the key -- None, not
                # a guess, so the UI shows no badge rather than a wrong one.
                "source": data.get("source"),
                "created_at": created_at.isoformat() if created_at else None,
            }
        )
    # F56 ordering; unknown severities sort last rather than crashing the page.
    weaknesses.sort(key=lambda w: (rank.get(w["severity"], len(rank)), w["concept_name"]))

    # 1.8.0（步5）：费曼树四板块，实时聚合、只读（C8）。
    tree_blocks = await _feynman_tree_blocks(session, repo=repo, space_id=space_id)

    # 掌握度叠加「探究深度」：取最新一条含该概念的轨迹轮判定。仍在薄弱清单 →
    # 仍未通过；该轮 passed 且无追问、全判对 → 一次通过；有追问且追问判对 →
    # 追问后通过；其余 passed → 讲解后通过；无轨迹 → None（不猜，硬红线）。
    weak_names = {w["concept_name"] for w in weaknesses}
    for concept in base["concepts"]:
        name = concept["concept_name"]
        depth: str | None = None
        if name in weak_names:
            depth = "仍未通过"
        else:
            for track in tree_blocks["feynman_tracks"]:
                nodes = [n for n in track["tree"] if n.get("concept") == name]
                if not nodes or name not in track["passed"]:
                    continue
                followups = [n for n in nodes if n.get("is_followup") is True]
                if not followups and all(n.get("verdict") == "correct" for n in nodes):
                    depth = "一次通过"
                elif any(n.get("verdict") == "correct" for n in followups):
                    depth = "追问后通过"
                else:
                    depth = "讲解后通过"
                break
        concept["depth"] = depth

    stats = {
        **base["stats"],
        "accuracy_pct": float(base["stats"]["accuracy"] or 0.0),
        "weakness_count": len(weaknesses),
        "feynman_rounds": feynman_rounds,
    }
    return {
        "chapters": base["chapters"],
        "concepts": base["concepts"],
        "stats": stats,
        "weaknesses": weaknesses,
        "review_queue": base["review_queue"],
        **tree_blocks,
    }


async def compute_review_due(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID,
) -> dict[str, Any]:
    """Count concepts still due for review today (C8's 「今日待复习 N 条」).

    "Due" means weak AND not since answered correctly. Derived from the same
    concept statuses the dashboard uses, so the card and the list can never
    disagree -- counting raw weakness rows would keep nagging about a concept the
    reader already fixed.

    No scheduling table and no cron: the count is a query, which is what keeps C8's
    "由查询实时聚合渲染，不落文件" true for this card too.

    Args:
        session: database session.
        user_id: owner.
        space_id: book.

    Returns:
        dict[str, Any]: ``count`` plus the ``items`` behind it, so the card can
        link straight to the list.
    """
    base = await compute_mastery(session, user_id=user_id, space_id=space_id)
    items = list(base["review_queue"])
    return {"count": len(items), "items": items}


async def export_learning_data(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID,
) -> AsyncIterator[str]:
    """Stream one user's learning data in one book as JSON (C8 / 假设⑨).

    Yields chunks so the response can stream: the header, then each record, then
    the footer. Nothing is buffered whole and nothing touches a filesystem --
    J1's low-memory rule and D6's no-path rule both point the same way.

    Hand-assembled JSON rather than ``json.dumps`` of one big dict: the latter
    would materialise every row in memory first, which is the thing being avoided.
    Each record is serialised individually, so escaping is still handled by the
    stdlib rather than by string concatenation.

    Args:
        session: database session.
        user_id: owner (C3).
        space_id: book (C3).

    Yields:
        str: successive pieces of one JSON document.
    """
    repo = UserScopedRepository(session, LearningEntry, user_id=user_id)
    yield '{"version":1,"learning_entries":['

    entries = (
        (
            await session.execute(
                repo.scope_select(
                    select(LearningEntry)
                    .where(LearningEntry.space_id == space_id)
                    .order_by(LearningEntry.created_at.asc())
                )
            )
        )
        .scalars()
        .all()
    )
    for index, row in enumerate(entries):
        record = {
            "id": str(row.id),
            "chapter": row.chapter,
            "entry_type": row.entry_type.value,
            "concept_name": row.concept_name,
            "severity": row.severity,
            "payload": row.payload,
            "tokens_used": row.tokens_used,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        prefix = "," if index else ""
        yield prefix + json.dumps(record, ensure_ascii=False)

    yield '],"highlights":['
    highlight_repo = UserScopedRepository(session, Highlight, user_id=user_id)
    highlights = (
        (
            await session.execute(
                highlight_repo.scope_select(
                    select(Highlight)
                    .where(Highlight.space_id == space_id)
                    .order_by(Highlight.created_at.asc())
                )
            )
        )
        .scalars()
        .all()
    )
    for index, row in enumerate(highlights):
        record = {
            "id": str(row.id),
            "node_id": str(row.node_id),
            "chapter_path": row.chapter_path,
            "anchor_text": row.anchor_text,
            "highlighted_text": row.highlighted_text,
            "context_before": row.context_before,
            "context_after": row.context_after,
            "annotation": row.annotation,
            "status": row.status.value if row.status is not None else None,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        prefix = "," if index else ""
        yield prefix + json.dumps(record, ensure_ascii=False)

    # V2.0.0（V-C1）：solve 用户态数据随导出走，双键过滤同口径。
    yield '],"solve_attempts":['
    from app.models.solve import SolveAttempt, SolveErrorItem, SolveStep

    attempt_repo = UserScopedRepository(session, SolveAttempt, user_id=user_id)
    attempts = (
        (
            await session.execute(
                attempt_repo.scope_select(
                    select(SolveAttempt)
                    .where(SolveAttempt.space_id == space_id)
                    .order_by(SolveAttempt.created_at.asc())
                )
            )
        )
        .scalars()
        .all()
    )
    for index, row in enumerate(attempts):
        steps = (
            (
                await session.execute(
                    select(SolveStep)
                    .where(SolveStep.attempt_id == row.id)
                    .order_by(SolveStep.ordinal)
                )
            )
            .scalars()
            .all()
        )
        record = {
            "id": str(row.id),
            "problem_id": str(row.problem_id),
            "status": row.status.value,
            "steps": [
                {"ordinal": s.ordinal, "latex": s.latex, "verdict": s.verdict.value} for s in steps
            ],
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        prefix = "," if index else ""
        yield prefix + json.dumps(record, ensure_ascii=False)

    yield '],"solve_error_items":['
    error_repo = UserScopedRepository(session, SolveErrorItem, user_id=user_id)
    error_items = (
        (
            await session.execute(
                error_repo.scope_select(
                    select(SolveErrorItem)
                    .where(SolveErrorItem.space_id == space_id)
                    .order_by(SolveErrorItem.created_at.asc())
                )
            )
        )
        .scalars()
        .all()
    )
    for index, row in enumerate(error_items):
        # V-F3：导出是学生自己的数据，但首错下标与标准错因仍不下发。
        record = {
            "id": str(row.id),
            "problem_id": str(row.problem_id),
            "wrong_steps": row.wrong_steps,
            "stage": row.stage.value,
            "explanation": row.explanation,
            "corrected_latex": row.corrected_latex,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        prefix = "," if index else ""
        yield prefix + json.dumps(record, ensure_ascii=False)

    yield "]}"


async def purge_learning_data(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID,
) -> dict[str, int]:
    """Delete this user's learning entries in one book, KEEPING highlights (C8).

    The one deliberate exception to C1's append-only rule, and it is narrow: C1
    constrains the BUSINESS FLOW from rewriting history, while C8 grants the user
    a one-click erasure right. Without this exception C8 could not be implemented
    at all. Nothing else may delete these rows.

    v2.0.1 需求12：**划线（highlights）不再随清空删除** —— 划线是读者对原文的
    标注而非做题记录，站主要求「清空学习数据不删划线」。返回字典仍带
    ``highlights`` 键但恒为 0（前端契约键形不变，文案接缝由前端组处理）。

    Scoped to ``(user_id, space_id)``. The account, its licence and its
    activation records are untouched -- erasing study history is not deleting an
    account, and conflating the two would be destructive far beyond what the
    user asked for.

    Args:
        session: database session. The caller owns the commit boundary.
        user_id: owner.
        space_id: book.

    Returns:
        dict[str, int]: rows removed per table (``highlights`` is always 0).
        A second call returns zeros, so the UI can report honestly rather than
        erroring.
    """
    # ``rowcount`` only exists on ``CursorResult``, which is what a DELETE really
    # returns at runtime. SQLAlchemy's ``execute`` is annotated as the base
    # ``Result`` for every statement kind, so the narrowing has to be asserted
    # here. ``cast`` rather than ``# type: ignore``: it states the intended type
    # at one place instead of silencing whatever error happens to appear, and a
    # future change to the statement kind would still be caught by the tests
    # that assert the removed-row counts.
    entry_result = cast(
        "CursorResult[Any]",
        await session.execute(
            delete(LearningEntry)
            .where(LearningEntry.user_id == user_id)
            .where(LearningEntry.space_id == space_id)
        ),
    )
    # v2.0.1 需求12：划线保留，不删（见 docstring）。highlights 键恒 0。
    # V2.0.0（V-C1）：solve 用户态数据同属「学习数据」，一键清空一并覆盖。
    # 子表（steps/events）先删——FK 指向 attempts；error_items 的 attempt_id
    # 是 SET NULL，但整行删除更干净。
    from app.models.solve import SolveAttempt, SolveErrorItem, SolveEvent, SolveStep

    attempt_ids = select(SolveAttempt.id).where(
        SolveAttempt.user_id == user_id, SolveAttempt.space_id == space_id
    )
    event_result = cast(
        "CursorResult[Any]",
        await session.execute(delete(SolveEvent).where(SolveEvent.attempt_id.in_(attempt_ids))),
    )
    step_result = cast(
        "CursorResult[Any]",
        await session.execute(delete(SolveStep).where(SolveStep.attempt_id.in_(attempt_ids))),
    )
    error_result = cast(
        "CursorResult[Any]",
        await session.execute(
            delete(SolveErrorItem)
            .where(SolveErrorItem.user_id == user_id)
            .where(SolveErrorItem.space_id == space_id)
        ),
    )
    attempt_result = cast(
        "CursorResult[Any]",
        await session.execute(
            delete(SolveAttempt)
            .where(SolveAttempt.user_id == user_id)
            .where(SolveAttempt.space_id == space_id)
        ),
    )
    removed = {
        "learning_entries": int(entry_result.rowcount or 0),
        # v2.0.1 需求12：划线保留，恒报 0（键保留以兼容前端契约形状）。
        "highlights": 0,
        "solve_attempts": int(attempt_result.rowcount or 0),
        "solve_steps": int(step_result.rowcount or 0),
        "solve_events": int(event_result.rowcount or 0),
        "solve_error_items": int(error_result.rowcount or 0),
    }
    logger.info("用户主动清空学习数据 user=%s space=%s removed=%s", user_id, space_id, removed)
    return removed
