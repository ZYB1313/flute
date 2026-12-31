"""Keep students' data when a library is deleted, and hang it on a new one (v4.7.0).

删库时（后台删除、作者删除自建库两条路径都走 :func:`snapshot_and_detach`）：

1. 记一份 :class:`DetachedSpace` 快照：书名、作者，每个条目的路径 / 标题 / 哈希；
   被画线或被做题引用的条目再存一小段正文开头。
2. 画线、学习记录、费曼会话、作答、错题的 ``space_id`` 置空、``origin_space_id``
   记下原库；画线另记 ``origin_node_id``。学生做过的题当作题目快照留下（同样置空）。
3. 之后删库代码照常删正文、条目和其它书级数据。

挂回新库（:func:`rebind_for_space`，在导入完成时、学生打开某本库时调用；
:func:`assign_detached` 是学生手动指定）：

* 条目匹配按顺序：稳定 ID（frontmatter 的 id/uid）或来源路径 → 标题完全一致 →
  正文哈希 → 模糊相似度（标题 + 正文开头）。每个新条目只认领一次。
* 整本书能不能认领：前三档命中的条目占旧书的一半以上，或书名相同且占两成以上。
  自建库只认同一作者的自建库；站长的书只认站长的书。
* 书认领后：学习记录、费曼会话整体挂过去；画线挂到对应条目，并用存下的原文片段
  和前后文在新正文里重新回找，找不到就标「原文已变动」（mismatch）；作答和错题
  找新库里对应的题（同条目同题号 → 题面哈希 → 题面相似度），AI 出的题整题搬过去。
* 挂不上的继续留着（未归属），学生在「我的学习」能看到并手动指定。
"""

from __future__ import annotations

import difflib
import hashlib
import logging
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.detached_space import DetachedSpace
from app.models.enums import HighlightStatus, NodeKind, SpaceVisibility
from app.models.feynman_tree import FeynmanSession
from app.models.highlight import Highlight
from app.models.learning import LearningEntry
from app.models.node import Frontmatter, Node, NodeContent
from app.models.solve import SolveAttempt, SolveErrorItem, SolveProblem
from app.models.space import Space
from app.services.anchor_service import markdown_plain_text, normalize_anchor, resolve_anchor

__all__ = [
    "RebindResult",
    "assign_detached",
    "body_hash",
    "has_pending",
    "list_detached_for_user",
    "map_nodes",
    "rebind_for_space",
    "snapshot_and_detach",
]

logger = logging.getLogger("kbsite.space_rebind")

#: 被引用条目存多少字正文开头，供模糊匹配。够区分章节，又不至于把整本书留下。
SAMPLE_CHARS: Final[int] = 600
#: 模糊匹配：综合分至少这么高，且领先第二名这么多，才算同一个条目。
FUZZY_MIN: Final[float] = 0.6
FUZZY_MARGIN: Final[float] = 0.05
#: 模糊匹配的规模上限；超了就跳过这一档（宁可留在未归属，也不让删库/打开库卡住）。
FUZZY_MAX_OLD: Final[int] = 300
FUZZY_MAX_NEW: Final[int] = 3000
#: 整本书认领门槛（前三档命中的条目 / 旧书条目数）。
BOOK_MIN_COVERAGE: Final[float] = 0.5
BOOK_MIN_COVERAGE_SAME_NAME: Final[float] = 0.2
#: 题面模糊匹配门槛：题目比条目更短，要求更严。
PROBLEM_FUZZY_MIN: Final[float] = 0.85
_STABLE_ID_KEYS: Final[tuple[str, ...]] = ("id", "uid", "uuid")
_SPACES: Final = re.compile(r"\s+")

#: 带 origin_space_id 的「只按书挂」的表。
_BOOK_LEVEL: Final = (LearningEntry, FeynmanSession)


# ---------------------------------------------------------------------------
# Fingerprints
# ---------------------------------------------------------------------------


def _norm_title(value: str | None) -> str:
    text = _SPACES.sub(" ", (value or "").strip()).casefold()
    return text[:-3] if text.endswith(".md") else text


def _plain(body: str | None) -> str:
    return normalize_anchor(markdown_plain_text(body or ""))


