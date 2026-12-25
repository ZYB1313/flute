"""Reader-owned notes: a private, editable library per account (v3.6.0).

笔记不是新的内容模型，而是读者自己的一本私有书（``Space``，visibility=private、
owner 为本人），每篇笔记就是一个 Markdown ``Node``。这样图谱、反链、标签、全文检索、
画线、书内问答、命题与费曼对笔记天然可用，权限也只有 ``services/scope.py`` 一处。

与导入的书不同的地方只有三点，都在本模块：标题在本人笔记内唯一（``[[标题]]`` 才不会
歧义）；改名时一并改写其他笔记里指向它的链接；新建笔记后，早先写下的未建链接会接上。
"""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy import func, literal, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, Conflict, Forbidden, NotFound
from app.models.enums import NodeKind, PublishStatus, SpaceVisibility, VisibleScope
from app.models.link import Link
from app.models.node import Node, NodeContent, NodeVersion
from app.models.space import Space
from app.services.content import search_nodes
from app.services.parse_pipeline import persist_parse_result
from app.services.rag_retrieval import MIN_PASSAGE_SCORE
from app.services.scope import ContentScope, apply_node_scope, node_visible_to_user
from app.services.version_service import save_version

__all__ = [
    "MAX_BODY_CHARS",
    "NOTES_SPACE_NAME",
    "TRASH_PREFIX",
    "create_note",
    "delete_note",
    "find_link_targets",
    "forbid_notes_export",
    "is_notes_space",
    "link_clue",
    "list_notes",
    "load_folder",
    "load_note",
    "note_detail",
    "note_path",
    "notes_space",
    "replace_body",
    "restore_note",
    "update_note",
]

NOTES_SPACE_NAME: Final[str] = "我的笔记"
MAX_BODY_CHARS: Final[int] = 200_000
_MAX_NOTES: Final[int] = 3000
_MAX_TITLE: Final[int] = 120
#: 自动保存很频繁，历史版本份数有限：间隔够久才归档一次，否则几次击键就冲光了。
_VERSION_EVERY: Final[timedelta] = timedelta(minutes=10)
TRASH_PREFIX: Final[str] = ".trash/"
#: 一篇笔记留几个历史版本；书里的文档仍按 ``version_service.MAX_VERSIONS``。
_KEEP_VERSIONS: Final[int] = 10

#: 「我想关联讲极限的那篇笔记」里的口头语，留下真正的线索「极限」。
_LINK_WORDS: Final[re.Pattern[str]] = re.compile(
    r"我想要?|我要|请|帮我|把(?:它|这篇)?|(?:关联|链接|连接|链|连)(?:到|上|起来)?|"
    r"(?:那|这|哪|某)一?(?:篇|个|条)|笔记|文章|文档|关于|有关|讲|里面?|内容|的|一下|和|跟|与|吧|呢|吗"
)
_PUNCT: Final[re.Pattern[str]] = re.compile(r"[\s，。！？、；：,.!?;:「」『』《》“”\"'()（）\[\]]+")


def _slug(user_id: uuid.UUID) -> str:
    return f"notes-{user_id.hex}"


def forbid_notes_export(user_id: uuid.UUID, slug: str | None) -> None:
    """Reject any file export of the caller's notes library (站长 2026-12-24 定).

    Raises:
        Forbidden: ``slug`` is the caller's own notes library.
    """
    if slug == _slug(user_id):
        raise Forbidden("笔记只能在 Flute 里使用，不支持导出")


def is_notes_space(space: Space) -> bool:
    """Whether a library is somebody's personal notes."""
    return space.owner_id is not None and space.slug == _slug(space.owner_id)


async def notes_space(
    session: AsyncSession, *, user_id: uuid.UUID, create: bool = False
) -> Space | None:
    """The caller's notes library, created on first write.

    Args:
        session: database session; the caller commits.
        user_id: the owner.
        create: create it when missing.

    Returns:
        Space | None: the library, or None when missing and ``create`` is False.
    """
    stmt = select(Space).where(Space.slug == _slug(user_id), Space.owner_id == user_id)
    space: Space | None = await session.scalar(stmt)
    if space is not None or not create:
        return space
    space = Space(
        name=NOTES_SPACE_NAME,
        slug=_slug(user_id),
        description="自己写的笔记，只有自己能看到",
        visibility=SpaceVisibility.PRIVATE,
        owner_id=user_id,
    )
    try:
        async with session.begin_nested():
            session.add(space)
    except IntegrityError:
        # 两个标签页同时写第一篇：用先建好的那个。
        space = await session.scalar(stmt)
    return space


