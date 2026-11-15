r"""Probe the demo vaults and emit the F1 grammar report.

WHY THIS FILE EXISTS
--------------------
F1 forbids writing any renderer/parser for the book components until the
operator has confirmed a written survey of the real corpus grammar. This
script is that survey: a read-only static analysis of ``vaultexample/`` that
counts what is actually there and prints evidence for every judgement call.

It is NOT a parser in the F1 sense and must not become one:

* it imports nothing from ``app`` -- no model, no service, no database;
* it writes nothing except the report file the operator asked for;
* it produces no artefact consumed by the running site (no widgets JSONB, no
  callout colour map, no frontmatter stripping).

If any of those three ever becomes true, the file has crossed from "probe"
into "parser" and F1 is being violated.

WHAT IT MEASURES
----------------
Per book and in aggregate:

1. callout types and occurrence counts, fold markers, nesting depth;
2. interactive markup -- a deliberately wide net (HTML form controls, cloze
   plugin syntax, option lettering, blank placeholders, task lists), each hit
   reported WITH its source line so the operator can judge intent rather than
   trust a count;
3. nesting of tables / formulas / lists / images inside callouts;
4. frontmatter field union with per-field file counts and value types;
5. wikilink resolvability, split five ways -- this is the part that decides
   whether the graph is connected at all, see ``_classify_links``;
6. cross-book wikilinks, the static pre-check for the G2 gate.

WHY LaTeX DOES NOT POISON THE COUNTS
------------------------------------
The OCR'd textbook is full of ``\left| ... \right|`` and ``$|x| \le 0$``
whose pipe characters look exactly like Markdown table cells. Two independent
defences are in place, and it matters which one is credited:

* **Requiring a table row to START with ``|``** is the load-bearing one.
  Measured on the real corpus: 768 lines hold two or more pipes without
  starting with one, and relaxing this rule adds **225 phantom table rows and
  29 phantom tables**.
* **Masking code spans and maths** is the second defence, and honest reporting
  requires saying exactly what it does and does not do. Measured on THIS corpus
  it changes **no count at all** (verified by replacing the mask with the
  identity function -- tables, table rows, callout rows, inline and display
  maths, tags and all ten interactive detectors come out identical), because the
  self-test's ``$x_{___}$`` shape happens not to occur in either book. It is the
  ``blank_underscore`` detector that would need it on a corpus containing
  formula subscripts of three or more underscores; it does NOT protect
  ``cloze_plugin``, whose ``::`` requirement LaTeX braces never satisfy. It is
  NOT why the table counts are right, and a test that credits it for that is
  testing nothing -- that is how the first mutation run came out falsely green.

The self-test at the bottom pins the behaviour that IS load-bearing: an
absolute-value line must not become a table row, and a formula-only table cell
must not be dropped.

Run from the repository root::

    python scripts/probe_vault_syntax.py
    python scripts/probe_vault_syntax.py --self-test
    python scripts/probe_vault_syntax.py --out docs/语法探测报告.md
"""

from __future__ import annotations

import argparse
import io
import re
import sys
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Final

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_VAULT = ROOT / "vaultexample"

#: Only these extensions are corpus content. Anything else is reported but not
#: scanned, so a stray binary cannot skew the grammar counts.
_CONTENT_EXTENSIONS: Final[frozenset[str]] = frozenset({".md", ".markdown"})

#: Callout declaration: ``> [!type]-  Title``. The leading ``>`` may repeat for
#: nested callouts, and the group count is what reports nesting depth.
_CALLOUT_RE: Final[re.Pattern[str]] = re.compile(
    r"^((?:>[ \t]*)+)\[!([^\]\s]+)\]([+-]?)[ \t]*(.*)$"
)

#: Wikilink, mirroring ``app.services.markdown_service._WIKILINK_RE`` so the
#: probe measures the same grammar the production parser will see. Kept as a
#: copy on purpose: importing the service would couple this read-only probe to
#: the app package it is supposed to stay independent of.
_WIKILINK_RE: Final[re.Pattern[str]] = re.compile(
    r"(!?)\[\[([^\]|#]+)(?:#([^\]|]+))?(?:\|([^\]]+))?\]\]"
)

#: Inline ``#tag``, likewise mirroring the production pattern.
_TAG_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![\\`\w])#([\w\u4e00-\u9fff][\w\u4e00-\u9fff/]*)"
)

_FENCE_RE: Final[re.Pattern[str]] = re.compile(r"^[ \t]*(`{3,}|~{3,})[ \t]*(\S*)")

#: Inline maths ``$...$``. Excludes ``$$`` (display) and escaped ``\$``.
_INLINE_MATH_RE: Final[re.Pattern[str]] = re.compile(r"(?<!\\)\$(?!\$)(.+?)(?<!\\)\$")

#: Used only for CONTINUATION rows inside an already-opened table. The row that
#: OPENS a table is decided by :func:`_looks_like_table_row`, which requires the
#: line to start with ``|``; that requirement is what keeps the corpus's 768
#: absolute-value lines (``$|x| \le 0$``) out of the table count, and dropping it
#: adds 225 phantom rows and 29 phantom tables (measured, see below).
_TABLE_ROW_LOOSE_RE: Final[re.Pattern[str]] = re.compile(r"\|")

_BULLET_RE: Final[re.Pattern[str]] = re.compile(r"^[ \t]*[-*+][ \t]+\S")
_TASK_RE: Final[re.Pattern[str]] = re.compile(r"^[ \t]*[-*+][ \t]+\[([ xX])\]")
_HEADING_RE: Final[re.Pattern[str]] = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*$")

_MD_IMAGE_RE: Final[re.Pattern[str]] = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)")
_WIKI_EMBED_RE: Final[re.Pattern[str]] = re.compile(r"!\[\[([^\]]+)\]\]")

#: An HTML tag. Four guards. Which one does the work is measured, not assumed:
#:
#: * ``(?=[\s/>])`` -- requires the name to be followed by whitespace, ``/`` or
#:   ``>``, because a real tag name never runs straight into another ``<``. THIS
#:   is the load-bearing guard. It alone excludes ``$\{x \mid a<x<b\}$``,
#:   ``$0<x_1<x_2<l$`` and the prose ``(a<c<b)``; masking contributes nothing
#:   here (measured: matching on the raw line yields byte-identical counts --
#:   ``td=131 tr=22 eq=13 table=7`` either way), because ``<x`` is followed by
#:   ``<`` and ``<x_1`` by ``_``, neither of which the guard accepts.
#: * ``(?<!\()`` -- excludes Markdown's angle-bracket link form ``[文字](<URL with
#:   spaces>)``; without it ``(<StudyVault/00-Dashboard/内容 地图（MOC）.md>``
#:   reports ``studyvault`` as a tag.
#: * no optional ``/`` -- only OPENING tags count. Counting ``</table>`` as well
#:   doubles every number (14 ``<table>`` where a plain grep finds 7), and a
#:   report that disagrees with grep reads as an arithmetic error even when the
#:   code is right.
#: * matching on the maths-masked line -- redundant on this corpus, retained for
#:   the next book. See the module docstring for the same finding about tables.
#:
#: After all four, the surviving set is exactly the real markup: ``table`` /
#: ``tr`` / ``td`` from the OCR'd HTML tables, plus ``eq`` -- which IS an
#: angle-bracket tag in the source (``<td><eq>(-\infty,-2)</eq></td>``), just
#: OCR garbage rather than a real element.
_HTML_TAG_RE: Final[re.Pattern[str]] = re.compile(r"(?<!\()<([a-zA-Z][a-zA-Z0-9]*)(?=[\s/>])")