def body_hash(body: str | None) -> str:
    """Hash of the normalised plain text, so formatting-only edits still match.

    Args:
        body: markdown source.

    Returns:
        str: hex sha256, or ``""`` for an empty body.
    """
    plain = _plain(body)
    return hashlib.sha256(plain.encode("utf-8")).hexdigest() if plain else ""


def _statement_hash(text: str | None) -> str:
    plain = normalize_anchor(text or "")
    return hashlib.sha256(plain.encode("utf-8")).hexdigest() if plain else ""


def _stable_id(data: dict[str, Any] | None) -> str:
    for key in _STABLE_ID_KEYS:
        value = (data or {}).get(key)
        if isinstance(value, str | int) and str(value).strip():
            return str(value).strip()
    return ""


def _ratio(left: str, right: str) -> float:
    if not left or not right:
        return 0.0
    return difflib.SequenceMatcher(None, left, right, autojunk=False).ratio()


def _bigrams(text: str) -> set[str]:
    return {text[i : i + 2] for i in range(max(len(text) - 1, 0))}


# ---------------------------------------------------------------------------
# Node mapping (pure; unit-tested directly)
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class NewNode:
    """A candidate node in the new library."""

    id: str
    path: str
    title: str
    sha256: str = ""
    body_sha256: str = ""
    fid: str = ""
    body_hash: str = ""
    sample: str = ""


def map_nodes(
    old_nodes: Iterable[dict[str, Any]],
    new_nodes: Iterable[NewNode],
) -> dict[str, tuple[str, str]]:
    """Pair old (deleted) nodes with new ones, strongest evidence first.

    Stages, each one-to-one over what the earlier stages left:

    1. ``id``：frontmatter 稳定 ID 相同；``path``：来源路径相同。
    2. ``title``：规范化后的标题完全一致，且两边都唯一。
    3. ``hash``：源文件哈希、正文哈希或归一化正文哈希相同。
    4. ``fuzzy``：只对存了正文开头的旧条目，标题相似度 × 0.35 + 正文相似度 × 0.65，
       至少 :data:`FUZZY_MIN` 且领先第二名 :data:`FUZZY_MARGIN`。

    Args:
        old_nodes: snapshot entries (``id``, ``path``, ``title``, ``sha256``,
            ``body_sha256``, ``body_hash``, ``fid``, ``sample``).
        new_nodes: candidates; ``body_hash`` / ``sample`` filled only when the
            caller loaded bodies.

    Returns:
        dict[str, tuple[str, str]]: ``old_id -> (new_id, stage)``.
    """
    olds = [dict(o) for o in old_nodes if o.get("id")]
    news = list(new_nodes)
    result: dict[str, tuple[str, str]] = {}
    used: set[str] = set()

    def left_old() -> list[dict[str, Any]]:
        return [o for o in olds if str(o["id"]) not in result]

    def left_new() -> list[NewNode]:
        return [n for n in news if n.id not in used]

    def pair(old: dict[str, Any], new: NewNode, stage: str) -> None:
        result[str(old["id"])] = (new.id, stage)
        used.add(new.id)

    # 1. stable id, then source path.
    by_fid = {n.fid: n for n in news if n.fid}
    for old in left_old():
        fid = str(old.get("fid") or "")
        cand = by_fid.get(fid) if fid else None
        if cand is not None and cand.id not in used:
            pair(old, cand, "id")
    by_path = {n.path: n for n in left_new()}
    for old in left_old():
        cand = by_path.get(str(old.get("path") or ""))
        if cand is not None and cand.id not in used:
            pair(old, cand, "path")

    # 2. exact title, only when unambiguous on both sides.
    def unique_by(items: Iterable[Any], key: Any) -> dict[str, Any]:
        seen: dict[str, Any] = {}
        dup: set[str] = set()
        for item in items:
            k = key(item)
            if not k:
                continue
            if k in seen:
                dup.add(k)
            seen[k] = item
        return {k: v for k, v in seen.items() if k not in dup}

    new_titles = unique_by(left_new(), lambda n: _norm_title(n.title))
    old_titles = unique_by(left_old(), lambda o: _norm_title(o.get("title")))
    for key, old in old_titles.items():
        cand = new_titles.get(key)
        if cand is not None and cand.id not in used:
            pair(old, cand, "title")

    # 3. body hashes.
    for attr in ("sha256", "body_sha256", "body_hash"):
        index = unique_by(left_new(), lambda n, a=attr: getattr(n, a))
        for old in left_old():
            value = str(old.get(attr) or "")
            cand = index.get(value) if value else None
            if cand is not None and cand.id not in used:
                pair(old, cand, "hash")

    # 4. fuzzy over referenced nodes only.
    olds_left = [o for o in left_old() if o.get("sample")]
    news_left = [n for n in left_new() if n.sample or n.title]
    if olds_left and len(olds_left) <= FUZZY_MAX_OLD and len(news_left) <= FUZZY_MAX_NEW:
        grams = {n.id: _bigrams(n.sample) for n in news_left}
        for old in olds_left:
            sample = str(old.get("sample") or "")
            title = _norm_title(old.get("title"))
            mine = _bigrams(sample)
            # 粗筛：二元字组 Jaccard 取前 8 名，再精算。
            rough = sorted(
                (n for n in news_left if n.id not in used),
                key=lambda n: (
                    len(mine & grams[n.id]) / max(len(mine | grams[n.id]), 1)
                    + _ratio(title, _norm_title(n.title)) * 0.5
                ),
                reverse=True,
            )[:8]
            scored = [
                (
                    _ratio(title, _norm_title(n.title)) * 0.35 + _ratio(sample, n.sample) * 0.65,
                    n,
                )
                for n in rough
            ]
            scored.sort(key=lambda pair_: pair_[0], reverse=True)
            if not scored:
                continue
            best, cand = scored[0]
            runner = scored[1][0] if len(scored) > 1 else 0.0
            if best >= FUZZY_MIN and best - runner >= FUZZY_MARGIN:
                pair(old, cand, "fuzzy")
    return result


