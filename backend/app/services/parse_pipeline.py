"""Parse pipeline: orchestrate markdown/.base parsing into database writes.

This module is the glue between the raw-text parsers
(:mod:`markdown_service`, :mod:`base_file_service`) and the database models.
The import service calls :func:`persist_parse_result` after creating or
updating a ``Node`` row; this function then writes everything else:

* ``Frontmatter`` 鈥?the parsed property bag.
* ``Tag`` / ``NodeTag`` 鈥?inline tags from the body and frontmatter.
* ``Link`` 鈥?wikilinks and embeds, with ``dst_id = NULL`` for dangling ones.
  A link whose target lives in ANOTHER space produces no row at all (H3) and is
  recorded on ``NodeContent.cross_space_links`` instead; see ``_replace_links``
  for why a dangling row there would be actively harmful.
* ``PropertyIndex`` / ``PropertyValue`` 鈥?the flattened filter dimensions.
* ``Node.backlink_count`` 鈥?updated on the target nodes of resolved links.

Why a separate module instead of putting this in ``markdown_service``:

The parsers are pure functions with no database dependency, which makes
them trivially testable.  The pipeline is the *impure* layer that touches
SQLAlchemy.  Keeping them apart means the parser tests never need a
database, and the pipeline tests can mock the parsers if they want to
focus on the write logic.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import LinkKind, NodeKind
from app.models.link import Link
from app.models.node import Frontmatter, Node, NodeContent
from app.models.tag import NodeTag, Tag
from app.services import base_file_service, markdown_service, property_service

__all__ = ["persist_parse_result"]


async def persist_parse_result(
    session: AsyncSession,
    *,
    node: Node,
    raw_text: str,
) -> None:
    """Parse *raw_text* and write all derived artefacts to the database.

    This is the single entry point the import pipeline uses.  It is
    idempotent: calling it again for the same node replaces the previous
    tags, links, frontmatter and property values.

    Args:
        session: database session (caller manages commit/rollback).
        node: the ``Node`` row already created or updated by the importer.
        raw_text: the full file content (markdown or .base).
    """
    if node.kind == NodeKind.BASE:
        await _persist_base(session, node, raw_text)
    elif node.kind == NodeKind.MD:
        await _persist_markdown(session, node, raw_text)
    # Folders and assets have no parseable content.


# ---------------------------------------------------------------------------
# Markdown path
# ---------------------------------------------------------------------------

async def _persist_markdown(
    session: AsyncSession,
    node: Node,
    raw_text: str,
) -> None:
    """Parse and persist a markdown document.

    Args:
        session: database session.
        node: the owning node.
        raw_text: full markdown source.
    """
    result = markdown_service.parse_markdown(raw_text)

    # Frontmatter
    await _upsert_frontmatter(
        session,
        node_id=node.id,
        data=result.frontmatter,
        base_kind=None,
        schema_errors=None,
    )

    # Tags (inline + frontmatter tags)
    fm_tags: list[str] = []
    raw_tags = result.frontmatter.get("tags")
    if isinstance(raw_tags, list):
        fm_tags = [str(t).lower() for t in raw_tags if isinstance(t, str | int | float)]
    elif isinstance(raw_tags, str):
        fm_tags = [raw_tags.lower()]
    all_tags = list(dict.fromkeys(result.tags + fm_tags))  # dedupe preserving order
    await _replace_node_tags(
        session, node.id, all_tags,
        source_inline="inline", source_fm="frontmatter",
        fm_tag_set=set(fm_tags),
    )

    # Links
    await _replace_links(session, node.id, result.links, space_id=node.space_id)

    # Properties
    if result.frontmatter:
        await property_service.upsert_properties(
            session,
            node_id=node.id,
            space_id=node.space_id,
            properties=result.frontmatter,
        )




# ---------------------------------------------------------------------------
# .base path
# ---------------------------------------------------------------------------

async def _persist_base(
    session: AsyncSession,
    node: Node,
    raw_text: str,
) -> None:
    """Parse and persist a .base file.

    Args:
        session: database session.
        node: the owning node.
        raw_text: full .base source.
    """
    result = base_file_service.parse_base_file(raw_text)

    errors_payload: list[dict[str, Any]] | None = None
    if result.errors:
        errors_payload = [{"line": e.line, "message": e.message} for e in result.errors]

    await _upsert_frontmatter(
        session,
        node_id=node.id,
        data=result.data,
        base_kind=result.kind,
        schema_errors=errors_payload,
    )

    # Tags from .base string values
    await _replace_node_tags(
        session, node.id, result.tags,
        source_inline="inline", source_fm="frontmatter",
        fm_tag_set=set(),
    )

    # Properties from .base data (top-level keys except kind/rows/fields)
    props = {k: v for k, v in result.data.items() if k not in {"kind", "rows", "fields"}}
    if props:
        await property_service.upsert_properties(
            session,
            node_id=node.id,
            space_id=node.space_id,
            properties=props,
        )


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

async def _upsert_frontmatter(
    session: AsyncSession,
    *,
    node_id: uuid.UUID,
    data: dict[str, Any],
    base_kind: str | None,
    schema_errors: list[dict[str, Any]] | None,
) -> None:
    """Create or update the Frontmatter row for a node.

    Args:
        session: database session.
        node_id: owning node.
        data: parsed property mapping.
        base_kind: ``card`` / ``dataset`` / None.
        schema_errors: validation problems, or None.
    """
    stmt = select(Frontmatter).where(Frontmatter.node_id == node_id)
    fm = (await session.execute(stmt)).scalar_one_or_none()
    if fm is None:
        fm = Frontmatter(node_id=node_id)
        session.add(fm)
    fm.data = data
    fm.base_kind = base_kind
    fm.schema_errors = schema_errors
    await session.flush()


async def _replace_node_tags(
    session: AsyncSession,
    node_id: uuid.UUID,
    tags: list[str],
    *,
    source_inline: str,
    source_fm: str,
    fm_tag_set: set[str],
) -> None:
    """Replace all tag associations for a node.

    Args:
        session: database session.
        node_id: owning node.
        tags: deduplicated tag names.
        source_inline: source label for inline tags.
        source_fm: source label for frontmatter tags.
        fm_tag_set: set of tags that came from frontmatter (for source labeling).
    """
    # Remove existing associations.
    await session.execute(delete(NodeTag).where(NodeTag.node_id == node_id))

    for tag_name in tags:
        # Ensure the Tag vocabulary row exists.
        await _ensure_tag(session, tag_name)
        source = source_fm if tag_name in fm_tag_set else source_inline
        nt = NodeTag(node_id=node_id, tag_name=tag_name, source=source)
        session.add(nt)

    await session.flush()


async def _ensure_tag(session: AsyncSession, name: str) -> None:
    """Create a Tag row if it does not already exist.

    Also creates any missing parent tags for nested names like ``a/b/c``.

    Args:
        session: database session.
        name: the tag name, lower-cased.
    """
    parts = [p for p in name.split("/") if p]
    for i in range(len(parts)):
        partial = "/".join(parts[: i + 1])
        stmt = select(Tag).where(Tag.name == partial)
        existing = (await session.execute(stmt)).scalar_one_or_none()
        if existing is None:
            parent, depth = Tag.split_parent(partial)
            slug = partial.replace("/", "--")
            tag = Tag(name=partial, slug=slug, parent_name=parent, depth=depth)
            session.add(tag)
    await session.flush()


async def _resolve_link_target(
    session: AsyncSession,
    *,
    target: str,
    space_id: uuid.UUID,
) -> tuple[uuid.UUID, str] | None:
    """Resolve a wikilink target to a node in THIS space, trying three forms.

    Args:
        session: database session.
        target: the link target exactly as written, e.g. ``鏋侀檺`` or
            ``90-鑰冨墠鎬ユ晳/01-棰勫鐭ヨ瘑-鎬ユ晳鍗`.
        space_id: the only space searched. Every branch filters on it, so a
            path-qualified link can never reach into another book (H3).

    Returns:
        tuple | None: ``(node_id, path)`` when unambiguously resolved, else None.

    Obsidian resolves ``[[a/b]]`` by path, not by title. The original code did a
    single ``Node.title == target`` lookup, so every path-qualified link missed:
    179 of 539 links (33%) in the test corpus landed as dangling edges, one whole
    book resolved zero links, and its graph fell apart. The bad-link report then
    told the operator to "create" notes that already existed.

    The three attempts, in order of decreasing specificity:

    1. **Exact title** -- the common ``[[鏍囬]]`` form, unchanged behaviour.
    2. **Path suffix** -- ``path`` ends with the written target. Stored paths
       carry a book-name prefix (``涔﹀悕/90-鑰冨墠鎬ユ晳/x.md``) that the link omits,
       so an exact path match would fail just as badly as the title lookup did.
    3. **Last segment** -- the target's own last segment matches the title, for
       links whose folder prefix does not correspond to the stored layout.

    Ambiguity returns None rather than picking the first row. Two notes named
    ``绱㈠紩`` in different folders make ``[[绱㈠紩]]`` genuinely ambiguous, and
    silently linking to whichever came first would put a wrong edge in the graph
    -- harder to notice than a dangling one, because it looks like it worked.
    """
    exact = (
        await session.execute(
            select(Node.id, Node.path).where(
                Node.space_id == space_id,
                Node.kind != NodeKind.FOLDER,
                Node.title == target,
            )
        )
    ).all()
    if len(exact) == 1:
        return uuid.UUID(str(exact[0][0])), str(exact[0][1])
    if len(exact) > 1:
        return None

    if "/" not in target:
        return None

    # Suffix match on the stored path. The `.md` extension is optional in a
    # wikilink, so accept both `鈥?x` and `鈥?x.md`.
    suffix_rows = (
        await session.execute(
            select(Node.id, Node.path).where(
                Node.space_id == space_id,
                Node.kind != NodeKind.FOLDER,
                or_(
                    Node.path.endswith(target),
                    Node.path.endswith(f"{target}.md"),
                ),
            )
        )
    ).all()
    if len(suffix_rows) == 1:
        return uuid.UUID(str(suffix_rows[0][0])), str(suffix_rows[0][1])
    if len(suffix_rows) > 1:
        return None

    leaf = target.rsplit("/", 1)[-1]
    if leaf.endswith(".md"):
        leaf = leaf[:-3]
    leaf_rows = (
        await session.execute(
            select(Node.id, Node.path).where(
                Node.space_id == space_id,
                Node.kind != NodeKind.FOLDER,
                Node.title == leaf,
            )
        )
    ).all()
    if len(leaf_rows) == 1:
        return uuid.UUID(str(leaf_rows[0][0])), str(leaf_rows[0][1])
    return None


async def _replace_links(
    session: AsyncSession,
    src_id: uuid.UUID,
    links: list[markdown_service.LinkExtract],
    *,
    space_id: uuid.UUID,
) -> None:
    """Replace all outbound links for a node and update backlink counts.

    Dangling links (target found NOWHERE) are stored with ``dst_id = NULL`` so
    the bad-link report can surface them. A target that exists in ANOTHER space
    is treated differently -- see the H3 block below.

    Args:
        session: database session.
        src_id: the source node.
        links: extracted link references.
        space_id: the space to resolve targets within. Targets outside it are
            refused (H3).
    """
    # Decrement old backlink counts before removing edges.
    old_stmt = select(Link.dst_id).where(
        Link.src_id == src_id, Link.dst_id.isnot(None)
    )
    old_dst_ids = (await session.execute(old_stmt)).scalars().all()
    if old_dst_ids:
        await session.execute(
            update(Node)
            .where(Node.id.in_(old_dst_ids))
            .values(backlink_count=func.greatest(Node.backlink_count - 1, 0))
        )

    # Remove existing outbound links.
    await session.execute(delete(Link).where(Link.src_id == src_id))

    new_dst_ids: list[uuid.UUID] = []
    cross_space: list[str] = []
    for le in links:
        kind = LinkKind.EMBED if le.kind == "embed" else LinkKind.WIKILINK
        # Try to resolve the target within the same space.
        dst_id: uuid.UUID | None = None
        dst_path: str | None = None
        resolved = await _resolve_link_target(
            session, target=le.target, space_id=space_id
        )
        if resolved is not None:
            dst_id, dst_path = resolved
        elif await _title_exists_in_other_space(session, title=le.target, space_id=space_id):
            # ---------------------------------------------------------------
            # H3: the target exists, but in another book. Refuse the edge.
            #
            # Before this branch the title fell through to the dangling path and
            # produced a ``links`` row with ``dst_id = NULL``. That row is not
            # inert: ``health_service.get_broken_links`` reports every dangling
            # edge, so the console told the operator "``鍔ㄩ噺`` is missing, go
            # create it" when ``鍔ㄩ噺`` already existed -- in another book.
            # Following that advice duplicates a document into the wrong library,
            # which is exactly the cross-book contamination H3 exists to stop.
            #
            # So no row at all: not a resolved edge (that would put a node from
            # book B into book A's graph and backlink counts), and not a dangling
            # one either (that would poison the bad-link report).
            #
            # The title is still recorded, because the renderer must be able to
            # tell this apart from a title that matches nothing anywhere -- one
            # deserves the struck-through dead-link styling, the other must be
            # plain text. Dropping the title without recording it would make the
            # two indistinguishable.
            # ---------------------------------------------------------------
            cross_space.append(le.target)
            continue

        link = Link(
            id=uuid.uuid4(),
            src_id=src_id,
            dst_id=dst_id,
            kind=kind,
            dst_title=le.target,
            dst_path=dst_path,
            anchor=le.anchor,
            display=le.display,
        )
        session.add(link)
        if dst_id is not None:
            new_dst_ids.append(dst_id)

    # Increment new backlink counts.
    if new_dst_ids:
        await session.execute(
            update(Node)
            .where(Node.id.in_(new_dst_ids))
            .values(backlink_count=Node.backlink_count + 1)
        )

    await _store_cross_space_links(session, src_id, cross_space)
    await session.flush()


async def _title_exists_in_other_space(
    session: AsyncSession, *, title: str, space_id: uuid.UUID
) -> bool:
    """Whether a document with ``title`` exists in a DIFFERENT space.

    The ``LIMIT 1`` keeps this an index probe on ``ix_nodes_space_title`` rather
    than a count: the caller only needs to know whether one exists.

    Args:
        session: database session.
        title: the link target as written.
        space_id: the source node's own space, excluded from the search.

    Returns:
        bool: True when the title resolves somewhere else.
    """
    found = await session.scalar(
        select(Node.id)
        .where(
            Node.title == title, Node.space_id != space_id, Node.kind != NodeKind.FOLDER
        )
        .limit(1)
    )
    return found is not None


async def _store_cross_space_links(
    session: AsyncSession, src_id: uuid.UUID, titles: list[str]
) -> None:
    """Persist the refused titles on the node's content row.

    Order-preserving de-duplication: one body can reference the same foreign
    title several times, and the renderer only needs it once. Written
    unconditionally rather than only when non-empty, so a re-import that removes
    a cross-space link also CLEARS the stale entry -- the parse is idempotent, and
    a "write only when there is something" rule would leave the old list behind.

    Args:
        session: database session.
        src_id: the node whose body produced the list.
        titles: refused titles, in first-seen order.
    """
    unique = list(dict.fromkeys(titles))
    await session.execute(
        update(NodeContent)
        .where(NodeContent.node_id == src_id)
        .values(cross_space_links=unique)
    )
