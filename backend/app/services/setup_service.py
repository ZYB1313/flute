"""Self-built library: compressed build prompt (D1/D2) and machine-checkable contract.

What this module is for
-----------------------
The user uploads a PDF; MinerU turns it into markdown + pictures; **this** module
drives the model that transwrites that material into a knowledge-base file set,
which the caller then packs into a zip and hands to the existing
:func:`app.services.import_service.import_zip`. Nothing here touches the
filesystem or the database: it builds messages, and it validates what came back.

Why the prompt is a compression, and of what
--------------------------------------------
Line-by-line against ``docs/转写对照表_自建库搭建.md`` (S01-S58, ratified
2026-11-23). Three decisions in that table shape everything here:

* **冲突①** — the original skill gates every stage on "show it to the user and
  wait for confirmation". A one-click batch pipeline has no conversation channel,
  so those gates became *server-side machine checks plus a visible report*. That
  is why :func:`validate_build_payload` exists as a pure function: the checks the
  model used to be asked to perform are now provable in tests.
* **冲突②** — the original "supplement with textbook-level knowledge" is narrowed
  to C4: every subtopic still gets its own note (coverage is not reduced), but the
  content may only come from the uploaded material. Missing detail is stated as
  missing, never invented. This also keeps token cost bounded.
* **冲突③** — the skill's entire "codebase mode" is dropped: users upload PDFs.

Cost discipline (the operator sells permanent licences at a fixed price)
-----------------------------------------------------------------------
Every clause that inflates output was either kept because it is a teaching
invariant (60-line cap, 8-question practice floor) or bounded here. The 60-line
cap in particular is *both* a quality rule and the main cost lever, so it is
machine-checked rather than merely requested.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final

__all__ = [
    "BANK_PRACTICE_INSTRUCTION",
    "GRANULARITY",
    "IMAGE_DECOR_REPEAT",
    "IMAGE_RULE_MIN_SIDE",
    "NOTE_BODY_LINE_CAP",
    "PRACTICE_MIN_QUESTIONS",
    "SETUP_PROMPT_VERSION",
    "SETUP_SYSTEM_PROMPT",
    "BuildFile",
    "BuildParseFailure",
    "BuildPayload",
    "ImageDecision",
    "assemble_setup_messages",
    "coarse_image_filter",
    "parse_build_payload",
    "setup_prompt_hash",
    "validate_build_payload",
]

#: Version of the compressed build prompt (D1). Bump together with the table.
SETUP_PROMPT_VERSION: Final[str] = "setup-1.0.0"

#: S20: a side shorter than this is a decoration candidate (number kept verbatim).
IMAGE_RULE_MIN_SIDE: Final[int] = 250

#: S21: the same picture appearing this many times is a header/footer/watermark.
IMAGE_DECOR_REPEAT: Final[int] = 3

#: S50: concept-note body line cap, excluding frontmatter and callout interiors.
NOTE_BODY_LINE_CAP: Final[int] = 60

#: S52: every topic folder needs a practice file with at least this many questions.
PRACTICE_MIN_QUESTIONS: Final[int] = 8

#: Model-side hard limit found by probing: images must exceed 10px on both sides.
#: Smaller ones cannot be sent for visual review at all, so they are rule-dropped.
IMAGE_MODEL_MIN_SIDE: Final[int] = 10

#: S55: practice question-type ratios (numbers kept verbatim).
PRACTICE_RECALL_MIN_PCT: Final[int] = 60
PRACTICE_APPLY_MIN_PCT: Final[int] = 20
PRACTICE_ANALYSIS_MIN: Final[int] = 2


#: The compressed system prompt. Every clause traces to a row in the table.
#: Contains NO filesystem path and NO StudyVault reference (D6): the model emits
#: library-relative paths inside a JSON contract, never file operations.
SETUP_SYSTEM_PROMPT: Final[str] = (
    "你是知识库搭建助手：把系统注入的书籍资料转写成结构化学习笔记文件集。"
    "只依据【资料】内容，资料未提供的细节写「原文未提供」，不得用自有知识补写、不得编造。"
    "笔记语言跟随资料语言；标题、标签、提示用中文。\n"
    "\n"
    "【结构】按主题建带编号的文件夹（01-主题、02-主题…），每个文件归入 3–5 个相关概念，不切碎。"
    "另建 00-Dashboard 三份工具页：内容地图、快速参考、易错陷阱。"
    "内容地图含主题地图、练习笔记、学习工具、标签索引（含层级规则）、薄弱区、非核心内容处理策略。"
    "快速参考每个小节标题都带 → [[概念笔记]] 链接并收录关键公式。"
    "易错陷阱按主题分节、用折叠标注、链回概念笔记。\n"
    "\n"
    "【覆盖】先列出完整主题与子主题清单，每个子主题都要有独立笔记，一笔带过的也要成篇。"
    "资料中「共有 N 类」「三种类型」等枚举，每个成员都要有独立笔记。"
    "每篇注明来源页码区间；不得凭文件名或标题推断内容。广告页、空白页、版权页等非学习内容标注排除。\n"
    "\n"
    "【概念笔记】YAML frontmatter 必含 source_pdf、part、keywords。"
    "正文用对比表格优先于大段文字，关键术语加粗，流程顺序类用 ASCII 示意图。"
    "交叉引用一律 [[双链]]；次级细节用 > [!tip]- 等折叠标注。"
    "凡概括性表述都要注明边界与例外。每篇有 ## 相关笔记 小节。"
    "正文不超过约 60 行（不含 frontmatter 与折叠块内部）；超限先提炼压缩，再移入折叠，"
    "确实独立成题的才拆子笔记并双链回母笔记。\n"
    "\n"
    "【图片】资料中的图片引用位置即原图位置，不得另找插入点。"
    "判收的图片用 ![[图片名.png]] 嵌入就近章节，原图注保留为斜体说明行，"
    "每张图在正文至少有一句呼应，不许孤图。判丢的图片必须同步删掉其引用行，不留死链。"
    "图片只嵌入：绝不为图片建笔记、绝不用 [[双链]] 指向图片（图片不进知识图谱）。"
    "图片的收丢判定写入 image_decisions，不要输出图片内容本身。\n"
    "\n"
    "【练习】每个主题文件夹一份练习文件，至少 8 题。"
    "所有答案一律用 > [!answer]- 查看答案 折叠隐藏，绝不直接可见；"
    "套路用 > [!hint]- 、小结用 > [!summary]- 折叠。"
    "题目小标题标 [回忆]/[应用]/[分析]：回忆题≥60%、应用题≥20%、每份至少 2 道分析题。"
    "题干一行放引用块，答案 1–3 行。必含 ## 相关概念 小节并 [[双链]] 回概念笔记。\n"
    "\n"
    "【标签】只用本次登记的标签，细分标签必须同时挂父级领域标签；中文标签，必要时连字符。"
    "标签索引写清层级规则。\n"
    "\n"
    "【链接】内容地图链向每一篇概念与练习笔记；概念↔练习互链，兄弟笔记互引；"
    "薄弱区链向笔记与易错陷阱，易错陷阱与概念笔记双向。\n"
    "\n"
    "【输出】只输出一个 JSON 对象，JSON 之外不得有任何文字或代码围栏："
    '{"files":[{"path":"01-主题/笔记名.md","content":"完整 markdown"}],'
    '"tags":["标签名"],'
    '"image_decisions":[{"name":"图片文件名","keep":true,"category":"原理图","reason":"判定依据"}],'
    '"source_map":[{"topic":"主题","pages":"12-18"}],'
    '"excluded":[{"item":"被排除内容","reason":"原因"}]}。'
    "path 一律库内相对路径，不得出现任何绝对路径或盘符。"
    "书名、章节范围、页码信息由系统注入，不得向用户追问。输出前自查上述各项。"
)


def setup_prompt_hash() -> str:
    """SHA-256 of the injected prompt text (D1).

    Returns:
        str: hex digest of the UTF-8 encoded prompt, computed rather than
        hard-coded so it can never disagree with the text actually sent.
    """
    import hashlib

    return hashlib.sha256(SETUP_SYSTEM_PROMPT.encode("utf-8")).hexdigest()


#: v2.1.1（契约7）：任务含「习题/题库」文件时经 extra_instruction 注入。
#: 练习以题库原题为主（题干与选项逐字保留），数量不足才自命补题；
#: 无题库文件的任务不注入本段，保持全自命的既有行为。
#: v3.6.0：建库颗粒度 → (每批资料字数上限, 附加指令)。批越短，模型能分给每个知识点的
#: 篇幅越多。standard 与此前完全相同，不加指令。
GRANULARITY: Final[dict[str, tuple[int, str]]] = {
    "coarse": (
        20000,
        "【颗粒度：概览】本条优先于上文对篇数的要求。按大主题成篇，相近的小节合并到同一篇，"
        "本批概念笔记控制在 2 到 4 篇；每篇只写主线、关键结论、核心公式与适用条件，"
        "细节用一句话带过，不为次要名词单独建篇。练习照常保留。",
    ),
    "standard": (12000, ""),
    "fine": (
        6000,
        "【颗粒度：精细】本条优先于上文对篇幅的要求。每个概念、定理、公式、方法、题型各自单独成篇，"
        "不要合并；每篇写全定义、成立条件、推导或理由、例子与易错点，"
        "资料里出现的例题、表格数据和注释都要落到对应笔记里。"
        "拆开的笔记之间用链接标明先后与从属关系。",
    ),
}

BANK_PRACTICE_INSTRUCTION: Final[str] = (
    "【题库规则】本次资料含用户标注为「习题/题库」的文件（见来源文件标题的［题库］标记）。"
    "练习文件的题目以题库原题为主：题干、选项、条件逐字保留（verbatim），不得改写、"
    "不得合并、不得新编替换原题；答案与解析仍按折叠规范隐藏，题库未给答案的写"
    "「原文未提供」。仅当题库原题不足以覆盖某主题或不足每份 8 题时，才依据教材内容"
    "自命补题，并在题目小标题注明 [自命]。教材/PPT 文件的练习同样优先复用题库原题。"
)


# ---------------------------------------------------------------------------
# The output contract
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BuildFile:
    """One markdown file the model produced.

    Attributes:
        path: library-relative path, e.g. ``01-极限/数列极限.md``.
        content: full markdown source.
    """

    path: str
    content: str


@dataclass(frozen=True, slots=True)
class ImageDecision:
    """The model's keep/drop verdict for one picture (S25/S31).

    Attributes:
        name: picture file name as referenced by the source markdown.
        keep: True to archive and embed, False to drop (and delete its reference).
        category: teaching category when kept (原理图/流程图/数据图…), else "".
        reason: why, surfaced in the parse report so the user can audit it.
        borderline: True when the model could not decide confidently (S26).
    """

    name: str
    keep: bool
    category: str = ""
    reason: str = ""
    borderline: bool = False


@dataclass(frozen=True, slots=True)
class BuildPayload:
    """A parsed build result.

    Attributes:
        files: the markdown file set.
        tags: the registered tag vocabulary.
        image_decisions: per-picture verdicts.
        source_map: topic → page range, for traceability (S16/S35).
        excluded: non-learning items deliberately left out (S18).
    """

    files: tuple[BuildFile, ...]
    tags: tuple[str, ...] = ()
    image_decisions: tuple[ImageDecision, ...] = ()
    source_map: tuple[dict[str, str], ...] = ()
    excluded: tuple[dict[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class BuildParseFailure:
    """A machine-readable reason the output broke the contract.

    Attributes:
        reason: human-readable cause (K4: never a raw traceback).
    """

    reason: str


#: Path safety: library-relative, forward slashes, no traversal, no drive letters.
_BAD_PATH_RE: Final[re.Pattern[str]] = re.compile(
    r"(^/)|(^[A-Za-z]:)|(\.\.)|(\\)|(^~)|(:)"
)

#: Frontmatter block at the very start of a file.
_FRONTMATTER_RE: Final[re.Pattern[str]] = re.compile(r"\A---\s*\n.*?\n---\s*\n?", re.DOTALL)

#: A collapsed callout opener, e.g. ``> [!answer]- 查看答案``.
_CALLOUT_OPEN_RE: Final[re.Pattern[str]] = re.compile(r"^>\s*\[!\w+\][-+]?", re.IGNORECASE)

#: Practice question markers. TWO shapes are accepted, because a real build
#: produced the second one and the first-only check reported "0 questions" for a
#: file that actually had nine (found by the live end-to-end run):
#:   * heading style — ``## 第 1 题 — 极限 [回忆]``
#:   * folded style  — ``> [!question]- 1. 题干`` (answer folded into the callout)
_QUESTION_RE: Final[re.Pattern[str]] = re.compile(
    r"^#{2,4}\s*第\s*\d+\s*题|^>\s*\[!(?:question|quiz)\][-+]?\s*\d+[.、]",
    re.MULTILINE | re.IGNORECASE,
)

#: Answer callout (must be collapsed, i.e. carry the trailing ``-``).
#: ``[!question]-`` counts too: folding the question folds its answer with it,
#: which satisfies the same "not visible until clicked" requirement (S53).
_ANSWER_OPEN_RE: Final[re.Pattern[str]] = re.compile(
    r"^>\s*\[!(?:answer|question|quiz)\](-?)", re.IGNORECASE | re.MULTILINE
)

#: Embed and link shapes, for the dead-link / no-image-wikilink checks.
_EMBED_RE: Final[re.Pattern[str]] = re.compile(r"!\[\[([^\]|]+)(?:\|[^\]]*)?\]\]")
_MD_IMG_RE: Final[re.Pattern[str]] = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")
_WIKILINK_RE: Final[re.Pattern[str]] = re.compile(r"(?<!\!)\[\[([^\]|#]+)(?:\|[^\]]*)?\]\]")

_IMAGE_EXT_RE: Final[re.Pattern[str]] = re.compile(
    r"\.(png|jpe?g|gif|webp|svg|bmp|avif)$", re.IGNORECASE
)


def _extract_json(text: str) -> Any:
    """Pull the first JSON object out of a model reply.

    Tolerates a fenced block because models add one despite being told not to;
    anything else is a contract failure the caller reports.

    Args:
        text: the full accumulated reply.

    Returns:
        Any: the decoded object, or None when no JSON object could be read.
    """
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"\A```[a-zA-Z]*\s*\n", "", stripped)
        stripped = re.sub(r"\n```\s*\Z", "", stripped)
    try:
        return json.loads(stripped)
    except (ValueError, TypeError):
        pass
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(stripped[start : end + 1])
        except (ValueError, TypeError):
            return None
    return None


def parse_build_payload(text: str) -> tuple[BuildPayload | None, str | None]:
    """Parse a build reply into typed files, or explain why it failed.

    Args:
        text: the full accumulated model reply.

    Returns:
        tuple: ``(payload, None)`` on success, ``(None, reason)`` on failure.
    """
    payload = _extract_json(text)
    if not isinstance(payload, dict):
        return None, "输出不是合法 JSON 对象"
    raw_files = payload.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        return None, "缺少 files 文件集"

    files: list[BuildFile] = []
    seen: set[str] = set()
    for index, item in enumerate(raw_files, start=1):
        if not isinstance(item, dict):
            return None, f"第 {index} 个文件项不是对象"
        path = item.get("path")
        content = item.get("content")
        if not isinstance(path, str) or not path.strip():
            return None, f"第 {index} 个文件缺少 path"
        # Reject BEFORE normalising: stripping leading "/" or "./" first would
        # launder an absolute path (``/etc/passwd.md`` → ``etc/passwd.md``) past
        # the very check meant to stop it. Found by the traversal test.
        raw = path.strip()
        if _BAD_PATH_RE.search(raw):
            return None, f"文件路径非法（必须是库内相对路径）：{raw}"
        clean = raw.replace("\\", "/")
        while clean.startswith("./"):
            clean = clean[2:]
        if not clean or _BAD_PATH_RE.search(clean):
            return None, f"文件路径非法（必须是库内相对路径）：{raw}"
        if not clean.lower().endswith((".md", ".base")):
            return None, f"文件类型非法（只接受 md/base）：{clean}"
        if clean in seen:
            return None, f"文件路径重复：{clean}"
        if not isinstance(content, str) or not content.strip():
            return None, f"文件 {clean} 内容为空"
        seen.add(clean)
        files.append(BuildFile(path=clean, content=content))

    tags = tuple(
        str(t).strip()
        for t in (payload.get("tags") or [])
        if isinstance(t, str) and t.strip()
    )

    decisions: list[ImageDecision] = []
    for item in payload.get("image_decisions") or []:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        decisions.append(
            ImageDecision(
                name=name.strip(),
                keep=bool(item.get("keep")),
                category=str(item.get("category") or ""),
                reason=str(item.get("reason") or ""),
                borderline=bool(item.get("borderline")),
            )
        )

    source_map = tuple(
        {str(k): str(v) for k, v in item.items()}
        for item in (payload.get("source_map") or [])
        if isinstance(item, dict)
    )
    excluded = tuple(
        {str(k): str(v) for k, v in item.items()}
        for item in (payload.get("excluded") or [])
        if isinstance(item, dict)
    )
    return (
        BuildPayload(
            files=tuple(files),
            tags=tags,
            image_decisions=tuple(decisions),
            source_map=source_map,
            excluded=excluded,
        ),
        None,
    )


def _body_lines(content: str) -> list[str]:
    """Return the body lines that count against the 60-line cap (S50).

    Frontmatter and the *interior* of collapsed callouts are excluded, exactly as
    the original rule states -- otherwise a note could never carry a folded
    answer block without blowing the cap.

    Args:
        content: full markdown source of one note.

    Returns:
        list[str]: the counted lines (blank lines dropped).
    """
    body = _FRONTMATTER_RE.sub("", content, count=1)
    counted: list[str] = []
    in_callout = False
    for line in body.splitlines():
        if _CALLOUT_OPEN_RE.match(line):
            in_callout = True
            counted.append(line)  # the opener itself is a body line
            continue
        if in_callout:
            if line.startswith(">"):
                continue  # callout interior: not counted
            in_callout = False
        if line.strip():
            counted.append(line)
    return counted


def _is_practice(path: str, content: str) -> bool:
    """Whether a file is a practice file (by name or by question headings)."""
    name = path.rsplit("/", 1)[-1]
    if "练习" in name or "practice" in name.lower():
        return True
    return len(_QUESTION_RE.findall(content)) >= 3


def _is_dashboard(path: str) -> bool:
    """Whether a file belongs to the dashboard folder."""
    return path.startswith("00-") or "Dashboard" in path


@dataclass(slots=True)
class _Finding:
    """One machine-check finding."""

    code: str
    detail: str
    path: str = ""


def validate_build_payload(payload: BuildPayload) -> list[dict[str, str]]:
    """Machine-check the build against the table's provable rules (S58).

    This is the server-side replacement for the original "verify every item and
    fix until it passes" instruction (冲突①). Each check is a rule that can be
    falsified in a test, which is why it lives in a pure function rather than in
    the prompt: the model is asked to self-check, but only this decides.

    Checks: 60-line cap (S50) / practice floor and ratios (S52/S55) / answers
    collapsed (S53) / frontmatter fields (S45) / no absolute paths (N04) /
    image embeds resolve and no wikilink points at a picture (S19/S30) /
    dashboard trio present (S41) / tags registered (S38).

    Args:
        payload: a parsed build result.

    Returns:
        list[dict[str, str]]: findings, each ``{code, detail, path}``. Empty means
        every checkable rule passed. Non-fatal findings are reported to the user
        rather than silently dropped.
    """
    findings: list[_Finding] = []
    kept_images = {d.name for d in payload.image_decisions if d.keep}
    dropped_images = {d.name for d in payload.image_decisions if not d.keep}
    tag_set = {t.lstrip("#") for t in payload.tags}

    concepts = [
        f
        for f in payload.files
        if not _is_practice(f.path, f.content) and not _is_dashboard(f.path)
    ]
    practices = [f for f in payload.files if _is_practice(f.path, f.content)]

    for f in concepts:
        lines = _body_lines(f.content)
        if len(lines) > NOTE_BODY_LINE_CAP:
            findings.append(
                _Finding(
                    "note_too_long",
                    f"正文 {len(lines)} 行，超过 {NOTE_BODY_LINE_CAP} 行红线",
                    f.path,
                )
            )
        fm = _FRONTMATTER_RE.match(f.content)
        if fm is None:
            findings.append(_Finding("missing_frontmatter", "缺少 YAML frontmatter", f.path))
        else:
            block = fm.group(0)
            for key in ("source_pdf", "part", "keywords"):
                if f"{key}:" not in block:
                    findings.append(
                        _Finding("frontmatter_field", f"frontmatter 缺少 {key}", f.path)
                    )

    # Every topic folder that holds concept notes needs a practice file (S52).
    topic_folders = {
        f.path.rsplit("/", 1)[0] for f in concepts if "/" in f.path and not _is_dashboard(f.path)
    }
    practice_folders = {f.path.rsplit("/", 1)[0] for f in practices if "/" in f.path}
    for folder in sorted(topic_folders - practice_folders):
        findings.append(_Finding("missing_practice", f"主题 {folder} 缺少练习文件", folder))

    for f in practices:
        questions = _QUESTION_RE.findall(f.content)
        if len(questions) < PRACTICE_MIN_QUESTIONS:
            findings.append(
                _Finding(
                    "practice_too_few",
                    f"练习 {len(questions)} 题，少于 {PRACTICE_MIN_QUESTIONS} 题；"
                    f"请补齐到至少 {PRACTICE_MIN_QUESTIONS} 题并保持题型配比",
                    f.path,
                )
            )
        for match in _ANSWER_OPEN_RE.finditer(f.content):
            if match.group(1) != "-":
                findings.append(
                    _Finding("answer_not_collapsed", "答案未折叠隐藏（应为 [!answer]-）", f.path)
                )
                break
        headings = re.findall(r"^#{2,4}\s*第\s*\d+\s*题[^\n]*", f.content, re.MULTILINE)
        if not headings:
            # Section style: 「## 回忆题」 followed by its questions. The live build
            # used this shape, so ratios are counted per section rather than per
            # heading tag. Without this the check silently skipped ratio validation.
            total = len(questions)
            recall = apply_ = analysis = 0
            current = ""
            for line in f.content.splitlines():
                section = re.match(r"^#{2,4}\s*(.+)$", line)
                if section:
                    current = section.group(1)
                    continue
                if _QUESTION_RE.match(line):
                    if "回忆" in current or "recall" in current.lower():
                        recall += 1
                    elif "应用" in current or "appl" in current.lower():
                        apply_ += 1
                    elif "分析" in current or "analy" in current.lower():
                        analysis += 1
                    elif "[回忆]" in line:
                        recall += 1
                    elif "[应用]" in line:
                        apply_ += 1
                    elif "[分析]" in line:
                        analysis += 1
        else:
            recall = sum(1 for h in headings if "[回忆]" in h)
            apply_ = sum(1 for h in headings if "[应用]" in h)
            analysis = sum(1 for h in headings if "[分析]" in h)
            total = len(headings)
        if total:
            if recall * 100 < PRACTICE_RECALL_MIN_PCT * total:
                findings.append(
                    _Finding("practice_ratio", f"回忆题占比不足 {PRACTICE_RECALL_MIN_PCT}%", f.path)
                )
            if apply_ * 100 < PRACTICE_APPLY_MIN_PCT * total:
                findings.append(
                    _Finding("practice_ratio", f"应用题占比不足 {PRACTICE_APPLY_MIN_PCT}%", f.path)
                )
            if analysis < PRACTICE_ANALYSIS_MIN:
                findings.append(
                    _Finding("practice_ratio", f"分析题不足 {PRACTICE_ANALYSIS_MIN} 道", f.path)
                )
        if "## 相关概念" not in f.content:
            findings.append(_Finding("practice_links", "练习缺少 ## 相关概念 小节", f.path))

    # Dashboard trio (S41): each must exist as its OWN page. Checking the merged
    # text was wrong — the map links to 「易错陷阱」 by name, so deleting that whole
    # page still left the string present and the check passed (found by mutation).
    dashboard_files = [f for f in payload.files if _is_dashboard(f.path)]
    for label in ("内容地图", "快速参考", "易错陷阱"):
        has_page = any(
            label in f.path.rsplit("/", 1)[-1]
            or any(line.startswith("# ") and label in line for line in f.content.splitlines()[:30])
            for f in dashboard_files
        )
        if not has_page:
            findings.append(
                _Finding(
                    "dashboard_missing",
                    f"看板缺少「{label}」；请在 00-Dashboard 下补齐该独立页面",
                    "00-Dashboard",
                )
            )

    # Image rules: embeds resolve, no wikilink to a picture, no dropped residue.
    for f in payload.files:
        for name in _EMBED_RE.findall(f.content):
            base = name.strip().rsplit("/", 1)[-1]
            if base in dropped_images:
                findings.append(
                    _Finding("image_dead_embed", f"嵌入了已丢弃的图片 {base}", f.path)
                )
            elif kept_images and base not in kept_images:
                findings.append(
                    _Finding("image_unknown_embed", f"嵌入的图片 {base} 不在收图清单中", f.path)
                )
        for target in _MD_IMG_RE.findall(f.content):
            base = target.strip().rsplit("/", 1)[-1]
            if base in dropped_images:
                findings.append(
                    _Finding("image_dead_link", f"残留已删图片引用 {base}", f.path)
                )
        for target in _WIKILINK_RE.findall(f.content):
            if _IMAGE_EXT_RE.search(target.strip()):
                findings.append(
                    _Finding(
                        "image_wikilink",
                        f"用双链指向图片 {target.strip()}（图片不进图谱）",
                        f.path,
                    )
                )
        if _BAD_PATH_RE.search(f.path):
            findings.append(_Finding("bad_path", "路径不是库内相对路径", f.path))

    # Tags must come from the registry (S38).
    if tag_set:
        for f in payload.files:
            for tag in re.findall(r"(?:^|\s)#([\w\u4e00-\u9fff-]+)", f.content):
                if tag not in tag_set and not any(
                    tag.startswith(f"{parent}-") for parent in tag_set
                ):
                    findings.append(_Finding("tag_unregistered", f"标签 #{tag} 未登记", f.path))

    return [
        {"code": x.code, "detail": x.detail, "path": x.path}
        for x in findings
    ]


def coarse_image_filter(
    images: Sequence[dict[str, Any]],
) -> tuple[list[str], list[str], list[str]]:
    """Rule-only first funnel (S20-S24): zero model cost.

    Args:
        images: one dict per picture with keys ``name``, ``width``, ``height``,
            ``repeat`` (how many times it appears), ``referenced`` (whether the
            source md references it), ``context_hint`` (whether the surrounding
            prose says 图 N-N / 如图所示 / Figure / 示意图).

    Returns:
        tuple: ``(important, decoration, needs_review)`` name lists. ``needs_review``
        goes to the visual pass; ``decoration`` is dropped without spending tokens.
    """
    important: list[str] = []
    decoration: list[str] = []
    review: list[str] = []
    for item in images:
        name = str(item.get("name") or "")
        if not name:
            continue
        width = int(item.get("width") or 0)
        height = int(item.get("height") or 0)
        repeat = int(item.get("repeat") or 1)
        hint = bool(item.get("context_hint"))

        too_small = min(width, height) < IMAGE_RULE_MIN_SIDE
        extreme = (
            width > 0
            and height > 0
            and (width / height >= 8 or height / width >= 8)
        )
        # Below the model's own limit the picture cannot be reviewed at all.
        unreviewable = min(width, height) <= IMAGE_MODEL_MIN_SIDE

        if unreviewable:
            decoration.append(name)
        elif hint:
            important.append(name)
        elif repeat >= IMAGE_DECOR_REPEAT or too_small or extreme:
            review.append(name)
        else:
            important.append(name)
    return important, decoration, review


def assemble_setup_messages(
    *,
    book_title: str,
    material: str,
    image_names: Sequence[str],
    tags_hint: Sequence[str] = (),
    page_range: str = "",
    extra_instruction: str = "",
    system_prompt: str = SETUP_SYSTEM_PROMPT,
) -> list[dict[str, str]]:
    """Assemble one build request (no conversation history: batch transwrite).

    Args:
        book_title: the library name, injected by the system (N05).
        material: the merged markdown from MinerU, already trimmed to budget.
        image_names: picture file names the model may rule on.
        tags_hint: an existing tag vocabulary to reuse when continuing a book.
        page_range: page span this chunk covers, for source traceability.
        extra_instruction: a repair instruction on the single retry (S58).
        system_prompt: the compressed build prompt.

    Returns:
        list[dict[str, str]]: ``[system, user]`` ready for a non-streaming call.
    """
    parts = [f"【书名】{book_title}"]
    if page_range:
        parts.append(f"【本批页码范围】{page_range}")
    if tags_hint:
        parts.append("【已登记标签（只用这些）】" + "、".join(tags_hint[:40]))
    if image_names:
        parts.append(
            "【图片清单（在 image_decisions 中逐个表态）】\n" + "\n".join(image_names[:200])
        )
    parts.append("【资料】\n" + material)
    if extra_instruction:
        parts.append(extra_instruction)
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": "\n\n".join(parts)},
    ]