def _book_claims(
    detached: DetachedSpace, space: Space, mapping: dict[str, tuple[str, str]], n_new: int
) -> bool:
    if n_new == 0:
        return False
    strong = sum(1 for _, stage in mapping.values() if stage != "fuzzy")
    same_name = _norm_title(detached.name) == _norm_title(space.name)
    total = len(detached.nodes or [])
    if total == 0:
        return same_name
    coverage = strong / total
    return coverage >= BOOK_MIN_COVERAGE or (same_name and coverage >= BOOK_MIN_COVERAGE_SAME_NAME)


# ---------------------------------------------------------------------------
# Detach
# ---------------------------------------------------------------------------


async def _count(session: AsyncSession, model: Any, where: Any) -> int:
    return int(await session.scalar(select(func.count()).select_from(model).where(where)) or 0)


async def snapshot_and_detach(
    session: AsyncSession,
    space: Space,
    *,
    actor_user_id: uuid.UUID | None,
) -> DetachedSpace | None:
    """Unbind every student row from ``space`` and keep a fingerprint of the book.

    Must run BEFORE the caller deletes nodes / the space. Nothing is written
    when no student data exists.

    Args:
        session: the caller's session (joins its transaction).
        space: the library about to be deleted.
        actor_user_id: who deletes it.

    Returns:
        DetachedSpace | None: the snapshot, or None when there was nothing to keep.
    """
    sid = space.id
    attempted = select(SolveAttempt.problem_id).where(SolveAttempt.space_id == sid)
    erred = select(SolveErrorItem.problem_id).where(SolveErrorItem.space_id == sid)
    kept_problems = (
        await session.execute(
            select(SolveProblem.id, SolveProblem.node_id, SolveProblem.ordinal, SolveProblem.source)
            .where(SolveProblem.space_id == sid)
            .where(or_(SolveProblem.id.in_(attempted), SolveProblem.id.in_(erred)))
        )
    ).all()
    totals = [
        await _count(session, Highlight, Highlight.space_id == sid),
        await _count(session, LearningEntry, LearningEntry.space_id == sid),
        await _count(session, FeynmanSession, FeynmanSession.space_id == sid),
        await _count(session, SolveAttempt, SolveAttempt.space_id == sid),
        await _count(session, SolveErrorItem, SolveErrorItem.space_id == sid),
    ]
    if not any(totals) and not kept_problems:
        return None

    referenced: set[uuid.UUID] = {
        nid
        for nid in (
            await session.scalars(
                select(Highlight.node_id).where(Highlight.space_id == sid).distinct()
            )
        ).all()
        if nid is not None
    }
    referenced |= {row.node_id for row in kept_problems if row.node_id is not None}

    node_rows = (
        await session.execute(
            select(Node.id, Node.path, Node.title, Node.sha256, NodeContent.body_sha256)
            .outerjoin(NodeContent, NodeContent.node_id == Node.id)
            .where(Node.space_id == sid)
            .where(Node.kind == NodeKind.MD)
        )
    ).all()
    fids = {
        row.node_id: _stable_id(row.data)
        for row in (
            await session.execute(
                select(Frontmatter.node_id, Frontmatter.data).where(
                    Frontmatter.node_id.in_(select(Node.id).where(Node.space_id == sid))
                )
            )
        ).all()
    }
    bodies: dict[uuid.UUID, str] = {}
    if referenced:
        bodies = {
            row.node_id: row.body or ""
            for row in (
                await session.execute(
                    select(NodeContent.node_id, NodeContent.body).where(
                        NodeContent.node_id.in_(referenced)
                    )
                )
            ).all()
        }
    nodes: list[dict[str, Any]] = []
    for row in node_rows:
        entry: dict[str, Any] = {
            "id": str(row.id),
            "path": row.path,
            "title": row.title,
            "sha256": row.sha256 or "",
            "body_sha256": row.body_sha256 or "",
            "fid": fids.get(row.id, ""),
        }
        if row.id in bodies:
            entry["body_hash"] = body_hash(bodies[row.id])
            entry["sample"] = _plain(bodies[row.id])[:SAMPLE_CHARS]
        nodes.append(entry)

    snapshot = DetachedSpace(
        id=uuid.uuid4(),
        origin_space_id=sid,
        name=space.name,
        slug=space.slug,
        visibility=space.visibility.value,
        owner_id=space.owner_id if space.visibility is SpaceVisibility.PRIVATE else None,
        deleted_by=actor_user_id,
        nodes=nodes,
        problems=[
            {
                "id": str(row.id),
                "node_id": str(row.node_id) if row.node_id else None,
                "ordinal": row.ordinal,
                "source": row.source,
            }
            for row in kept_problems
        ],
        tried={},
    )
    session.add(snapshot)

    await session.execute(
        update(Highlight)
        .where(Highlight.space_id == sid)
        .values(
            origin_space_id=sid,
            origin_node_id=Highlight.node_id,
            space_id=None,
            node_id=None,
        )
        .execution_options(synchronize_session=False)
    )
    for model in (*_BOOK_LEVEL, SolveAttempt, SolveErrorItem):
        await session.execute(
            update(model)
            .where(model.space_id == sid)
            .values(origin_space_id=sid, space_id=None)
            .execution_options(synchronize_session=False)
        )
    if kept_problems:
        await session.execute(
            update(SolveProblem)
            .where(SolveProblem.id.in_([row.id for row in kept_problems]))
            .values(
                origin_space_id=sid,
                origin_node_id=SolveProblem.node_id,
                space_id=None,
                node_id=None,
            )
            .execution_options(synchronize_session=False)
        )
    await session.flush()
    return snapshot


