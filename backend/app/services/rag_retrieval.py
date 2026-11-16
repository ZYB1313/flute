"""RAG retrieval and learning-profile queries (C4 / C5).

与 :mod:`app.services.rag_context` 的分工：那一层是**纯函数**（不碰数据库），负责把
已查好的资料裁进 C5 的预算；本层负责**查**——按书强制过滤的全文检索，与按双键过滤
的学习画像。

为什么检索必须走 ``scoped_search`` 而不是自己写查询
--------------------------------------------------
C4 与 H1 要求 space_id **只能**从服务端注入。:func:`app.services.isolation.scoped_search`
的 ``space_id`` 是 keyword-only 且无默认值，所以「忘了传」在语法层就编译不过；它内部
又用 :func:`narrow_scope_to_space` 把收窄同时落到 ``pinned_space_id``（对 admin 也生效）
与 licence 白名单（对越权读者塌成空集）两条机制上。自己写查询就会把这两条各漏一半 ——
P1-2 的变异测试正是靠 admin 路径抓到过这个。

为什么用 snippet 而不是整篇正文
----------------------------
:func:`app.services.content.search_nodes` 返回的 ``SearchHit`` 只带 ``snippet``
（命中处前后各 120 字），不带 ``body``。这是**故意**顺着它走，而不是再按 node_id 去
取整篇：C5 的总预算只有 400 token，整篇正文塞进来会被立刻裁到只剩开头几十字，反而
丢掉了命中处周围的语境。snippet 恰好是「命中处 ± 120 字」，正是模型需要的局部证据。

``snippet`` 是 HTML 转义过并用 ``<mark>`` 标出命中的（服务端高亮，前端再过 DOMPurify）。
喂给模型前必须用 :func:`app.services.rag_context.strip_markup` 还原成纯文本 —— 否则
模型会看到一堆 ``&lt;`` 与 ``<mark>`` 标签，既占预算又干扰理解。
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import EntryType
from app.models.learning import LearningEntry
from app.services.isolation import UserScopedRepository, scoped_search
from app.services.rag_context import Passage, strip_markup
from app.services.scope import ContentScope

__all__ = [
    "MIN_PASSAGE_SCORE",
    "build_learning_profile",
    "normalize_question",
    "retrieve_passages",
]

#: OR 匹配后的相关度下限。低于它的命中视为「只共享了虚词」，不算证据。
#:
#: 数值来自实测而非拍脑袋（demo 库 ts_rank）：
#:   真实术语头名 0.083–0.096（罗尔定理 / 微分中值定理 / 行列式 / 极限）
#:   完全无关的问句头名仅 0.0154（「量子色动力学里的渐近自由是什么xyz」）
#: 0.03 落在两个分布之间，既放行真命中，也挡住噪声。
MIN_PASSAGE_SCORE: float = 0.03

#: 全部命中都低于下限时的兜底门槛：头名达到它就单独放行一篇。
#:
#: 为什么需要兜底：短问句只有一个实词时 ts_rank 天然偏低，统一阈值会误杀精确命中。
#: 为什么定在 0.025 而不是更低：实测无关问句的头名是 0.0154，门槛必须**高于它**，
#: 否则 C4 的拒答门禁会被这条兜底绕过 —— 那正是「书里没有却硬答」的漏洞。
#: 兜底只看最高分那一篇，不会把一堆低分噪声一起放进来。
FALLBACK_PASSAGE_SCORE: float = 0.025

#: 问句里剥离的疑问/礼貌成分。它们不携带检索意图，却会生成
#: 「是罗」这类跨词 bigram，在 AND 语义下直接把整条查询打成零命中。
_QUESTION_NOISE: tuple[str, ...] = (
    "请问一下", "请问", "请告诉我", "告诉我", "我想知道", "想知道", "帮我讲讲",
    "帮我", "麻烦", "一下", "什么是", "是什么", "什么叫", "怎么样", "怎么理解",
    "如何理解", "如何", "怎样", "为什么", "能否", "可以", "能不能", "是不是",
    "有没有", "你好", "您好", "谢谢", "多谢", "拜托", "解释", "介绍一下",
    "介绍", "讲讲", "说说", "谈谈", "吗", "呢", "吧", "啊", "呀", "嘛",
)

#: 全角/半角标点。``kb_bigram_tokenize`` 会把标点也切成 gram（实测「微分中值定理？」
#: 会多出 ``理？`` 与 ``？``），在 AND 下足以让精确术语也落空。
_PUNCT_RE = re.compile(r"[\s，。！？；：、,.!?;:~`\"'“”‘’（）()\[\]【】《》<>—\-_/\\|]+")


def normalize_question(query: str) -> str:
    """Strip interrogative filler and punctuation from a natural-language question.

    Args:
        query: the user's raw question.

    Returns:
        str: the retrieval-oriented form. May be empty -- a pure greeting has no
        retrieval intent and must keep triggering the C4 refusal.

    Only the *search input* is rewritten. The question actually sent to the model
    is untouched, so the answer still addresses what the user asked rather than
    the stripped keyword soup.
    """
    text = query.strip()
    for noise in _QUESTION_NOISE:
        text = text.replace(noise, " ")
    text = _PUNCT_RE.sub(" ", text).strip()
    # 剥完只剩一两个字符时不要拿去检索：单字 bigram 命中率极高但毫无区分度，
    # 会把整本书都当成证据。宁可拒答，也不给模型一堆无关段落。
    return text if len(text) >= 2 else ""

#: 计入「最近错因」的记录类型。
#:
#: 刻意排除 ``WIDGET_QUIZ``：F5 明令书内组件答题**不并入** AI 命题模式的掌握度主
#: 计算，两套数据完全区分。把它算进画像就等于偷偷并了进来。
_MISTAKE_TYPES: tuple[EntryType, ...] = (EntryType.QUIZ, EntryType.FEYNMAN)


async def retrieve_passages(
    session: AsyncSession,
    scope: ContentScope,
    *,
    space_id: uuid.UUID,
    query: str,
    limit: int = 4,
) -> Sequence[Passage]:
    """Retrieve in-book passages for one query, confined to ``space_id`` (C4).

    Args:
        session: database session.
        scope: the caller's resolved :class:`ContentScope`.
        space_id: the only book passages may come from (server-injected, H1).
        query: the user's question.
        limit: maximum passages to return.

    Returns:
        Sequence[Passage]: relevance-ordered passages, possibly empty. **Empty is
        the C4 refusal trigger** -- the caller must answer with
        :data:`app.services.rag_context.REFUSAL_TEMPLATE` instead of asking the
        model, which would be exactly the "自由发挥" C4 forbids.
    """
    cleaned = normalize_question(query)
    if not cleaned:
        # 空 query 交给 websearch_to_tsquery 会得到一个空 tsquery，而空 tsquery 在
        # PostgreSQL 里**匹配一切**。那会让「什么都没问」变成「整本书都是证据」，
        # 既撑爆 C5 预算，也让 C4 的「检索为空 → 拒答」永远不触发。
        #
        # 归一化后为空同样走这里：「您好」「谢谢」剥掉寒暄后什么都不剩，本就该拒答，
        # 不能因为放宽了匹配就把问候语当成检索词。
        return []

    result = await scoped_search(
        session, scope, cleaned, space_id=space_id, size=limit, match_any=True
    )
    hits = [hit for hit in result.items if hit.score >= MIN_PASSAGE_SCORE]
    if not hits and result.items:
        # OR 会把「只碰巧共享一个虚词 bigram」的文档也捞进来。相关度下限把它们挡掉，
        # 挡完为空仍然拒答 —— 这一步只可能**减少**证据，绝不会让模型拿到无依据的
        # prompt，所以 C4 的语义没有被放宽。
        best = max(hit.score for hit in result.items)
        if best >= FALLBACK_PASSAGE_SCORE:
            hits = [max(result.items, key=lambda h: h.score)]
    return [
        Passage(
            title=hit.title,
            # snippet 是服务端高亮过的（``<mark>`` + HTML 转义）。喂模型前必须还原成
            # 纯文本，否则标签既占预算又干扰理解。
            text=strip_markup(hit.snippet),
            score=hit.score,
        )
        for hit in hits
    ]


async def build_learning_profile(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID,
    max_concepts: int = 6,
    max_recent: int = 3,
) -> str:
    """Build the C5 learning profile: weak concepts plus a few recent mistakes.

    Args:
        session: database session.
        user_id: the principal (C3 double key, first half).
        space_id: the book (C3 double key, second half).
        max_concepts: how many weak concepts to list.
        max_recent: how many recent error causes to include.

    Returns:
        str: profile text, or ``""`` when the user has no learning records here.
        Empty is legitimate and common -- a new user has no mistakes yet.
    """
    if max_concepts <= 0 and max_recent <= 0:
        return ""

    # 走 UserScopedRepository 而不是裸 select：C3 要求所有用户态读写一律双键过滤，
    # 而这个基类把 user_id 钉死在构造时、无法按调用覆盖 —— 「忘了加过滤」这条路
    # 根本不存在。scope_select 是它为「要自己组合 order_by / limit」的调用方留的
    # 口子（I4 流式导出用的同一个），它返回新语句且始终带上 owner 过滤。
    repo = UserScopedRepository(session, LearningEntry, user_id=user_id)

    concepts = await _weak_concepts(
        session, repo, space_id=space_id, limit=max_concepts
    )
    recent = await _recent_mistakes(session, repo, space_id=space_id, limit=max_recent)

    lines: list[str] = []
    if concepts:
        listed = "、".join(f"{name}（{count}次）" for name, count in concepts)
        lines.append(f"薄弱概念：{listed}")
    if recent:
        listed = "、".join(
            f"{name}[{severity}]" if severity else name for name, severity in recent
        )
        lines.append(f"最近错因：{listed}")
    return "\n".join(lines)


async def _weak_concepts(
    session: AsyncSession,
    repo: UserScopedRepository,
    *,
    space_id: uuid.UUID,
    limit: int,
) -> list[tuple[str, int]]:
    """Aggregate the user's weak concepts in one book, most frequent first.

    用 SQL 聚合而不是把行捞进内存再数：C6 说单用户单书上限 300 条，全站按
    PROJECT_OVERVIEW §7 的 200 人算是 6 万行，在 2GB 内存的机器上整表入内存是事故。
    ``ix_learning_entries_weak_concept`` 部分索引正是为这个查询建的。

    Args:
        session: database session.
        repo: owner-pinned repository over ``LearningEntry``.
        space_id: the book.
        limit: how many concepts to return.

    Returns:
        list[tuple[str, int]]: ``(concept_name, occurrence_count)``, desc by count.
    """
    if limit <= 0:
        return []
    stmt = repo.scope_select(
        select(LearningEntry.concept_name, func.count().label("hits"))
        .where(LearningEntry.space_id == space_id)
        .where(LearningEntry.entry_type == EntryType.WEAKNESS)
        .where(LearningEntry.concept_name.is_not(None))
        .group_by(LearningEntry.concept_name)
        # 次数相同的按名字定序：不写第二排序键的话，并列项的先后由执行计划决定，
        # 同一份数据两次跑可能给出不同画像（C8 要求掌握度可复现）。
        .order_by(func.count().desc(), LearningEntry.concept_name)
        .limit(limit)
    )
    rows = (await session.execute(stmt)).all()
    return [(str(name), int(count)) for name, count in rows]


async def _recent_mistakes(
    session: AsyncSession,
    repo: UserScopedRepository,
    *,
    space_id: uuid.UUID,
    limit: int,
) -> list[tuple[str, str | None]]:
    """Take the most recent mistake records in one book (C5's "最近几条错因").

    Args:
        session: database session.
        repo: owner-pinned repository over ``LearningEntry``.
        space_id: the book.
        limit: how many records to return.

    Returns:
        list[tuple[str, str | None]]: ``(concept_name, severity)``, newest first.
    """
    if limit <= 0:
        return []
    stmt = repo.scope_select(
        select(LearningEntry.concept_name, LearningEntry.severity)
        .where(LearningEntry.space_id == space_id)
        .where(LearningEntry.entry_type.in_(_MISTAKE_TYPES))
        .where(LearningEntry.concept_name.is_not(None))
        .order_by(LearningEntry.created_at.desc())
        .limit(limit)
    )
    rows = (await session.execute(stmt)).all()
    return [(str(name), (str(sev) if sev else None)) for name, sev in rows]
