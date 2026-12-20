"""Finding the right micro: search, facets, ranking, paths.

为什么在内存里排序而不是写一条大 SQL：已发布的微项目是几十到几百条、每条只取
轻量列（不取 ``content`` / 情境正文），一次查询几十 KB；而排序依据（掌握度、做过没、
同源进阶）分散在三张表里，用 SQL 表达既难读也难改。规模到几千条时再谈索引。
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import PblMicroStatus, PblSessionStatus
from app.models.pbl import (
    ContentSource,
    PblEvent,
    PblMastery,
    PblMicro,
    PblMicroKnowledge,
    PblPath,
    PblSession,
)
from app.services.pbl.schema import DIFFICULTIES, DIMENSIONS, LANGS

__all__ = [
    "Card",
    "facets",
    "load_cards",
    "path_view",
    "published_paths",
    "record_browse",
    "related",
    "search",
    "source_view",
    "suggest_path",
]

_DIFFICULTY_RANK: Final[dict[str, int]] = {k: i for i, k in enumerate(DIFFICULTIES)}
_BROWSE_GAP: Final[timedelta] = timedelta(minutes=30)


@dataclass(slots=True)
class Card:
    """One library card: light columns plus this learner's relation to it."""

    id: uuid.UUID
    code: str
    title: str
    hook: str
    question: str
    subject: str
    dimension: str
    difficulty: str
    lang: str
    minutes: int
    tags: list[str]
    source_ref: str
    source_title: str
    published_at: datetime | None
    knowledge: list[str] = field(default_factory=list)
    progress: str = "new"
    act: int = 0
    mastery: str | None = None
    states: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """Wire shape of a card."""
        return {
            "code": self.code,
            "title": self.title,
            "hook": self.hook,
            "question": self.question,
            "subject": self.subject,
            "dimension": self.dimension,
            "dimension_label": DIMENSIONS.get(self.dimension, self.dimension),
            "difficulty": self.difficulty,
            "difficulty_label": DIFFICULTIES.get(self.difficulty, self.difficulty),
            "lang": self.lang,
            "minutes": self.minutes,
            "tags": self.tags,
            "knowledge": self.knowledge,
            "source": f"{self.source_title} {self.source_ref}".strip(),
            "progress": self.progress,
            "act": self.act,
            "mastery": self.mastery,
        }


async def load_cards(session: AsyncSession, user_id: uuid.UUID) -> list[Card]:
    """All published micros with this learner's progress merged in."""
    rows = (
        await session.execute(
            select(
                PblMicro.id,
                PblMicro.code,
                PblMicro.title,
                PblMicro.hook,
                PblMicro.question,
                PblMicro.subject,
                PblMicro.dimension,
                PblMicro.difficulty,
                PblMicro.lang,
                PblMicro.minutes,
                PblMicro.tags,
                PblMicro.source_ref,
                func.coalesce(ContentSource.title, ""),
                PblMicro.published_at,
            )
            .outerjoin(ContentSource, ContentSource.id == PblMicro.source_id)
            .where(PblMicro.status == PblMicroStatus.PUBLISHED)
            .order_by(PblMicro.published_at.desc().nulls_last(), PblMicro.code)
        )
    ).all()
    cards = {row[0]: Card(*[*row[:10], list(row[10] or []), *row[11:]]) for row in rows}
    if not cards:
        return []
    for micro_id, name in (
        await session.execute(
            select(PblMicroKnowledge.micro_id, PblMicroKnowledge.name)
            .where(PblMicroKnowledge.micro_id.in_(cards))
            .order_by(PblMicroKnowledge.ordinal)
        )
    ).all():
        cards[micro_id].knowledge.append(name)
    runs = (
        await session.execute(
            select(PblSession.micro_id, PblSession.status, PblSession.act)
            .where(PblSession.user_id == user_id, PblSession.deleted_at.is_(None))
            .where(PblSession.status != PblSessionStatus.ABANDONED)
        )
    ).all()
    for micro_id, status, act in runs:
        card = cards.get(micro_id)
        if card is None:
            continue
        if status == PblSessionStatus.ACTIVE:
            card.progress, card.act = "active", act
        elif card.progress != "active":
            card.progress, card.act = "done", 4
    states = dict(
        (
            await session.execute(
                select(PblMastery.knowledge, PblMastery.state).where(
                    PblMastery.user_id == user_id, PblMastery.deleted_at.is_(None)
                )
            )
        )
        .tuples()
        .all()
    )
    order = {"red": 0, "yellow": 1, "green": 2}
    for card in cards.values():
        card.states = {k: states[k] for k in card.knowledge if k in states}
        own = list(card.states.values())
        card.mastery = min(own, key=lambda s: order.get(s, 0)) if own else None
    return list(cards.values())