# ---------------------------------------------------------------------------
# Rebind
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class RebindResult:
    """What one snapshot handed to one library."""

    detached_id: str
    name: str
    space_id: str
    claimed: bool = False
    highlights: int = 0
    highlights_mismatch: int = 0
    learning: int = 0
    feynman: int = 0
    attempts: int = 0
    errors: int = 0
    problems_moved: int = 0
    nodes_matched: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """Plain dict for JSON responses and logs (counts only, no text)."""
        return {
            "detached_id": self.detached_id,
            "name": self.name,
            "space_id": self.space_id,
            "claimed": self.claimed,
            "highlights": self.highlights,
            "highlights_mismatch": self.highlights_mismatch,
            "learning": self.learning,
            "feynman": self.feynman,
            "attempts": self.attempts,
            "errors": self.errors,
            "problems_moved": self.problems_moved,
            "nodes_matched": dict(self.nodes_matched),
        }


def _pending(model: Any, origin: uuid.UUID, user_id: uuid.UUID | None) -> Any:
    clause = (model.origin_space_id == origin) & model.space_id.is_(None)
    if user_id is not None:
        clause = clause & (model.user_id == user_id)
    return clause


async def has_pending(session: AsyncSession, origin: uuid.UUID, user_id: uuid.UUID | None) -> bool:
    """Whether any row (of ``user_id``, or anyone) still waits for a home."""
    for model in (Highlight, *_BOOK_LEVEL, SolveAttempt, SolveErrorItem):
        found = await session.scalar(
            select(model.id).where(_pending(model, origin, user_id)).limit(1)
        )
        if found is not None:
            return True
    return False


