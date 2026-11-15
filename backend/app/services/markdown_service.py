"""Markdown parsing pipeline: frontmatter, tags, wikilinks, TOC, cache key.

This module is the *single* place that turns raw markdown text into the
structured artefacts the rest of the system needs.  Keeping every extraction
in one file means a change to the ``#tag`` grammar or the ``[[wikilink]]``
syntax propagates everywhere at once, rather than silently diverging across
three services.

Design decisions worth recording:

* **Frontmatter is YAML, not TOML.**  The Obsidian ecosystem (which this
  product mirrors) settled on YAML, and users expect compatibility.  PyYAML
  is already a dependency; adding tomllib would be a second parser for no
  user-facing gain.
* **Tags are extracted from the body with a regex, not a full AST parse.**
  A proper markdown AST would be more correct but also much slower, and the
  tag grammar is simple enough (``#word`` where word allows ``/`` nesting)
  that a regex with negative look-behind covers the real-world cases.
* **Wikilinks support anchors and aliases** (``[[doc#section|alias]]``).
  The three parts are captured in one pass so the link table receives all
  the metadata it needs without re-parsing.
* **TOC is a flat list with depth**, not a nested tree.  The frontend builds
  the tree at render time; shipping a flat list keeps the JSON small and
  avoids recursive schema headaches.
* **Cache key is SHA-256 of the body bytes.**  Two documents with identical
  content share one rendered result, and an edit produces a new key without
  any explicit invalidation (G9).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Final

import yaml

__all__ = [
    "LinkExtract",
    "ParseResult",
    "TocEntry",
    "compute_cache_key",
    "extract_tags",
    "extract_wikilinks",
    "parse_frontmatter",
    "parse_markdown",
    "parse_toc",
]

# ---------------------------------------------------------------------------
# Regex patterns
# ---------------------------------------------------------------------------

#: Matches ``#tag`` in running text.  Negative look-behind prevents matching
#: inside words (``foo#bar`` is not a tag) and inside code fences.  The tag
#: body allows Unicode word characters plus ``/`` for nesting (``a/b/c``).
_TAG_RE: Final[re.Pattern[str]] = re.compile(
    # ``&`` joins the exclusion set because of HTML entities: in ``&#x27;`` the
    # ``#`` is preceded by ``&``, and without this the body ``x27`` was extracted
    # as a tag, written to the tags table, and shown in the admin tag console.
    # ``&`` cannot legitimately precede a tag anyway -- ``foo&#bar`` is not a
    # tag in Obsidian either -- so this costs no real matches.
    r"(?<![\\`\w&])"       # not preceded by backslash, backtick, word char, or &
    r"\#"                  # literal hash
    r"([\w\u4e00-\u9fff]"  # first char: word or CJK
    r"[\w\u4e00-\u9fff/]*" # subsequent: word, CJK, or slash
    r")"                   # end capture
)

#: Matches ``[[target]]``, ``[[target#anchor]]``, ``[[target|alias]]``,
#: ``[[target#anchor|alias]]``, and the embed variant ``![[...]]``.
#: Group 1: leading ``!`` (embed) or empty (wikilink).
#: Group 2: target document title/path.
#: Group 3: anchor fragment (without ``#``), or None.
#: Group 4: display alias (without ``|``), or None.
_WIKILINK_RE: Final[re.Pattern[str]] = re.compile(
    r"(!?)\[\["            # group 1: embed marker
    # Group 2 stops at an *unescaped* pipe. Inside a table Obsidian writes
    # ``[[target\|alias]]`` -- the backslash keeps the pipe from being read as a
    # cell separator. The old group ``[^\]|#]+`` treated ``\`` as an ordinary
    # character and swallowed it, so the target came out as ``target\`` and
    # never matched a title: the link became a dangling edge and
    # ``get_broken_links`` told the reader to "create" a note that already
    # existed in the same book. ``(?:\\.|...)`` consumes the escaped pair as a
    # unit; :func:`extract_wikilinks` then unescapes ``\|`` back to ``|``.
    # ``\\(?!\|)`` lets a backslash through ONLY when it is not escaping a pipe.
    # A plain ``\\.`` alternative would greedily consume ``\|`` as part of the
    # target, leaving nothing for the alias group -- which is exactly the bug
    # this is meant to fix, re-introduced one layer down.
    r"((?:\\(?!\|)|[^\]|#\\])+)"  # group 2: target
    r"(?:\#((?:\\(?!\|)|[^\]|\\])+))?"  # group 3: anchor (optional)
    r"(?:\\?\|([^\]]+))?"  # group 4: alias, with optional escaping backslash
    r"\]\]"
)

#: Heading pattern for TOC extraction.  Captures the depth (number of ``#``)
#: and the heading text.  Code-fence awareness is handled by skipping lines
#: inside fenced blocks before applying this regex.
_HEADING_RE: Final[re.Pattern[str]] = re.compile(r"^(#{1,6})\s+(.+?)(?:\s+#+\s*)?$")


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass(slots=True, frozen=True)
class LinkExtract:
    """One outbound reference extracted from the body.

    Attributes:
        target: the document title or path as written.
        kind: ``wikilink`` or ``embed``.
        anchor: heading fragment from ``#section``, or None.
        display: alias text from ``|alias``, or None.
    """

    target: str
    kind: str  # "wikilink" | "embed"
    anchor: str | None = None
    display: str | None = None


@dataclass(slots=True, frozen=True)
class TocEntry:
    """One heading in the table of contents.

    Attributes:
        depth: heading level, 1–6.
        text: heading text, stripped of trailing ``#`` markers.
    """

    depth: int
    text: str


@dataclass(slots=True)
class ParseResult:
    """Complete output of :func:`parse_markdown`.

    Attributes:
        frontmatter: parsed YAML mapping, empty dict when absent.
        body: the markdown body *after* the frontmatter block.
        tags: unique inline tags found in the body.
        links: outbound wikilinks and embeds.
        toc: heading tree as a flat list.
        cache_key: SHA-256 hex digest of the body bytes.
    """

    frontmatter: dict[str, Any] = field(default_factory=dict)
    body: str = ""
    tags: list[str] = field(default_factory=list)
    links: list[LinkExtract] = field(default_factory=list)
    toc: list[TocEntry] = field(default_factory=list)
    cache_key: str = ""


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Split YAML frontmatter from the markdown body.

    Frontmatter must start at the very first character of the document and
    be delimited by ``---`` lines.  When absent or unparseable the function
    returns an empty dict and the original text unchanged — a malformed
    frontmatter block is never fatal, because the body is still readable.

    Args:
        text: raw document text, possibly starting with a YAML block.

    Returns:
        tuple[dict[str, Any], str]: ``(metadata, body)`` where *body* is the
        text after the closing ``---`` delimiter.
    """
    stripped = text.lstrip("\ufeff")  # tolerate BOM
    if not stripped.startswith("---"):
        return {}, text

    # Find the closing fence.  It must be on its own line.
    end = stripped.find("\n---", 3)
    if end == -1:
        return {}, text

    yaml_block = stripped[3:end].strip()
    # Body starts after the closing "---" line.
    body_start = stripped.find("\n", end + 1)
    body = stripped[body_start + 1 :] if body_start != -1 else ""

    try:
        data = yaml.safe_load(yaml_block)
    except yaml.YAMLError:
        # Unparseable YAML is treated as absent frontmatter.  The import
        # report will flag it via the base_file_service schema check; here
        # we just want to avoid crashing the whole parse.
        return {}, text

    if not isinstance(data, dict):
        # A scalar or list at the top level is not useful frontmatter.
        return {}, text

    return data, body