async def load_note(session: AsyncSession, *, user_id: uuid.UUID, note_id: uuid.UUID) -> Node:
    """One of the caller's live notes; anything else is reported as missing."""
    note = await session.scalar(
        select(Node)
        .join(Space, Space.id == Node.space_id)
        .where(
            Node.id == note_id,
            Node.kind == NodeKind.MD,
            Node.deleted_at.is_(None),
            Space.slug == _slug(user_id),
            Space.owner_id == user_id,
        )
    )
    if note is None:
        raise NotFound("笔记不存在或已删除")
    return note


async def load_folder(
    session: AsyncSession, *, user_id: uuid.UUID, folder_id: uuid.UUID | None
) -> Node | None:
    """One of the caller's folders; None stands for the top level."""
    if folder_id is None:
        return None
    folder: Node | None = await session.scalar(
        select(Node)
        .join(Space, Space.id == Node.space_id)
        .where(
            Node.id == folder_id,
            Node.kind == NodeKind.FOLDER,
            Space.slug == _slug(user_id),
            Space.owner_id == user_id,
        )
        .execution_options(populate_existing=True)
    )
    if folder is None:
        raise NotFound("文件夹不存在或已删除")
    return folder


def note_path(folder: Node | None, title: str) -> str:
    """Where a note lives: ``文件夹/子文件夹/标题.md``."""
    return f"{folder.path}/{title}.md" if folder else f"{title}.md"


async def _path_beside(session: AsyncSession, note: Node, title: str) -> str:
    folder = await session.get(Node, note.parent_id) if note.parent_id else None
    return note_path(folder, title)


async def _body(session: AsyncSession, note_id: uuid.UUID) -> NodeContent:
    content = await session.get(NodeContent, note_id)
    if content is None:
        raise NotFound("笔记不存在或已删除")
    return content


def clean_title(raw: str) -> str:
    """Normalise a title so it can be written inside ``[[…]]`` and used as a path."""
    title = " ".join(re.sub(r"[\[\]|#/\\\r\n\t]+", " ", raw).split())[:_MAX_TITLE].strip(" .")
    return title or "未命名笔记"


async def _unique_title(
    session: AsyncSession, *, space_id: uuid.UUID, title: str, exclude: uuid.UUID | None = None
) -> str:
    stmt = select(func.lower(Node.title)).where(
        Node.space_id == space_id, Node.deleted_at.is_(None), Node.kind == NodeKind.MD
    )
    if exclude is not None:
        stmt = stmt.where(Node.id != exclude)
    taken = set((await session.scalars(stmt)).all())
    if title.lower() not in taken:
        return title
    n = 2
    while f"{title} {n}".lower() in taken:
        n += 1
    return f"{title} {n}"


def _check_body(body: str) -> str:
    text = body.replace("\r\n", "\n").replace("\x00", "")
    if len(text) > MAX_BODY_CHARS:
        raise BadRequest(f"一篇笔记最多 {MAX_BODY_CHARS // 10000} 万字，请拆成几篇")
    return text