async def _signature(session: AsyncSession, space_id: uuid.UUID) -> str:
    nodes = await session.execute(
        select(func.count(), func.max(Node.updated_at)).where(Node.space_id == space_id)
    )
    count, latest = nodes.one()
    problems = await _count(session, SolveProblem, SolveProblem.space_id == space_id)
    return f"{count}:{latest.isoformat() if latest else ''}:{problems}"


async def _new_nodes(session: AsyncSession, space_id: uuid.UUID) -> list[NewNode]:
    rows = (
        await session.execute(
            select(Node.id, Node.path, Node.title, Node.sha256, NodeContent.body_sha256)
            .outerjoin(NodeContent, NodeContent.node_id == Node.id)
            .where(Node.space_id == space_id)
            .where(Node.kind == NodeKind.MD)
            .where(Node.deleted_at.is_(None))
        )
    ).all()
    fids = (
        {
            row.node_id: _stable_id(row.data)
            for row in (
                await session.execute(
                    select(Frontmatter.node_id, Frontmatter.data).where(
                        Frontmatter.node_id.in_([row.id for row in rows])
                    )
                )
            ).all()
        }
        if rows
        else {}
    )
    return [
        NewNode(
            id=str(row.id),
            path=row.path,
            title=row.title,
            sha256=row.sha256 or "",
            body_sha256=row.body_sha256 or "",
            fid=fids.get(row.id, ""),
        )
        for row in rows
    ]


async def _fill_bodies(session: AsyncSession, nodes: list[NewNode]) -> None:
    ids = [uuid.UUID(n.id) for n in nodes if not n.sample]
    if not ids:
        return
    bodies = {
        str(row.node_id): row.body or ""
        for row in (
            await session.execute(
                select(NodeContent.node_id, NodeContent.body).where(NodeContent.node_id.in_(ids))
            )
        ).all()
    }
    for node in nodes:
        body = bodies.get(node.id)
        if body is None:
            continue
        node.body_hash = body_hash(body)
        node.sample = _plain(body)[:SAMPLE_CHARS]


async def _mapping_for(
    session: AsyncSession, detached: DetachedSpace, space_id: uuid.UUID
) -> tuple[dict[str, tuple[str, str]], int]:
    news = await _new_nodes(session, space_id)
    olds = list(detached.nodes or [])
    mapping = map_nodes(olds, news)
    # 前两档没认全、且还有存了正文的旧条目没对上时，才去读新库正文（导入大书时省 IO）。
    leftover = [o for o in olds if o.get("sample") and str(o["id"]) not in mapping]
    if leftover:
        free = [n for n in news if n.id not in {v[0] for v in mapping.values()}]
        if len(free) <= FUZZY_MAX_NEW:
            await _fill_bodies(session, free)
            mapping = map_nodes(olds, news)
    return mapping, len(news)


async def _attach_highlights(
    session: AsyncSession,
    detached: DetachedSpace,
    space: Space,
    mapping: dict[str, tuple[str, str]],
    user_id: uuid.UUID | None,
    result: RebindResult,
) -> None:
    rows = (
        await session.scalars(
            select(Highlight).where(_pending(Highlight, detached.origin_space_id, user_id))
        )
    ).all()
    haystacks: dict[str, str] = {}
    for row in rows:
        target = mapping.get(str(row.origin_node_id)) if row.origin_node_id else None
        if target is None:
            continue
        new_id = target[0]
        if new_id not in haystacks:
            body = await session.scalar(
                select(NodeContent.body).where(NodeContent.node_id == uuid.UUID(new_id))
            )
            haystacks[new_id] = _plain(body)
        hit = resolve_anchor(
            anchor_text=row.anchor_text,
            haystack=haystacks[new_id],
            context_before=row.context_before,
            context_after=row.context_after,
        )
        row.space_id = space.id
        row.node_id = uuid.UUID(new_id)
        row.origin_space_id = None
        row.origin_node_id = None
        if hit.status == HighlightStatus.ACTIVE.value:
            row.status = HighlightStatus.ACTIVE
        else:
            row.status = HighlightStatus.MISMATCH
            result.highlights_mismatch += 1
        result.highlights += 1