def extract_tags(body: str) -> list[str]:
    """Extract inline ``#tag`` references from the markdown body.

    Tags inside fenced code blocks (`` ``` ``) and inline code (`` ` ``)
    are ignored.  Nested tags like ``a/b/c`` are returned as-is; the
    hierarchy is derived later by :meth:`Tag.split_parent`.

    Args:
        body: markdown text *after* frontmatter removal.

    Returns:
        list[str]: deduplicated, lower-cased tag names in order of first
        appearance.
    """
    # Strip fenced code blocks to avoid false positives.
    cleaned = _strip_code_blocks(body)
    seen: set[str] = set()
    result: list[str] = []
    for match in _TAG_RE.finditer(cleaned):
        tag = match.group(1).lower().rstrip("/")
        if tag and tag not in seen:
            seen.add(tag)
            result.append(tag)
    return result


def _unescape_link_part(raw: str) -> str:
    r"""Undo the ``\|`` escaping Obsidian requires inside tables.

    Args:
        raw: a target or anchor captured by :data:`_WIKILINK_RE`.

    Returns:
        str: the text with ``\|`` collapsed to ``|``.

    Only ``\|`` is unescaped, deliberately. A blanket ``rstrip("\\")`` (the
    obvious quick fix) would also strip a backslash that is genuinely part of
    the title, and ``replace("\\", "")`` would corrupt any escaped character.
    The pipe is the only character Obsidian requires escaping here, because it
    is the only one that collides with table syntax.
    """
    return raw.replace("\\|", "|")