def _matches(card: Card, words: list[str]) -> int:
    """Relevance of one card; 0 means some word matched nothing."""
    total = 0
    fields = (
        (" ".join(card.knowledge).lower(), 8),
        (card.title.lower(), 5),
        (" ".join(card.tags).lower(), 4),
        (card.subject.lower(), 3),
        (f"{card.question} {card.hook}".lower(), 2),
        (f"{card.source_title} {card.source_ref}".lower(), 1),
    )
    for word in words:
        best = max((weight for text, weight in fields if word in text), default=0)
        if best == 0:
            return 0
        total += best
    return total


def _affinity(card: Card, subjects: Counter[str]) -> float:
    """Default ranking: continue > weak points > familiar ground > easy start.

    没做过任何微项目的人看到的是入门难度在前；做过的人，先看见没收尾的，再看见
    掌握度还是红黄的知识点。做完且已经转绿的沉底，但不隐藏。
    """
    score = 0.0
    if card.progress == "active":
        score += 100
    if card.mastery == "red":
        score += 24
    elif card.mastery == "yellow":
        score += 16
    if card.progress == "done":
        score -= 10 if card.mastery in ("red", "yellow") else 60
    score += min(subjects[card.subject], 4) * 3
    rank = _DIFFICULTY_RANK.get(card.difficulty, 1)
    target = min(sum(subjects.values()) // 3, 2)
    return score - abs(rank - target) * 5


def search(
    cards: list[Card],
    *,
    q: str = "",
    subject: str | None = None,
    dimension: str | None = None,
    difficulty: str | None = None,
    knowledge: str | None = None,
    lang: str | None = None,
    progress: str | None = None,
    max_minutes: int | None = None,
    sort: str = "recommend",
) -> list[Card]:
    """Filter and order cards."""
    words = [w for w in q.lower().split() if w][:6]
    hits: list[tuple[float, Card]] = []
    subjects = Counter(c.subject for c in cards if c.progress != "new")
    for card in cards:
        if subject and card.subject != subject:
            continue
        if dimension and card.dimension != dimension:
            continue
        if difficulty and card.difficulty != difficulty:
            continue
        if knowledge and knowledge not in card.knowledge:
            continue
        if lang and card.lang != lang:
            continue
        if progress and card.progress != progress:
            continue
        if max_minutes and card.minutes > max_minutes:
            continue
        relevance = _matches(card, words) if words else 0
        if words and relevance == 0:
            continue
        hits.append((relevance * 10 + _affinity(card, subjects), card))
    if sort == "short":
        hits.sort(key=lambda h: (h[1].minutes, -h[0]))
    elif sort == "easy":
        hits.sort(key=lambda h: (_DIFFICULTY_RANK.get(h[1].difficulty, 1), -h[0]))
    elif sort != "new":  # cards arrive newest-first already
        hits.sort(key=lambda h: -h[0])
    return [card for _score, card in hits]


def facets(cards: list[Card]) -> dict[str, Any]:
    """Counts for the filter rail, computed over the whole library."""
    knowledge: Counter[str] = Counter(k for c in cards for k in c.knowledge)
    states = {k: v for c in cards for k, v in c.states.items()}

    def rows(values: Counter[str], labels: dict[str, str] | None = None) -> list[dict[str, Any]]:
        keys = [k for k in labels if values[k]] if labels else [k for k, _ in values.most_common()]
        return [{"value": k, "label": labels[k] if labels else k, "count": values[k]} for k in keys]

    return {
        "total": len(cards),
        "subjects": rows(Counter(c.subject for c in cards)),
        "dimensions": rows(Counter(c.dimension for c in cards), DIMENSIONS),
        "difficulties": rows(Counter(c.difficulty for c in cards), DIFFICULTIES),
        "langs": rows(Counter(c.lang for c in cards), LANGS),
        "knowledge": [{**row, "mastery": states.get(str(row["value"]))} for row in rows(knowledge)],
    }


def related(cards: list[Card], micro_id: uuid.UUID, *, limit: int = 3) -> list[dict[str, Any]]:
    """What to do next: same knowledge first, then same source, then same subject."""
    me = next((c for c in cards if c.id == micro_id), None)
    if me is None:
        return []
    mine = set(me.knowledge)
    scored: list[tuple[float, str, Card]] = []
    for card in cards:
        if card.id == me.id or card.progress == "done":
            continue
        harder = _DIFFICULTY_RANK.get(card.difficulty, 1) - _DIFFICULTY_RANK.get(me.difficulty, 1)
        if mine & set(card.knowledge):
            shared = next(k for k in me.knowledge if k in card.knowledge)
            scored.append((30 + harder, f"同样用到「{shared}」，换个场景再用一次", card))
        elif card.source_title and (card.source_title, card.source_ref) == (
            me.source_title,
            me.source_ref,
        ):
            scored.append((20 + harder, "来自同一个真实问题的另一个卡点", card))
        elif card.subject == me.subject:
            scored.append((10 - abs(harder), f"继续在{card.subject}里往前走", card))
    scored.sort(key=lambda s: -s[0])
    return [{**card.as_dict(), "reason": reason} for _score, reason, card in scored[:limit]]


async def published_paths(session: AsyncSession) -> list[PblPath]:
    """All published paths in display order."""
    return list(
        (
            await session.execute(
                select(PblPath)
                .where(PblPath.published.is_(True))
                .order_by(PblPath.ordinal, PblPath.created_at)
            )
        )
        .scalars()
        .all()
    )


def path_view(path: PblPath, cards: list[Card]) -> dict[str, Any]:
    """A path with its visible items; taken-down micros drop out silently."""
    by_code = {c.code: c for c in cards}
    items = [by_code[code] for code in path.items if code in by_code]
    done = sum(1 for c in items if c.progress == "done")
    return {
        "code": path.code,
        "title": path.title,
        "intro": path.intro,
        "items": [c.as_dict() for c in items],
        "done": done,
        "total": len(items),
        "minutes": sum(c.minutes for c in items),
        "knowledge": list(dict.fromkeys(k for c in items for k in c.knowledge)),
        "completed": bool(items) and done == len(items),
    }


def suggest_path(
    paths: list[PblPath], cards: list[Card], *, min_done: int = 3
) -> dict[str, Any] | None:
    """Offer a path once three related micros are done (规划 §8.3)."""
    if sum(1 for c in cards if c.progress == "done") < min_done:
        return None
    views = [path_view(p, cards) for p in paths]
    open_views = [v for v in views if v["total"] and not v["completed"] and v["done"]]
    if not open_views:
        return None
    best = max(open_views, key=lambda v: (v["done"], v["done"] / v["total"]))
    return {k: best[k] for k in ("code", "title", "done", "total")}


def source_view(source: ContentSource | None, ref: str) -> dict[str, Any] | None:
    """Footer attribution. Licence and link are always visible to the reader."""
    if source is None:
        return None
    return {
        "title": source.title,
        "ref": ref,
        "url": source.url,
        "license": source.license_spdx,
        "tier": source.license_tier,
        "attribution": source.attribution,
    }


async def record_browse(session: AsyncSession, user_id: uuid.UUID, *, q: str) -> None:
    """Funnel entry: at most one browse event per half hour per learner."""
    recent = await session.scalar(
        select(PblEvent.id)
        .where(
            PblEvent.user_id == user_id,
            PblEvent.kind == "browse",
            PblEvent.created_at >= datetime.now(UTC) - _BROWSE_GAP,
        )
        .limit(1)
    )
    if recent is None:
        session.add(PblEvent(user_id=user_id, kind="browse", payload={"q": q[:60]}))