async def _attach_book_level(
    session: AsyncSession,
    detached: DetachedSpace,
    space: Space,
    user_id: uuid.UUID | None,
    result: RebindResult,
) -> None:
    for model, attr in ((LearningEntry, "learning"), (FeynmanSession, "feynman")):
        done = await session.execute(
            update(model)
            .where(_pending(model, detached.origin_space_id, user_id))
            .values(space_id=space.id, origin_space_id=None)
            .execution_options(synchronize_session=False)
        )
        setattr(result, attr, getattr(result, attr) + int(getattr(done, "rowcount", 0) or 0))


async def _find_problem(
    session: AsyncSession,
    problem: SolveProblem,
    space: Space,
    mapping: dict[str, tuple[str, str]],
    cache: dict[str, list[Any]],
) -> uuid.UUID | None:
    """The new library's extracted problem that is the same question, if any."""
    if "rows" not in cache:
        cache["rows"] = list(
            (
                await session.execute(
                    select(
                        SolveProblem.id,
                        SolveProblem.node_id,
                        SolveProblem.ordinal,
                        SolveProblem.title,
                        SolveProblem.statement_md,
                    )
                    .where(SolveProblem.space_id == space.id)
                    .where(SolveProblem.source == "extract")
                )
            ).all()
        )
    rows = cache["rows"]
    if not rows:
        return None
    mine = _statement_hash(problem.statement_md)
    target = mapping.get(str(problem.origin_node_id)) if problem.origin_node_id else None
    if target is not None:
        for row in rows:
            if str(row.node_id) == target[0] and row.ordinal == problem.ordinal:
                return row.id
    if mine:
        same = [row for row in rows if _statement_hash(row.statement_md) == mine]
        if len(same) == 1:
            return same[0].id
    text = normalize_anchor(f"{problem.title} {problem.statement_md}")[:400]
    scored = sorted(
        (
            (_ratio(text, normalize_anchor(f"{row.title} {row.statement_md}")[:400]), row.id)
            for row in rows
        ),
        key=lambda pair: pair[0],
        reverse=True,
    )
    best = scored[0]
    runner = scored[1][0] if len(scored) > 1 else 0.0
    if best[0] >= PROBLEM_FUZZY_MIN and best[0] - runner >= FUZZY_MARGIN:
        return best[1]
    return None


async def _attach_solve(
    session: AsyncSession,
    detached: DetachedSpace,
    space: Space,
    mapping: dict[str, tuple[str, str]],
    user_id: uuid.UUID | None,
    result: RebindResult,
) -> None:
    origin = detached.origin_space_id
    pids = set(
        (
            await session.scalars(
                select(SolveAttempt.problem_id).where(_pending(SolveAttempt, origin, user_id))
            )
        ).all()
    ) | set(
        (
            await session.scalars(
                select(SolveErrorItem.problem_id).where(_pending(SolveErrorItem, origin, user_id))
            )
        ).all()
    )
    cache: dict[str, list[Any]] = {}
    for pid in pids:
        problem = await session.get(SolveProblem, pid)
        if problem is None:
            continue
        if problem.space_id is not None:
            target: uuid.UUID | None = problem.id  # 已被搬进某本库（同快照的另一位学生先挂过）
            if problem.space_id != space.id:
                continue
        elif problem.source == "extract":
            target = await _find_problem(session, problem, space, mapping, cache)
            if target is None:
                continue
        else:
            # AI / 作业题：按账号私有，不和别人的题合并，整题搬进新库。
            if user_id is not None and problem.created_by != user_id:
                continue
            ordinal = problem.ordinal
            if problem.source == "ai":
                top = await session.scalar(
                    select(func.max(SolveProblem.ordinal))
                    .where(SolveProblem.space_id == space.id)
                    .where(SolveProblem.source == "ai")
                )
                ordinal = int(top or 0) + 1
            problem.space_id = space.id
            problem.origin_space_id = None
            problem.ordinal = ordinal
            await session.flush()
            target = problem.id
            result.problems_moved += 1
        for model, attr in ((SolveAttempt, "attempts"), (SolveErrorItem, "errors")):
            done = await session.execute(
                update(model)
                .where(_pending(model, origin, user_id))
                .where(model.problem_id == pid)
                .values(problem_id=target, space_id=space.id, origin_space_id=None)
                .execution_options(synchronize_session=False)
            )
            setattr(result, attr, getattr(result, attr) + int(getattr(done, "rowcount", 0) or 0))
        if target != pid and problem.space_id is None:
            still = await _count(session, SolveAttempt, SolveAttempt.problem_id == pid)
            still += await _count(session, SolveErrorItem, SolveErrorItem.problem_id == pid)
            if not still:
                await session.delete(problem)
    await session.flush()


