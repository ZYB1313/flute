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

from sqlalchemy import func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import EntryType
from app.models.learning import LearningEntry
from app.models.node import Node, NodeContent
from app.schemas.content import SearchHit
from app.services.isolation import (
    UserScopedRepository,
    narrow_scope_to_space,
    scoped_search,
)
from app.services.rag_context import Passage, strip_markup
from app.services.scope import ContentScope, apply_node_scope

__all__ = [
    "MIN_PASSAGE_SCORE",
    "build_learning_profile",
    "cite_sources",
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

#: 回答与片段至少共用这么多个「提问里没有的」二字词，才算引用了这篇笔记。
_CITE_MIN_SHARED: int = 5

#: 全部命中都低于下限时的兜底门槛：头名达到它就单独放行一篇。
#:
#: 为什么需要兜底：短问句只有一个实词时 ts_rank 天然偏低，统一阈值会误杀精确命中。
#: 为什么定在 0.025 而不是更低：实测无关问句的头名是 0.0154，门槛必须**高于它**，
#: 否则 C4 的拒答门禁会被这条兜底绕过 —— 那正是「书里没有却硬答」的漏洞。
#: 兜底只看最高分那一篇，不会把一堆低分噪声一起放进来。
FALLBACK_PASSAGE_SCORE: float = 0.025

#: v2.0.2 需求2（上下文防溢出）：检索查询的长度硬顶（字符）。
#: kb_bigram_tokenize 把 CJK 切成单字+bigram，一条 7900 字的讲述会生成上万个
#: OR 操作数，to_tsquery 直接撑爆 PostgreSQL 栈深（StatementTooComplexError，
#: 实测 500）。400 字符≈800 操作数是问答硬顶同款安全量级；长查询的前段已携带
#: 核心检索意图，截断只影响检索输入，阈值与 C4 拒答语义一概不放宽。
_RETRIEVAL_QUERY_MAX_CHARS: int = 400

#: 问句里剥离的疑问/礼貌成分。它们不携带检索意图，却会生成
#: 「是罗」这类跨词 bigram，在 AND 语义下直接把整条查询打成零命中。
_QUESTION_NOISE: tuple[str, ...] = (
    "请问一下", "请问", "请告诉我", "告诉我", "我想知道", "想知道", "帮我讲讲",
    "帮我", "麻烦", "一下", "什么是", "是什么", "什么叫", "怎么样", "怎么理解",
    "如何理解", "如何", "怎样", "为什么", "能否", "可以", "能不能", "是不是",
    "有没有", "你好", "您好", "谢谢", "多谢", "拜托", "解释", "介绍一下",
    "介绍", "讲讲", "说说", "谈谈", "吗", "呢", "吧", "啊", "呀", "嘛",
    # v1.6 需求12：概念性问句的常见尾缀（「极限的定义」「导数的几何意义」）。
    # 它们与术语粘连成跨词 bigram，稀释 ts_rank 导致真命中被阈值误杀。
    "的定义", "定义是", "的概念", "概念是", "的含义", "意思是", "怎么证明",
    "如何证明", "证明", "的区别", "有何", "有哪些", "包括", "指的是",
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

#: 与 0002 迁移 ``kb_is_cjk`` 同一 Unicode 区间。Python 侧按**单字**判 CJK，
#: 把连续 CJK 切成单字+bigram、Latin 切成整词——SQL 分词器对「空白+非 CJK」
#: 会整段连成一个 lexeme，问句空格越多分母越稀释，这正是概念问句被误杀的根因。
_CJK_RANGES: tuple[tuple[int, int], ...] = (
    (0x2E80, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xA000, 0xA4CF),
    (0xA840, 0xA87F),
    (0xA900, 0xA95F),
    (0xAA00, 0xAA5F),
    (0xAC00, 0xD7AF),
    (0xF900, 0xFAFF),
    (0xFF00, 0xFFEF),
)


def _is_cjk(ch: str) -> bool:
    """Mirror ``kb_is_cjk`` (0002) per character."""
    code = ord(ch)
    return any(lo <= code <= hi for lo, hi in _CJK_RANGES)


def _split_runs(cleaned: str) -> list[str]:
    """Split into CJK runs / Latin words on script boundaries (no cross grams).

    「epsilon含义」→ [「epsilon」, 「含义」]；与 SQL 分词器的 CJK/Latin 分段
    同口径，但**不**把空白连进 Latin 段。

    Args:
        cleaned: normalized query.

    Returns:
        list[str]: runs of length >= 1 (caller filters >= 2).
    """
    runs: list[str] = []
    cur: list[str] = []
    cur_cjk: bool | None = None
    for ch in cleaned:
        if ch.isspace():
            if cur:
                runs.append("".join(cur))
                cur = []
            cur_cjk = None
            continue
        is_cjk = _is_cjk(ch)
        if cur_cjk is not None and is_cjk != cur_cjk:
            runs.append("".join(cur))
            cur = []
        cur.append(ch)
        cur_cjk = is_cjk
    if cur:
        runs.append("".join(cur))
    return runs


def _query_operands(cleaned: str) -> list[str]:
    """OR-expr operands: CJK singles+bigrams, Latin whole words, no cross grams.

    Args:
        cleaned: normalized query.

    Returns:
        list[str]: deduped lexemes, all present in the stored vector's vocabulary.
    """
    operands: list[str] = []
    latin: list[str] = []
    prev: str | None = None
    for ch in cleaned:
        if ch.isspace():
            if latin:
                operands.append("".join(latin))
                latin = []
            prev = None
            continue
        if _is_cjk(ch):
            if latin:
                operands.append("".join(latin))
                latin = []
            operands.append(ch)
            if prev is not None and _is_cjk(prev):
                operands.append(prev + ch)
            prev = ch
        else:
            latin.append(ch)
            prev = ch
    if latin:
        operands.append("".join(latin))
    return list(dict.fromkeys(o for o in operands if o))


async def _token_or_search(
    session: AsyncSession,
    scope: ContentScope,
    cleaned: str,
    *,
    space_id: uuid.UUID,
    limit: int,
) -> list[SearchHit]:
    """Second-chance search with a within-token OR expression (v1.6 需求12).

    作用域、snippet、排序全部复用 :func:`scoped_search`（H1/C4 不放宽），
    只把 tsquery 换成词内 OR 表达式：分母不含跨词/跨空格 lexeme，真命中
    分数回到正常分布；阈值不放宽，无关问句依旧被挡。

    Args:
        session: database session.
        scope: caller scope.
        cleaned: normalized query.
        space_id: the only book searched.
        limit: max hits.

    Returns:
        list[SearchHit]: relevance-ordered hits (possibly empty).
    """
    # 逐词 OR：每个词单独检索（分母只含该词 gram，分数高），再按 id 并集取
    # 最高分。整句一次 OR 的分母含全部词 gram，长问句会把真命中稀释到阈值下。
    merged: dict[str, SearchHit] = {}
    for token in [t for t in _split_runs(cleaned) if len(t) >= 2][:4]:
        operands = _query_operands(token)
        if not operands:
            continue
        result = await scoped_search(
            session,
            scope,
            token,
            space_id=space_id,
            size=limit,
            tsquery_expr=" | ".join(operands),
        )
        for hit in result.items:
            prev = merged.get(hit.id)
            if prev is None or hit.score > prev.score:
                merged[hit.id] = hit
    return sorted(merged.values(), key=lambda h: h.score, reverse=True)[:limit]


def _filter_hits(items: Sequence[SearchHit]) -> list[SearchHit]:
    """Apply the relevance floor + single-best fallback (C4 语义不放宽).

    Args:
        items: 检索命中（已按相关度排序或待排序）。

    Returns:
        list[SearchHit]: 过阈值的命中；全低分时仅放行头名（达兜底门槛时）。
    """
    hits = [hit for hit in items if hit.score >= MIN_PASSAGE_SCORE]
    if not hits and items:
        best = max(hit.score for hit in items)
        if best >= FALLBACK_PASSAGE_SCORE:
            hits = [max(items, key=lambda h: h.score)]
    return hits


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
    match_titles: bool = False,
) -> Sequence[Passage]:
    """Retrieve in-book passages for one query, confined to ``space_id`` (C4).

    Args:
        session: database session.
        scope: the caller's resolved :class:`ContentScope`.
        space_id: the only book passages may come from (server-injected, H1).
        query: the user's question.
        limit: maximum passages to return.
        match_titles: also return documents whose title the question names. For
            the reader's own notes: people title a note 「极限」 and never repeat
            the word in the body, which is all the full-text index covers.

    Returns:
        Sequence[Passage]: relevance-ordered passages, possibly empty. **Empty is
        the C4 refusal trigger** -- the caller must answer with
        :data:`app.services.rag_context.REFUSAL_TEMPLATE` instead of asking the
        model, which would be exactly the "自由发挥" C4 forbids.
    """
    cleaned = normalize_question(query)
    # v2.0.2 需求2：检索输入加长度硬顶。费曼端点把整段讲述（可达 8000 字）
    # 直接当检索词，上万个 OR 操作数会让 to_tsquery 撑爆 PostgreSQL 栈深
    # （StatementTooComplexError → 500）。截断只作用于检索副本：阈值、C4
    # 拒答语义、发往模型的讲述文本（另有 API 层硬顶）一概不受影响。
    cleaned = cleaned[:_RETRIEVAL_QUERY_MAX_CHARS]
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
    hits = _filter_hits(result.items)
    if not hits:
        # v1.6 需求12：整句 bigram OR 的分母含跨词 gram（「epsilon 是」类粘连），
        # 真命中被稀释到阈值下。把每个词**内部**的 bigram OR 起来拼成一条表达式
        # 再检索：分母只含词内 gram，分数回到正常分布。阈值不放宽，无关问句依旧
        # 被挡。只在主检索为空时触发，不改变既有命中路径。
        hits = _filter_hits(
            await _token_or_search(session, scope, cleaned, space_id=space_id, limit=limit)
        )
    titled = (
        await _titled_passages(session, scope, space_id=space_id, query=cleaned)
        if match_titles
        else []
    )
    named = {p.node_id for p in titled}
    return [
        *titled,
        *_hit_passages([hit for hit in hits if hit.id not in named]),
    ][:limit]


async def _titled_passages(
    session: AsyncSession, scope: ContentScope, *, space_id: uuid.UUID, query: str
) -> list[Passage]:
    """Documents of one space whose title appears in the question, longest title first."""
    stmt = apply_node_scope(
        select(Node.id, Node.title, func.left(NodeContent.body, 1200))
        .join(NodeContent, NodeContent.node_id == Node.id)
        .where(
            func.length(Node.title) >= 2,
            func.strpos(func.lower(literal(query)), func.lower(Node.title)) > 0,
        ),
        narrow_scope_to_space(scope, space_id),
    )
    rows = (await session.execute(stmt.order_by(func.length(Node.title).desc()).limit(2))).all()
    return [
        Passage(title=title, text=" ".join(body.split())[:240], score=1.0, node_id=str(node_id))
        for node_id, title, body in rows
        if body.strip()
    ]


def _hit_passages(hits: Sequence[SearchHit]) -> list[Passage]:
    return [
        Passage(
            title=hit.title,
            # snippet 是服务端高亮过的（``<mark>`` + HTML 转义）。喂模型前必须还原成
            # 纯文本，否则标签既占预算又干扰理解。
            text=strip_markup(hit.snippet),
            score=hit.score,
            node_id=hit.id,
        )
        for hit in hits
    ]


def _grams(text: str) -> set[str]:
    clean = _PUNCT_RE.sub("", text)
    return {clean[i : i + 2] for i in range(len(clean) - 1)}


def cite_sources(
    passages: Sequence[Passage], *, prompt: str, query: str, reply: str
) -> list[dict[str, str]]:
    """Pick the notes an answer actually drew on (V3.6.0).

    检索到不等于用到：预算不够时低分片段会被裁掉，用到的片段才会在回答里留下
    提问本身没有的词。两条都查，避免把无关笔记标成出处。

    Args:
        passages: what retrieval returned, relevance-ordered.
        prompt: the assembled system message the model saw.
        query: the learner's question.
        reply: the finished answer.

    Returns:
        list[dict[str, str]]: ``node_id`` / ``title`` / ``quote`` per source;
        empty when nothing in the answer can be traced to a passage.
    """
    answer = _grams(reply) - _grams(query)
    out: list[dict[str, str]] = []
    for item in passages:
        if not item.node_id or f"《{item.title}》" not in prompt:
            continue
        if len(_grams(item.text) & answer) < _CITE_MIN_SHARED:
            continue
        out.append({"node_id": item.node_id, "title": item.title, "quote": item.text[:240]})
    return out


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
