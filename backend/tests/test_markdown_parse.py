"""Tests for the markdown parsing service (batch 7).

Covers frontmatter extraction, inline tag parsing, wikilink/embed
extraction with anchors and aliases, TOC generation, and cache key
computation.  All tests are pure-function — no database needed.
"""

from __future__ import annotations

from app.services.markdown_service import (
    LinkExtract,
    TocEntry,
    compute_cache_key,
    extract_tags,
    extract_wikilinks,
    parse_frontmatter,
    parse_markdown,
    parse_toc,
)

# ---------------------------------------------------------------------------
# Frontmatter
# ---------------------------------------------------------------------------

def test_frontmatter_basic() -> None:
    text = "---\ntitle: 极限\nauthor: 张三\n---\n正文内容"
    fm, body = parse_frontmatter(text)
    assert fm == {"title": "极限", "author": "张三"}
    assert "正文内容" in body


def test_frontmatter_absent() -> None:
    text = "# 标题\n正文"
    fm, body = parse_frontmatter(text)
    assert fm == {}
    assert text == body


def test_frontmatter_malformed_yaml() -> None:
    text = "---\ntitle: [unclosed\n---\n正文"
    fm, body = parse_frontmatter(text)
    assert fm == {}
    assert text == body


def test_frontmatter_scalar_top_level() -> None:
    """A scalar at the top level is not useful frontmatter."""
    text = "---\njust a string\n---\n正文"
    fm, body = parse_frontmatter(text)
    assert fm == {}


def test_frontmatter_with_bom() -> None:
    text = "\ufeff---\ntitle: BOM\n---\nbody"
    fm, body = parse_frontmatter(text)
    assert fm == {"title": "BOM"}


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------

def test_extract_tags_basic() -> None:
    tags = extract_tags("这是 #数学 和 #物理 的内容")
    assert "数学" in tags
    assert "物理" in tags


def test_extract_tags_nested() -> None:
    tags = extract_tags("#数学/微积分/极限 很重要")
    assert "数学/微积分/极限" in tags


def test_extract_tags_deduplication() -> None:
    tags = extract_tags("#math and #math again")
    assert tags.count("math") == 1


def test_extract_tags_ignores_code_blocks() -> None:
    text = "```\n#not_a_tag\n```\n#real_tag"
    tags = extract_tags(text)
    assert "not_a_tag" not in tags
    assert "real_tag" in tags


def test_extract_tags_ignores_inline_code() -> None:
    text = "`#code_tag` and #real_tag"
    tags = extract_tags(text)
    assert "code_tag" not in tags
    assert "real_tag" in tags


def test_extract_tags_no_false_positive_in_word() -> None:
    """foo#bar should not produce a tag."""
    tags = extract_tags("foo#bar")
    assert len(tags) == 0


# ---------------------------------------------------------------------------
# Wikilinks
# ---------------------------------------------------------------------------

def test_wikilink_simple() -> None:
    links = extract_wikilinks("参见 [[极限]] 的定义")
    assert len(links) == 1
    assert links[0] == LinkExtract(target="极限", kind="wikilink")


def test_wikilink_with_anchor() -> None:
    links = extract_wikilinks("[[文档#小节]]")
    assert links[0].target == "文档"
    assert links[0].anchor == "小节"


def test_wikilink_with_alias() -> None:
    links = extract_wikilinks("[[文档|别名]]")
    assert links[0].target == "文档"
    assert links[0].display == "别名"


def test_wikilink_with_anchor_and_alias() -> None:
    links = extract_wikilinks("[[文档#小节|别名]]")
    assert links[0].target == "文档"
    assert links[0].anchor == "小节"
    assert links[0].display == "别名"


def test_embed_link() -> None:
    links = extract_wikilinks("![[图片.png]]")
    assert len(links) == 1
    assert links[0].kind == "embed"
    assert links[0].target == "图片.png"


def test_wikilink_ignores_code_blocks() -> None:
    text = "```\n[[not_a_link]]\n```\n[[real_link]]"
    links = extract_wikilinks(text)
    targets = [ln.target for ln in links]
    assert "not_a_link" not in targets
    assert "real_link" in targets


# ---------------------------------------------------------------------------
# TOC
# ---------------------------------------------------------------------------

def test_toc_basic() -> None:
    body = "# 标题一\n## 标题二\n### 标题三"
    toc = parse_toc(body)
    assert toc == [
        TocEntry(depth=1, text="标题一"),
        TocEntry(depth=2, text="标题二"),
        TocEntry(depth=3, text="标题三"),
    ]


def test_toc_skips_code_blocks() -> None:
    body = "# Real\n```\n# Not a heading\n```\n# Also real"
    toc = parse_toc(body)
    texts = [e.text for e in toc]
    assert "Real" in texts
    assert "Also real" in texts
    assert "Not a heading" not in texts


def test_toc_strips_trailing_hashes() -> None:
    body = "## Heading ##"
    toc = parse_toc(body)
    assert toc[0].text == "Heading"


# ---------------------------------------------------------------------------
# Cache key
# ---------------------------------------------------------------------------

def test_cache_key_deterministic() -> None:
    k1 = compute_cache_key("hello")
    k2 = compute_cache_key("hello")
    assert k1 == k2
    assert len(k1) == 64


def test_cache_key_differs_for_different_content() -> None:
    k1 = compute_cache_key("hello")
    k2 = compute_cache_key("world")
    assert k1 != k2


# ---------------------------------------------------------------------------
# Full parse
# ---------------------------------------------------------------------------

def test_parse_markdown_integration() -> None:
    text = (
        "---\ntitle: 测试\ntags:\n  - math\n---\n"
        "# 标题\n\n这是 #tag1 和 [[链接]] 的内容。\n"
        "![[embed.png]]\n"
    )
    result = parse_markdown(text)
    assert result.frontmatter["title"] == "测试"
    assert "tag1" in result.tags
    assert len(result.links) == 2
    assert len(result.toc) == 1
    assert len(result.cache_key) == 64