async def _apply(
    session: AsyncSession,
    detached: DetachedSpace,
    space: Space,
    mapping: dict[str, tuple[str, str]],
    user_id: uuid.UUID | None,
) -> RebindResult:
    result = RebindResult(
        detached_id=str(detached.id), name=detached.name, space_id=str(space.id), claimed=True
    )
    for _, stage in mapping.values():
        result.nodes_matched[stage] = result.nodes_matched.get(stage, 0) + 1
    await _attach_book_level(session, detached, space, user_id, result)
    await _attach_highlights(session, detached, space, mapping, user_id, result)
    await _attach_solve(session, detached, space, mapping, user_id, result)
    await session.flush()
    return result


def _eligible(space: Space) -> Any:
    if space.visibility is SpaceVisibility.PRIVATE:
        return (DetachedSpace.visibility == SpaceVisibility.PRIVATE.value) & (
            DetachedSpace.owner_id == space.owner_id
        )
    return DetachedSpace.visibility != SpaceVisibility.PRIVATE.value


async def rebind_for_space(
    session: AsyncSession,
    space: Space,
    *,
    force: bool = False,
) -> list[RebindResult]:
    """Let ``space`` claim matching snapshots and take over their pending rows.

    Cheap when nothing is pending: one query over ``detached_spaces``. An
    unchanged library is not compared twice (``tried`` signature) unless
    ``force``. The caller commits.

    Args:
        session: database session.
        space: the new / opened library.
        force: ignore the ``tried`` memo.

    Returns:
        list[RebindResult]: one entry per snapshot that this library claimed.
    """
    from app.services.notes_service import is_notes_space

    if is_notes_space(space) or (
        space.visibility is SpaceVisibility.PRIVATE and space.owner_id is None
    ):
        return []
    candidates = (
        await session.scalars(
            select(DetachedSpace)
            .where(_eligible(space))
            .where(DetachedSpace.origin_space_id != space.id)
            .where(
                DetachedSpace.matched_space_id.is_(None)
                | (DetachedSpace.matched_space_id == space.id)
            )
            .order_by(DetachedSpace.created_at.desc())
        )
    ).all()
    if not candidates:
        return []
    signature = await _signature(session, space.id)
    results: list[RebindResult] = []
    for detached in candidates:
        key = str(space.id)
        if not force and (detached.tried or {}).get(key) == signature:
            continue
        if not await has_pending(session, detached.origin_space_id, None):
            continue
        mapping, n_new = await _mapping_for(session, detached, space.id)
        claimed = detached.matched_space_id == space.id or _book_claims(
            detached, space, mapping, n_new
        )
        detached.tried = {**(detached.tried or {}), key: signature}
        if not claimed:
            continue
        if detached.matched_space_id is None:
            detached.matched_space_id = space.id
            detached.matched_at = datetime.now(UTC)
        result = await _apply(session, detached, space, mapping, None)
        logger.info("space_rebind", extra={"detail": result.as_dict()})
        results.append(result)
    await session.flush()
    return results