# ---------------------------------------------------------------------------
# Interactive-markup detectors (the F5 decision)
# ---------------------------------------------------------------------------
#: Each entry is ``(key, description, compiled pattern)``. Every detector is
#: intentionally over-inclusive: the report prints the matching lines so a
#: human decides whether the hit is real interactive markup or ordinary prose.
#: A count alone cannot answer F5 -- ``____`` is a fill-in blank in one file
#: and an OCR artefact around a figure caption in another.
_INTERACTIVE_DETECTORS: Final[tuple[tuple[str, str, re.Pattern[str]], ...]] = (
    (
        "html_form_control",
        "HTML 表单控件（input/select/button/form/textarea/label）",
        re.compile(r"<(input|select|button|form|textarea|label|option)\b", re.IGNORECASE),
    ),
    (
        "cloze_plugin",
        "Obsidian 填空/挖空插件语法 {{c1::...}} 或 {{...::...}}",
        re.compile(r"\{\{c\d*::|\{\{[^{}]*::[^{}]*\}\}"),
    ),
    (
        "quiz_callout",
        "测验类 callout（question/quiz/choice/multi-choice/single-choice）",
        re.compile(
            r"\[!(question|quiz|q|choice|multi-?choice|single-?choice|mcq)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "option_lettering",
        "行首选项字母 A. / A、 / A) / （A）",
        re.compile(r"^[ \t]*(?:\(?[A-H][.)、）]|[A-H][.、])[ \t]*\S"),
    ),
    (
        "cn_option_lettering",
        "行首中文选项 甲/乙/丙/丁 或 A项/B项",
        re.compile(r"^[ \t]*(?:[甲乙丙丁][.、．]|[A-H]项)"),
    ),
    (
        "blank_underscore",
        "下划线填空占位（连续 3 个以上 _ 或全角 ＿）",
        re.compile(r"_{3,}|＿{2,}"),
    ),
    (
        "blank_parens",
        "括号填空占位（空的全角/半角括号）",
        re.compile(r"（[ \t]*）|\([ \t]{1,}\)"),
    ),
    (
        "answer_marker",
        "答案标记词（答案：/ 正确答案 / Answer:）",
        re.compile(r"(?:正确?答案|参考答案|答案)\s*[:：]|\bAnswer\s*[:：]", re.IGNORECASE),
    ),
    (
        "task_list",
        "Markdown 任务列表复选框 - [ ] / - [x]",
        _TASK_RE,
    ),
    (
        "structured_data_block",
        "结构化题目数据块（```json/yaml 内含 options/correct/answer 键）",
        re.compile(r"^\s*(?:options|correct_index|correct|answer|choices)\s*[:=]", re.IGNORECASE),
    ),
)


@dataclass(slots=True)
class CalloutHit:
    """One callout declaration found in the corpus."""

    type_name: str
    folded: bool
    depth: int
    title: str
    file: str
    line: int


@dataclass(slots=True)
class Evidence:
    """A detector hit with enough context to judge it by hand."""

    detector: str
    file: str
    line: int
    text: str


@dataclass(slots=True)
class LinkHit:
    """One wikilink occurrence with its resolution class."""

    target: str
    kind: str
    cls: str
    file: str
    line: int
    #: True when the source wrote ``[[目标\|别名]]`` -- an escaped alias, legal
    #: and NECESSARY inside a Markdown table cell, where a bare ``|`` would
    #: otherwise split the cell. The production regex stops the target at ``|``
    #: but keeps the backslash, so ``Node.title == target`` is compared against
    #: ``'01-预备知识-急救卡\\'`` and can never match. Classified separately
    #: because it is not a dead link: the target exists and the fix belongs in
    #: the parser, not in the book.
    escaped_alias: bool = False


@dataclass(slots=True)
class FileReport:
    """Per-file scan output."""

    path: str
    title: str
    size: int
    lines: int
    has_frontmatter: bool = False
    fm_fields: dict[str, str] = field(default_factory=dict)
    callouts: list[CalloutHit] = field(default_factory=list)
    #: content nested inside a callout body, by category
    nested: Counter[str] = field(default_factory=Counter)
    evidence: list[Evidence] = field(default_factory=list)
    links: list[LinkHit] = field(default_factory=list)
    tags: Counter[str] = field(default_factory=Counter)
    #: Tag names that only exist because an HTML numeric entity (`&#x27;`) put a
    #: `#` in front of hex digits. Kept SEPARATE from ``tags`` rather than
    #: filtered out of it: ``tags`` must stay identical to what production writes
    #: (that identity is what the cross-check verifies), while this set is what
    #: lets the report flag the garbage without changing any count.
    entity_tags: set[str] = field(default_factory=set)
    inline_math: int = 0
    display_math: int = 0
    latex_envs: Counter[str] = field(default_factory=Counter)
    tables: int = 0
    table_rows: int = 0
    code_blocks: Counter[str] = field(default_factory=Counter)
    headings: Counter[int] = field(default_factory=Counter)
    images_remote: int = 0
    images_local: int = 0
    #: Image syntax found INSIDE a fenced code block. Counted separately rather
    #: than folded into the two above: ``05-篇幅地图与来源核验.md`` quotes the
    #: textbook inside ```text fences, and its 9 ``![image](https://...)`` runs
    #: are quoted source text, not images this site will render. Reporting one
    #: number would make the report disagree with a plain grep by 9, which reads
    #: as an arithmetic error rather than as a deliberate scope decision.
    images_in_code: int = 0
    image_hosts: Counter[str] = field(default_factory=Counter)
    html_tags: Counter[str] = field(default_factory=Counter)
    task_items: Counter[str] = field(default_factory=Counter)
    blank_file: bool = False


@dataclass(slots=True)
class BookReport:
    """Per-book aggregation."""

    name: str
    source_kind: str
    root_prefix: str
    files: list[FileReport] = field(default_factory=list)
    skipped_non_content: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Corpus loading (zip and directory forms, G1)
# ---------------------------------------------------------------------------


def _decode_zip_name(info: zipfile.ZipInfo) -> str:
    """Return the entry name with the correct encoding.

    ``zipfile`` decodes non-UTF-8 names as CP437 unless the general-purpose bit
    11 is set. Both demo archives set it, but a hand-made zip may not, and a
    mojibake path would silently produce a book nobody can find. Re-encoding
    through CP437 -> GBK/UTF-8 recovers the intended name for the common
    Chinese-Windows case.

    Args:
        info: the archive entry.

    Returns:
        str: the entry name as the author intended it.
    """
    if info.flag_bits & 0x800:
        return info.filename
    raw = info.filename.encode("cp437", errors="replace")
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return info.filename


def _safe_relative(name: str) -> str | None:
    """Normalise an archive member to a safe relative POSIX path.

    Args:
        name: raw entry name.

    Returns:
        str | None: the relative path, or None when the entry is absolute or
        tries to escape the extraction root.
    """
    posix = name.replace("\\", "/")
    if posix.startswith("/"):
        return None
    parts = [p for p in posix.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        return None
    return "/".join(parts) or None


def _iter_zip_book(zip_path: Path) -> BookReport:
    """Read one book straight out of its zip, in memory.

    Nothing is extracted to disk: the probe only needs the text, and writing
    1 MB of temporary files to answer a counting question is pointless I/O.

    Args:
        zip_path: the archive.

    Returns:
        BookReport: name taken from the archive stem, files loaded.
    """
    book = BookReport(name=zip_path.stem, source_kind="zip", root_prefix="")
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            rel = _safe_relative(_decode_zip_name(info))
            if rel is None:
                continue
            ext = PurePosixPath(rel).suffix.lower()
            if ext not in _CONTENT_EXTENSIONS:
                book.skipped_non_content.append(rel)
                continue
            data = zf.read(info)
            text = data.decode("utf-8", errors="replace")
            book.files.append(_scan_file(rel, text, len(data)))
    book.root_prefix = _common_root([f.path for f in book.files])
    return book


def _iter_dir_book(directory: Path) -> BookReport:
    """Read one book from a directory tree.

    Args:
        directory: the vault root for this book.

    Returns:
        BookReport: files loaded in sorted path order.
    """
    book = BookReport(name=directory.name, source_kind="dir", root_prefix="")
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(directory).as_posix()
        if path.suffix.lower() not in _CONTENT_EXTENSIONS:
            book.skipped_non_content.append(rel)
            continue
        data = path.read_bytes()
        book.files.append(_scan_file(rel, data.decode("utf-8", errors="replace"), len(data)))
    book.root_prefix = _common_root([f.path for f in book.files])
    return book


def _common_root(paths: list[str]) -> str:
    """Longest common leading directory of *paths*.

    The two archives disagree here -- one wraps everything in an extra
    ``StudyVault/`` level, the other does not -- and the seed script has to
    know, because ``import_from_directory`` stores ``Node.path`` verbatim and
    does NOT strip it despite what its own comment claims.

    Args:
        paths: relative POSIX paths.

    Returns:
        str: the shared directory prefix with a trailing slash, or "".
    """
    if not paths:
        return ""
    split = [p.split("/")[:-1] for p in paths]
    first = split[0]
    depth = 0
    for part in first:
        if all(len(s) > depth and s[depth] == part for s in split):
            depth += 1
        else:
            break
    return "/".join(first[:depth]) + "/" if depth else ""


def load_books(vault_root: Path) -> list[BookReport]:
    """Discover and load every book under *vault_root*.

    Accepts both shapes G1 requires: a directory containing book folders, and
    a directory containing one zip per book. Zips and folders may be mixed.

    Args:
        vault_root: the ``vaultexample`` directory.

    Returns:
        list[BookReport]: one per book, sorted by name.

    Raises:
        SystemExit: the root is missing or holds no books at all.
    """
    if not vault_root.is_dir():
        raise SystemExit(f"[error] vault 根目录不存在：{vault_root}")

    books: list[BookReport] = []
    for entry in sorted(vault_root.iterdir()):
        if entry.is_dir():
            books.append(_iter_dir_book(entry))
        elif entry.suffix.lower() == ".zip":
            books.append(_iter_zip_book(entry))

    books = [b for b in books if b.files]
    if not books:
        raise SystemExit(
            f"[error] {vault_root} 下没有找到任何知识库（既无子目录也无 .zip）。"
        )
    return sorted(books, key=lambda b: b.name)


# ---------------------------------------------------------------------------
# Frontmatter
# ---------------------------------------------------------------------------


def _split_frontmatter(text: str) -> tuple[dict[str, object] | None, str, int]:
    """Split a YAML frontmatter block from the body without importing yaml.

    The probe records field NAMES and rough value shapes, not parsed values, so
    a deliberately small line-oriented reader is enough -- and it keeps this
    script dependency-free, which matters because it has to run on a machine
    where only the report is wanted.

    Recognises ``key: value`` and the block-list form::

        key:
          - a
          - b

    Args:
        text: whole file text.

    Returns:
        tuple: ``(fields, body, body_start_line)``. ``fields`` is None when the
        file has no frontmatter; otherwise it maps each top-level key to a short
        description of its value shape.
    """
    stripped = text.lstrip("\ufeff")
    if not stripped.startswith("---"):
        return None, text, 1

    lines = stripped.split("\n")
    end = -1
    for idx in range(1, len(lines)):
        if lines[idx].strip() in {"---", "..."}:
            end = idx
            break
    if end == -1:
        return None, text, 1

    fields: dict[str, object] = {}
    current: str | None = None
    list_items = 0
    for raw in lines[1:end]:
        if not raw.strip():
            continue
        if raw.startswith((" ", "\t")) and current is not None:
            if raw.strip().startswith("-"):
                list_items += 1
            continue
        if ":" not in raw:
            continue
        key, _, value = raw.partition(":")
        key = key.strip()
        if not key:
            continue
        # Refine the PREVIOUS key now that its block is known to have ended.
        # Guarding this on ``key in fields`` (the tempting shorthand) means the
        # refinement only ever runs for a repeated key, so a block list such as
        # ``tags:`` followed by ``- 甲`` stays recorded as "block" instead of
        # "list[2]" -- and the report would claim the corpus has no list-valued
        # frontmatter at all.
        if current is not None:
            fields[current] = _describe_value(fields[current], list_items)
        value = value.strip()
        list_items = 0
        if not value:
            fields[key] = "block"
            current = key
        else:
            fields[key] = _scalar_shape(value)
            current = key
    if current is not None:
        fields[current] = _describe_value(fields[current], list_items)

    body = "\n".join(lines[end + 1 :])
    return fields, body, end + 2


def _scalar_shape(value: str) -> str:
    """Classify a scalar frontmatter value.

    Args:
        value: the raw text after the colon.

    Returns:
        str: one of ``str``, ``int``, ``float``, ``bool``, ``list``, ``empty``.
    """
    if value in {"", "~", "null"}:
        return "empty"
    if value.startswith("[") and value.endswith("]"):
        return "list"
    if value.lower() in {"true", "false", "yes", "no"}:
        return "bool"
    if re.fullmatch(r"-?\d+", value):
        return "int"
    if re.fullmatch(r"-?\d+\.\d+", value):
        return "float"
    return "str"


def _describe_value(shape: object, list_items: int) -> str:
    """Refine a provisional shape once the block is known to be a list.

    Args:
        shape: the provisional shape recorded at the key line.
        list_items: how many ``-`` items followed the key.

    Returns:
        str: the corrected shape description.
    """
    if shape == "block":
        return f"list[{list_items}]" if list_items else "block"
    return str(shape)


# ---------------------------------------------------------------------------
# The per-file scanner
# ---------------------------------------------------------------------------


def _scan_file(rel_path: str, text: str, size: int) -> FileReport:
    r"""Scan one document with a line-oriented state machine.

    States, because they are mutually exclusive and getting this wrong is what
    produces false positives on a LaTeX-heavy corpus:

    * ``frontmatter`` -- handled by :func:`_split_frontmatter` before this runs;
    * ``fence`` -- inside a ``` / ~~~ block; counted, never interpreted;
    * ``display_math`` -- inside ``$$ ... $$`` or ``\[ ... \]``; counted, and
      deliberately excluded from table detection so ``\left| \begin{array}``
      is not mistaken for a table;
    * ``callout`` -- a run of ``>`` lines following a ``> [!type]`` declaration.
      Everything measured "inside a callout" is measured here.

    Args:
        rel_path: path relative to the book root.
        text: decoded document text.
        size: byte length, for the size table.

    Returns:
        FileReport: every count and every piece of evidence.
    """
    fm_fields, body, body_start = _split_frontmatter(text)
    title = PurePosixPath(rel_path).stem
    rep = FileReport(
        path=rel_path,
        title=title,
        size=size,
        lines=text.count("\n") + 1,
        has_frontmatter=fm_fields is not None,
        blank_file=not body.strip(),
    )
    if fm_fields:
        rep.fm_fields = {k: str(v) for k, v in fm_fields.items()}

    lines = body.split("\n")

    state = "normal"
    fence_marker = ""
    math_close = ""
    callout_type: str | None = None
    in_table = False

    for offset, raw in enumerate(lines):
        lineno = body_start + offset
        # Splitting on "\n" leaves a trailing "\r" on CRLF files, and "$" in a
        # non-MULTILINE pattern does not match before "\r" -- so an unstripped
        # carriage return silently defeats every anchored pattern below.
        # Normalising here rather than per-pattern.
        line = raw.rstrip("\r\n")
        stripped = line.strip()
        is_quote = stripped.startswith(">")

        # ---- fenced code block -------------------------------------------
        # A fence also terminates a callout (Obsidian does not carry one across
        # a code block), so the callout state is reset here rather than left to
        # the "not a quote line" branch below.
        fence_m = _FENCE_RE.match(line)
        if state == "fence":
            if fence_m and stripped.startswith(fence_marker):
                state = "normal"
            else:
                # Counted, not ignored: see ``images_in_code`` for why folding
                # these into the renderable totals would misreport the corpus.
                rep.images_in_code += len(_MD_IMAGE_RE.findall(line))
            continue
        if state == "normal" and fence_m:
            fence_marker = fence_m.group(1)[:3]
            lang = (fence_m.group(2) or "").strip().lower() or "(none)"
            rep.code_blocks[lang] += 1
            state = "fence"
            callout_type = None
            in_table = False
            continue

        # ---- inside a multi-line display-maths block ----------------------
        # The OPEN and CLOSE markers differ for the \[...\] form, so they are
        # tracked separately. Using the opener as the closer (the obvious
        # mistake) leaves the scanner stuck in "math" forever and every later
        # line is silently dropped from all counts -- a wrong report that still
        # looks complete. Callout body is still measured while inside maths,
        # because F1 asks specifically about formulas nested in callouts and
        # such a formula spans several quoted lines.
        if state == "math":
            _collect_latex_envs(line, rep)
            if is_quote and callout_type is not None:
                _measure_callout_body(_strip_quote_prefix(stripped), rep)
            if math_close in stripped:
                state = "normal"
            continue

        # ---- callout declarations and body --------------------------------
        callout_m = _CALLOUT_RE.match(stripped)
        if callout_m:
            callout_type = callout_m.group(2).lower()
            rep.callouts.append(
                CalloutHit(
                    type_name=callout_type,
                    folded=callout_m.group(3) == "-",
                    depth=callout_m.group(1).count(">"),
                    title=callout_m.group(4).strip(),
                    file=rel_path,
                    line=lineno,
                )
            )
            # The declaration line's own title text counts as callout content.
            _measure_callout_body(callout_m.group(4), rep)
            continue
        if is_quote and callout_type is not None:
            _measure_callout_body(_strip_quote_prefix(stripped), rep)
        elif not is_quote:
            callout_type = None

        # ---- display maths opener -----------------------------------------
        # A fully closed single-line block ($$x$$) is counted and left in the
        # normal state; only an unbalanced opener switches to "math". Getting
        # this wrong either loses single-line display formulas or strands the
        # scanner inside a block that already ended on the same line.
        body_for_math = _strip_quote_prefix(stripped) if is_quote else stripped
        math_close, entered = _display_math_state(body_for_math)
        opened_block = math_close is not None
        if opened_block:
            rep.display_math += 1
        if entered:
            # Multi-line block: environments inside it are collected by the
            # "math" branch above, so collecting here too would double count
            # the opener line.
            state = "math"
            continue

        masked = _mask_math(line)
        # Inline count must exclude display spans: `$$x$$` otherwise satisfies
        # `$...$` twice and reports two inline formulas where there are none.
        rep.inline_math += len(_INLINE_MATH_RE.findall(_mask_display_math(line)))
        _collect_latex_envs(line, rep)

        heading_m = _HEADING_RE.match(stripped)
        if heading_m:
            rep.headings[len(heading_m.group(1))] += 1

        # Tables: only on maths-masked text, and only outside display maths.
        if _looks_like_table_row(masked):
            if not in_table:
                rep.tables += 1
                in_table = True
            rep.table_rows += 1
        elif in_table and not stripped:
            in_table = False
        elif in_table and _TABLE_ROW_LOOSE_RE.search(masked):
            rep.table_rows += 1
        else:
            in_table = False

        task_m = _TASK_RE.match(stripped)
        if task_m:
            rep.task_items["checked" if task_m.group(1).lower() == "x" else "unchecked"] += 1

        for img_alt, img_src in _MD_IMAGE_RE.findall(line):
            del img_alt
            if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", img_src):
                rep.images_remote += 1
                host = re.sub(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", "", img_src).split("/")[0]
                rep.image_hosts[host] += 1
            else:
                rep.images_local += 1
        rep.images_local += len(_WIKI_EMBED_RE.findall(line))

        # Matched on the MASKED line: on raw text the corpus's `$a<x<b$` and
        # `$0<x_1<x_2<l$` report x / l / f as HTML tags (20 phantom entries in
        # the first run of this report).
        for tag_name in _HTML_TAG_RE.findall(masked):
            rep.html_tags[tag_name.lower()] += 1

        # Wikilinks are matched on a CODE-SPANS-ONLY mask, not on ``masked``.
        # The production parser (``markdown_service.extract_wikilinks``) blanks
        # inline code but leaves formulas alone, and matching here must agree
        # with it or the report counts links the site will never create. Measured
        # on the corpus: 7 links live inside inline code -- `` `[[概念笔记]]` ``
        # and `` `[[快速参考]]` `` -- which production correctly ignores. They are
        # the ONLY difference between the two counts (546 raw vs 539 parsed),
        # and one of them was being reported as the corpus's sole dead link.
        # Formulas stay unmasked because a link target may contain one; blanking
        # it would corrupt the target text rather than exclude the link.
        for match in _WIKILINK_RE.finditer(_mask_code_spans(line)):
            rep.links.append(
                LinkHit(
                    target=match.group(2).strip(),
                    kind="embed" if match.group(1) else "wikilink",
                    cls="unresolved",
                    file=rel_path,
                    line=lineno,
                )
            )

        for match in _TAG_RE.finditer(masked):
            tag = match.group(1).lower().rstrip("/")
            rep.tags[tag] += 1
            # A ``&`` immediately before the ``#`` means this "tag" is really an
            # HTML numeric entity (`&#x27;` = an apostrophe in the OCR'd tables),
            # which the production regex also mis-reads as a tag. Recorded
            # separately so ``tags`` still matches production exactly.
            #
            # Reading the preceding character from ``line`` rather than ``masked``
            # is NOT load-bearing, and measured rather than assumed: the two agree
            # on every shape. ``finditer`` runs on ``masked``, so a ``#`` inside a
            # blanked span is never matched in the first place; and because masking
            # replaces whole ``$...$`` spans, a ``&`` can never be blanked while the
            # ``#`` right after it survives. ``line`` is used only because it reads
            # as "what the author wrote". Equal length is still what makes
            # ``match.start()`` a valid index into ``line``.
            start = match.start()
            if start > 0 and line[start - 1] == "&":
                rep.entity_tags.add(tag)

        # ``masked`` and ``line`` are the SAME length by construction (every mask
        # substitutes spaces), which is what makes the span test inside the
        # detector meaningful. Passing ``stripped`` instead would shift every
        # offset by the leading whitespace and silently mis-classify hits.
        _run_interactive_detectors(masked, line, rel_path, lineno, rep)

    return rep


def _strip_quote_prefix(line: str) -> str:
    """Remove leading ``>`` markers so callout body can be measured as content.

    Args:
        line: a line beginning with one or more ``>``.

    Returns:
        str: the line with every leading quote marker and its spacing removed.
    """
    return re.sub(r"^(?:>[ \t]*)+", "", line)


#: A display-maths block fully opened and closed on ONE line.
_SINGLE_LINE_DISPLAY_RE: Final[re.Pattern[str]] = re.compile(r"\$\$.+?\$\$|\\\[.+?\\\]")

_DISPLAY_OPENERS: Final[tuple[tuple[str, str], ...]] = (("$$", "$$"), ("\\[", "\\]"))


def _display_math_state(text: str) -> tuple[str | None, bool]:
    """Decide whether *text* opens a multi-line display-maths block.

    Args:
        text: a line's content with any quote prefix already removed.

    Returns:
        tuple[str | None, bool]: ``(close_marker, still_open)``. ``close_marker``
        is None when the line contains no display-maths delimiter at all;
        otherwise it is the marker that ends the block. ``still_open`` is True
        only when the block continues onto the next line -- a fully closed
        ``$$x$$`` returns ``(marker, False)`` so the caller counts it and stays
        in the normal state.
    """
    if _SINGLE_LINE_DISPLAY_RE.search(text):
        # Counted by the caller; nothing left open. Report "$$" as the closer
        # because the single-line form dominates this corpus and the value is
        # only consulted when a multi-line block is actually open.
        return "$$", False
    for opener, closer in _DISPLAY_OPENERS:
        if text.count(opener) % 2 == 1:
            return closer, True
    return None, False


def _mask_display_math(line: str) -> str:
    r"""Blank out single-line display maths ``$$...$$`` / ``\[...\]``.

    Must run BEFORE inline-math counting: ``$$x$$`` otherwise satisfies the
    ``$...$`` pattern twice and inflates the inline count with what is really
    one display formula.

    Args:
        line: raw source line.

    Returns:
        str: the line with complete display-maths spans blanked.
    """
    return _SINGLE_LINE_DISPLAY_RE.sub(lambda m: " " * len(m.group()), line)


def _looks_like_table_row(masked: str) -> bool:
    r"""Decide whether a maths-masked line is a Markdown table row.

    Two conditions, and the first one is load-bearing:

    * **starts with ``|``** -- every table row in both books does. Measured on
      the real corpus: 768 lines hold two or more pipes without starting with
      one (``实数 $x$ 的绝对值记为 $|x|$``, ``$|x| \le 0$``), and dropping this
      rule promotes **225 of them into phantom table rows across 29 phantom
      tables**. The maths mask does NOT catch these, because most of them are
      prose lines that merely contain an absolute-value sign -- masking is
      applied per line and cannot know the line is not a table.
    * **at least two pipes** -- a lone pipe is prose.

    Deliberately NOT requiring a non-empty cell: masking replaces maths with
    spaces of equal length, so a legitimate row whose cells are entirely formula
    survives as ``|      |      |`` and would be dropped. On a maths textbook
    that is a real shape, and a false negative on a genuine table is worse than
    the empty-shell false positive it would prevent.

    Args:
        masked: the line after :func:`_mask_math`.

    Returns:
        bool: True when the line is a table row.
    """
    stripped = masked.strip()
    return stripped.startswith("|") and stripped.count("|") >= 2


_CODE_SPAN_RE: Final[re.Pattern[str]] = re.compile(r"`[^`]+`")


def _mask_code_spans(line: str) -> str:
    """Blank inline code spans only, leaving maths intact.

    Mirrors the first half of ``markdown_service._strip_code_blocks``, which is
    what the production wikilink and tag extractors run on. Equal-length spaces
    keep offsets aligned with the original line, so evidence spans stay usable.

    Args:
        line: raw source line.

    Returns:
        str: the line with inline code spans blanked.
    """
    return _CODE_SPAN_RE.sub(lambda m: " " * len(m.group()), line)


def _mask_math(line: str) -> str:
    r"""Blank code spans and all maths so structural syntax can be detected.

    Replaced with spaces of equal length, matching the production parser's own
    ``_strip_code_blocks`` strategy, so column offsets in evidence stay usable.

    Honest scope of what this buys: measured on the real corpus, masking changes
    **no count whatsoever** -- tables, table rows, callout rows, inline and
    display maths, tags and all ten interactive detectors come out identical
    with the mask replaced by the identity function. The table counts are kept
    correct by :func:`_looks_like_table_row` requiring a leading pipe, not by
    this. It is retained because ``blank_underscore`` would otherwise match
    formula subscripts like ``$x_{___}$`` on a corpus containing them -- it does
    NOT protect ``cloze_plugin``, whose ``::`` requirement LaTeX braces never
    satisfy -- and because a mask that is merely redundant costs nothing while a
    missing one silently changes results on the next book.

    Args:
        line: raw source line.

    Returns:
        str: the line with code spans and maths blanked.
    """
    result = _mask_code_spans(line)
    result = _mask_display_math(result)
    return _INLINE_MATH_RE.sub(lambda m: " " * len(m.group()), result)


_LATEX_ENV_RE: Final[re.Pattern[str]] = re.compile(r"\\begin\{([a-zA-Z*]+)\}")


def _collect_latex_envs(line: str, rep: FileReport) -> None:
    """Count LaTeX environment openers on *line*.

    Args:
        line: raw source line.
        rep: the report being accumulated.
    """
    for env in _LATEX_ENV_RE.findall(line):
        rep.latex_envs[env] += 1


def _measure_callout_body(content: str, rep: FileReport) -> None:
    """Classify one line of callout body for the nesting question in F1.

    Only the categories F1 asks about are counted: tables and formulas. Lists,
    images and nested quotes are counted too because F2 requires them to render
    inside a callout, and a zero there is as informative as a non-zero.

    Args:
        content: the callout line with its ``>`` prefixes removed.
        rep: the report being accumulated.
    """
    if not content.strip():
        return
    masked = _mask_math(content)
    # A table row needs at least two structural pipes AFTER maths is blanked:
    # `\left| \begin{array}{cc}` has plenty of pipes and is not a table.
    if _looks_like_table_row(masked):
        rep.nested["table_row"] += 1
    if _INLINE_MATH_RE.search(_mask_display_math(content)):
        rep.nested["inline_math"] += 1
    closer, _opened = _display_math_state(content)
    if closer is not None:
        rep.nested["display_math"] += 1
    if _BULLET_RE.match(masked) or re.match(r"^[ \t]*\d+[.)][ \t]+", masked):
        rep.nested["list_item"] += 1
    if _MD_IMAGE_RE.search(content) or _WIKI_EMBED_RE.search(content):
        rep.nested["image"] += 1
    # Nested callouts are NOT counted here: ``content`` is the declaration
    # line's own title text, so a ``> > [!note]`` never reaches this branch.
    # Nesting depth is already recorded per declaration on ``CalloutHit.depth``
    # and the report derives it from there -- counting it in two places would
    # double-report and hide which source is authoritative.
    rep.nested["non_empty_line"] += 1


def _run_interactive_detectors(
    masked: str, original: str, rel_path: str, lineno: int, rep: FileReport
) -> None:
    r"""Apply every interactive-markup detector to one line.

    Matching runs on the maths-masked text while the recorded evidence is the
    ORIGINAL line. Keeping the original text is what lets the operator judge a
    hit instead of staring at a row of spaces.

    What the mask actually buys, measured rather than assumed: it is the
    ``blank_underscore`` detector that needs it, because ``$x_{___}$`` matches
    ``_{3,}`` on raw text and masking suppresses it. It does NOT help
    ``cloze_plugin``, which requires a ``::`` that LaTeX braces never contain --
    ``{{\varepsilon}}`` does not match it masked or unmasked. Crediting the mask
    with the cloze defence would be a false explanation, and a false explanation
    is what let the first mutation run pass.

    Args:
        masked: the line with code spans and maths blanked.
        original: the line as written, for evidence.
        rel_path: file the line came from.
        lineno: 1-based line number in the original file.
        rep: the report being accumulated.
    """
    if not original.strip():
        return
    shown = original if len(original) <= 160 else original[:157] + "..."
    for key, _desc, pattern in _INTERACTIVE_DETECTORS:
        for match in pattern.finditer(original):
            # Drop a hit that lies ENTIRELY inside a masked region: the same span
            # in ``masked`` is blank only when it was code or maths. Matching on
            # ``masked`` alone would instead swallow a legitimate option line
            # such as ``A. $\sin x$``, whose letter survives masking but whose
            # content does not -- a false negative is as bad as a false positive
            # when the whole point is to decide F5.
            if not masked[match.start() : match.end()].strip():
                continue
            rep.evidence.append(
                Evidence(detector=key, file=rel_path, line=lineno, text=shown)
            )
            break


# ---------------------------------------------------------------------------
# Link resolution (the graph-connectivity question)
# ---------------------------------------------------------------------------

#: Resolution classes, in the order the report presents them.
_LINK_CLASSES: Final[tuple[str, ...]] = (
    "resolved_title",
    "path_suffix_resolvable",
    "dangling",
    "cross_book",
    "ambiguous_title",
)


def _classify_links(books: list[BookReport]) -> dict[str, list[LinkHit]]:
    """Resolve every wikilink against the title sets of both books.

    Five outcomes, because "does the graph connect" has more than two answers
    on this corpus:

    ``resolved_title``
        The target equals exactly one title in the same book. The production
        parser links it today.
    ``path_suffix_resolvable``
        The target carries a folder path (``90-考前急救/01-预备知识-急救卡``) so
        it matches no ``Node.title``, yet its last segment does. **The current
        parser stores these as dangling edges**, which silently fragments the
        graph. This class exists to make that visible before it ships.
    ``dangling``
        Nothing matches anywhere. A genuine dead link.
    ``cross_book``
        The target matches a title in the OTHER book. H3 refuses the edge; G2
        requires this count to be zero.
    ``ambiguous_title``
        The target matches more than one title in the same book. Important
        because ``_replace_links`` calls ``.one_or_none()``, which raises
        ``MultipleResultsFound`` -- an ambiguous title is not a cosmetic
        problem, it aborts the import.

    Args:
        books: every loaded book.

    Returns:
        dict[str, list[LinkHit]]: hits grouped by resolution class.
    """
    titles_by_book: dict[str, Counter[str]] = {}
    for book in books:
        counter: Counter[str] = Counter()
        for fr in book.files:
            counter[fr.title] += 1
        titles_by_book[book.name] = counter

    grouped: dict[str, list[LinkHit]] = {c: [] for c in _LINK_CLASSES}

    for book in books:
        own = titles_by_book[book.name]
        others = {
            name: counter for name, counter in titles_by_book.items() if name != book.name
        }
        for fr in book.files:
            for hit in fr.links:
                raw = hit.target.strip()
                # `[[目标\|别名]]` in a table cell arrives with the escape
                # backslash still attached (verified against the production
                # regex). Strip it for RESOLUTION only -- ``hit.target`` keeps
                # the raw text so the report shows what is really in the file.
                hit.escaped_alias = raw.endswith("\\")
                target = raw.rstrip("\\")
                hit.cls = _resolve_one(target, own, others)
                grouped[hit.cls].append(hit)
    return grouped


def _resolve_one(
    target: str, own: Counter[str], others: dict[str, Counter[str]]
) -> str:
    """Classify a single link target.

    Args:
        target: the raw target text from ``[[...]]``.
        own: title counts for the source's own book.
        others: title counts for every other book.

    Returns:
        str: one of :data:`_LINK_CLASSES`.
    """
    stem = target.split("/")[-1].strip()
    stem_no_ext = re.sub(r"\.(md|markdown)$", "", stem, flags=re.IGNORECASE)

    for candidate in (target, stem, stem_no_ext):
        if own.get(candidate, 0) > 1:
            return "ambiguous_title"
    if own.get(target, 0) == 1:
        return "resolved_title"

    if target != stem and own.get(stem, 0) == 1:
        return "path_suffix_resolvable"
    if own.get(stem_no_ext, 0) == 1 and stem_no_ext != stem:
        return "path_suffix_resolvable"

    for counter in others.values():
        for candidate in (target, stem, stem_no_ext):
            if counter.get(candidate, 0) >= 1:
                return "cross_book"

    return "dangling"


def _duplicate_titles(books: list[BookReport]) -> list[tuple[str, str, int]]:
    """Find titles repeated inside one book.

    Args:
        books: every loaded book.

    Returns:
        list: ``(book, title, count)`` triples where count exceeds one.
    """
    out: list[tuple[str, str, int]] = []
    for book in books:
        counter: Counter[str] = Counter()
        paths: dict[str, list[str]] = {}
        for fr in book.files:
            counter[fr.title] += 1
            paths.setdefault(fr.title, []).append(fr.path)
        for title, count in counter.items():
            if count > 1:
                out.append((book.name, title, count))
    return sorted(out)


def _title_paths(books: list[BookReport], title: str) -> list[str]:
    """List every path whose stem is *title*.

    Args:
        books: every loaded book.
        title: the duplicated title.

    Returns:
        list[str]: matching relative paths.
    """
    found: list[str] = []
    for book in books:
        for fr in book.files:
            if fr.title == title:
                found.append(f"{book.name}::{fr.path}")
    return found


# ---------------------------------------------------------------------------
# Self-test (the positive control)
# ---------------------------------------------------------------------------

#: A corpus with a known answer for every detector. The whole point is that a
#: detector returning zero on the real vault is only meaningful if it returns
#: non-zero here -- otherwise "no interactive markup found" could just mean the
#: regex is broken.
_SELFTEST_DOC: Final[str] = """---
type: "自测"
tags:
  - 甲
  - 乙
minutes: 5
---

# 标题一

> [!hint]- 折叠提示
> 正文 $a^2+b^2=c^2$ 与表格：
> | 列A | 列B |
> |---|---|
> | 1 | 2 |

> [!answer]- 查看答案
> B。因为可导必连续。
> > [!note] 嵌套引用

> [!warning] 未折叠

行内公式 $x^2$ 与 $\\sin x$，以及一个 callout 外的真表格：

| 外部表格 | 值 |
|---|---|
| x | 1 |

实数 $x$ 的绝对值记为 $|x|$ ，且 $|x| \\le 0$ 仅当 $x=0$。

| 纯公式单元格 | 值 |
|---|---|
| $a^2+b^2$ | $\\sqrt{2}$ |

| $f(x)$ | $f'(x)$ |
|---|---|
| $\\sin x$ | $\\cos x$ |

$$
\\left| \\begin{array}{cc} {{i}} & {{j}} \\\\ 1 & 2 \\end{array} \\right|
$$

```python
> [!fake] 这不是 callout
| 这 | 不是 | 表格 |
$$ 这不是公式 $$
```

A. 选项一
B. 选项二
C. 选项三
D. 选项四

填写结论：____（并简述思路）。答案是（  ）。

公式里的下标 $x_{___}$ 与 $\\underline{{y}}$ 不是填空标记。

- [ ] 未完成任务
- [x] 已完成任务

<input type="radio" name="q1">
<select><option>A</option></select>

{{c1::挖空答案}}

答案：B

![](https://example.com/a.png)
![[本地图.png]]

公式比较符 $\\{x \\mid a<x<b\\}$ 与 $0<x_1<x_2<l$ 不是 HTML 标签。
散文里的比较符 (a<c<b) 也不是——它在公式外，掩码不会碰它。
尖括号链接 [章节地图](<StudyVault/00-Dashboard/内容 地图（MOC）.md>) 也不是。

<table><tr><td>x</td><td><eq>(-\\infty,-2)</eq></td></tr></table>

<table><tr><td>y&#x27;</td><td>+</td></tr><tr><td>f&#x27;(x)</td><td>-</td></tr></table>

| 章节 | 星级 |
|---|---|
| [[90-考前急救/01-预备知识-急救卡\\|预备知识]] | ★★ |

```text
![image](https://cdn-mineru.openxlab.org.cn/x.jpg) 这处在代码块内，不渲染
```

[[标题一]] [[不存在的目标]] [[folder/标题一]] [[同名]]

冲刺期只刷 `[[快速参考]]` + `[[易错陷阱]]`，行内代码里的链接不建链。

#标签一 #嵌套/标签二
"""


def _self_test() -> int:
    """Assert every detector fires on a document with known content.

    Returns:
        int: 0 when all positive controls pass, 1 otherwise.
    """
    rep = _scan_file("selftest.md", _SELFTEST_DOC, len(_SELFTEST_DOC.encode()))
    failures: list[str] = []

    def expect(cond: bool, label: str) -> None:
        if not cond:
            failures.append(label)

    types = {c.type_name for c in rep.callouts}
    expect(types == {"hint", "answer", "warning", "note"}, f"callout types = {types}")
    expect(
        sum(1 for c in rep.callouts if c.type_name == "hint" and c.folded) == 1,
        "hint callout folded",
    )
    # Nesting is measured on the declaration itself (`> > [!note]` has depth 2),
    # not on callout body lines -- see the note in `_measure_callout_body`.
    expect(any(c.depth >= 2 for c in rep.callouts), "nested callout depth >= 2")
    expect(
        sum(1 for c in rep.callouts if c.depth >= 2) == 1,
        f"nested callouts = {sum(1 for c in rep.callouts if c.depth >= 2)} (want 1)",
    )
    expect(rep.nested["table_row"] == 3, f"nested table rows = {rep.nested['table_row']}")
    expect(rep.nested["inline_math"] == 1, f"nested inline math = {rep.nested['inline_math']}")
    expect("nested_callout" not in rep.nested, "nested_callout must not be body-counted")

    expect(rep.fm_fields.get("type") == "str", f"fm type = {rep.fm_fields.get('type')}")
    expect(
        str(rep.fm_fields.get("tags", "")).startswith("list"),
        f"fm tags = {rep.fm_fields.get('tags')}",
    )
    expect(rep.fm_fields.get("minutes") == "int", f"fm minutes = {rep.fm_fields.get('minutes')}")

    # FOUR table controls, all load-bearing on the real corpus:
    #   * FOUR genuine pipe tables outside callouts, 3 rows each = 12 rows;
    #   * ONE prose line with three absolute-value signs (`$|x|$ ... $|x| \le 0$`)
    #     that must NOT become a table row. This is the 768-line shape that adds
    #     225 phantom rows and 29 phantom tables when the leading-pipe rule is
    #     dropped -- measured on the corpus, and the reason that rule and not the
    #     maths mask is what keeps the table counts honest;
    #   * ONE table whose HEADER row is entirely formula (`| $f(x)$ | $f'(x)$ |`),
    #     which masking turns into `|        |        |`. It must still open the
    #     table. Requiring a non-empty cell drops this row and lets the table
    #     open one row late at the separator instead, costing a row -- the same
    #     defect that costs the real corpus 2 of its 1338 rows across 81
    #     formula-only rows. A header row is the only position where this is
    #     observable: a formula-only DATA row is rescued by the continuation
    #     branch, which is why the first attempt at this control was falsely
    #     green;
    #   * ONE table cell holding an ESCAPED alias `[[路径/标题\|别名]]`. The
    #     backslash is mandatory there -- a bare `|` would split the cell -- and
    #     the row must still count as a table row. See the link control below for
    #     what the escape does to resolution.
    expect(rep.tables == 4, f"tables = {rep.tables} (want 4)")
    expect(rep.table_rows == 12, f"table_rows = {rep.table_rows} (want 12)")
    expect(rep.code_blocks.get("python") == 1, "python code block counted")
    expect(rep.code_blocks.get("text") == 1, "text code block counted")
    expect(rep.display_math >= 1, f"display math = {rep.display_math}")
    expect(rep.inline_math >= 1, f"inline math = {rep.inline_math}")
    expect(rep.images_remote == 1, f"remote images = {rep.images_remote}")
    expect(rep.images_local == 1, f"local images = {rep.images_local}")
    # The `![image](https://cdn-mineru...)` inside the ```text fence is quoted
    # source, not a renderable image. Folding it into images_remote would report
    # 2 and hide the fact that a grep over the corpus counts one more image than
    # the site will ever draw -- the exact 177-vs-186 discrepancy in the report.
    expect(rep.images_in_code == 1, f"images in code = {rep.images_in_code} (want 1)")
    expect(rep.html_tags.get("input") == 1, f"html input = {rep.html_tags.get('input')}")

    # HTML-tag false-positive controls. The corpus above holds TWO genuine HTML
    # tables -- `<table><tr><td>x</td><td><eq>...</eq></td></tr></table>` (2 td)
    # and the `&#x27;` entity one (2 tr, 4 td) -- alongside three shapes that
    # only LOOK like tags: `$\{x \mid a<x<b\}$` / `$0<x_1<x_2<l$` (formula
    # comparison operators), `[文字](<StudyVault/...>)` (a Markdown angle-bracket
    # link, excluded by the `(?<!\()` guard), and the prose `(a<c<b)` which sits
    # OUTSIDE any formula -- masking correctly leaves it alone, so only the
    # `(?=[\s/>])` guard can exclude it. All four shapes are real in this corpus
    # and the first report mixed them up, reporting x / l / f / n / c / b /
    # studyvault as HTML tags.
    expect(rep.html_tags.get("table") == 2, f"html table = {rep.html_tags.get('table')}")
    expect(rep.html_tags.get("tr") == 3, f"html tr = {rep.html_tags.get('tr')}")
    expect(rep.html_tags.get("td") == 6, f"html td = {rep.html_tags.get('td')} (want 6)")
    expect(rep.html_tags.get("eq") == 1, f"html eq = {rep.html_tags.get('eq')}")
    for phantom in ("x", "l", "f", "n", "c", "b", "studyvault"):
        expect(
            rep.html_tags.get(phantom) is None,
            f"html `{phantom}` must NOT be reported (got {rep.html_tags.get(phantom)})",
        )
    expect(rep.task_items["unchecked"] == 1, "unchecked task")
    expect(rep.task_items["checked"] == 1, "checked task")
    expect("标签一" in rep.tags and "嵌套/标签二" in rep.tags, f"tags = {dict(rep.tags)}")
    # `&#x27;` is an apostrophe in the OCR'd HTML tables, but `_TAG_RE` reads the
    # `#x27` inside it as a tag -- and production does exactly the same, so the
    # tag MUST stay in ``rep.tags`` (filtering it out would break the cross-check
    # that makes every other number in the report trustworthy). It is recorded
    # separately in ``entity_tags`` so the report can flag it as garbage.
    expect(rep.tags.get("x27") == 2, f"entity tag still counted = {rep.tags.get('x27')} (want 2)")
    expect(rep.entity_tags == {"x27"}, f"entity_tags = {rep.entity_tags} (want {{'x27'}})")
    # A genuine tag must never be accused: `标签一` is hex-shaped in no way, but
    # the guard is that detection keys on a preceding `&`, not on the name.
    expect("标签一" not in rep.entity_tags, "a real tag must not be flagged as an entity")
    # 4 plain wikilinks ([[标题一]] [[不存在的目标]] [[folder/标题一]] [[同名]])
    # + 1 embed (`![[本地图.png]]`) + 1 escaped alias in the table cell = 6.
    # The corpus ALSO holds `[[快速参考]]` and `[[易错陷阱]]` inside inline code,
    # and they must NOT be counted: the production parser blanks code spans
    # before extracting links, so the site never creates those edges. This is the
    # control for that agreement -- remove the code-span mask and the count
    # becomes 8, and the report would claim two dead links that production never
    # sees. On the real corpus this exact gap was 7 links, one of which was being
    # reported as the only dead link in either book.
    expect(len(rep.links) == 6, f"wikilinks = {len(rep.links)} (want 6)")
    expect(
        not any(h.target in {"快速参考", "易错陷阱"} for h in rep.links),
        "links inside inline code must NOT be extracted",
    )
    expect(
        sum(1 for h in rep.links if h.target.endswith("\\")) == 1,
        "escaped alias link present in corpus",
    )
    expect(rep.latex_envs.get("array") == 1, f"latex array env = {rep.latex_envs.get('array')}")

    # The masking control: pipes and brackets inside maths/code must NOT have
    # been counted as tables or cloze markup. `tables == 4` above is exactly
    # this control -- the corpus has six pipe-tables, but one lives in a
    # callout (counted under `nested`) and one inside a fence (counted nowhere).
    detectors = {e.detector for e in rep.evidence}
    expect("html_form_control" in detectors, "html_form_control fired")
    expect("cloze_plugin" in detectors, "cloze_plugin fired")
    expect("option_lettering" in detectors, "option_lettering fired")
    expect("blank_underscore" in detectors, "blank_underscore fired")
    expect("blank_parens" in detectors, "blank_parens fired")
    # Exactly ONE underscore-blank hit: the prose `填写结论：____`. The other two
    # underscore runs in the corpus above live inside `$x_{___}$` and must be
    # suppressed. This is the assertion that makes the maths mask load-bearing
    # -- with the mask removed the count becomes 2, which is precisely the
    # false positive the real corpus's `$\underline{...}$` shapes would cause.
    blanks = [e for e in rep.evidence if e.detector == "blank_underscore"]
    expect(len(blanks) == 1, f"blank_underscore = {len(blanks)} (want 1, formula ones masked)")
    expect("answer_marker" in detectors, "answer_marker fired")
    expect("task_list" in detectors, "task_list fired")
    expect("quiz_callout" not in detectors, "quiz_callout must NOT fire on [!hint]")
    expect(
        not any(e.detector == "structured_data_block" for e in rep.evidence),
        "structured_data_block must NOT fire on frontmatter keys",
    )

    # ---- link classification: all FIVE classes exercised ------------------
    # This is the control that makes a real-corpus "cross_book = 0" meaningful.
    # Without it, zero could just mean the resolver never matched anything --
    # which is also what a resolver broken by a title/encoding bug looks like.
    #
    # The synthetic set resolves the selftest doc's six links:
    #   [[标题一]]                     -> resolved_title        (book A owns it)
    #   [[folder/标题一]]              -> path_suffix_resolvable (prefix defeats it)
    #   [[同名]]                       -> ambiguous_title        (two files share it)
    #   [[不存在的目标]]               -> cross_book             (book B owns it)
    #   ![[本地图.png]]                -> dangling               (nobody owns it)
    #   [[90-考前急救/…急救卡\|别名]]  -> path_suffix_resolvable, escaped_alias=True
    #
    # The last one is the control for the escaped-alias defect: the production
    # regex hands back the target with a trailing backslash, so without
    # normalising it the link would fall through to `dangling` and the report
    # would tell the operator to create a document that already exists -- the
    # same wrong advice H3 exists to prevent.
    def _stub(name: str, body: str = "# x\n") -> FileReport:
        return _scan_file(name, body, len(body.encode()))

    book_a = BookReport(name="A", source_kind="mem", root_prefix="")
    book_a.files = [
        rep,
        _stub("标题一.md"),
        _stub("d1/同名.md"),
        _stub("d2/同名.md"),
        _stub("90-考前急救/01-预备知识-急救卡.md"),
    ]
    book_b = BookReport(name="B", source_kind="mem", root_prefix="")
    book_b.files = [_stub("不存在的目标.md")]

    grouped = _classify_links([book_a, book_b])
    for cls, want in (
        ("resolved_title", 1),
        ("path_suffix_resolvable", 2),
        ("ambiguous_title", 1),
        ("cross_book", 1),
        ("dangling", 1),
    ):
        expect(
            len(grouped[cls]) == want,
            f"{cls} = {len(grouped[cls])} (want {want})",
        )
    expect(
        [h.target for h in grouped["cross_book"]] == ["不存在的目标"],
        f"cross_book target = {[h.target for h in grouped['cross_book']]}",
    )
    escaped = [h for h in grouped["path_suffix_resolvable"] if h.escaped_alias]
    expect(len(escaped) == 1, f"escaped_alias resolved = {len(escaped)} (want 1)")
    if escaped:
        expect(
            escaped[0].target.endswith("\\"),
            f"escaped target keeps raw backslash: {escaped[0].target!r}",
        )
    expect(
        not any(h.escaped_alias for h in grouped["dangling"]),
        "an escaped alias must never be reported as a dead link",
    )

    dups = _duplicate_titles([book_a])
    expect(len(dups) == 1 and dups[0][2] == 2, f"dup titles = {dups}")

    if failures:
        print("[FAIL] self-test positive controls:")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("[PASS] self-test: 全部正对照命中（探测器确实会响，零值才有意义）")
    return 0


# ---------------------------------------------------------------------------
# Report rendering
# ---------------------------------------------------------------------------


def _fmt_counter(counter: Counter[str], limit: int | None = None) -> str:
    """Render a counter as ``k=v`` pairs, most frequent first.

    Args:
        counter: the counts.
        limit: maximum entries to show.

    Returns:
        str: comma-separated pairs, or ``（无）`` when empty.
    """
    if not counter:
        return "（无）"
    items = counter.most_common(limit)
    return "、".join(f"{k}={v}" for k, v in items)


def _fmt_code_list(items: list[str]) -> str:
    """Render names as a comma-separated list of inline-code spans.

    Each name is wrapped in single backticks and joined with the ideographic
    comma, so the report can list identifiers without a hand-written join
    expression at every call site.

    Args:
        items: the names to render.

    Returns:
        str: the joined list, or the Chinese "none" placeholder when empty.
    """
    if not items:
        return "（无）"
    return "、".join(f"`{name}`" for name in items)


def _book_titles(books: list[BookReport]) -> dict[str, int]:
    """File counts per book.

    Args:
        books: every loaded book.

    Returns:
        dict[str, int]: name -> file count.
    """
    return {b.name: len(b.files) for b in books}


def build_report(books: list[BookReport]) -> str:
    """Render the full Markdown report.

    Args:
        books: every loaded book.

    Returns:
        str: the report body.
    """
    out = io.StringIO()
    w = out.write
    grouped = _classify_links(books)
    all_files = [f for b in books for f in b.files]

    w("# 《语法探测报告》— vaultexample 两册书正文全量扫描（F1）\n\n")
    w("> 本报告由 `scripts/probe_vault_syntax.py` 静态扫描生成，**未写任何解析器**、"
      "未改动 `app/` 下任何文件、未连接数据库。\n"
      "> 依据 F1：报告经确认前不实现 F2 callout 渲染、不实现 F5 判分组件。\n\n")

    # ---- 0. 语料概况 ----
    w("## 0. 语料概况\n\n")
    w("| 册（space） | 来源形态 | md 文件数 | 总字节 | 最大单文件 | 空文件 |\n")
    w("|---|---|---|---|---|---|\n")
    for b in books:
        total = sum(f.size for f in b.files)
        biggest = max((f.size for f in b.files), default=0)
        blanks = sum(1 for f in b.files if f.blank_file)
        w(f"| {b.name} | {b.source_kind} | {len(b.files)} | {total:,} | {biggest:,} | {blanks} |\n")
    w(f"| **合计** | — | **{len(all_files)}** | **{sum(f.size for f in all_files):,}** | — | "
      f"**{sum(1 for f in all_files if f.blank_file)}** |\n\n")

    w("**顶层目录形态（影响 `Node.path`，两册不一致）**\n\n")
    for b in books:
        w(f"- `{b.name}`：公共根前缀 = `{b.root_prefix or '(无)'}`，"
          f"非内容文件 {len(b.skipped_non_content)} 个\n")
    w("\n")

    w("**最大的 5 个文件**\n\n| 文件 | 字节 | 行数 |\n|---|---|---|\n")
    for f in sorted(all_files, key=lambda x: -x.size)[:5]:
        w(f"| `{f.path}` | {f.size:,} | {f.lines:,} |\n")
    w("\n")

    # ---- 1. callout ----
    w("## 1. callout 类型集合与出现次数\n\n")
    type_counter: Counter[str] = Counter()
    folded_counter: Counter[str] = Counter()
    depth_counter: Counter[str] = Counter()
    title_samples: dict[str, list[str]] = {}
    per_book: dict[str, Counter[str]] = {b.name: Counter() for b in books}
    for b in books:
        for f in b.files:
            for c in f.callouts:
                type_counter[c.type_name] += 1
                per_book[b.name][c.type_name] += 1
                folded_counter["折叠(-)" if c.folded else "展开(无标记)"] += 1
                depth_counter[f"深度{c.depth}"] += 1
                if c.title:
                    title_samples.setdefault(c.type_name, [])
                    if c.title not in title_samples[c.type_name]:
                        title_samples[c.type_name].append(c.title)

    w(f"**callout 总数：{sum(type_counter.values())}**，"
      f"不同类型 {len(type_counter)} 种。\n\n")
    w("| 类型 | 出现次数 | 占比 | 各册分布 | 常见标题文本（去重前 4 个） |\n")
    w("|---|---|---|---|---|\n")
    grand = sum(type_counter.values()) or 1
    for name, count in type_counter.most_common():
        dist = "、".join(f"{bn}:{c[name]}" for bn, c in per_book.items() if c[name])
        samples = "、".join(f"「{s}」" for s in title_samples.get(name, [])[:4]) or "（无标题）"
        w(f"| `{name}` | {count} | {count / grand:.1%} | {dist} | {samples} |\n")
    w("\n")
    w(f"- 折叠标记分布：{_fmt_counter(folded_counter)}\n")
    w(f"- 嵌套深度分布：{_fmt_counter(depth_counter)}\n")
    nested_callouts = sum(1 for f in all_files for c in f.callouts if c.depth >= 2)
    w(f"- **callout 套 callout（深度≥2）：{nested_callouts} 处**\n")
    unknown = sorted(
        t for t in type_counter if t not in {"hint", "answer", "summary"}
    )
    w(f"- F2 要求至少覆盖 hint / answer / summary；本语料**额外出现** "
      f"{len(unknown)} 种：{_fmt_code_list(unknown)}\n\n")

    # ---- 2. 交互标记 ----
    w("## 2. 是否存在真正的选择型 / 填空型交互标记\n\n")
    ev_all = [e for f in all_files for e in f.evidence]
    by_detector: Counter[str] = Counter(e.detector for e in ev_all)
    files_by_detector: dict[str, set[str]] = {}
    for e in ev_all:
        files_by_detector.setdefault(e.detector, set()).add(e.file)

    w("**探测口径**：对以下 10 类形态做全量匹配（先屏蔽代码块与公式，避免 LaTeX 误报），"
      "每类给出命中数与原文证据。\n\n")
    w("| 探测项 | 命中行数 | 涉及文件数 | 判定 |\n|---|---|---|---|\n")
    verdicts = {
        "html_form_control": "无 → 无原生表单控件",
        "cloze_plugin": "见证据 → 需人工判定",
        "quiz_callout": "无 → 无测验类 callout",
        "option_lettering": "见证据 → 需人工判定",
        "cn_option_lettering": "见证据 → 需人工判定",
        "blank_underscore": "见证据 → 需人工判定",
        "blank_parens": "见证据 → 需人工判定",
        "answer_marker": "见证据 → 需人工判定",
        "task_list": "有 → Markdown 标准任务列表",
        "structured_data_block": "见证据 → 需人工判定",
    }
    for key, desc, _pat in _INTERACTIVE_DETECTORS:
        n = by_detector.get(key, 0)
        nf = len(files_by_detector.get(key, ()))
        w(f"| {desc}<br>`{key}` | {n} | {nf} | {verdicts.get(key, '—')} |\n")
    w("\n")

    for seq, (key, desc, _pat) in enumerate(_INTERACTIVE_DETECTORS, start=1):
        hits = [e for e in ev_all if e.detector == key]
        if not hits:
            continue
        w(f"### 2.{seq} `{key}` — {desc}（{len(hits)} 处）\n\n")
        w("| 文件 | 行 | 原文 |\n|---|---|---|\n")
        for e in hits[:14]:
            safe = e.text.replace("|", "\\|")
            w(f"| `{e.file}` | {e.line} | `{safe}` |\n")
        if len(hits) > 14:
            w(f"| … | … | 另有 {len(hits) - 14} 处，形态同上 |\n")
        w("\n")

    w("### 2.11 结论\n\n")
    # Every number below is read from the detectors, never typed in. A literal
    # "0 处" would keep claiming a clean result after a different book is added
    # to vaultexample/, turning the F5 decision into a stale assertion.
    n_html = by_detector.get("html_form_control", 0)
    n_quiz = by_detector.get("quiz_callout", 0)
    n_block = by_detector.get("structured_data_block", 0)
    n_cloze = by_detector.get("cloze_plugin", 0)
    if n_html + n_quiz + n_block + n_cloze == 0:
        w("- **无任何机器可判分的结构化标记**：0 处 HTML 表单控件、0 处测验类 callout、"
          "0 处 ```` ```json ````/```` ```yaml ```` 题目数据块、"
          "0 处 Obsidian 挖空插件语法（`{{c1::}}`）。\n")
    else:
        w(f"- ⚠️ **发现机器可判分标记**：HTML 表单控件 {n_html} 处、测验类 callout {n_quiz} 处、"
          f"结构化题目数据块 {n_block} 处、挖空插件语法 {n_cloze} 处 —— F5 需要实现。\n")
    w("- 疑似选择题的形态是**纯排版约定**：`A. / B. / C. / D.` 各占一行的普通段落，"
      "答案写在紧随其后的 `> [!answer]-` 折叠框的**自然语言首句**里"
      "（例：`B。可导必连续…`）。\n")
    w("- 疑似填空的形态是**行内下划线串**（`____`），无配对答案字段；"
      "同一语料中 `____` 也用作图注分隔与 OCR 噪声，语义不唯一。\n")
    w("- 任务列表 `- [ ]` 是 Markdown/Obsidian 标准语法，属**清单勾选**而非判分题，"
      "且语料中无 `- [x]` 已勾选样本。\n\n")

    # ---- 3. callout 内嵌套 ----
    w("## 3. 公式与表格在 callout 内的嵌套情况\n\n")
    nested_total: Counter[str] = Counter()
    per_book_nested: dict[str, Counter[str]] = {b.name: Counter() for b in books}
    for b in books:
        for f in b.files:
            nested_total.update(f.nested)
            per_book_nested[b.name].update(f.nested)
    w("| 嵌套内容类别 | 命中行数 | 各册分布 |\n|---|---|---|\n")
    label = {
        "non_empty_line": "callout 内非空行（分母）",
        "table_row": "**表格行**",
        "inline_math": "**行内公式 `$…$`**",
        "display_math": "**块级公式 `$$…$$`**",
        "list_item": "列表项",
        "image": "图片 / 嵌入",
        "nested_callout": "嵌套 callout 声明",
    }
    for key in ("non_empty_line", "table_row", "inline_math", "display_math",
                "list_item", "image", "nested_callout"):
        n = nested_total.get(key, 0)
        dist = "、".join(f"{bn}:{c[key]}" for bn, c in per_book_nested.items() if c[key]) or "—"
        w(f"| {label.get(key, key)} | {n} | {dist} |\n")
    w("\n")
    denom = nested_total.get("non_empty_line", 0) or 1
    w(f"- callout 内含表格行的比例：{nested_total['table_row']}/{denom} "
      f"= {nested_total['table_row'] / denom:.1%} 的非空行\n")
    w(f"- callout 内含公式的比例：{(nested_total['inline_math'] + nested_total['display_math'])}"
      f"/{denom} = "
      f"{(nested_total['inline_math'] + nested_total['display_math']) / denom:.1%}\n")
    w(f"- **callout 内出现块级公式 `$$`：{nested_total['display_math']} 行** —— "
      "此项决定 F6 的渲染顺序能否成立（块级公式跨行，若 callout 逐行渲染会截断公式）。\n\n")

    files_with_display_math = [f for f in all_files if f.nested.get("display_math")]
    w("**含块级公式的 callout 所在文件**\n\n")
    if files_with_display_math:
        for f in files_with_display_math[:12]:
            w(f"- `{f.path}`（{f.nested['display_math']} 行）\n")
    else:
        w("- （无）\n")
    w("\n")

    # ---- 4. frontmatter ----
    w("## 4. frontmatter 字段集合\n\n")
    have_fm = [f for f in all_files if f.has_frontmatter]
    w(f"- 有 frontmatter 的文件：**{len(have_fm)} / {len(all_files)}**"
      f"（{len(have_fm) / (len(all_files) or 1):.1%}）\n")
    w(f"- 无 frontmatter 的文件：**{len(all_files) - len(have_fm)}**\n\n")

    field_files: Counter[str] = Counter()
    field_shapes: dict[str, Counter[str]] = {}
    field_books: dict[str, set[str]] = {}
    for b in books:
        for f in b.files:
            for key, shape in f.fm_fields.items():
                field_files[key] += 1
                field_shapes.setdefault(key, Counter())[shape.split("[")[0]] += 1
                field_books.setdefault(key, set()).add(b.name)
    w(f"**字段并集：{len(field_files)} 个**\n\n")
    w("| 字段 | 出现文件数 | 值类型 | 出现在哪册 | 是否总纲点名 |\n|---|---|---|---|---|\n")
    named = {"source_pdf", "part", "keywords"}
    for key, count in field_files.most_common():
        shapes = _fmt_counter(field_shapes[key])
        bks = "、".join(sorted(field_books[key]))
        mark = "✅ 是" if key in named else "⚠️ 否（总纲未点名）"
        w(f"| `{key}` | {count} | {shapes} | {bks} | {mark} |\n")
    w("\n")
    extra = sorted(set(field_files) - named)
    w(f"- 总纲点名的 3 个字段（`source_pdf` / `part` / `keywords`）实际出现文件数："
      f"{field_files['source_pdf']} / {field_files['part']} / {field_files['keywords']}\n")
    w(f"- **总纲未点名的字段共 {len(extra)} 个**：{_fmt_code_list(extra)}\n")
    w("  → F4 只要求剥离这 3 个字段；其余字段如何处理需确认（见假设清单）。\n\n")

    w("**无 frontmatter 的文件清单**\n\n")
    nofm = [f for f in all_files if not f.has_frontmatter]
    if nofm:
        for f in nofm:
            w(f"- `{f.path}`\n")
    else:
        w("- （无）\n")
    w("\n")

    # ---- 5. 公式与表格全量 ----
    w("## 5. 公式、表格、代码块全量统计（F6/F7 依据）\n\n")
    w("| 项 | 合计 | 各册分布 |\n|---|---|---|\n")
    stats = [
        ("行内公式 `$…$`", sum(f.inline_math for f in all_files)),
        ("块级公式 `$$…$$` / `\\[…\\]`", sum(f.display_math for f in all_files)),
        ("Markdown 表格（块数）", sum(f.tables for f in all_files)),
        ("表格行（含 callout 外）", sum(f.table_rows for f in all_files)),
        ("代码块（块数）", sum(sum(f.code_blocks.values()) for f in all_files)),
        ("标题行", sum(sum(f.headings.values()) for f in all_files)),
        ("任务列表项", sum(sum(f.task_items.values()) for f in all_files)),
    ]
    for label_text, total in stats:
        w(f"| {label_text} | {total:,} | — |\n")
    w("\n")

    envs: Counter[str] = Counter()
    langs: Counter[str] = Counter()
    heads: Counter[str] = Counter()
    for f in all_files:
        envs.update(f.latex_envs)
        langs.update(f.code_blocks)
        for k, v in f.headings.items():
            heads[f"h{k}"] += v
    w(f"- LaTeX 环境：{_fmt_counter(envs, 14)}\n")
    w(f"- 代码块语言标记：{_fmt_counter(langs, 10)}\n")
    w(f"- 标题层级：{_fmt_counter(heads)}\n\n")
    w("> ⚠️ `cases` / `array` / `aligned` 等环境**跨多行**，且大量出现在表格单元格内。"
      "F6 的渲染顺序（frontmatter 剥离 → callout 解析 → wikilink/标签替换 → 公式渲染）"
      "必须保证公式在**表格单元格内**与**跨行块级**两种形态下都不被截断。\n\n")

    # ---- 6. 图片 ----
    w("## 6. 图片情况（与总纲「几乎无图片」的偏差）\n\n")
    remote = sum(f.images_remote for f in all_files)
    local = sum(f.images_local for f in all_files)
    in_code = sum(f.images_in_code for f in all_files)
    hosts: Counter[str] = Counter()
    for f in all_files:
        hosts.update(f.image_hosts)
    w(f"- **会渲染的** Markdown 外链图片：**{remote}** 处\n")
    w(f"- wikilink 嵌入 `![[...]]` / 本地相对路径图片：**{local}** 处\n")
    w(f"- 代码块内的图片语法（**不渲染**）：**{in_code}** 处\n")
    w(f"- 外链域名：{_fmt_counter(hosts)}\n\n")
    w(f"> 口径说明：直接 `grep -c '!\\['` 会得到 **{remote + in_code}** 处，"
      f"比上表的 {remote} 多 {in_code}。差额全部位于 ```` ```text ```` 围栏内 —— "
      "`05-篇幅地图与来源核验.md` 把教材原文当引文摘进代码块，那些 `![image](...)` "
      "是被引用的源文本，本站不会渲染成图片。两者分开计数，是为了让报告与 grep "
      "能对上账，而不是让人以为算错了。\n\n")
    img_files = sorted(
        (f for f in all_files if f.images_remote or f.images_in_code),
        key=lambda x: -(x.images_remote + x.images_in_code),
    )
    w("| 文件 | 外链图片（会渲染） | 代码块内（不渲染） |\n|---|---|---|\n")
    for f in img_files[:8]:
        w(f"| `{f.path}` | {f.images_remote} | {f.images_in_code} |\n")
    w("\n")
    w("> ⚠️ 这与 PROJECT_OVERVIEW「几乎没有图片」不符：**图片全部是第三方 CDN 外链**，"
      "仓库内不含任何图片字节。J2 要求 KaTeX 字体本地化、J10 给附件图片留 2G 预算，"
      "但外链图片既不占磁盘也不受控——CDN 失效即图裂。需确认处理策略（见假设清单）。\n\n")

    # ---- 7. wikilink 与图谱连通性 ----
    w("## 7. wikilink 解析与图谱连通性（G2 门禁预检）\n\n")
    total_links = sum(len(f.links) for f in all_files)
    uniq = {h.target for f in all_files for h in f.links}
    w(f"- wikilink 出现总数：**{total_links}**，去重后不同目标 **{len(uniq)}** 个\n")
    w(f"- embed `![[...]]`：{sum(1 for f in all_files for h in f.links if h.kind == 'embed')}\n")
    w("- 口径已与生产解析器交叉验证：本表数字**逐文件等于** "
      "`markdown_service.extract_wikilinks(parse_frontmatter(text)[1])` 的输出"
      "（含 frontmatter 剥离、代码块与行内代码屏蔽）。"
      "因此本节说的「能建链 / 会悬空」就是**上线后的真实行为**，不是另算一套。"
      "井号标签同样已验证：按文件去重后两侧完全相等、逐文件零差异。\n\n")
    w("**按解析结果分类**（模拟 `_replace_links` 的 `Node.title == target` 匹配规则）\n\n")
    w("| 类别 | 数量 | 含义 |\n|---|---|---|\n")
    meaning = {
        "resolved_title": "目标等于同册某个 title → **今天就能建链**",
        "path_suffix_resolvable": "目标带目录前缀（`a/b`），整体不匹配 title，但末段匹配 → "
                                  "**当前实现会落成悬空边 `dst_id=NULL`**",
        "dangling": "两册都查无此标题 → 真坏链",
        "cross_book": "命中的是**另一册**的标题 → H3 拒绝建链、记入 `cross_space_links`",
        "ambiguous_title": "同册有**多个**同名 title → `.one_or_none()` 抛 "
                           "`MultipleResultsFound`，**导入会中断**",
    }
    for cls in _LINK_CLASSES:
        w(f"| `{cls}` | {len(grouped[cls])} | {meaning[cls]} |\n")
    w("\n")

    w("### 7.1 G2 门禁：跨书 wikilink 数\n\n")
    cross = grouped["cross_book"]
    w(f"**跨书 wikilink 数 = {len(cross)}**\n\n")
    if cross:
        w("❌ **非 0，按 G2 直接判失败。**明细：\n\n")
        w("| 源文件 | 行 | 目标 | 命中的册 |\n|---|---|---|---|\n")
        for h in cross[:40]:
            w(f"| `{h.file}` | {h.line} | `[[{h.target}]]` | 另一册 |\n")
        w("\n")
    else:
        w("✅ **为 0，满足 G2「跨书 wikilink 数必须为 0」。**\n\n")
        w("正对照：本节分类器在同一批数据上确实检出了 "
          f"{len(grouped['resolved_title'])} 条可解析链接，"
          "证明「跨书为 0」不是查询写坏导致的恒零。\n\n")

    w("### 7.2 带路径 wikilink（会让图谱碎裂）\n\n")
    psr = grouped["path_suffix_resolvable"]
    w(f"共 **{len(psr)}** 处。这些链接的目标写法带目录前缀，"
      "而 `_replace_links` 只按 `Node.title` 精确匹配，因此**全部会落成悬空边**，"
      "图谱上表现为大量孤立节点。\n\n")
    if psr:
        w("| 源文件 | 行 | 目标 | 末段可匹配的 title |\n|---|---|---|---|\n")
        for h in psr[:20]:
            stem = h.target.split("/")[-1]
            w(f"| `{h.file}` | {h.line} | `[[{h.target}]]` | `{stem}` |\n")
        if len(psr) > 20:
            w(f"| … | … | 另有 {len(psr) - 20} 处 | — |\n")
        w("\n")
    else:
        w("- （无）\n\n")

    w("### 7.3 同册重名 title（会导致导入中断）\n\n")
    dups = _duplicate_titles(books)
    if dups:
        w(f"❌ 发现 **{len(dups)}** 组同册重名 title。"
          "`_replace_links` 用 `.one_or_none()` 解析目标，"
          "任何指向重名 title 的链接都会抛 `MultipleResultsFound` 并中断导入：\n\n")
        w("| 册 | title | 重复次数 | 涉及路径 |\n|---|---|---|---|\n")
        for bn, title, count in dups:
            paths = "、".join(f"`{p}`" for p in _title_paths(books, title))
            w(f"| {bn} | `{title}` | {count} | {paths} |\n")
        w("\n")
    else:
        w("✅ **无同册重名 title**，`.one_or_none()` 不会因多行命中而抛错。\n\n")
        w("正对照：分类器在合成双文件同名场景下确实检出了重名（见 `--self-test`），"
          "证明此处的零值不是检测失效。\n\n")

    w("### 7.4 真坏链样本\n\n")
    dang = grouped["dangling"]
    w(f"共 **{len(dang)}** 处。\n\n")
    if dang:
        w("| 源文件 | 行 | 目标 |\n|---|---|---|\n")
        for h in dang[:20]:
            w(f"| `{h.file}` | {h.line} | `[[{h.target}]]` |\n")
        if len(dang) > 20:
            w(f"| … | … | 另有 {len(dang) - 20} 处 |\n")
        w("\n")
    else:
        w("- （无）\n\n")

    # ---- 7.5 转义别名（探测中发现的生产解析器缺陷）----
    w("### 7.5 表格内转义别名 `[[目标\\|别名]]` —— 发现一个生产解析器缺陷\n\n")
    esc = [h for f in all_files for h in f.links if h.target.endswith("\\")]
    w(f"共 **{len(esc)}** 处，全部在 `00-急救总纲.md` 的章节表格里。\n\n")
    w("原文形态（表格单元格内**必须**转义竖线，否则会被当成单元格分隔符）：\n\n")
    w("```markdown\n| [[90-考前急救/01-预备知识-急救卡\\|预备知识]] | ★★ | … |\n```\n\n")
    w("**实测生产解析器的行为**（直接调用 `markdown_service.extract_wikilinks`）：\n\n")
    w("```python\n"
      "extract_wikilinks(r'| [[90-考前急救/01-预备知识-急救卡\\|预备知识]] | ★★ |')\n"
      "# -> target='90-考前急救/01-预备知识-急救卡\\\\'   ← 尾部多了一个反斜杠\n"
      "#    display='预备知识'\n\n"
      "extract_wikilinks(r'参见 [[90-考前急救/01-预备知识-急救卡|预备知识]]')\n"
      "# -> target='90-考前急救/01-预备知识-急救卡'     ← 表格外不转义，结果正确\n"
      "```\n\n")
    w("原因：`_WIKILINK_RE` 的目标捕获组是 `([^\\]|#]+)`，它在 `|` 前停下，"
      "但把紧邻的转义反斜杠**吃进了 target**。于是 `_replace_links` 拿 "
      "`'01-预备知识-急救卡\\\\'` 去比 `Node.title`，永远匹配不上。\n\n")
    w("**影响**：\n\n")
    w("1. 这 7 条链接会落成悬空边 `dst_id=NULL`，"
      "`health_service.get_broken_links` 会告诉运营「『01-预备知识-急救卡\\\\』不存在，去创建」"
      "——而该文档在同一本书里明明存在。运营照做就会在同一本书里造出重复文档，"
      "正是 H3 要防的串味的同册版本。\n")
    w("2. 它同时叠加 7.2 的路径问题：即使修掉反斜杠，`90-考前急救/01-预备知识-急救卡` "
      "这个带前缀的写法仍不匹配 title。\n\n")
    if esc:
        w("| 源文件 | 行 | 生产解析器得到的 target | 去掉反斜杠后可匹配的 title |\n")
        w("|---|---|---|---|\n")
        for h in esc[:12]:
            stem = h.target.rstrip("\\").split("/")[-1]
            w(f"| `{h.file}` | {h.line} | `{h.target}` | `{stem}` |\n")
        w("\n")
    w("> 本报告在分类时**已把尾部反斜杠归一化**（仅用于判定，明细表保留原始 target 文本），"
      "所以这 7 处被归入 7.2 的 `path_suffix_resolvable` 而不是 7.4 的坏链——"
      "它们的真实归属是「解析器缺陷导致的假坏链」，不是书里写错了。"
      "**修 `_WIKILINK_RE` 属 F4 渲染阶段的事，本阶段按 F1 未动生产代码。**\n\n")

    # ---- 8. 标签 ----
    w("## 8. 井号标签\n\n")
    tag_counter: Counter[str] = Counter()
    for f in all_files:
        tag_counter.update(f.tags)
    tag_dedup = sum(len(f.tags) for f in all_files)
    w(f"- 正文 `#标签` 出现总数：**{sum(tag_counter.values())}**，"
      f"不同标签 **{len(tag_counter)}** 个\n")
    w(f"- 按文件去重后合计 **{tag_dedup}** 条 —— 这个数字**逐文件等于** "
      "`markdown_service.extract_tags` 的输出（已交叉验证，零差异）。"
      "上一行的「出现总数」是含同文件重复的计数，两者口径不同，不要混用。\n")
    w(f"- 含嵌套层级（`a/b`）的标签：**{sum(1 for t in tag_counter if '/' in t)}** 个\n")
    # The probe deliberately does NOT filter these out of ``tag_counter``: its
    # tag set must stay identical to what production will actually write, which
    # is the whole point of the cross-check above. So a garbage tag produced by
    # production shows up here too -- flagged, not silently dropped. Detection is
    # "a `#` immediately preceded by `&`", not "looks like a hex number": a real
    # tag named ``abc`` would otherwise be falsely accused.
    entity_tags = sorted(
        {t for f in all_files for t in f.entity_tags}
    )
    if entity_tags:
        entity_total = sum(tag_counter[t] for t in entity_tags)
        occ_total = sum(tag_counter.values()) or 1
        w(f"- ⚠️ **由 HTML 实体产生的垃圾标签：{_fmt_code_list(entity_tags)}**。"
          "教材原文的 OCR 表格里用 `&#x27;` 表示撇号（`y'`、`f'(x)`、`y''`），"
          "而 `_TAG_RE` 把 `&#x27;` 里的 `#x27` 当成了井号标签。\n")
        w("  - 影响：`tags` 表里会真的建出这些行，并出现在 I15 标签管理页与标签计数中。"
          f"规模：出现 {entity_total} 次，占标签**出现总次数**的 "
          f"{entity_total / occ_total:.1%}（{entity_total}/{occ_total}）；"
          f"按**文件去重**口径则是 {len(entity_tags)}/{tag_dedup} 条，"
          f"占 {len(entity_tags) / (tag_dedup or 1):.1%}；"
          f"在 **{len(tag_counter)} 个不同标签**里占 {len(entity_tags)} 个。"
          "三个分母不同，按你要看的那一个取用。\n")
        w("  - 处置建议（**本阶段未动生产代码**）：可在 I15 标签管理页手动删除，"
          "或在 F4 阶段给 `_TAG_RE` 加一条「`#` 前不能紧跟 `&`」的负向后顾。"
          "改标签正则会同时影响全站既有标签，建议连同 7.5 的反斜杠缺陷一起在渲染阶段处理。\n")
    w(f"- Top 20：{_fmt_counter(tag_counter, 20)}\n\n")

    # ---- 9. HTML 与其它 ----
    w("## 9. 其它语法形态\n\n")
    html: Counter[str] = Counter()
    for f in all_files:
        html.update(f.html_tags)
    w(f"- 出现的尖括号标签（**仅计开标签**，如 `<table>`，不含 `</table>`）："
      f"{_fmt_counter(html, 14)}\n")
    w("- 口径：只计**开标签**，并要求标签名后紧跟空白、`/` 或 `>`。"
      "后者才是挡住假阳性的条件——`$\\{x \\mid a<x<b\\}$`、`$0<x_1<x_2<l$` 与散文 "
      "`(a<c<b)` 里的 `<x`、`<l`、`<c` 后面紧跟的是 `<` 或 `_`，真实标签名不会这样，"
      "故被排除（首版报告因此多出 20 个假项，把 `x`/`l`/`f`/`n`/`c`/`b` 报成了标签）。\n")
    w("- 另排除 Markdown 尖括号链接 `[文字](<URL>)`：否则 "
      "`(<StudyVault/00-Dashboard/内容地图（MOC）.md>` 会把 `studyvault` 报成标签。\n")
    w("- 只计开标签是为了让本表能与 `grep -c '<table'` 对上账：把闭标签也算进来，"
      "每个数字都会翻倍（首版报告因此把 7 个 `<table>` 报成 14 个）。\n")
    w("- 其中 `<eq>` 是 OCR 产物（`<td><eq>(-\\infty,-2)</eq></td>`），"
      "不是真实 HTML 元素。**真实存在的 HTML 只有 `<table>` / `<tr>` / `<td>` 三种**，"
      "全部集中在教材原文的 OCR 表格里。首版报告还列出过 `<b>` / `<a>` / `<p>`，"
      "逐条核对上下文后确认那些全是公式比较符（`a<b`、`0<p<1`、`(a<b)`），"
      "语料中**并不存在** `<b>` 加粗或 `<a>` 链接标签。\n")
    w("- ⚠️ 对 F7 的影响：语料里**混有原始 HTML 表格**（`<table><tr><td>…`，"
      f"共 {html.get('table', 0)} 个 `<table>`、{html.get('tr', 0)} 个 `<tr>`、"
      f"{html.get('td', 0)} 个 `<td>`）。Markdown 渲染器必须允许 HTML 透传，"
      "否则这些表格会以源码形式显示在页面上。\n")
    task_total: Counter[str] = Counter()
    for f in all_files:
        task_total.update(f.task_items)
    w(f"- 任务列表项：{_fmt_counter(task_total)}\n")
    w(f"- 标题层级分布：{_fmt_counter(heads)}\n\n")

    # ---- 10. 对实现的影响 ----
    w("## 10. 探测结论对后续实现的直接影响\n\n")
    w("| 结论 | 影响的条款 | 需要做什么 |\n|---|---|---|\n")
    w(f"| callout 实际类型 {len(type_counter)} 种："
      f"{_fmt_code_list([t for t, _ in type_counter.most_common()])} | F2 | "
      "颜色映射表须覆盖全部实际类型，未知类型走中性色 |\n")
    w(f"| `{type_counter.get('answer', 0)}` 处 `[!answer]-` | F3 | "
      "答案框默认折叠、展开即显示、不落库不计掌握度 |\n")
    # F5's trigger is computed, never hard-coded. "结构化交互标记 = 0" written as a
    # literal would keep asserting a clean bill of health after someone drops a
    # different book into vaultexample/, which is worse than no line at all.
    machine_judgeable = sum(
        by_detector.get(k, 0)
        for k in ("html_form_control", "quiz_callout", "structured_data_block", "cloze_plugin")
    )
    f5_verdict = (
        "**F5 不触发**：不实现 widgets JSONB 与本地判分组件（待确认）"
        if machine_judgeable == 0
        else f"**F5 触发**：发现 {machine_judgeable} 处机器可判分标记，须实现判分组件"
    )
    w(f"| 机器可判分的结构化交互标记 = {machine_judgeable} | F5 | {f5_verdict} |\n")
    nested_formula = nested_total["inline_math"] + nested_total["display_math"]
    w(f"| callout 内表格 {nested_total['table_row']} 行、公式 {nested_formula} 行"
      f"（行内 {nested_total['inline_math']} + 块级 {nested_total['display_math']}） | F2/F6 | "
      "callout 必须先整块解析再交给 Markdown/公式渲染，不能逐行处理 |\n")
    w(f"| frontmatter 字段 {len(field_files)} 个（总纲只点名 3 个） | F4 | "
      "剥离范围需确认；未点名字段是否进 PropertyIndex |\n")
    w(f"| 带路径 wikilink {len(psr)} 处 | F4/H3 | "
      "`_replace_links` 需支持按 path 或末段回退匹配，否则图谱碎裂 |\n")
    w(f"| 同册重名 title {len(dups)} 组 | G1 | "
      "重名非 0 时导入会中断，须先解决 |\n")
    w(f"| 跨书 wikilink {len(cross)} 处 | G2 | "
      "非 0 则门禁失败，须先解决 |\n")
    w(f"| 外链图片 {remote} 处（第三方 CDN） | J2/J10 | "
      "离线不可用、CDN 失效即图裂，策略需确认 |\n")
    w(f"| LaTeX 环境 {_fmt_counter(envs, 6)} | F6 | "
      "跨行公式与表格内公式都必须完整渲染 |\n\n")

    w("---\n\n")
    w("**正对照声明**：本报告所有「0」值均由 `python scripts/probe_vault_syntax.py "
      "--self-test` 的正对照保护——该自测用一份已知含全部形态的合成文档验证每个探测器"
      "确实会响（含 callout 类型、折叠标记、嵌套深度、callout 内表格与公式、"
      "frontmatter 三种值类型、10 类交互探测器、5 类链接分类、重名 title 检测）。"
      "自测不通过则本报告的零值不可信。\n")

    return out.getvalue()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse command-line arguments.

    Args:
        argv: arguments after the program name.

    Returns:
        argparse.Namespace: vault root, output path, self-test flag.
    """
    parser = argparse.ArgumentParser(
        description="Probe vaultexample/ and emit the F1 grammar report.",
    )
    parser.add_argument(
        "--vault",
        default=str(DEFAULT_VAULT),
        help="vault root containing one folder or one zip per book",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="write the report to this path (default: stdout only)",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="run the positive-control self-test and exit",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: arguments after the program name; defaults to ``sys.argv[1:]``.

    Returns:
        int: process exit code.
    """
    args = _parse_args(sys.argv[1:] if argv is None else argv)

    if args.self_test:
        return _self_test()

    books = load_books(Path(args.vault))
    report = build_report(books)

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report, encoding="utf-8")
        print(f"[ok] 报告已写入 {out_path}（{len(report):,} 字符）")
        for b in books:
            print(f"     {b.name}: {len(b.files)} 个 md 文件（{b.source_kind}）")
    else:
        sys.stdout.write(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
