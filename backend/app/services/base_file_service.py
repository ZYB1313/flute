"""``.base`` file parser: structured cards and datasets (C1–C4).

A ``.base`` file is a YAML document with a mandatory ``kind`` field that
selects one of two templates:

* **card** — a single record with free-form fields (flashcard, glossary
  entry, contact card).  The schema requires ``title`` and allows any
  additional keys.
* **dataset** — a list of records under the ``rows`` key, each sharing
  the column names declared in ``fields``.  Think of it as an inline CSV
  with type annotations.

Anything else is classified as **unknown** and recorded with a schema
error so the import report can tell the admin exactly what went wrong.

Why not use Pydantic for validation:

The schema is *user-defined* — every ``.base`` file can declare its own
fields.  Building a dynamic Pydantic model per file would be possible but
adds complexity for little gain: the validation rules are simple (required
keys, correct types) and the error messages need line numbers, which
Pydantic does not track.  A hand-rolled checker with explicit line tracking
gives better diagnostics for the import report.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Final

import yaml

__all__ = [
    "BaseParseResult",
    "SchemaError",
    "parse_base_file",
]

_VALID_KINDS: Final[frozenset[str]] = frozenset({"card", "dataset"})


@dataclass(slots=True, frozen=True)
class SchemaError:
    """One validation problem found during parsing.

    Attributes:
        line: 1-based line number where the problem was detected, or 0
            when the error is structural (e.g. missing top-level key).
        message: human-readable description.
    """

    line: int
    message: str


@dataclass(slots=True)
class BaseParseResult:
    """Output of :func:`parse_base_file`.

    Attributes:
        kind: ``card``, ``dataset``, or ``unknown``.
        data: the parsed YAML mapping.  For ``dataset`` files the ``rows``
            key contains the list of records.
        errors: validation problems; empty means the file is clean.
        tags: inline tags extracted from string values (``#tag``).
    """

    kind: str = "unknown"
    data: dict[str, Any] = field(default_factory=dict)
    errors: list[SchemaError] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def parse_base_file(text: str) -> BaseParseResult:
    """Parse a ``.base`` file and validate its structure.

    Args:
        text: raw file content.

    Returns:
        BaseParseResult: parsed data with any schema errors attached.
    """
    result = BaseParseResult()

    # --- YAML parse ---
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        line = _yaml_error_line(exc)
        result.errors.append(SchemaError(line=line, message=f"YAML 解析失败：{exc}"))
        return result

    if not isinstance(data, dict):
        result.errors.append(SchemaError(line=1, message="顶层结构必须是映射（mapping）"))
        return result

    result.data = data

    # --- kind ---
    kind = data.get("kind")
    if kind is None:
        result.errors.append(
            SchemaError(line=_find_key_line(text, "kind"), message="缺少必填字段 kind")
        )
        result.kind = "unknown"
        return result

    if not isinstance(kind, str) or kind.lower() not in _VALID_KINDS:
        result.errors.append(
            SchemaError(
                line=_find_key_line(text, "kind"),
                message=f"kind 必须是 card 或 dataset，实际为 {kind!r}",
            )
        )
        result.kind = "unknown"
        return result

    result.kind = kind.lower()

    # --- kind-specific validation ---
    if result.kind == "card":
        _validate_card(data, text, result)
    elif result.kind == "dataset":
        _validate_dataset(data, text, result)

    # --- extract tags ---
    # Two sources, merged:
    #   1. a dedicated ``tags`` key (list or delimited string), the natural way
    #      to declare tags in a structured file;
    #   2. inline ``#tag`` scanned from the RAW source text.
    # Why raw text and not the parsed mapping: in YAML an unquoted ``#`` after
    # whitespace starts a comment, so ``title: 测试 #math`` parses to
    # ``{"title": "测试"}`` -- the ``#math`` is gone before we ever see the dict.
    # Users write ``#tag`` expecting it to work exactly as it does in a markdown
    # body, so we scan the source we were handed rather than the parsed values.
    # ``_TAG_RE`` requires ``#`` to be immediately followed by a word char, so a
    # real prose comment like ``# some note`` is not mistaken for a tag; only a
    # no-space ``#math`` is. This is a superset of quoted-scalar tags too: any
    # ``#tag`` inside a quoted value still appears verbatim in the raw text.
    result.tags = _merge_tags(_tags_from_field(data), _extract_tags_from_text(text))

    return result


# ---------------------------------------------------------------------------
# Validators
# ---------------------------------------------------------------------------

def _validate_card(
    data: dict[str, Any],
    text: str,
    result: BaseParseResult,
) -> None:
    """Validate a card-kind .base file.

    Args:
        data: parsed YAML mapping.
        text: raw source for line-number lookup.
        result: accumulator for errors.
    """
    if "title" not in data:
        result.errors.append(
            SchemaError(line=_find_key_line(text, "title"), message="card 类型缺少必填字段 title")
        )


def _validate_dataset(
    data: dict[str, Any],
    text: str,
    result: BaseParseResult,
) -> None:
    """Validate a dataset-kind .base file.

    Args:
        data: parsed YAML mapping.
        text: raw source for line-number lookup.
        result: accumulator for errors.
    """
    if "fields" not in data:
        result.errors.append(
            SchemaError(
                line=_find_key_line(text, "fields"),
                message="dataset 类型缺少必填字段 fields",
            )
        )

    rows = data.get("rows")
    if rows is not None and not isinstance(rows, list):
        result.errors.append(
            SchemaError(
                line=_find_key_line(text, "rows"),
                message="rows 必须是列表",
            )
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_TAG_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![\\`\w])\#([\w\u4e00-\u9fff][\w\u4e00-\u9fff/]*)"
)

#: Separators accepted inside a single-string ``tags`` value, e.g. ``a, b/c``.
_TAG_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"[,;/\s]+")


def _normalise_tag(raw: str) -> str:
    """Lower-case and trim a tag, dropping a leading ``#`` and stray slashes.

    Args:
        raw: the tag text as written.

    Returns:
        str: the canonical tag, or an empty string when nothing remains.
    """
    tag = raw.strip().lower().lstrip("#").strip()
    # Collapse empty segments from a stray leading/trailing slash so ``/a/``
    # becomes ``a`` rather than leaving holes in a nested name.
    parts = [p for p in tag.split("/") if p]
    return "/".join(parts)


def _tags_from_field(data: dict[str, Any]) -> list[str]:
    """Read the dedicated ``tags`` key, accepting a list or a delimited string.

    Args:
        data: parsed YAML mapping.

    Returns:
        list[str]: normalised tags declared under ``tags``, in source order.
    """
    raw = data.get("tags")
    if raw is None:
        return []
    if isinstance(raw, str):
        items: list[Any] = _TAG_SPLIT_RE.split(raw)
    elif isinstance(raw, list):
        items = raw
    else:
        # A scalar like ``tags: 42`` is not a usable tag list; ignore rather
        # than coerce, so a malformed value cannot inject junk tags.
        return []
    out: list[str] = []
    for item in items:
        if isinstance(item, str):
            tag = _normalise_tag(item)
            if tag:
                out.append(tag)
    return out


def _merge_tags(*sources: list[str]) -> list[str]:
    """Concatenate tag lists, de-duplicating while preserving first-seen order.

    Args:
        *sources: tag lists to merge.

    Returns:
        list[str]: the union, each tag appearing once.
    """
    seen: set[str] = set()
    merged: list[str] = []
    for source in sources:
        for tag in source:
            if tag and tag not in seen:
                seen.add(tag)
                merged.append(tag)
    return merged


def _extract_tags_from_text(text: str) -> list[str]:
    r"""Scan the raw ``.base`` source for inline ``#tag`` references.

    Unlike walking the parsed mapping, this sees tags that YAML would otherwise
    swallow as end-of-line comments (``title: 测试 #math``). The rule mirrors
    :func:`app.services.markdown_service.extract_tags` so a ``#tag`` means the
    same thing in a ``.base`` file as it does in a markdown body.

    ``_TAG_RE`` uses a negative look-behind for ``\\``, a backtick, and word
    chars, and requires the ``#`` to be immediately followed by a word or CJK
    char. That keeps ``foo#bar`` and a prose ``# note`` out of the result while
    matching ``#math``, ``#a/b/c``, and ``#中文``.

    Args:
        text: raw file content, exactly as supplied to :func:`parse_base_file`.

    Returns:
        list[str]: deduplicated lower-cased tags in first-seen order.
    """
    seen: set[str] = set()
    result: list[str] = []
    for m in _TAG_RE.finditer(text):
        tag = m.group(1).lower().rstrip("/")
        if tag and tag not in seen:
            seen.add(tag)
            result.append(tag)
    return result


def _find_key_line(text: str, key: str) -> int:
    """Find the 1-based line number where *key* first appears.

    This is a best-effort heuristic for error reporting.  When the key is
    not found the function returns 0, meaning "structural / unknown line".

    Args:
        text: raw source text.
        key: the YAML key to locate.

    Returns:
        int: 1-based line number, or 0.
    """
    pattern = re.compile(rf"^\s*{re.escape(key)}\s*:", re.MULTILINE)
    m = pattern.search(text)
    if m:
        return text[: m.start()].count("\n") + 1
    return 0


def _yaml_error_line(exc: yaml.YAMLError) -> int:
    """Extract the line number from a PyYAML error, if available.

    Args:
        exc: the YAML parsing exception.

    Returns:
        int: 1-based line number, or 0 when unavailable.
    """
    if hasattr(exc, "problem_mark") and exc.problem_mark is not None:
        # `problem_mark` is only reachable through `hasattr`, so its attribute
        # access types as Any; the int() makes the declared return type honest.
        return int(exc.problem_mark.line) + 1
    return 0