async def safe_rebind_for_space(session: AsyncSession, space_id: uuid.UUID) -> list[dict[str, Any]]:
    """:func:`rebind_for_space` inside a savepoint; a failure never breaks the caller.

    Used by the import pipeline and the library-open route: rebinding is a
    convenience, so an unexpected error is logged and rolled back to the
    savepoint, and the import / page load goes on.

    Args:
        session: database session; the caller commits.
        space_id: the library.

    Returns:
        list[dict[str, Any]]: result dicts, empty on failure.
    """
    try:
        async with session.begin_nested():
            space = await session.get(Space, space_id)
            if space is None:
                return []
            return [r.as_dict() for r in await rebind_for_space(session, space)]
    except Exception:
        logger.exception("space_rebind failed", extra={"detail": {"space_id": str(space_id)}})
        return []


async def assign_detached(
    session: AsyncSession,
    detached: DetachedSpace,
    space: Space,
    *,
    user_id: uuid.UUID,
) -> RebindResult:
    """A student points their own pending rows of ``detached`` at ``space``.

    Only the caller's rows move. Book-level rows always move; highlights and
    solve rows move only where their node / problem is found in ``space``
    (the rest stay pending). The snapshot's automatic claim is left alone.

    Args:
        session: database session; the caller commits.
        detached: the snapshot.
        space: a library the caller may read (checked by the route).
        user_id: the caller.

    Returns:
        RebindResult: counts.
    """
    mapping, _ = await _mapping_for(session, detached, space.id)
    return await _apply(session, detached, space, mapping, user_id)


async def list_detached_for_user(
    session: AsyncSession, *, user_id: uuid.UUID, limit_highlights: int = 30
) -> list[dict[str, Any]]:
    """The caller's pending data grouped by deleted library (「未归属」).

    Args:
        session: database session.
        user_id: the caller.
        limit_highlights: how many unplaced highlights to show per library.

    Returns:
        list[dict[str, Any]]: newest deletion first; libraries with nothing
        pending for this user are omitted.
    """
    origins: set[uuid.UUID] = set()
    for model in (Highlight, *_BOOK_LEVEL, SolveAttempt, SolveErrorItem):
        origins |= {
            o
            for o in (
                await session.scalars(
                    select(model.origin_space_id)
                    .where(model.user_id == user_id)
                    .where(model.space_id.is_(None))
                    .where(model.origin_space_id.is_not(None))
                    .where(model.deleted_at.is_(None))
                    .distinct()
                )
            ).all()
            if o is not None
        }
    if not origins:
        return []
    snapshots = (
        await session.scalars(
            select(DetachedSpace)
            .where(DetachedSpace.origin_space_id.in_(origins))
            .order_by(DetachedSpace.created_at.desc())
        )
    ).all()
    out: list[dict[str, Any]] = []
    for snap in snapshots:
        origin = snap.origin_space_id

        async def count(model: Any, origin: uuid.UUID = origin) -> int:
            return await _count(
                session,
                model,
                _pending(model, origin, user_id) & model.deleted_at.is_(None),
            )

        highlights = (
            await session.scalars(
                select(Highlight)
                .where(_pending(Highlight, origin, user_id))
                .where(Highlight.deleted_at.is_(None))
                .order_by(Highlight.created_at.desc())
                .limit(limit_highlights)
            )
        ).all()
        matched = await session.get(Space, snap.matched_space_id) if snap.matched_space_id else None
        out.append(
            {
                "id": str(snap.id),
                "name": snap.name,
                "deleted_at": snap.created_at.isoformat() if snap.created_at else None,
                "matched_space": (
                    {"id": str(matched.id), "slug": matched.slug, "name": matched.name}
                    if matched is not None
                    else None
                ),
                "counts": {
                    "highlights": await count(Highlight),
                    "learning": await count(LearningEntry),
                    "feynman": await count(FeynmanSession),
                    "attempts": await count(SolveAttempt),
                    "errors": await count(SolveErrorItem),
                },
                "highlights": [
                    {
                        "id": str(h.id),
                        "text": h.highlighted_text,
                        "chapter": h.chapter_path,
                        "annotation": h.annotation,
                        "color": h.color,
                    }
                    for h in highlights
                ],
            }
        )
    return out