def extract_wikilinks(body: str) -> list[LinkExtract]:
    """Extract ``[[wikilink]]`` and ``![[embed]]`` references.

    Supports ``[[doc#section]]`` anchors and ``[[doc|alias]]`` display
    text.  Links inside code blocks are ignored.

    Args:
        body: markdown text after frontmatter removal.

    Returns:
        list[LinkExtract]: every link found, in document order.
    """
    cleaned = _strip_code_blocks(body)
    results: list[LinkExtract] = []
    for match in _WIKILINK_RE.finditer(cleaned):
        embed_marker = match.group(1)
        target = _unescape_link_part(match.group(2)).strip()
        anchor = match.group(3)
        display = match.group(4)
        if anchor is not None:
            anchor = _unescape_link_part(anchor).strip()
        if display is not None:
            display = display.strip()
        kind = "embed" if embed_marker == "!" else "wikilink"
        results.append(LinkExtract(target=target, kind=kind, anchor=anchor, display=display))
    return results


def parse_toc(body: str) -> list[TocEntry]:
    """Build a flat heading list from the markdown body.

    Headings inside fenced code blocks are skipped.  The trailing ``#``
    markers that some authors use for visual balance are stripped.

    Args:
        body: markdown text after frontmatter removal.

    Returns:
        list[TocEntry]: headings in document order.
    """
    entries: list[TocEntry] = []
    in_fence = False
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = _HEADING_RE.match(stripped)
        if m:
            depth = len(m.group(1))
            text = m.group(2).strip()
            entries.append(TocEntry(depth=depth, text=text))
    return entries


def compute_cache_key(body: str) -> str:
    """SHA-256 hex digest of the body, used as the render-cache key.

    Args:
        body: the markdown source text.

    Returns:
        str: 64-character lowercase hex digest.
    """
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def parse_markdown(text: str) -> ParseResult:
    """Run the full markdown parse in one call.

    This is the entry point the import pipeline uses.  It chains the
    individual extractors so callers do not have to remember the order
    or the intermediate state.

    Args:
        text: raw document text, possibly with YAML frontmatter.

    Returns:
        ParseResult: all extracted artefacts.
    """
    frontmatter, body = parse_frontmatter(text)
    tags = extract_tags(body)
    links = extract_wikilinks(body)
    toc = parse_toc(body)
    cache_key = compute_cache_key(body)
    return ParseResult(
        frontmatter=frontmatter,
        body=body,
        tags=tags,
        links=links,
        toc=toc,
        cache_key=cache_key,
    )


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _strip_code_blocks(text: str) -> str:
    """Remove fenced code blocks and inline code spans.

    This is intentionally conservative: it replaces code regions with
    whitespace of equal length so that character offsets stay valid (useful
    for error reporting).  For tag/link extraction we only need the text
    to *not contain* false positives, so blanking is sufficient.

    Args:
        text: markdown source.

    Returns:
        str: text with code regions replaced by spaces.
    """
    # Fenced blocks: ``` ... ```
    result = re.sub(r"```[\s\S]*?```", lambda m: " " * len(m.group()), text)
    # Inline code: `...`
    result = re.sub(r"`[^`]+`", lambda m: " " * len(m.group()), result)
    return result
