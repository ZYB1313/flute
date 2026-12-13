"""Content request/response schemas (B / D).

Two shapes dominate:

* ``NodeOut`` -- the tree/listing projection. Carries everything a file tree
  or a result row needs but NEVER the body, so listing a 5 000-node vault is a
  small payload (G3). ``NodeDetail`` adds the body for the single-document
  read.
* ``SearchResult`` / ``TagOut`` -- the retrieval projections, shaped for the
  highlight rendering and the tag cloud respectively.

Dates are serialised as ISO-8601 strings (``iso()``), not ``datetime``
objects, so the frontend never has to guess a wire format; ids are strings
because UUIDs cross the JSON boundary as text.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "BacklinkOut",
    "GraphEdge",
    "GraphNode",
    "GraphOut",
    "NodeDetail",
    "NodeOut",
    "SearchHit",
    "SearchOut",
    "SpaceOut",
    "StarIn",
    "TagOut",
]


class _Base(BaseModel):
    """Project-wide Pydantic behaviour for content models."""

    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


class SpaceOut(_Base):
    """A library the principal may browse (F2 gate 2).

    Attributes:
        id: space id.
        slug: URL-stable identifier.
        name: display name.
        description: optional blurb.
        visibility: ``private`` / ``licensed`` / ``public``.
        node_count: cached document count for the sidebar badge.
        is_owner: whether the CALLER owns this library (V2.0.0 T3). Per-viewer
            like ``is_starred``; drives the home page's manage mode, which may
            only select self-built libraries for deletion.
    """

    id: str
    slug: str
    name: str
    description: str | None = None
    visibility: str = "public"
    node_count: int = 0
    is_owner: bool = False


class NodeOut(_Base):
    """A tree entry or result row (no body).

    Attributes:
        id: node id.
        space_id: owning library, for grouping multi-space results.
        parent_id: parent folder, or None for a space root.
        path: space-relative path, e.g. ``数学/微积分/极限.md``.
        title: display title.
        kind: ``md`` / ``base`` / ``folder`` / ``asset``.
        published_status: workflow state, meaningful to admins.
        visible_scope: audience, meaningful to admins.
        sort_order: manual ordering among siblings (B1).
        is_starred: whether THIS user pinned it (B1), per-viewer.
        backlink_count: inbound-link count for graph sizing (B6).
        updated_at: ISO modification time, drives "recently updated".
        properties: the frontmatter/.base property bag (C3), or {}.
    """

    id: str
    space_id: str
    parent_id: str | None = None
    path: str
    title: str
    kind: Literal["md", "base", "folder", "asset"]
    published_status: str = "published"
    visible_scope: str = "all"
    sort_order: int = 0
    is_starred: bool = False
    backlink_count: int = 0
    updated_at: str | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    #: 1.2: for ``kind == "asset"`` only — a reusable, short-lived signed URL the
    #: browser can put straight into an ``<img src>`` (no Authorization header).
    #: None for every other kind and when the caller did not request signing.
    asset_url: str | None = None


class NodeDetail(NodeOut):
    """A single document with its body (B2).

    Attributes:
        body: the markdown/.base source. Rendered client-side by markdown-it;
            the server sends source, never HTML, so DOMPurify runs in the
            browser on exactly the text the admin stored.
        body_sha256: digest of ``body``, the render-cache key (G9).
        truncated: True when the stored body was cut at DOC_TRUNCATE_KB (G3),
            so the client can show "truncated" instead of implying completeness.
        word_count: cached length for the reading-time hint.
        cross_space_links: wikilink titles this body referenced that H3 refused
            because they resolve in ANOTHER space. The renderer shows these as
            plain text; without the list it cannot tell them apart from titles
            that match nothing anywhere, and would style both as broken links.
    """

    body: str = ""
    body_sha256: str = ""
    truncated: bool = False
    word_count: int = 0
    cross_space_links: list[str] = Field(default_factory=list)


class BacklinkOut(_Base):
    """One inbound reference to the current document (B4).

    Attributes:
        src_id: the referencing node's id.
        src_title: its title.
        src_path: its path.
        kind: ``wikilink`` / ``embed`` / ``ref``.
    """

    src_id: str
    src_title: str
    src_path: str
    kind: str


class TagOut(_Base):
    """A tag with its usage count (B5 tag cloud).

    Attributes:
        name: tag text, e.g. ``数学/微积分``.
        slug: URL form (``/`` -> ``--``).
        parent_name: immediate parent tag, or None for top level.
        depth: slash count, for indentation without client-side parsing.
        node_count: usage count, sizes the cloud bubble.
    """

    name: str
    slug: str = ""
    parent_name: str | None = None
    depth: int = 0
    node_count: int = 0


class SearchHit(_Base):
    """One search match (B9).

    Attributes:
        id: node id.
        title: display title.
        path: space-relative path.
        kind: node kind.
        snippet: a body excerpt with matches marked by ``<mark>``; the client
            renders it as trusted HTML ONLY after DOMPurify, and the server
            escapes the surrounding text first.
        score: relevance, for ordering (higher is better).
        tags: the node's tags, shown as chips on the result row.
    """

    id: str
    title: str
    path: str
    kind: str
    snippet: str = ""
    score: float = 0.0
    tags: list[str] = Field(default_factory=list)


class SearchOut(_Base):
    """A page of search results (B9 / G3).

    Attributes:
        items: the hits, already relevance-ordered.
        total: total matches, for the result count and pager.
        page: 1-based page.
        size: page size applied.
        took_ms: server-side latency, surfaced in the UI and logged.
    """

    items: list[SearchHit] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    size: int = 20
    took_ms: int = 0


class GraphNode(_Base):
    """A graph vertex (B6).

    Attributes:
        id: node id.
        title: label.
        kind: node kind, drives colour.
        degree: inbound-link count, drives size. Computed server-side so the
            browser never computes a whole-vault graph.

    1.1: the former ``tags`` field is gone. Tags are metadata on a document,
    never vertices of the knowledge graph -- carrying them on every vertex
    invited consumers to render them as nodes. The tag cloud (B5) remains the
    one place tags are listed.
    """

    id: str
    title: str
    kind: str
    degree: int = 0


class GraphEdge(_Base):
    """A graph edge (B6).

    Attributes:
        source: source node id.
        target: target node id. Dangling links are omitted from the graph --
            they have no target node to draw an edge to.
    """

    source: str
    target: str


class GraphOut(_Base):
    """A whole graph payload (B6).

    Attributes:
        nodes: vertices, already degree-sized.
        edges: links between them.
    """

    nodes: list[GraphNode] = Field(default_factory=list)
    edges: list[GraphEdge] = Field(default_factory=list)


class StarIn(_Base):
    """Request body for pinning/unpinning a document (B1).

    Attributes:
        starred: True to pin, False to unpin. Per-viewer state; the shared
            Node row is never mutated.
    """

    starred: bool
