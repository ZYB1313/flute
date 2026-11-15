"""Tests for the .base file parser (batch 7).

Covers the three kind values (card, dataset, unknown), schema validation
with line-number error reports, and tag extraction from string values.
All tests are pure-function — no database needed.
"""

from __future__ import annotations

from app.services.base_file_service import parse_base_file

# ---------------------------------------------------------------------------
# Card kind
# ---------------------------------------------------------------------------

def test_card_valid() -> None:
    text = "kind: card\ntitle: 测试卡片\nfield1: value1"
    result = parse_base_file(text)
    assert result.kind == "card"
    assert result.data["title"] == "测试卡片"
    assert len(result.errors) == 0


def test_card_missing_title() -> None:
    text = "kind: card\nfield1: value1"
    result = parse_base_file(text)
    assert result.kind == "card"
    assert any("title" in e.message for e in result.errors)


# ---------------------------------------------------------------------------
# Dataset kind
# ---------------------------------------------------------------------------

def test_dataset_valid() -> None:
    text = "kind: dataset\nfields:\n  - name\nrows:\n  - name: Alice"
    result = parse_base_file(text)
    assert result.kind == "dataset"
    assert len(result.errors) == 0


def test_dataset_missing_fields() -> None:
    text = "kind: dataset\nrows:\n  - name: Alice"
    result = parse_base_file(text)
    assert result.kind == "dataset"
    assert any("fields" in e.message for e in result.errors)


def test_dataset_rows_not_list() -> None:
    text = "kind: dataset\nfields:\n  - name\nrows: not_a_list"
    result = parse_base_file(text)
    assert any("rows" in e.message for e in result.errors)


# ---------------------------------------------------------------------------
# Unknown / invalid kind
# ---------------------------------------------------------------------------

def test_unknown_kind() -> None:
    text = "kind: widget\ntitle: test"
    result = parse_base_file(text)
    assert result.kind == "unknown"
    assert any("kind" in e.message for e in result.errors)


def test_missing_kind() -> None:
    text = "title: no kind here"
    result = parse_base_file(text)
    assert result.kind == "unknown"
    assert any("kind" in e.message for e in result.errors)


# ---------------------------------------------------------------------------
# YAML errors
# ---------------------------------------------------------------------------

def test_malformed_yaml() -> None:
    text = "key: [unclosed"
    result = parse_base_file(text)
    assert len(result.errors) > 0
    assert "YAML" in result.errors[0].message


def test_non_mapping_top_level() -> None:
    text = "- just a list"
    result = parse_base_file(text)
    assert any("映射" in e.message for e in result.errors)


# ---------------------------------------------------------------------------
# Tag extraction
# ---------------------------------------------------------------------------

def test_tags_from_string_values() -> None:
    text = "kind: card\ntitle: 测试 #math\ndesc: 这是 #physics 的内容"
    result = parse_base_file(text)
    assert "math" in result.tags
    assert "physics" in result.tags


def test_tags_deduplicated() -> None:
    text = "kind: card\ntitle: #dup\nfield: #dup"
    result = parse_base_file(text)
    assert result.tags.count("dup") == 1


# ---------------------------------------------------------------------------
# Line numbers
# ---------------------------------------------------------------------------

def test_error_line_number_for_missing_key() -> None:
    text = "kind: card\nfield1: value1"
    result = parse_base_file(text)
    title_errors = [e for e in result.errors if "title" in e.message]
    assert len(title_errors) == 1
    # The line number should be 0 (key not found) or point to the right area.
    assert title_errors[0].line >= 0