def _digest(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


async def _store(session: AsyncSession, note: Node, content: NodeContent, body: str) -> None:
    content.body = body
    content.body_sha256 = note.sha256 = _digest(body)
    content.word_count = len(re.sub(r"\s+", "", body))
    note.size = len(body.encode("utf-8"))
    await session.flush()
    await persist_parse_result(session, node=note, raw_text=body)


async def _relink(session: AsyncSession, *, space_id: uuid.UUID, title: str) -> None:
    """Re-resolve every note that mentions ``[[title`` after that title changed hands.

    按正文找而不按 links 表找：标题恰好在别的书里存在时，导入管道不会留下悬空边。
    """
    rows = (
        await session.execute(
            select(Node, NodeContent.body)
            .join(NodeContent, NodeContent.node_id == Node.id)
            .where(
                Node.space_id == space_id,
                Node.deleted_at.is_(None),
                NodeContent.body.contains(f"[[{title}", autoescape=True),
            )
        )
    ).all()
    for source, body in rows:
        await persist_parse_result(session, node=source, raw_text=body)


async def create_note(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    title: str,
    body: str,
    folder_id: uuid.UUID | None = None,
) -> Node:
    """Create one note; a taken title gets a number appended.

    Args:
        session: database session; the caller commits.
        user_id: the owner.
        title: requested title.
        body: markdown source.
        folder_id: the folder to put it in; None for the top level.

    Returns:
        Node: the new note.
    """
    text = _check_body(body)
    space = await notes_space(session, user_id=user_id, create=True)
    assert space is not None
    folder = await load_folder(session, user_id=user_id, folder_id=folder_id)
    held = await session.scalar(
        select(func.count())
        .select_from(Node)
        .where(Node.space_id == space.id, Node.kind == NodeKind.MD)
    )
    if int(held or 0) >= _MAX_NOTES:
        raise BadRequest("笔记数量已达上限，可以先清空回收站")
    name = await _unique_title(session, space_id=space.id, title=clean_title(title))
    note = Node(
        id=uuid.uuid4(),
        space_id=space.id,
        parent_id=folder_id,
        path=note_path(folder, name),
        title=name,
        kind=NodeKind.MD,
        published_status=PublishStatus.PUBLISHED,
        visible_scope=VisibleScope.ALL,
        created_by=user_id,
        updated_by=user_id,
    )
    session.add(note)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise Conflict("刚刚有一篇同名笔记保存，请再试一次") from exc
    content = NodeContent(node_id=note.id, body="", body_sha256="")
    session.add(content)
    await _store(session, note, content, text)
    await _relink(session, space_id=space.id, title=name)
    return note


async def replace_body(
    session: AsyncSession,
    note: Node,
    content: NodeContent,
    text: str,
    *,
    user_id: uuid.UUID,
    keep_current: bool = False,
) -> None:
    """Write a new body, archiving the current one when it is due.

    Args:
        session: database session; the caller commits.
        note: the note.
        content: its content row, already locked by the caller.
        text: the new body.
        user_id: the owner.
        keep_current: archive the current body even if one was archived recently.
    """
    last = await session.scalar(
        select(func.max(NodeVersion.created_at)).where(NodeVersion.node_id == note.id)
    )
    due = keep_current or last is None or datetime.now(UTC) - last > _VERSION_EVERY
    if content.body and due:
        await save_version(
            session,
            node_id=note.id,
            body=content.body,
            sha256=content.body_sha256,
            created_by=user_id,
            keep=_KEEP_VERSIONS,
        )
    await _store(session, note, content, text)
    from app.services.highlight_service import relocate_node_highlights

    await relocate_node_highlights(session, node_id=note.id)


async def update_note(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    note_id: uuid.UUID,
    title: str,
    body: str,
    base_sha256: str,
) -> Node:
    """Save an edit made on top of ``base_sha256``.

    Raises:
        Conflict: another tab or device saved in between; nothing is overwritten.
    """
    text = _check_body(body)
    note = await load_note(session, user_id=user_id, note_id=note_id)
    content = await session.scalar(
        select(NodeContent)
        .where(NodeContent.node_id == note.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if content is None:
        raise NotFound("笔记不存在或已删除")
    if content.body_sha256 != base_sha256:
        raise Conflict("这篇笔记在别处改过了，请先处理两边的差异")
    if text != content.body:
        await replace_body(session, note, content, text, user_id=user_id)
    wanted = clean_title(title)
    if wanted != note.title:
        await _rename(session, note, wanted)
    note.updated_by = user_id
    note.updated_at = datetime.now(UTC)
    await session.flush()
    return note


async def _rename(session: AsyncSession, note: Node, wanted: str) -> None:
    """Rename a note and rewrite ``[[old]]`` in the notes that link to it."""
    old = note.title
    note.title = await _unique_title(
        session, space_id=note.space_id, title=wanted, exclude=note.id
    )
    note.path = await _path_beside(session, note, note.title)
    await session.flush()
    sources = (
        await session.execute(
            select(Node, NodeContent)
            .join(NodeContent, NodeContent.node_id == Node.id)
            .where(
                Node.id.in_(select(Link.src_id).where(Link.dst_id == note.id)),
                Node.deleted_at.is_(None),
            )
        )
    ).all()
    pattern = re.compile(rf"(!?\[\[){re.escape(old)}(?=\]\]|\||#)")
    for source, content in sources:
        renamed = pattern.sub(lambda m: m.group(1) + note.title, content.body)
        if renamed != content.body:
            await _store(session, source, content, renamed)
    await _relink(session, space_id=note.space_id, title=note.title)


async def delete_note(session: AsyncSession, *, user_id: uuid.UUID, note_id: uuid.UUID) -> None:
    """Move a note to the trash; :func:`restore_note` brings it back.

    标题与路径一并让出来，之后可以新建同名笔记，链接也不会指向已删除的那篇。
    """
    note = await load_note(session, user_id=user_id, note_id=note_id)
    title = note.title
    note.deleted_at = datetime.now(UTC)
    note.path = f"{TRASH_PREFIX}{note.id.hex}/{note.path}"
    note.title = f"{title}（已删除 {note.id.hex[:6]}）"
    await session.flush()
    await _relink(session, space_id=note.space_id, title=title)


async def restore_note(session: AsyncSession, *, user_id: uuid.UUID, note_id: uuid.UUID) -> Node:
    """Bring a deleted note back under its old title (numbered if taken since)."""
    note = await session.scalar(
        select(Node)
        .join(Space, Space.id == Node.space_id)
        .where(
            Node.id == note_id,
            Node.deleted_at.is_not(None),
            Node.path.startswith(TRASH_PREFIX),
            Space.slug == _slug(user_id),
            Space.owner_id == user_id,
        )
    )
    if note is None:
        raise NotFound("笔记不存在或无法恢复")
    old = note.path.rsplit("/", 1)[-1].removesuffix(".md")
    note.deleted_at = None
    note.title = await _unique_title(session, space_id=note.space_id, title=old, exclude=note.id)
    note.path = await _path_beside(session, note, note.title)
    await session.flush()
    await _relink(session, space_id=note.space_id, title=note.title)
    return note


async def list_notes(session: AsyncSession, *, user_id: uuid.UUID) -> dict[str, Any]:
    """Every live note of the caller, most recently edited first."""
    space = await notes_space(session, user_id=user_id)
    if space is None:
        return {"slug": None, "notes": []}
    rows = (
        await session.execute(
            select(Node, NodeContent.word_count, func.left(NodeContent.body, 160))
            .join(NodeContent, NodeContent.node_id == Node.id)
            .where(
                Node.space_id == space.id,
                Node.kind == NodeKind.MD,
                Node.deleted_at.is_(None),
            )
            .order_by(Node.updated_at.desc(), Node.title)
            .execution_options(populate_existing=True)
        )
    ).all()
    return {
        "slug": space.slug,
        "notes": [
            {
                "id": str(note.id),
                "title": note.title,
                "folder_id": str(note.parent_id) if note.parent_id else None,
                "excerpt": excerpt,
                "word_count": words,
                "backlink_count": note.backlink_count,
                "updated_at": note.updated_at.isoformat() if note.updated_at else None,
            }
            for note, words, excerpt in rows
        ],
    }


async def note_detail(session: AsyncSession, note: Node) -> dict[str, Any]:
    """The editor's view of one note: source, digest, and links both ways."""
    # 解析管道用 SQL 直接改过反链数，会让 ORM 对象上的 updated_at 等失效，先取回来。
    await session.refresh(note)
    content = await _body(session, note.id)
    slug = await session.scalar(select(Space.slug).where(Space.id == note.space_id))
    outgoing = (
        await session.execute(
            select(Link.dst_id, Link.dst_title).where(Link.src_id == note.id)
        )
    ).all()
    incoming = (
        await session.execute(
            select(Node.id, Node.title)
            .where(
                Node.id.in_(select(Link.src_id).where(Link.dst_id == note.id)),
                Node.deleted_at.is_(None),
                Node.id != note.id,
            )
            .order_by(Node.title)
        )
    ).all()
    links = {str(title): str(dst) if dst else None for dst, title in outgoing if title}
    return {
        "id": str(note.id),
        "slug": slug,
        "title": note.title,
        "folder_id": str(note.parent_id) if note.parent_id else None,
        "body": content.body,
        "body_sha256": content.body_sha256,
        "updated_at": note.updated_at.isoformat() if note.updated_at else None,
        "links": [{"title": title, "node_id": dst} for title, dst in links.items()],
        "backlinks": [{"node_id": str(i), "title": t} for i, t in incoming],
    }


def _grams(text: str) -> set[str]:
    clean = _PUNCT.sub("", text).lower()
    return {clean[i : i + 2] for i in range(len(clean) - 1)} or ({clean} if clean else set())


def link_clue(said: str) -> str:
    """What is left of 「我想关联讲极限的那篇笔记」 once the filler is gone: 「极限」."""
    clue = _PUNCT.sub(" ", _LINK_WORDS.sub(" ", said)).strip()
    return " ".join(clue.split()) or said.strip()


def _title_match(title: str, clue: str) -> float:
    a, b = title.lower(), clue.lower().replace(" ", "")
    if not b:
        return 0.0
    if a == b:
        return 3.0
    if b in a or (len(a) >= 2 and a in b):
        return 2.0 + min(len(a), len(b)) / max(len(a), len(b))
    ga, gb = _grams(a), _grams(b)
    return len(ga & gb) / max(1, len(gb))


async def find_link_targets(
    session: AsyncSession,
    scope: ContentScope,
    *,
    note: Node,
    said: str = "",
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Notes worth linking from ``note``: what the user asked for, or what fits.

    给了一句话就按它找；没给就看正文——已经提到但没链接的标题排最前，其次是内容相近的。
    范围是本人看得到的全部内容。自己的笔记用 ``[[标题]]``，会进图谱；其他书里的文档用
    站内链接，点得开但不进图谱（H3：不同的书之间不连边）。

    Args:
        session: database session.
        scope: the caller's read scope; candidates never leave it.
        note: the note being edited.
        said: what the user typed or dictated, e.g. 「关联讲极限的那篇」.
        limit: maximum candidates.

    Returns:
        list[dict[str, Any]]: best first, each with ready-to-insert ``markup``.
    """
    body = (await _body(session, note.id)).body
    linked = {
        uuid.UUID(str(x))
        for x in (
            await session.scalars(
                select(Link.dst_id).where(Link.src_id == note.id, Link.dst_id.is_not(None))
            )
        ).all()
    }
    scored: dict[uuid.UUID, tuple[float, str]] = {}
    docs = Node.kind.in_((NodeKind.MD, NodeKind.BASE))

    if said.strip():
        clue = link_clue(said)
        rows = (
            await session.execute(
                apply_node_scope(select(Node.id, Node.title).where(docs), scope).limit(8000)
            )
        ).all()
        for node_id, title in rows:
            score = max(_title_match(title, clue), _title_match(title, said))
            if score >= 0.5:
                scored[uuid.UUID(str(node_id))] = (10 + score, "标题相符")
        query = clue
    else:
        plain = re.sub(r"\[\[[^\]]*\]\]|\]\([^)]*\)", " ", body)
        rows = (
            await session.execute(
                apply_node_scope(
                    select(Node.id, Node.title).where(
                        docs,
                        func.length(Node.title) >= 2,
                        func.strpos(literal(plain[:20000]), Node.title) > 0,
                    ),
                    scope,
                ).limit(40)
            )
        ).all()
        for node_id, title in rows:
            scored[uuid.UUID(str(node_id))] = (10 + min(len(title), 20) / 20, "正文里提到了")
        query = f"{note.title} {plain[:120]}"

    query = _PUNCT.sub(" ", query).strip()
    if len(query) >= 2:
        found = await search_nodes(session, scope, query, size=12, match_any=True)
        for hit in found.items:
            if hit.score >= MIN_PASSAGE_SCORE:
                scored.setdefault(uuid.UUID(hit.id), (hit.score, "内容相近"))

    for known in (note.id, *linked):
        scored.pop(known, None)
    if not scored:
        return []
    rows = (
        await session.execute(
            apply_node_scope(
                select(Node, Space.slug, Space.name).join(Space, Space.id == Node.space_id), scope
            ).where(Node.id.in_(scored), docs)
        )
    ).all()
    out = []
    for node, slug, space_name in rows:
        if not node_visible_to_user(node, scope):
            continue
        own = node.space_id == note.space_id
        score, reason = scored[node.id]
        label = re.sub(r"[\[\]]", "", node.title)
        url = f"/s/{slug}/n/{node.id}"
        if not own and url in body:
            continue
        out.append(
            (
                score + (0.4 if own else 0),
                {
                    "node_id": str(node.id),
                    "title": node.title,
                    "slug": slug,
                    "space_name": space_name,
                    "own": own,
                    "reason": reason,
                    "markup": f"[[{node.title}]]" if own else f"[{label}]({url})",
                },
            )
        )
    out.sort(key=lambda pair: (-pair[0], pair[1]["title"]))
    return [item for _score, item in out[:limit]]
