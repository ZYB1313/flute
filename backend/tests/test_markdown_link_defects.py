"""Regressions for the three parser defects found in P0-3 and never fixed.

These sat unfixed across the whole F-group rendering stage: the syntax probe
reported them, HANDOFF_P0-3 §3 recorded them, and every later stage assumed
someone else would pick them up. They are pinned here first, red, so the fix
can be shown to actually change behaviour rather than merely look plausible.

The three, with the corpus evidence that made them worth fixing:

1. **Escaped alias inside a table** -- ``[[target\\|alias]]``. Obsidian requires
   the backslash because a bare ``|`` would be read as a table cell separator.
   The target group swallowed the backslash, so the title never matched and the
   link landed as a dangling edge. ``get_broken_links`` then told the reader
   "this note does not exist, create it" about a note in the same book.
   7 occurrences in the real corpus.

2. **Path-qualified wikilink** -- ``[[folder/note]]``. Resolution matched on
   title only, so every path-qualified link missed. 179 of 539 links (33%) in
   the corpus; one whole book resolved zero links and its graph fell apart.

3. **HTML entity mistaken for a tag** -- ``&#x27;`` yielded the tag ``x27``,
   which was written to the tags table and surfaced in the admin tag console.

Defect 2 lives in the resolution layer (``parse_pipeline``), not in this
extractor -- the extractor is *supposed* to return the path verbatim. It is
covered in ``test_parse_pipeline_link_resolution.py``.
"""

from __future__ import annotations

from app.services.markdown_service import extract_tags, extract_wikilinks

# ---------------------------------------------------------------------------
# Defect 1: escaped alias in tables
# ---------------------------------------------------------------------------


def test_escaped_alias_does_not_leak_backslash_into_target() -> None:
    """``[[note\\|alias]]`` must yield target ``note``, not ``note\\``."""
    links = extract_wikilinks(r"| 概念 | 参见 [[极限\|极限的定义]] |")
    assert len(links) == 1
    assert links[0].target == "极限"
    assert links[0].display == "极限的定义"


def test_escaped_alias_with_anchor() -> None:
    """The anchor form must survive the same escaping."""
    links = extract_wikilinks(r"| [[导数#定义\|求导]] |")
    assert len(links) == 1
    assert links[0].target == "导数"
    assert links[0].anchor == "定义"
    assert links[0].display == "求导"


def test_unescaped_alias_still_works() -> None:
    """Positive control: the ordinary form must not regress."""
    links = extract_wikilinks("[[极限|定义]]")
    assert len(links) == 1
    assert links[0].target == "极限"
    assert links[0].display == "定义"


def test_target_without_alias_keeps_its_backslash() -> None:
    """A backslash with no ``|`` after it is part of the name, not an escape.

    Only ``\\|`` is an escape sequence. Stripping every trailing backslash
    would corrupt a legitimate (if unusual) title ending in one.
    """
    links = extract_wikilinks(r"[[奇异标题\]]")
    assert len(links) == 1
    assert links[0].target == "奇异标题\\"


# ---------------------------------------------------------------------------
# Defect 3: HTML entities are not tags
# ---------------------------------------------------------------------------


def test_numeric_html_entity_is_not_a_tag() -> None:
    """``&#x27;`` must not produce the tag ``x27``."""
    assert extract_tags("It&#x27;s fine") == []


def test_decimal_html_entity_is_not_a_tag() -> None:
    assert extract_tags("&#39;quoted&#39;") == []


def test_named_html_entity_is_not_a_tag() -> None:
    assert extract_tags("&copy; 2026") == []


def test_real_tag_next_to_entity_still_found() -> None:
    """Positive control: suppressing entities must not suppress real tags."""
    assert extract_tags("&#x27;文本 #数学/分析") == ["数学/分析"]


def test_hash_after_space_is_still_a_tag() -> None:
    """Positive control: the ordinary case is untouched."""
    assert extract_tags("正文 #极限 结尾") == ["极限"]
