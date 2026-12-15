"""Self-built library pipeline: split → parse → merge → build → import (v1.3).

The shape of the whole feature
------------------------------
upload PDF → count pages → split above 200 → parse per part → merge into ONE
markdown + ONE images folder → qwen3.8-flash transwrites a file set → pack a zip
→ the existing ``import_zip`` builds the user's **private** library.

v1.2.3: parsing defaults to the SAME vision model that builds the library
(``selfbuild_parse_engine=vision``): PDF pages are rendered locally and
transcribed by the model; decks are extracted locally then polished by it.
The legacy MinerU upstream stays reachable as a console-set fallback.

Reusing ``import_zip`` is the load-bearing decision: folder hierarchy, asset
nodes, wikilinks, the graph and full-text search all come for free, and the new
book behaves exactly like an admin-imported one (v1.1/v1.2 work applies to it).

Why the split is by page count, not file size
---------------------------------------------
MinerU's limit is pages (the operator asked for 200). A 30MB scanned book can be
40 pages; a 2MB text book can be 800. Splitting on bytes would either fail small
page-dense files or needlessly fragment large sparse ones.

Cost controls (the operator sells permanent licences)
-----------------------------------------------------
* thinking mode OFF on every model call (probed: it otherwise bills reasoning
  tokens for nothing);
* the material is chunked by chapter so one call never carries a whole book;
* the 60-line note cap is machine-checked, not just requested;
* at most ONE repair retry per chunk, then the finding is reported, not looped.

Nothing here writes user-visible files. Intermediate artifacts live in the
storage backend under ``selfbuild/{user}/{job}/`` and are cleaned up on finish.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import math
import re
import time
import uuid
import zipfile
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

import httpx
from cryptography.fernet import InvalidToken
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import get_cache
from app.core.config import get_settings
from app.core.security import decrypt_secret, derive_fernet_key
from app.models.self_build import MinerUToken
from app.services import mineru_client
from app.services.config_service import get_config, get_secret
from app.services.setup_service import BuildPayload

logger = logging.getLogger("kbsite.selfbuild")

__all__ = [
    "PROGRESS_STAGE_LABELS",
    "SPLIT_PAGES",
    "STAGE_WEIGHTS",
    "PdfPart",
    "build_progress_detail",
    "call_build_model",
    "call_pooled_model",
    "cancel_preview",
    "chunk_markdown",
    "clear_progress_heartbeat",
    "count_pages",
    "count_ppt_slides",
    "count_slides",
    "merge_mineru_zips",
    "pick_pool_model",
    "ppt_to_markdown",
    "pptx_to_markdown",
    "progress_for",
    "progress_for_fraction",
    "progress_key",
    "read_progress_heartbeat",
    "reset_pool_state",
    "settle_cancel_tokens",
    "split_pdf",
    "write_progress_heartbeat",
]

#: Pages per MinerU part (operator-ratified; official docs quote 200 and 600).
SPLIT_PAGES: Final[int] = 200

#: Stage weights for the progress bar. Parsing dominates real elapsed time, so
#: it owns the largest share — a bar that jumps to 90% then stalls reads as broken.
STAGE_WEIGHTS: Final[dict[str, tuple[int, int]]] = {
    "uploaded": (0, 2),
    "splitting": (2, 6),
    "parsing": (6, 70),
    "merging": (70, 74),
    "building": (74, 94),
    "importing": (94, 99),
    "done": (100, 100),
}

#: Material chunk ceiling in characters. qwen3.8-flash has a 1M window, but a
#: whole book in one call produces shallow notes and one failure loses everything.
#: v1.2.4: 24000 chars of dense material routinely overflowed the 16000-token
#: output ceiling; the truncated JSON then failed the contract for the WHOLE job.
#: 12000 keeps a chapter's notes + practice comfortably inside the ceiling.
_CHUNK_CHARS: Final[int] = 12000

#: Output ceiling per build call. Generous enough for a chapter's notes + practice.
_MAX_OUTPUT_TOKENS: Final[int] = 16000

#: Total wall-clock ceiling for one model call (see the call site for why httpx's
#: own timeout is not enough). Fits several calls inside the task's soft limit.
_MODEL_CALL_TIMEOUT: Final[float] = 420.0

#: Pages per vision transcription call (v1.2.3). Small batches keep one failure
#: cheap and the output JSON far below the token ceiling.
_VISION_BATCH_PAGES: Final[int] = 4

#: Render resolution: ~144 dpi, enough for small print without ballooning the
#: base64 payload sent to the model.
_RENDER_DPI: Final[int] = 144

#: Hard cap on the longest rendered edge, bounding memory on the 2GB box.
_RENDER_MAX_EDGE: Final[int] = 2200

# ---------------------------------------------------------------------------
# v1.2.4 J: model pool + operator-set concurrency ceiling
# ---------------------------------------------------------------------------

#: Per-model busy state (worker-process local): in-flight call count and the
#: monotonic deadline until which a rate-limited model is skipped. Cross-process
#: fairness comes from the Redis slot gate below, not from this dict.
_POOL_STATE: dict[str, dict[str, Any]] = {}

#: How long a model stays out of rotation after a 429 / empty reply. Short on
#: purpose: upstream throttles usually clear within seconds, and a long ban
#: would strand a single-model pool.
_POOL_COOLDOWN_SECONDS: Final[float] = 30.0

#: v2.1.1（契约10）：连续限流的冷却上限。30s 起逐次翻倍（30→60→120→240→300），
#: 封顶 300s，避免一个持续被限流的条目被无限拉长冷却、也避免反复撞上游。
_POOL_COOLDOWN_MAX_SECONDS: Final[float] = 300.0

#: v2.1.1（契约10）：智谱官方 OpenAI 兼容地址。池条目是 glm- 模型却没写地址、
#: 而主通道是 DashScope 时，自动改走这里（DashScope 的 Key 打不了智谱接口）。
_ZHIPU_BASE_URL: Final[str] = "https://open.bigmodel.cn/api/paas/v4"

#: v2.0.6（需求⑧）：一次调用内最多尝试的不同池条目数。瞬态失败立即换下一个
#: 健康条目；试满仍失败则回退主通道一次，避免全坏池无限烧配额。
_MAX_POOL_ATTEMPTS: Final[int] = 3

#: 值得换条目重试的错误类别：通道/网络/密钥/限流类故障。契约、截断等确定性
#: 失败不重试——换条目只会为同一个失败再烧一次配额。
_POOL_FAILOVER_CODES: Final[frozenset[str]] = frozenset(
    {"network", "timeout", "rate_limited", "model_error", "model_key"}
)

#: Redis key parts for the cross-job slot counter.
_SLOT_KEY_PARTS: Final[tuple[str, ...]] = ("selfbuild", "model_slots")

#: Slot TTL: a crashed worker must not hold slots forever. Longer than the
#: per-call ceiling (420s) so a live call never loses its slot mid-flight.
_SLOT_TTL: Final[int] = 900

#: Poll interval while waiting for a free slot.
_SLOT_POLL_SECONDS: Final[float] = 0.5

#: Longest a call waits for a slot before proceeding anyway (fail-open: a
#: stuck counter must never wedge the whole build queue).
_SLOT_WAIT_TIMEOUT: Final[float] = 600.0

#: Hard bounds for the operator-set concurrency (config value is clamped).
_MAX_CONCURRENCY_CEILING: Final[int] = 8

#: Pages rendered per batch (v1.2.4). A 200-page scan rendered all at once held
#: hundreds of MB of PNGs and blew the 256M worker-selfbuild limit; rendering in
#: small batches and releasing each after use bounds peak memory to one batch.
_RENDER_BATCH_PAGES: Final[int] = 8

# ---------------------------------------------------------------------------
# v2.0.1: fine-grained progress heartbeat + progress-aware stall window
# ---------------------------------------------------------------------------

#: Default stall window (minutes). The watchdog reaps a job only after this much
#: silence on its progress heartbeat — NOT after an absolute wall-clock ceiling,
#: so a slow-but-alive book (dense pages, a throttled model) is never killed.
#: Overridable from the console via the ``selfbuild_stall_minutes`` config row.
_STALL_MINUTES_DEFAULT: Final[int] = 30

#: Config key the watchdog reads directly (bypassing the write whitelist, which
#: this iteration does not extend). A row may be seeded by the operator; absent
#: row falls back to ``_STALL_MINUTES_DEFAULT``.
_STALL_CONFIG_KEY: Final[str] = "selfbuild_stall_minutes"

#: Redis key parts for the per-job progress heartbeat. The DB ``report_json``
#: mirror is the source of truth for the UI; this key is a low-latency copy the
#: watchdog can read without a JSON parse, and it expires so a dead job's
#: heartbeat cannot outlive it.
_PROGRESS_KEY_PARTS: Final[tuple[str, ...]] = ("selfbuild", "progress")

#: Heartbeat TTL: comfortably longer than the stall window so a live job's key
#: never expires mid-flight, but a crashed worker's key self-clears.
_PROGRESS_TTL: Final[int] = 7200

#: How often (seconds) the heartbeat is refreshed while a batch is in flight, so
#: a slow model call still counts as "alive" between batch completions.
_HEARTBEAT_INTERVAL: Final[float] = 15.0

#: Output ceiling for one transcription batch (4 dense pages fit comfortably).
_VISION_MAX_TOKENS: Final[int] = 8000

_VISION_TRANSCRIBE_SYSTEM: Final[str] = (
    "你是文档转写引擎。用户给你若干张按顺序编号的文档页面图片，请把每页内容"
    "忠实转写为 Markdown：正文、标题层级、列表、表格（Markdown 表格语法）、"
    "公式（LaTeX，行内 $...$，独立 $$...$$）都要保留；不要概括、不要评论、"
    "不要遗漏正文；页眉页脚与页码可省略；看不清的内容标注 [无法辨认]。"
    "插图处理：页面中的插图、照片、示意图不要描述也不要转写其内容，"
    "在插图原本出现的位置输出占位标记 [[FIGk]]，k 为该页插图按从上到下、"
    "从左到右出现顺序的编号（从 1 开始）；严禁编造图片文件名，"
    "严禁输出 image_placeholder 或任何 ![](图片路径) 形式的图片引用。"
    '只输出一个 JSON 对象，格式 {"pages":[{"page":页码数字,'
    '"markdown":"该页转写内容"}]}，pages 数组必须覆盖每一张输入图片，'
    "page 用图片前标注的序号。不要输出 JSON 以外的任何文字。"
)

_VISION_POLISH_SYSTEM: Final[str] = (
    "你是讲义整理引擎。输入是从演示文稿逐页本地抽取的 Markdown 草稿"
    "（可能含 ![[图片名]] 引用），以及其中部分图片。请把草稿整理成通顺、"
    "结构清晰的 Markdown：修正抽取产生的断行、乱序与乱码；保留全部知识内容、"
    "「## 第 N 页」页码结构、表格与图片引用（引用名必须原样保留，不得改名、"
    "不得删除、不得新增）；演讲者备注折叠块保留。不要概括删减正文，不要添加"
    "原文没有的知识。直接输出整理后的 Markdown 全文，不要代码围栏，"
    "不要任何解释。"
)


@dataclass(frozen=True, slots=True)
class PdfPart:
    """One split part of the uploaded document.

    Attributes:
        index: 0-based part index.
        data: the PDF bytes for this part.
        first_page: 1-based first page in the original document.
        last_page: 1-based last page (inclusive).
    """

    index: int
    data: bytes
    first_page: int
    last_page: int

    @property
    def pages(self) -> int:
        """How many pages this part carries."""
        return self.last_page - self.first_page + 1


def count_pages(data: bytes) -> int:
    """Count a PDF's pages.

    Args:
        data: the PDF bytes.

    Returns:
        int: page count.

    Raises:
        ValueError: the file is not a readable PDF (encrypted or corrupt). The
        caller maps this to the ``bad_file`` explanation.
    """
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            # An encrypted PDF cannot be parsed by MinerU either; say so plainly
            # rather than letting the user wait for an upstream failure.
            try:
                reader.decrypt("")
            except Exception as exc:
                raise ValueError("encrypted") from exc
        return len(reader.pages)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("unreadable") from exc


def count_slides(data: bytes) -> int:
    """Count a .pptx deck's slides (1.2.1 task 5).

    Slide count plays the same role page count plays for PDFs: quota check,
    charging and the source map all reuse the existing per-page machinery.

    Args:
        data: the .pptx bytes.

    Returns:
        int: slide count.

    Raises:
        ValueError: the file is not a readable .pptx (corrupt, or the old binary
        .ppt format renamed). The caller maps this to a plain-language refusal.
    """
    from pptx import Presentation

    try:
        prs = Presentation(io.BytesIO(data))
        return len(prs.slides)
    except Exception as exc:
        raise ValueError("unreadable") from exc


def pptx_to_markdown(data: bytes) -> tuple[str, dict[str, bytes], list[dict[str, Any]]]:
    """Extract a .pptx deck into markdown + images locally (1.2.1 task 5).

    Why local instead of MinerU: the upstream has no documented pptx support and
    the whole client/split/storage path is PDF-shaped. A .pptx is a zip of XML +
    media, so python-pptx can emit exactly the ``markdown + images`` shape the
    build step already consumes — skipping the upstream queue and its quota.

    Output shape mirrors :func:`merge_mineru_zips` so everything downstream
    (chunk → build → pack → import_zip → search_vector) is reused unchanged:
    one ``## 第 N 页`` heading per slide, slide title as ``###``, text frames as
    prose/tables, pictures deduplicated by content hash and referenced inline.

    Args:
        data: the .pptx bytes.

    Returns:
        tuple: ``(markdown, images_by_name, image_meta)``; meta carries
        width/height/repeat/context_hint/referenced like the MinerU merge.

    Raises:
        ValueError: the deck cannot be read.
    """
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    try:
        prs = Presentation(io.BytesIO(data))
    except Exception as exc:
        raise ValueError("unreadable") from exc

    chunks: list[str] = []
    images: dict[str, bytes] = {}
    meta_by_name: dict[str, dict[str, Any]] = {}
    seen_hashes: dict[str, int] = {}

    def _register_image(raw: bytes, ext: str) -> str | None:
        """Store one picture once; repeated bytes reuse the first name."""
        if not raw:
            return None
        digest = _digest(raw)
        for name, info in meta_by_name.items():
            if info["digest"] == digest:
                seen_hashes[digest] = seen_hashes.get(digest, 1) + 1
                return name
        name = f"slide{len(images) + 1}.{ext.lstrip('.') or 'png'}"
        images[name] = raw
        width, height = _image_size(raw)
        meta_by_name[name] = {
            "name": name,
            "width": width,
            "height": height,
            "digest": digest,
        }
        seen_hashes[digest] = 1
        return name

    def _walk_shapes(shapes: Any, lines: list[str]) -> None:
        for shape in shapes:
            if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                _walk_shapes(shape.shapes, lines)
                continue
            if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                try:
                    blob = shape.image.blob
                    ext = shape.image.ext or "png"
                except Exception:
                    # 损坏/不支持的内嵌图：跳过该图，不拖垮整页抽取。
                    logger.debug("pptx: unreadable picture shape skipped", exc_info=True)
                    continue
                name = _register_image(blob, ext)
                if name:
                    lines.append(f"![[{name}]]")
                continue
            if getattr(shape, "has_table", False):
                table = shape.table
                rows = [
                    "| "
                    + " | ".join(cell.text.strip().replace("\n", " ") for cell in row.cells)
                    + " |"
                    for row in table.rows
                ]
                if rows:
                    lines.append(rows[0])
                    lines.append("|" + "---|" * len(table.columns))
                    lines.extend(rows[1:])
                continue
            if getattr(shape, "has_text_frame", False):
                for para in shape.text_frame.paragraphs:
                    text = "".join(run.text for run in para.runs).strip()
                    if not text:
                        continue
                    # 缩进层级转列表，保留讲义的条目结构。
                    prefix = "- " if para.level > 0 else ""
                    lines.append(f"{prefix}{text}")

    for index, slide in enumerate(prs.slides, start=1):
        lines: list[str] = [f"## 第 {index} 页"]
        title = ""
        try:
            if slide.shapes.title is not None and slide.shapes.title.has_text_frame:
                title = slide.shapes.title.text_frame.text.strip()
        except Exception:
            title = ""
        if title:
            lines.append(f"### {title}")
        body: list[str] = []
        _walk_shapes(slide.shapes, body)
        # 标题文本会在正文遍历里重复出现一次，去掉紧邻标题的重复行。
        if title:
            body = [ln for ln in body if ln.strip() != title]
        lines.extend(body)
        # 演讲者备注也是学习素材，折叠保留。
        try:
            if slide.has_notes_slide:
                notes = slide.notes_slide.notes_text_frame.text.strip()
                if notes:
                    lines.append("")
                    lines.append("> [!note]- 演讲者备注")
                    lines.extend(f"> {ln}" for ln in notes.splitlines())
        except Exception:
            # 备注损坏不影响正文抽取，记日志即可。
            logger.debug("pptx: unreadable notes on slide %s", index, exc_info=True)
        chunks.append("\n".join(lines))

    merged = "\n\n".join(chunks)
    meta: list[dict[str, Any]] = []
    for name, info in meta_by_name.items():
        meta.append(
            {
                "name": name,
                "width": info["width"],
                "height": info["height"],
                "repeat": seen_hashes.get(info["digest"], 1),
                "context_hint": _has_figure_hint(merged, name),
                "referenced": name in merged,
            }
        )
    return merged, images, meta


def count_ppt_slides(data: bytes) -> int:
    """Count a legacy .ppt deck's slides (1.2.1 task 5b).

    Args:
        data: the .ppt bytes.

    Returns:
        int: slide count.

    Raises:
        ValueError: the file is not a readable PowerPoint 97-2003 deck.
    """
    from app.services.ppt_legacy import parse_ppt

    slides, _images = parse_ppt(data)
    return len(slides)


def ppt_to_markdown(data: bytes) -> tuple[str, dict[str, bytes], list[dict[str, Any]]]:
    """Extract a legacy .ppt deck into the same shape as :func:`pptx_to_markdown`.

    The binary reader lives in :mod:`app.services.ppt_legacy` (pure Python, no
    LibreOffice on the 2GB box). Pictures come from the Pictures stream without
    per-slide positions, so they are appended as a trailing 「本讲义图片」
    section — the build step's image funnel decides keep/drop and placement
    from context, exactly as it does for MinerU output.

    Args:
        data: the .ppt bytes.

    Returns:
        tuple: ``(markdown, images_by_name, image_meta)``.

    Raises:
        ValueError: the deck cannot be read.
    """
    from app.services.ppt_legacy import parse_ppt

    slides, raw_images = parse_ppt(data)

    chunks: list[str] = []
    for slide in slides:
        lines: list[str] = [f"## 第 {slide.index} 页"]
        if slide.title:
            lines.append(f"### {slide.title}")
        lines.extend(slide.body)
        if slide.notes:
            lines.append("")
            lines.append("> [!note]- 演讲者备注")
            lines.extend(f"> {ln}" for ln in slide.notes.splitlines())
        chunks.append("\n".join(lines))

    images: dict[str, bytes] = {}
    meta_by_name: dict[str, dict[str, Any]] = {}
    if raw_images:
        pic_lines: list[str] = ["## 本讲义图片"]
        for name, raw in raw_images.items():
            images[name] = raw
            width, height = _image_size(raw)
            meta_by_name[name] = {
                "name": name,
                "width": width,
                "height": height,
                "digest": _digest(raw),
            }
            pic_lines.append(f"![[{name}]]")
        chunks.append("\n".join(pic_lines))

    merged = "\n\n".join(chunks)
    meta: list[dict[str, Any]] = []
    for name, info in meta_by_name.items():
        meta.append(
            {
                "name": name,
                "width": info["width"],
                "height": info["height"],
                "repeat": 1,
                "context_hint": _has_figure_hint(merged, name),
                "referenced": name in merged,
            }
        )
    return merged, images, meta


# ---------------------------------------------------------------------------
# v2.0.2：Word（.docx/.doc）与 Markdown（.md）本地抽取
# ---------------------------------------------------------------------------

#: 文本文档的伪页字符数：与 PDF 一页 dense 正文同量级，配额/计费/来源映射
#: 全部复用按页机器，不需要第二套口径。
_TEXT_PAGE_CHARS: Final[int] = 1500


def _text_pages(text: str) -> int:
    """Pseudo-page count of a plain-text document (≥1 when non-empty)."""
    stripped = text.strip()
    if not stripped:
        return 0
    return max(1, math.ceil(len(stripped) / _TEXT_PAGE_CHARS))


def _paginate_markdown(text: str) -> str:
    """Prefix ``## 第 N 页`` headings every ~1500 chars, paragraph-aligned.

    The pseudo pages give the per-page machinery (quota, charging, source map)
    the same shape PDFs and decks produce. Existing headings are preserved.
    """
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    pages: list[str] = []
    current: list[str] = []
    size = 0
    for line in lines:
        current.append(line)
        size += len(line) + 1
        if size >= _TEXT_PAGE_CHARS and not line.strip():
            pages.append("\n".join(current).strip())
            current = []
            size = 0
    if current and "\n".join(current).strip():
        pages.append("\n".join(current).strip())
    if not pages:
        return ""
    return "\n\n".join(f"## 第 {i} 页\n\n{body}" for i, body in enumerate(pages, start=1))


def md_to_markdown(data: bytes) -> tuple[str, dict[str, bytes], list[dict[str, Any]]]:
    """Read an uploaded .md file into the pipeline's markdown shape.

    Args:
        data: the .md bytes (UTF-8, UTF-8-BOM or GB18030).

    Returns:
        tuple: ``(markdown, {}, [])`` — markdown documents carry no embedded
        pictures; remote image links stay verbatim for the build step to judge.

    Raises:
        ValueError: the bytes are not decodable text or contain no content.
    """
    text: str | None = None
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("unreadable")
    if not text.strip():
        raise ValueError("empty")
    return _paginate_markdown(text), {}, []


def count_md_pages(data: bytes) -> int:
    """Pseudo-page count of a .md upload (quota/charging parity with PDF)."""
    md, _images, _meta = md_to_markdown(data)
    return _text_pages(md)


def _docx_extract(data: bytes) -> tuple[list[str], dict[str, bytes], dict[str, dict[str, Any]]]:
    """Walk a .docx body in document order → lines + deduplicated pictures."""
    from docx import Document
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    try:
        doc = Document(io.BytesIO(data))
    except Exception as exc:
        raise ValueError("unreadable") from exc

    images: dict[str, bytes] = {}
    meta_by_name: dict[str, dict[str, Any]] = {}
    seen_hashes: dict[str, int] = {}

    def _register_image(raw: bytes, ext: str) -> str | None:
        if not raw:
            return None
        digest = _digest(raw)
        for name, info in meta_by_name.items():
            if info["digest"] == digest:
                seen_hashes[digest] = seen_hashes.get(digest, 1) + 1
                return name
        name = f"doc{len(images) + 1}.{ext.lstrip('.') or 'png'}"
        images[name] = raw
        width, height = _image_size(raw)
        meta_by_name[name] = {"name": name, "width": width, "height": height, "digest": digest}
        seen_hashes[digest] = 1
        return name

    def _paragraph_lines(para: Any) -> list[str]:
        out: list[str] = []
        # 内嵌图片（DrawingML 与旧式 VML 都收）。
        for blip in para._p.iter(qn("a:blip")):
            rid = blip.get(qn("r:embed"))
            if not rid:
                continue
            try:
                part = doc.part.related_parts[rid]
                raw = bytes(part.blob)
                ext = str(getattr(part, "partname", "")).rsplit(".", 1)[-1]
            except Exception:
                logger.debug("docx: unreadable drawing picture skipped", exc_info=True)
                continue
            name = _register_image(raw, ext)
            if name:
                out.append(f"![[{name}]]")
        # VML 命名空间不在 python-docx 的 nsmap 里，用完整 URI。
        for shape in para._p.iter("{urn:schemas-microsoft-com:vml}imagedata"):
            rid = shape.get(qn("r:id"))
            if not rid:
                continue
            try:
                part = doc.part.related_parts[rid]
                raw = bytes(part.blob)
                ext = str(getattr(part, "partname", "")).rsplit(".", 1)[-1]
            except Exception:
                logger.debug("docx: unreadable VML picture skipped", exc_info=True)
                continue
            name = _register_image(raw, ext)
            if name:
                out.append(f"![[{name}]]")
        text = para.text.strip()
        if text:
            style = str(getattr(para.style, "name", "") or "")
            if style.startswith("Heading"):
                digits = "".join(ch for ch in style if ch.isdigit())
                level = min(6, max(1, int(digits))) if digits else 1
                out.append(f"{'#' * (level + 2)} {text}")
            elif style.startswith("List"):
                out.append(f"- {text}")
            else:
                out.append(text)
        return out

    lines: list[str] = []
    for child in doc.element.body.iterchildren():
        if child.tag == qn("w:p"):
            lines.extend(_paragraph_lines(Paragraph(child, doc)))
        elif child.tag == qn("w:tbl"):
            table = Table(child, doc)
            rows = [
                "| " + " | ".join(cell.text.strip().replace("\n", " ") for cell in row.cells) + " |"
                for row in table.rows
            ]
            if rows:
                lines.append(rows[0])
                lines.append("|" + "---|" * len(table.columns))
                lines.extend(rows[1:])
    return lines, images, meta_by_name


def docx_to_markdown(data: bytes) -> tuple[str, dict[str, bytes], list[dict[str, Any]]]:
    """Extract a .docx into markdown + images locally (v2.0.2).

    Same contract as :func:`pptx_to_markdown`: pseudo pages of ~1500 chars with
    ``## 第 N 页`` headings, pictures deduplicated by content hash and referenced
    inline, so chunk → build → pack → import_zip is reused unchanged.

    Args:
        data: the .docx bytes.

    Returns:
        tuple: ``(markdown, images_by_name, image_meta)``.

    Raises:
        ValueError: the file cannot be read or has no extractable content.
    """
    lines, images, meta_by_name = _docx_extract(data)
    body = "\n\n".join(ln for ln in lines if ln.strip())
    if not body.strip():
        raise ValueError("empty")
    merged = _paginate_markdown(body)
    meta: list[dict[str, Any]] = []
    for name, info in meta_by_name.items():
        meta.append(
            {
                "name": name,
                "width": info["width"],
                "height": info["height"],
                "repeat": 1,
                "context_hint": _has_figure_hint(merged, name),
                "referenced": name in merged,
            }
        )
    return merged, images, meta


def count_docx_pages(data: bytes) -> int:
    """Pseudo-page count of a .docx upload."""
    md, _images, _meta = docx_to_markdown(data)
    return _text_pages(md)


def doc_to_markdown(data: bytes) -> tuple[str, dict[str, bytes], list[dict[str, Any]]]:
    """Best-effort text extraction from a legacy Word 97-2003 .doc (v2.0.2).

    Pure ``olefile`` + ``struct`` (same discipline as :mod:`ppt_legacy` — no
    LibreOffice on the 2GB box). Only the simple contiguous-text case is
    supported; complex (piece-table) documents raise a plain-language refusal
    asking the user to re-save as .docx. Pictures in .doc are not extracted.

    Args:
        data: the .doc bytes.

    Returns:
        tuple: ``(markdown, {}, [])``.

    Raises:
        ValueError: ``legacy_complex`` (re-save as .docx), ``unreadable`` or
        ``empty``.
    """
    import struct

    import olefile

    try:
        ole = olefile.OleFileIO(io.BytesIO(data))
    except Exception as exc:
        raise ValueError("unreadable") from exc
    try:
        if not ole.exists("WordDocument"):
            raise ValueError("unreadable")
        word = ole.openstream("WordDocument").read()
        if len(word) < 0x40:
            raise ValueError("unreadable")
        flags = struct.unpack_from("<H", word, 0x000A)[0]
        if flags & 0x0004:  # fComplex: piece table — out of scope, refuse plainly
            raise ValueError("legacy_complex")
        table_name = "1Table" if flags & 0x0200 else "0Table"
        if not ole.exists(table_name):
            raise ValueError("unreadable")
        table = ole.openstream(table_name).read()
        fc_min = struct.unpack_from("<I", word, 0x0018)[0]
        fc_mac = struct.unpack_from("<I", word, 0x001C)[0]
        ccp_text = struct.unpack_from("<I", table, 0x004C)[0] if len(table) > 0x50 else 0
        if ccp_text <= 0 or fc_mac <= fc_min:
            raise ValueError("empty")
        raw = word[fc_min:fc_mac]
        text: str | None = None
        if len(raw) == ccp_text * 2:
            try:
                text = raw.decode("utf-16-le")
            except UnicodeDecodeError:
                text = None
        if text is None:
            for encoding in ("cp1252", "gbk", "gb18030", "latin-1"):
                try:
                    text = raw.decode(encoding)
                    break
                except UnicodeDecodeError:
                    continue
        if text is None:
            raise ValueError("unreadable")
        # Word 控制字符：\r=段落、\x07=表格/单元格边界、\x0b=软换行。
        text = text.replace("\x07", "\n").replace("\x0b", "\n").replace("\r", "\n")
        text = "".join(ch for ch in text if ch == "\n" or ch == "\t" or ord(ch) >= 32)
        if not text.strip():
            raise ValueError("empty")
        return _paginate_markdown(text), {}, []
    finally:
        ole.close()


def count_doc_pages(data: bytes) -> int:
    """Pseudo-page count of a legacy .doc upload."""
    md, _images, _meta = doc_to_markdown(data)
    return _text_pages(md)


def split_pdf(data: bytes, *, pages_per_part: int = SPLIT_PAGES) -> list[PdfPart]:
    """Split a PDF into parts of at most ``pages_per_part`` pages.

    A document at or below the threshold is returned as a single part unchanged
    (byte-identical), so the common case pays no re-encoding cost.

    Args:
        data: the PDF bytes.
        pages_per_part: page ceiling per part.

    Returns:
        list[PdfPart]: parts in order, covering every page exactly once.
    """
    from pypdf import PdfReader, PdfWriter

    total = count_pages(data)
    if total <= pages_per_part:
        return [PdfPart(index=0, data=data, first_page=1, last_page=total)]

    reader = PdfReader(io.BytesIO(data))
    parts: list[PdfPart] = []
    for start in range(0, total, pages_per_part):
        end = min(start + pages_per_part, total)
        writer = PdfWriter()
        for page_index in range(start, end):
            writer.add_page(reader.pages[page_index])
        buffer = io.BytesIO()
        writer.write(buffer)
        parts.append(
            PdfPart(
                index=len(parts),
                data=buffer.getvalue(),
                first_page=start + 1,
                last_page=end,
            )
        )
    return parts


# ---------------------------------------------------------------------------
# Merging MinerU output
# ---------------------------------------------------------------------------


#: Generic aggregate markdown names MinerU (or a re-layout pass) may emit alongside
#: the book-named transcription. Used ONLY as a tie-break AFTER two sources are
#: proven content-equivalent — never to infer content from a name (S16).
_GENERIC_MD_RE: Final[re.Pattern[str]] = re.compile(
    r"^(full|merged|merge|output|result|combined|all|concat)([_-]?\d+)?\.md$",
    re.IGNORECASE,
)


def _md_signature(text: str) -> dict[str, Any]:
    """Cheap content fingerprint: pure-text volume, image refs, headings.

    Deliberately NOT a full-text diff (two 80k-char books would cost seconds per
    pair). Volume ratio + reference/heading containment is enough to recognise a
    re-layout of the SAME book while leaving genuinely different chapters apart.
    """
    refs = {m.rsplit("/", 1)[-1] for m in re.findall(r"!\[[^\]]*\]\(([^)]+)\)", text)}
    refs |= {m.strip().rsplit("/", 1)[-1] for m in re.findall(r"!\[\[([^\]|]+)", text)}
    headings = {
        re.sub(r"\s+", "", line.lstrip("#").strip())
        for line in text.splitlines()
        if line.lstrip().startswith("#")
    }
    headings.discard("")
    plain = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    plain = re.sub(r"!\[\[[^\]]*\]\]", "", plain)
    plain = re.sub(r"\s+", "", plain)
    return {"chars": len(plain), "refs": refs, "headings": headings}


def _containment(a: set[str], b: set[str]) -> float:
    """How much of the smaller set sits inside the larger (0 when either empty)."""
    smaller = min(len(a), len(b))
    if smaller == 0:
        return 0.0
    return len(a & b) / smaller


def _is_duplicate_source(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Whether two markdowns are transcriptions of the SAME material.

    Requires similar pure-text volume AND strong reference/heading overlap. When
    neither carries references nor headings we cannot prove overlap, so we keep
    both — dropping real content is worse than keeping a duplicate.
    """
    lo, hi = sorted((a["chars"], b["chars"]))
    if hi == 0 or lo / hi < 0.8:
        return False
    if a["refs"] and b["refs"]:
        return _containment(a["refs"], b["refs"]) >= 0.9
    if a["headings"] and b["headings"]:
        return _containment(a["headings"], b["headings"]) >= 0.8
    return False


def _select_primary_sources(
    md_texts: dict[str, str], part_index: int
) -> tuple[list[str], list[dict[str, Any]], dict[str, str]]:
    """Pick ONE primary markdown per equivalence group; register the rest.

    A part zip may ship the book-named transcription AND a ``full.md`` re-layout
    of the same whole book (operator-observed: 8.35万 vs 8.37万 chars, 445 image
    refs each). Concatenating both would double the book into the build model and
    double every image reference, corrupting the repeat-count funnel (S21).

    Returns:
        tuple: ``(kept_names_in_order, excluded_records, effective_texts)`` where
        ``effective_texts`` carries the (possibly internally-trimmed) markdown the
        caller must actually merge.
    """
    # A single markdown can itself carry the book twice (a concat pass appended a
    # re-layout into the same file). Detect a repeated heading sequence and keep
    # the first copy only.
    md_texts = dict(md_texts)
    internal_excluded: list[dict[str, Any]] = []
    for name in list(md_texts):
        halves = _internal_duplicate_halves(md_texts[name])
        if halves is None:
            continue
        first, second = halves
        md_texts[name] = first
        internal_excluded.append(
            {
                "part": part_index + 1,
                "kept": name.rsplit("/", 1)[-1],
                "excluded": f"{name.rsplit('/', 1)[-1]}（内部重复后半）",
                "kept_chars": len(re.sub(r"\s+", "", first)),
                "excluded_chars": len(re.sub(r"\s+", "", second)),
                "kept_refs": len(_md_signature(first)["refs"]),
                "excluded_refs": len(_md_signature(second)["refs"]),
                "reason": "duplicate_source_internal",
            }
        )
    signatures = {name: _md_signature(text) for name, text in md_texts.items()}
    groups: list[list[str]] = []
    for name in sorted(md_texts):
        for group in groups:
            if _is_duplicate_source(signatures[name], signatures[group[0]]):
                group.append(name)
                break
        else:
            groups.append([name])

    kept: list[str] = []
    excluded: list[dict[str, Any]] = []
    for group in groups:
        # Prefer the book-named source over a generic aggregate; then the fuller
        # text; then name for determinism.
        primary = min(
            group,
            key=lambda n: (
                1 if _GENERIC_MD_RE.match(n.rsplit("/", 1)[-1]) else 0,
                -signatures[n]["chars"],
                n,
            ),
        )
        kept.append(primary)
        for name in group:
            if name == primary:
                continue
            excluded.append(
                {
                    "part": part_index + 1,
                    "kept": primary.rsplit("/", 1)[-1],
                    "excluded": name.rsplit("/", 1)[-1],
                    "kept_chars": signatures[primary]["chars"],
                    "excluded_chars": signatures[name]["chars"],
                    "kept_refs": len(signatures[primary]["refs"]),
                    "excluded_refs": len(signatures[name]["refs"]),
                    "reason": "duplicate_source",
                }
            )
    kept.sort(key=lambda n: sorted(md_texts).index(n))
    return kept, internal_excluded + excluded, md_texts


def _internal_duplicate_halves(text: str) -> tuple[str, str] | None:
    """If a markdown repeats its whole heading sequence, return (first, second).

    Guards against a concat pass appending a re-layout INTO the same file (one
    ``full.md`` that is really the book twice). Requires >=4 headings and the
    second half mirroring the first; a normal book with recurring section titles
    (e.g. every chapter ends with 「练习」) does not mirror as a whole sequence.
    """
    matches = list(re.finditer(r"(?m)^#{1,2}[^\n]*$", text))
    if len(matches) < 4 or len(matches) % 2:
        return None
    half = len(matches) // 2
    first_titles = [re.sub(r"\s+", "", m.group()) for m in matches[:half]]
    second_titles = [re.sub(r"\s+", "", m.group()) for m in matches[half:]]
    if first_titles != second_titles:
        return None
    cut = matches[half].start()
    first, second = text[:cut], text[cut:]
    sig_a, sig_b = _md_signature(first), _md_signature(second)
    lo, hi = sorted((sig_a["chars"], sig_b["chars"]))
    if hi == 0 or lo / hi < 0.8:
        return None
    return first, second


def merge_mineru_zips(
    zips: list[bytes],
    *,
    page_offsets: list[int] | None = None,
    duplicate_sources: list[dict[str, Any]] | None = None,
) -> tuple[str, dict[str, bytes], list[dict[str, Any]]]:
    """Merge part zips into ONE markdown plus ONE images folder.

    The operator asked for exactly this shape before the build step. MinerU emits
    ``*.md`` plus an ``images/`` folder per part; merging naively would collide on
    image names (every part has ``image_0.jpg``), so each part's pictures are
    prefixed with its index and every reference is rewritten to match.

    When a part ships several markdowns that are transcriptions of the SAME
    material (book-named + ``full.md`` re-layout), only the primary is merged and
    the rest are registered as excluded duplicate sources — never concatenated.

    Args:
        zips: one result zip per part, in order.
        page_offsets: optional first-page numbers, for the source map.
        duplicate_sources: optional list appended with one record per excluded
            duplicate source, for the job report / audit trail.

    Returns:
        tuple: ``(merged_markdown, images_by_name, image_meta)``. ``image_meta``
        carries width/height/repeat/context_hint for the rule funnel.
    """
    markdown_chunks: list[str] = []
    images: dict[str, bytes] = {}
    seen_hashes: dict[str, int] = {}
    meta_by_name: dict[str, dict[str, Any]] = {}

    for part_index, blob in enumerate(zips):
        if not blob:
            continue
        try:
            archive = zipfile.ZipFile(io.BytesIO(blob))
        except zipfile.BadZipFile:
            logger.warning("selfbuild: part %s returned a bad zip", part_index)
            continue
        with archive:
            names = archive.namelist()
            md_texts = {
                n: archive.read(n).decode("utf-8", errors="replace")
                for n in names
                if n.lower().endswith(".md")
            }
            md_names, excluded, md_texts = _select_primary_sources(md_texts, part_index)
            if duplicate_sources is not None:
                duplicate_sources.extend(excluded)
            # Rename this part's pictures first, so the markdown rewrite below
            # can point at the final names. Only pictures referenced by the KEPT
            # markdowns count toward the repeat funnel — a dropped duplicate must
            # not inflate header-image repeats (S21).
            kept_text = "\n".join(md_texts[n] for n in md_names)
            rename: dict[str, str] = {}
            for name in names:
                if not _is_image(name):
                    continue
                raw = archive.read(name)
                leaf = name.rsplit("/", 1)[-1]
                final = f"p{part_index + 1}-{leaf}"
                digest = _digest(raw)
                if leaf in kept_text or name in kept_text:
                    seen_hashes[digest] = seen_hashes.get(digest, 0) + 1
                if digest in {v["digest"] for v in meta_by_name.values()}:
                    # Identical bytes already stored: reuse that name so a repeated
                    # header image is counted, not duplicated.
                    existing = next(k for k, v in meta_by_name.items() if v["digest"] == digest)
                    rename[name] = existing
                    continue
                images[final] = raw
                rename[name] = final
                width, height = _image_size(raw)
                meta_by_name[final] = {
                    "name": final,
                    "width": width,
                    "height": height,
                    "digest": digest,
                    "repeat": 1,
                }
            for md_name in md_names:
                text = md_texts[md_name]
                for original, final in rename.items():
                    leaf = original.rsplit("/", 1)[-1]
                    text = text.replace(original, f"images/{final}")
                    text = text.replace(f"images/{leaf}", f"images/{final}")
                    text = text.replace(f"({leaf})", f"(images/{final})")
                offset = (page_offsets or [])[part_index] if page_offsets else 0
                if offset:
                    markdown_chunks.append(f"\n\n<!-- 原文第 {offset} 页起 -->\n\n{text}")
                else:
                    markdown_chunks.append(text)

    merged = "\n\n".join(markdown_chunks)
    # Repeat counts and prose hints drive the zero-cost funnel (S21/S23).
    meta: list[dict[str, Any]] = []
    for name, info in meta_by_name.items():
        repeats = seen_hashes.get(info["digest"], 1)
        meta.append(
            {
                "name": name,
                "width": info["width"],
                "height": info["height"],
                "repeat": repeats,
                "context_hint": _has_figure_hint(merged, name),
                "referenced": name in merged,
            }
        )
    return merged, images, meta


def _is_image(name: str) -> bool:
    """Whether a zip entry is a picture we handle."""
    return bool(re.search(r"\.(png|jpe?g|gif|webp|bmp|avif)$", name, re.IGNORECASE))


def _digest(data: bytes) -> str:
    """Content hash, for detecting repeated header/footer pictures."""
    import hashlib

    return hashlib.sha256(data).hexdigest()


def _image_size(data: bytes) -> tuple[int, int]:
    """Read a picture's pixel size without decoding the whole image."""
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as img:
            return int(img.width), int(img.height)
    except Exception:
        return 0, 0


_FIGURE_HINT_RE: Final[re.Pattern[str]] = re.compile(
    r"(图\s*\d+[-–.]\d+|如图所示|下图|示意图|Figure\s*\d+|Fig\.\s*\d+)", re.IGNORECASE
)


def _has_figure_hint(markdown: str, image_name: str) -> bool:
    """Whether prose near this picture's reference calls it a figure (S23)."""
    for match in re.finditer(re.escape(image_name), markdown):
        window = markdown[max(0, match.start() - 200) : match.end() + 200]
        if _FIGURE_HINT_RE.search(window):
            return True
    return False


# ---------------------------------------------------------------------------
# Chunking and the build model call
# ---------------------------------------------------------------------------


def chunk_markdown(markdown: str, *, max_chars: int = _CHUNK_CHARS) -> list[str]:
    """Split merged markdown into chapter-aligned chunks.

    Cuts at top-level headings when possible so a chunk is a coherent unit; falls
    back to a hard character cut for books with no headings. Never drops content.

    Args:
        markdown: the merged source.
        max_chars: soft ceiling per chunk.

    Returns:
        list[str]: chunks in order.
    """
    if len(markdown) <= max_chars:
        return [markdown] if markdown.strip() else []
    sections = re.split(r"(?m)^(?=#{1,2}\s)", markdown)
    chunks: list[str] = []
    current = ""
    for section in sections:
        if not section:
            continue
        if len(section) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            start = 0
            while start < len(section):
                piece = section[start : start + max_chars]
                if start + max_chars < len(section):
                    # v1.2.4: end hard cuts on a line boundary so a cut never
                    # lands inside frontmatter or a table row (which used to
                    # break the build JSON contract for heading-less books).
                    cut = piece.rfind("\n")
                    if cut > max_chars // 2:
                        piece = piece[: cut + 1]
                chunks.append(piece)
                start += len(piece)
            continue
        if len(current) + len(section) > max_chars:
            chunks.append(current)
            current = section
        else:
            current += section
    if current:
        chunks.append(current)
    return chunks


def _is_dashscope_base(base_url: str) -> bool:
    """Whether an OpenAI-compatible root belongs to DashScope (v2.1.1 契约10).

    Matched on the vendor host substring, not the full URL: operators may use
    a regional or proxy variant of ``dashscope.aliyuncs.com``.
    """
    return "dashscope" in base_url.lower()


def _retry_after_seconds(raw: str | None) -> float | None:
    """Parse an HTTP ``Retry-After`` header into seconds (v2.1.1 契约10).

    Only the delta-seconds form is honoured; an HTTP-date or garbage value
    returns None so the caller falls back to its local exponential cooldown.
    The value is clamped to the cooldown ceiling — a hostile or mistaken
    multi-hour header must not ban a pool entry for the rest of the day.

    Args:
        raw: the header value, possibly absent.

    Returns:
        float | None: bounded wait in seconds, or None when unparsable.
    """
    if raw is None:
        return None
    try:
        seconds = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if seconds < 0:
        return None
    return min(seconds, _POOL_COOLDOWN_MAX_SECONDS)


def _cool_pool_entry(state: dict[str, Any], *, retry_after: float | None = None) -> None:
    """Put one entry into cooldown, escalating on consecutive throttles.

    v2.1.1（契约10）：连续 rate_limited 从 30s 起逐次翻倍，封顶 300s；
    上游给了 Retry-After 时冷却不短于它（同样封顶）。成功一次即清零
    （见 :func:`_pool_success`）。其他瞬态失败（network/timeout 等）沿用
    基础 30s，不升级——升级只针对「持续限流」这一种信号。
    """
    strikes = int(state.get("rate_strikes") or 0) + 1
    state["rate_strikes"] = strikes
    delay = min(
        _POOL_COOLDOWN_SECONDS * (2 ** (strikes - 1)), _POOL_COOLDOWN_MAX_SECONDS
    )
    if retry_after is not None:
        delay = max(delay, min(retry_after, _POOL_COOLDOWN_MAX_SECONDS))
    state["cooldown_until"] = time.monotonic() + delay


def _pool_success(state: dict[str, Any]) -> None:
    """A healthy reply clears the entry's cooldown AND its escalation counter."""
    state["cooldown_until"] = 0.0
    state["rate_strikes"] = 0


async def call_build_model(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    max_tokens: int = _MAX_OUTPUT_TOKENS,
    usage_sink: dict[str, int] | None = None,
    retry_after_sink: dict[str, float] | None = None,
) -> tuple[str, int, mineru_client.ParseErrorInfo | None]:
    """One non-streaming build call, thinking mode disabled.

    The AI gateway only streams (``stream=True`` is hard-coded there), and a
    batch transwrite wants one complete JSON body — so this is a separate,
    deliberately small call path rather than a change to the gateway that every
    chat request depends on.

    Args:
        client: shared HTTP client.
        base_url: OpenAI-compatible root (DashScope compatible-mode, or the
            Zhipu bigmodel endpoint — the vendor decides the thinking knob).
        api_key: plaintext key, server-side only.
        model: model id (qwen3.8-flash).
        messages: system + user messages.
        max_tokens: output ceiling.
        usage_sink: optional dict filled with prompt_tokens/completion_tokens/
            total_tokens so the caller can accumulate per-job usage (v2.0.2).
        retry_after_sink: optional dict; on a 429 the upstream ``Retry-After``
            (seconds) is written here so the pool cooldown can respect it
            (v2.1.1 契约10).

    Returns:
        tuple: ``(text, tokens_used, error)``.
    """
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "stream": False,
    }
    # v2.1.1（契约10）：关思考的开关按供应商分家。智谱 bigmodel 不认
    # enable_thinking（会被忽略甚至报参数错），要用 thinking={"type":"disabled"}；
    # DashScope 兼容模式保持 enable_thinking=False（实测不带会按推理 token 计费）。
    if "bigmodel.cn" in base_url.lower():
        body["thinking"] = {"type": "disabled"}
    else:
        body["enable_thinking"] = False
    try:
        # asyncio.wait_for bounds the WHOLE call. httpx's timeout is per socket
        # operation, so an upstream dribbling bytes slowly never trips it — that
        # is how a build hangs forever while looking alive.
        resp = await asyncio.wait_for(
            client.post(
                f"{base_url.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json=body,
                timeout=300.0,
            ),
            timeout=_MODEL_CALL_TIMEOUT,
        )
    except (TimeoutError, httpx.HTTPError) as exc:
        return "", 0, mineru_client.explain_error(exc=exc)

    try:
        payload = resp.json()
    except ValueError:
        return "", 0, mineru_client.PARSE_ERRORS["model_error"]

    if resp.status_code in (401, 403):
        return "", 0, mineru_client.PARSE_ERRORS["model_key"]
    if resp.status_code == 429:
        # v2.1.1（契约10）：上游明说了要等多久（Retry-After 秒）就照办，
        # 冷却不短于这个数；缺失/非法时回退本地指数冷却。
        if retry_after_sink is not None:
            delay = _retry_after_seconds(resp.headers.get("Retry-After"))
            if delay is not None:
                retry_after_sink["retry_after"] = delay
        return "", 0, mineru_client.PARSE_ERRORS["rate_limited"]
    if resp.status_code >= 300 or "error" in payload:
        message = str((payload.get("error") or {}).get("message") or "")
        if "quota" in message.lower() or "balance" in message.lower() or "欠费" in message:
            return "", 0, mineru_client.PARSE_ERRORS["model_key"]
        return "", 0, mineru_client.PARSE_ERRORS["model_error"]

    choices = payload.get("choices") or []
    text = ""
    finish_reason = ""
    if choices:
        text = str((choices[0].get("message") or {}).get("content") or "")
        finish_reason = str(choices[0].get("finish_reason") or "")
    usage = payload.get("usage") or {}
    tokens = int(usage.get("total_tokens") or 0)
    if usage_sink is not None:
        # v2.0.2：取消按 token 计费需要输入/输出拆分（两档单价不同）。
        # 上游偶发缺省字段时按 0 计，绝不让统计口径抛错影响解析主链路。
        usage_sink["prompt_tokens"] = int(usage.get("prompt_tokens") or 0)
        usage_sink["completion_tokens"] = int(usage.get("completion_tokens") or 0)
        usage_sink["total_tokens"] = tokens
    if not text.strip():
        # v1.2.4: an empty reply is a transient blip (upstream hiccup / throttle),
        # not a permanent model fault — classify it retryable so the build step
        # retries with backoff instead of failing the book outright.
        return "", tokens, mineru_client.PARSE_ERRORS["rate_limited"]
    if finish_reason == "length":
        # v1.2.4: a truncated reply is NOT a quality problem — the JSON is simply
        # cut off. Callers shrink the chunk (build) or the batch (transcription)
        # instead of reporting "笔记质量不达标" for what is a length overflow.
        return text, tokens, mineru_client.PARSE_ERRORS["output_truncated"]
    return text, tokens, None


def _pool_state(model: str) -> dict[str, Any]:
    """Return (creating if needed) the busy-state record for one pool model."""
    return _POOL_STATE.setdefault(
        model, {"inflight": 0, "cooldown_until": 0.0, "rate_strikes": 0}
    )


def pick_pool_model(
    pool: list[dict[str, Any]], *, exclude: set[str] | None = None
) -> dict[str, Any] | None:
    """Pick the least busy pool model (in-flight / weight), skipping cooldowns.

    Args:
        pool: normalised pool entries (``model`` required, ``weight`` >= 1).
        exclude: entry labels already tried by the current call (v2.0.6
            failover); skipped even when not cooling down yet.

    Returns:
        dict | None: the chosen entry, or None when the pool is empty or every
        model is cooling down (the caller then waits/retries or falls back).
    """
    now = time.monotonic()
    candidates: list[tuple[float, int, dict[str, Any]]] = []
    for index, entry in enumerate(pool):
        model = str(entry.get("model") or "").strip()
        if not model:
            continue
        # v1.2.5: busy state is keyed by the entry LABEL (falling back to the
        # model name), so two entries of the same model with different keys
        # cool down independently.
        label = str(entry.get("label") or model)
        if exclude and label in exclude:
            continue
        state = _POOL_STATE.get(label) or {}
        if float(state.get("cooldown_until") or 0.0) > now:
            continue
        try:
            weight = max(1, int(entry.get("weight", 1)))
        except (TypeError, ValueError):
            weight = 1
        inflight = int(state.get("inflight") or 0)
        candidates.append((inflight / weight, index, entry))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[0][2]


def reset_pool_state() -> None:
    """Clear rate-limit cooldowns so cancelled work frees the models at once.

    v2.0.0: a user/admin cancel must not leave pool entries cooling down for a
    job that no longer runs — the next build would skip healthy models for up
    to ``_POOL_COOLDOWN_SECONDS``. In-flight counters are left alone: those
    calls are still running and decrement themselves when they finish.
    """
    for state in _POOL_STATE.values():
        state["cooldown_until"] = 0.0
        state["rate_strikes"] = 0


def clear_pool_cooldown(label: str) -> None:
    """Lift one entry's cooldown after a probe proves it healthy again (v2.0.6).

    In-flight counters are untouched: a probe success says nothing about calls
    that are still running. v2.1.1（契约10）：探通也清掉连续限流计数，
    下次偶发限流重新从 30s 起算，而不是接着上次的翻倍档位。
    """
    state = _POOL_STATE.get(label)
    if state is not None:
        state["cooldown_until"] = 0.0
        state["rate_strikes"] = 0


async def reset_slot_gate() -> None:
    """Best-effort clear of the cross-job slot counter after a cancel.

    A worker killed mid-call (hard limit / OOM / container restart) leaks its
    INCR; the TTL only expires the key when it was set on the first increment,
    so a leaked counter can stall every later call for the whole wait ceiling.
    Dropping the key lets live holders re-create it on their next acquire;
    their release may briefly drive it negative, which INCR tolerates.
    """
    try:
        cache = get_cache()
        client = cache.client
        if client is not None:
            await asyncio.wait_for(client.delete(cache.key(*_SLOT_KEY_PARTS)), timeout=5.0)
    except Exception:
        logger.warning("selfbuild: slot gate reset failed", exc_info=True)


async def _acquire_slot(
    limit: int, *, should_cancel: Callable[[], Awaitable[bool]] | None = None
) -> bool:
    """Reserve one cross-job model-call slot in Redis.

    Returns True only when a slot was actually taken (the caller must release
    it). Redis missing/unreachable, or a wait longer than the ceiling, returns
    False and the call proceeds ungated — fail-open, because a wedged counter
    must never stop the build queue (single-worker serial is the safe default).

    v2.0.0 fixes three stall sources:
    * every INCR refreshes the TTL (not just the first), so a counter leaked by
      a hard-killed worker self-heals within ``_SLOT_TTL`` instead of blocking
      every later call for the full wait ceiling;
    * each Redis round-trip is bounded by ``asyncio.wait_for`` — a wedged
      connection fails open in seconds instead of hanging the worker;
    * ``should_cancel`` is polled between waits, so a cancelled job stops
      waiting for a slot immediately instead of burning up to 10 minutes.
    """
    try:
        cache = get_cache()
        client = cache.client
    except Exception:  # pragma: no cover - settings/cache construction failure
        return False
    if client is None:
        return False
    key = cache.key(*_SLOT_KEY_PARTS)
    deadline = time.monotonic() + _SLOT_WAIT_TIMEOUT
    while True:
        try:
            count = int(await asyncio.wait_for(client.incr(key), timeout=5.0))
            if count <= limit:
                # v2.0.1: refresh the TTL ONLY when a slot is actually HELD.
                # The old code refreshed it on every probe — including the
                # over-limit INCR/DECR pairs of waiters — so a counter leaked by
                # a hard-killed worker was kept alive forever by the very jobs
                # waiting on it: every later call burned the full 600s wait and
                # then ran ungated, which is the "all jobs wedge / occasionally
                # one slips through" report. Now a leaked counter expires within
                # _SLOT_TTL of the last real holder, and waiters never extend it.
                await asyncio.wait_for(client.expire(key, _SLOT_TTL), timeout=5.0)
                return True
            await asyncio.wait_for(client.decr(key), timeout=5.0)
        except Exception:
            logger.warning("selfbuild: slot gate unavailable, proceeding", exc_info=True)
            return False
        if should_cancel is not None and await should_cancel():
            return False
        if time.monotonic() >= deadline:
            logger.warning("selfbuild: slot wait timed out, proceeding ungated")
            return False
        await asyncio.sleep(_SLOT_POLL_SECONDS)


async def _release_slot() -> None:
    """Give back one slot taken by :func:`_acquire_slot` (best effort)."""
    try:
        cache = get_cache()
        client = cache.client
        if client is not None:
            await asyncio.wait_for(client.decr(cache.key(*_SLOT_KEY_PARTS)), timeout=5.0)
    except Exception:
        logger.warning("selfbuild: slot release failed", exc_info=True)


async def call_pooled_model(
    client: httpx.AsyncClient,
    *,
    config: dict[str, Any],
    messages: list[dict[str, Any]],
    max_tokens: int = _MAX_OUTPUT_TOKENS,
    should_cancel: Callable[[], Awaitable[bool]] | None = None,
    usage_sink: dict[str, int] | None = None,
) -> tuple[str, int, mineru_client.ParseErrorInfo | None]:
    """One build/vision call routed through the model pool and the slot gate.

    Selection: least busy pool entry (in-flight / weight), skipping entries in
    cooldown after a failure. v2.0.6 (需求⑧): a transient failure hands the
    task to the next healthy entry immediately (at most ``_MAX_POOL_ATTEMPTS``
    distinct entries), cooling the failed one so later picks skip it. An
    empty/exhausted pool falls back to the main channel model once, so
    single-model deployments behave exactly as before.
    v1.2.5: each entry may carry its own API key (decrypted by build_config);
    entries without one share the main channel key. Busy state is keyed by the
    entry label so same-model entries with different keys isolate cooldowns.
    v2.1.1（契约10）：glm- 条目没写地址而主通道是 DashScope 时自动改走智谱
    官方地址；此时条目必须自带 Key（DashScope 的 Key 打不了智谱），否则报
    明确的 model_key 文案。连续限流冷却 30s 起翻倍封顶 300s，成功即清零；
    429 带 Retry-After 时冷却不短于它。

    Args:
        client: shared HTTP client.
        config: build channel config (may include ``pool``/``max_concurrency``).
        messages: assembled prompt.
        max_tokens: output ceiling.
        should_cancel: optional async predicate; a cancelled job stops waiting
            for a free slot immediately instead of burning the wait timeout.
        usage_sink: optional dict filled with the prompt/completion/total token
            split of this call (v2.0.2 cancel settlement reads it).

    Returns:
        tuple: ``(text, tokens_used, error)`` — same contract as
        :func:`call_build_model`.
    """
    pool = config.get("pool") or []
    limit = int(config.get("max_concurrency") or 1)
    # v2.0.6 (需求⑧): bounded in-call failover. A transient failure on one entry
    # immediately hands the task to the next healthy entry instead of failing
    # the whole part; the failed entry cools down so later picks skip it.
    tried: set[str] = set()
    for _ in range(_MAX_POOL_ATTEMPTS):
        entry = pick_pool_model(pool, exclude=tried)
        if entry is None:
            break
        model = str(entry["model"])
        label = str(entry.get("label") or model)
        tried.add(label)
        main_base = str(config["base_url"])
        base_url = str(entry.get("base_url") or "")
        entry_key = str(entry.get("api_key") or "")
        if not base_url and model.lower().startswith("glm-") and _is_dashscope_base(main_base):
            # v2.1.1（契约10）：DashScope 上托管的智谱模型 ID 大小写敏感
            # （ZHIPU/GLM-5.3-Flash 这类写法才认），裸 glm- 小写名默认按智谱
            # 官方直连处理，免得拿 DashScope 的 Key 和地址反复 401。
            base_url = _ZHIPU_BASE_URL
        if not base_url:
            base_url = main_base
        if not entry_key:
            # 条目没配 Key：回退主 Key。但主 Key 属 DashScope（主地址非智谱）
            # 而条目最终打智谱接口时必然 401——在这里把话说清，不烧一次必败调用。
            if "bigmodel.cn" in base_url.lower() and "bigmodel.cn" not in main_base.lower():
                state = _pool_state(label)
                state["cooldown_until"] = time.monotonic() + _POOL_COOLDOWN_SECONDS
                logger.warning(
                    "selfbuild: pool entry %s targets %s without its own key", label, base_url
                )
                return "", 0, mineru_client.ParseErrorInfo(
                    "model_key",
                    f"模型池条目「{label}」走智谱（bigmodel.cn）接口，但没有配置自己的"
                    " API Key；主通道的 DashScope Key 不能用于智谱。请在自建库模型池"
                    "为该条目填写智谱 API Key。另注意：若想在 DashScope 上调用智谱"
                    "模型，模型 ID 大小写敏感（如 ZHIPU/GLM-5.3-Flash），请核对写法。",
                    False,
                    False,
                )
            api_key = str(config["api_key"])
        else:
            api_key = entry_key
        state = _pool_state(label)
        held = await _acquire_slot(limit, should_cancel=should_cancel)
        state["inflight"] = int(state.get("inflight") or 0) + 1
        retry_sink: dict[str, float] = {}
        try:
            text, tokens, err = await call_build_model(
                client,
                base_url=base_url,
                api_key=api_key,
                model=model,
                messages=messages,
                max_tokens=max_tokens,
                usage_sink=usage_sink,
                retry_after_sink=retry_sink,
            )
        finally:
            state["inflight"] = max(0, int(state.get("inflight") or 0) - 1)
            if held:
                await _release_slot()
        if err is None:
            _pool_success(state)
            return text, tokens, err
        if err.code not in _POOL_FAILOVER_CODES:
            # 契约/截断类错误不是通道故障：换条目重试只会为同一个确定性失败烧配额。
            return text, tokens, err
        if err.code == "rate_limited":
            _cool_pool_entry(state, retry_after=retry_sink.get("retry_after"))
        else:
            state["cooldown_until"] = time.monotonic() + _POOL_COOLDOWN_SECONDS
        logger.warning("selfbuild: pool entry %s failed (%s), failing over", label, err.code)
    # 空池、全部冷却或尝试用尽：回退主通道一次（单模型部署行为与从前完全一致）。
    held = await _acquire_slot(limit, should_cancel=should_cancel)
    try:
        return await call_build_model(
            client,
            base_url=str(config["base_url"]),
            api_key=str(config["api_key"]),
            model=str(config["model"]),
            messages=messages,
            max_tokens=max_tokens,
            usage_sink=usage_sink,
        )
    finally:
        if held:
            await _release_slot()


def progress_for(stage: str, *, done: int = 0, total: int = 1) -> int:
    """Map a stage plus part progress to a 0-100 percentage.

    Args:
        stage: current pipeline stage.
        done: finished units within the stage.
        total: units in the stage.

    Returns:
        int: percentage, monotonic within a stage.
    """
    start, end = STAGE_WEIGHTS.get(stage, (0, 0))
    if stage == "done":
        return 100
    if total <= 0:
        return start
    fraction = min(1.0, max(0.0, done / total))
    return int(start + (end - start) * fraction)


def progress_for_fraction(stage: str, *, fraction: float) -> int:
    """Map a stage plus a 0-1 completion fraction to a 0-100 percentage.

    v2.0.0: part-level ``progress_for`` froze the bar at the parsing floor (6%)
    for a whole 200-page part — a 282-page book showed 6% for over an hour and
    read as stuck. Batch-level callers pass the fractional part progress here
    so the bar moves after every transcribed batch.

    Args:
        stage: current pipeline stage.
        fraction: completion within the stage, clamped to [0, 1].

    Returns:
        int: percentage, monotonic within a stage.
    """
    start, end = STAGE_WEIGHTS.get(stage, (0, 0))
    if stage == "done":
        return 100
    return int(start + (end - start) * min(1.0, max(0.0, fraction)))


# ---------------------------------------------------------------------------
# v2.0.1: fine-grained progress detail + heartbeat
# ---------------------------------------------------------------------------

#: 阶段中文名（管理端/用户端细进度文案；与任务层 _STAGE_LABELS 同口径）。
PROGRESS_STAGE_LABELS: Final[dict[str, str]] = {
    "uploaded": "上传",
    "splitting": "拆分",
    "parsing": "解析",
    "merging": "合并",
    "building": "建库",
    "importing": "入库",
    "done": "完成",
}


def progress_key(job_id: uuid.UUID | str) -> str:
    """Return the Redis heartbeat key for one job's fine-grained progress.

    Args:
        job_id: the parse job id.

    Returns:
        str: namespaced key, e.g. ``kbsite:selfbuild:progress:{id}``.
    """
    return get_cache().key(*_PROGRESS_KEY_PARTS, str(job_id))


def build_progress_detail(
    *,
    stage: str,
    pages_done: int = 0,
    pages_total: int = 0,
    batches_done: int = 0,
    batches_total: int = 0,
    current_batch: int = 0,
    retries: int = 0,
    last_error: str = "",
    model: str = "",
    last_progress_at: str | None = None,
) -> dict[str, Any]:
    """Assemble the fine-grained progress payload persisted on the job row.

    The coarse ``progress`` percentage is derived from page completion inside the
    parsing stage so the user bar advances after every batch instead of freezing
    at the 6% floor. ``last_progress_at`` is the heartbeat the watchdog reads.

    Args:
        stage: coarse pipeline stage.
        pages_done: pages transcribed/finished so far (whole job).
        pages_total: total pages of the job.
        batches_done: transcription batches finished so far.
        batches_total: total transcription batches expected.
        current_batch: 1-based index of the batch in flight (0 when idle).
        retries: cumulative transient retries observed.
        last_error: last transient error code ("" when healthy).
        model: model label currently serving the call.
        last_progress_at: ISO heartbeat timestamp; defaults to now (UTC).

    Returns:
        dict[str, Any]: the ``progress_detail`` payload.
    """
    now = last_progress_at or datetime.now(UTC).isoformat()
    return {
        "stage": stage,
        "stage_label": PROGRESS_STAGE_LABELS.get(stage, stage),
        "pages_done": int(pages_done),
        "pages_total": int(pages_total),
        "batches_done": int(batches_done),
        "batches_total": int(batches_total),
        "current_batch": int(current_batch),
        "retries": int(retries),
        "last_error": last_error,
        "model": model,
        "last_progress_at": now,
    }


async def write_progress_heartbeat(job_id: uuid.UUID | str, detail: dict[str, Any]) -> None:
    """Best-effort mirror of the progress detail into Redis (low-latency copy).

    The DB ``report_json.progress_detail`` is the source of truth; this key lets
    the watchdog read a fresh heartbeat without parsing JSON, and it expires so a
    dead job's heartbeat cannot outlive it. Never raises: a cache outage must not
    fail the pipeline.

    Args:
        job_id: the parse job id.
        detail: the progress payload to mirror.
    """
    try:
        cache = get_cache()
        client = cache.client
        if client is None:
            return
        await asyncio.wait_for(
            client.set(
                progress_key(job_id), json.dumps(detail, ensure_ascii=False), ex=_PROGRESS_TTL
            ),
            timeout=5.0,
        )
    except Exception:
        logger.debug("selfbuild: progress heartbeat write failed", exc_info=True)


async def read_progress_heartbeat(job_id: uuid.UUID | str) -> dict[str, Any] | None:
    """Read the Redis progress heartbeat, or None on miss/outage.

    Args:
        job_id: the parse job id.

    Returns:
        dict | None: the mirrored progress payload, or None.
    """
    try:
        cache = get_cache()
        client = cache.client
        if client is None:
            return None
        raw = await asyncio.wait_for(client.get(progress_key(job_id)), timeout=5.0)
        if not raw:
            return None
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except Exception:
        logger.debug("selfbuild: progress heartbeat read failed", exc_info=True)
        return None


async def clear_progress_heartbeat(job_id: uuid.UUID | str) -> None:
    """Drop a job's Redis heartbeat on terminal state (best effort).

    Args:
        job_id: the parse job id.
    """
    try:
        cache = get_cache()
        client = cache.client
        if client is not None:
            await asyncio.wait_for(client.delete(progress_key(job_id)), timeout=5.0)
    except Exception:
        logger.debug("selfbuild: progress heartbeat clear failed", exc_info=True)


async def build_config(session: AsyncSession) -> dict[str, Any]:
    """Read the build channel configuration (key decrypted server-side only).

    Args:
        session: database session.

    Returns:
        dict: model, base_url, api_key, vision flag, split threshold.
    """
    model = await get_config(session, "selfbuild_model", default="qwen3.8-flash")
    base_url = await get_secret(session, "selfbuild_base_url") or (
        "https://dashscope.aliyuncs.com/compatible-mode/v1"
    )
    api_key = await get_secret(session, "selfbuild_api_key") or ""
    vision = await get_config(session, "selfbuild_image_vision_enabled", default=True)
    split_at = await get_config(session, "selfbuild_split_pages", default=SPLIT_PAGES)
    try:
        split_pages = max(20, int(split_at))
    except (TypeError, ValueError):
        split_pages = SPLIT_PAGES
    engine = await get_config(session, "selfbuild_parse_engine", default="vision")
    # v1.2.4: three console-selectable engines. "mineru_vision" tries the MinerU
    # upstream first and falls back to the vision model per file when it fails;
    # anything unrecognised stays on the default vision path (a typo must not
    # silently re-enable the failing upstream).
    engine_raw = str(engine).strip().lower()
    if engine_raw == "mineru":
        engine_norm = "mineru"
    elif engine_raw in {"mineru_vision", "mineru+vision"}:
        engine_norm = "mineru_vision"
    else:
        engine_norm = "vision"
    # v1.2.4 J: normalise the pool. Bad entries are dropped, never fatal — a
    # typo in one row must not take the whole build channel down.
    pool_raw = await get_config(session, "selfbuild_model_pool", default=[])
    pool: list[dict[str, Any]] = []
    if isinstance(pool_raw, list):
        for item in pool_raw:
            if not isinstance(item, dict):
                continue
            name = str(item.get("model") or "").strip()
            if not name:
                continue
            try:
                weight = max(1, int(item.get("weight", 1)))
            except (TypeError, ValueError):
                weight = 1
            entry: dict[str, Any] = {"model": name, "weight": weight}
            label = str(item.get("label") or "").strip()
            if label:
                entry["label"] = label
            extra_url = str(item.get("base_url") or "").strip()
            if extra_url:
                entry["base_url"] = extra_url
            # v1.2.5: per-entry API key, Fernet-encrypted at rest by
            # config_service. Legacy/hand-written plaintext entries fail
            # decryption and stay usable as-is — one bad row must not take the
            # whole pool down.
            raw_key = str(item.get("api_key") or "").strip()
            if raw_key:
                try:
                    entry["api_key"] = decrypt_secret(
                        raw_key, derive_fernet_key(get_settings().secret_key)
                    )
                except InvalidToken:
                    entry["api_key"] = raw_key
            pool.append(entry)
    conc_raw = await get_config(session, "selfbuild_max_concurrency", default=1)
    try:
        max_concurrency = max(1, min(_MAX_CONCURRENCY_CEILING, int(conc_raw)))
    except (TypeError, ValueError):
        max_concurrency = 1
    # v1.2.4: quality gate mode. "lenient" (default) records style findings but
    # never blocks the import; "strict" keeps the old repair loop; "off" skips
    # validation. Anything unrecognised falls back to lenient — a typo must not
    # resurrect the gate that kept failing whole books.
    quality_raw = await get_config(session, "selfbuild_quality_mode", default="lenient")
    quality_norm = str(quality_raw).strip().lower()
    if quality_norm not in {"strict", "off"}:
        quality_norm = "lenient"
    return {
        "model": str(model),
        "base_url": str(base_url),
        "api_key": str(api_key),
        "vision": bool(vision),
        "split_pages": split_pages,
        "engine": engine_norm,
        "pool": pool,
        "max_concurrency": max_concurrency,
        "quality_mode": quality_norm,
    }


# ---------------------------------------------------------------------------
# Vision parsing (v1.2.3): the build model transcribes pages itself
# ---------------------------------------------------------------------------


def iter_pdf_page_batches(
    data: bytes, *, batch_size: int = _RENDER_BATCH_PAGES
) -> Iterator[list[bytes]]:
    """Render PDF pages to PNGs in bounded batches, releasing each after use.

    PyMuPDF ships its own renderer (no poppler/system deps). Resolution is ~144
    dpi with a hard edge cap. Unlike a whole-document render, only ``batch_size``
    PNGs are alive at once: the caller consumes a batch then drops it, so a
    200-page scan never holds hundreds of MB and stays inside the 256M
    worker-selfbuild limit (v1.2.4 OOM fix).

    Args:
        data: the PDF bytes (one split part).
        batch_size: pages per yielded batch (>= 1).

    Yields:
        list[bytes]: up to ``batch_size`` PNGs per batch, in document order.

    Raises:
        ValueError: the PDF cannot be opened (corrupt or encrypted), or the
        renderer is unavailable.
    """
    try:
        import fitz  # type: ignore[import-untyped]
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise ValueError("renderer unavailable") from exc
    size = max(1, batch_size)
    try:
        with fitz.open(stream=data, filetype="pdf") as doc:
            batch: list[bytes] = []
            for page in doc:
                rect = page.rect
                longest = max(float(rect.width), float(rect.height), 1.0)
                zoom = min(_RENDER_DPI / 72.0, _RENDER_MAX_EDGE / longest)
                pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
                batch.append(bytes(pix.tobytes("png")))
                if len(batch) >= size:
                    yield batch
                    batch = []
            if batch:
                yield batch
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("unreadable") from exc


#: Per-page picture ceiling: a scanned page can embed dozens of fragments;
#: keeping at most this many bounds both memory and the part zip size.
_EXTRACT_MAX_IMAGES_PER_PAGE: Final[int] = 12

#: Skip tiny decorations (bullets, rules, logos) — they are not study figures.
_EXTRACT_MIN_EDGE: Final[int] = 64

#: Skip absurdly large embedded pictures (full-page scans re-embedded, etc.).
_EXTRACT_MAX_BYTES: Final[int] = 8 * 1024 * 1024


def extract_page_images(
    doc: Any, page_index: int, seen_xrefs: set[int] | None = None
) -> dict[int, bytes]:
    """Extract a page's embedded pictures, keyed by 1-based figure number.

    v2.0.0 image fix: the vision pipeline used to ship markdown with NO picture
    bytes, so the model invented ``image_placeholder_N.png`` references and the
    reader showed "图片缺失". Pictures are now extracted locally and referenced
    through ``[[FIGk]]`` markers the transcription contract emits.

    Resilience contract: this function NEVER raises. Any failure (unreadable
    xref, unsupported codec, renderer hiccup) skips that picture with a debug
    log — transcription must not die because one embedded image is corrupt.

    Args:
        doc: an open PyMuPDF document.
        page_index: 0-based page index within ``doc``.
        seen_xrefs: optional cross-page dedup set; an xref already extracted on
            an earlier page is skipped (repeated headers/logos).

    Returns:
        dict[int, bytes]: figure number (1-based, document appearance order) →
        raw picture bytes. Empty when the page has no usable pictures.
    """
    out: dict[int, bytes] = {}
    try:
        page = doc[page_index]
        infos = page.get_images(full=True)
    except Exception:
        logger.debug("selfbuild: page %s image listing failed", page_index)
        return out
    for info in infos:
        if len(out) >= _EXTRACT_MAX_IMAGES_PER_PAGE:
            break
        try:
            xref = int(info[0])
            if seen_xrefs is not None and xref in seen_xrefs:
                continue
            raw = doc.extract_image(xref)
            data = bytes(raw.get("image") or b"")
            if not data or len(data) > _EXTRACT_MAX_BYTES:
                continue
            width = int(raw.get("width") or 0)
            height = int(raw.get("height") or 0)
            if width < _EXTRACT_MIN_EDGE or height < _EXTRACT_MIN_EDGE:
                continue
            if seen_xrefs is not None:
                seen_xrefs.add(xref)
            out[len(out) + 1] = data
        except Exception:
            logger.debug("selfbuild: page %s image extract skipped", page_index)
            continue
    return out


def render_pdf_pages(data: bytes) -> list[bytes]:
    """Render every PDF page to a PNG (whole-list convenience wrapper).

    Retained for callers/tests that want the full list; the pipeline itself uses
    :func:`iter_pdf_page_batches` to bound memory. Same output contract: one PNG
    per page, in order.

    Args:
        data: the PDF bytes (one split part).

    Returns:
        list[bytes]: one PNG per page, in order.

    Raises:
        ValueError: the PDF cannot be opened (corrupt or encrypted).
    """
    return [png for batch in iter_pdf_page_batches(data) for png in batch]


def _parse_transcription(text: str) -> dict[int, str] | None:
    """Parse the model's transcription JSON into page-number → markdown.

    Tolerates code fences around the JSON. Returns None when the contract is
    broken (not an object, no usable pages) so the caller can fail the part.
    """
    import json

    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        obj = json.loads(cleaned)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    raw_pages = obj.get("pages")
    if not isinstance(raw_pages, list):
        return None
    out: dict[int, str] = {}
    for item in raw_pages:
        if not isinstance(item, dict):
            continue
        try:
            number = int(item.get("page", 0))
        except (TypeError, ValueError):
            continue
        markdown = str(item.get("markdown") or "")
        if number > 0 and markdown.strip():
            out[number] = markdown
    return out or None


async def vision_transcribe_batch(
    client: httpx.AsyncClient,
    *,
    config: dict[str, Any],
    pages: list[bytes],
    first_page: int,
    should_cancel: Callable[[], Awaitable[bool]] | None = None,
    usage_sink: dict[str, int] | None = None,
) -> tuple[list[str], int, mineru_client.ParseErrorInfo | None]:
    """Transcribe one batch of rendered pages with the build model.

    Args:
        client: shared HTTP client.
        config: build channel config (model/base_url/api_key).
        pages: rendered PNG bytes, in document order.
        first_page: 1-based number of the batch's first page in the document.
        should_cancel: optional async cancel predicate forwarded to the pool gate.
        usage_sink: optional dict filled with this call's prompt/completion/total
            token split (v2.0.2 cancel settlement reads it).

    Returns:
        tuple: ``(markdown_per_page, tokens, error)``. On success the list has
        one entry per input page; a page the model skipped gets a plain marker
        rather than silently vanishing.
    """
    import base64

    content: list[dict[str, Any]] = []
    for offset, png in enumerate(pages):
        encoded = base64.b64encode(png).decode()
        content.append({"type": "text", "text": f"第 {first_page + offset} 页："})
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{encoded}"},
            }
        )
    content.append(
        {
            "type": "text",
            "text": f"请转写以上 {len(pages)} 页，只输出约定 JSON。",
        }
    )
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _VISION_TRANSCRIBE_SYSTEM},
        {"role": "user", "content": content},
    ]
    text, tokens, err = await call_pooled_model(
        client,
        config=config,
        messages=messages,
        max_tokens=_VISION_MAX_TOKENS,
        should_cancel=should_cancel,
        usage_sink=usage_sink,
    )
    if err is not None:
        return [], tokens, err
    parsed = _parse_transcription(text)
    if parsed is None:
        return [], tokens, mineru_client.PARSE_ERRORS["contract_failed"]
    markdowns = [
        parsed.get(first_page + offset, f"（第 {first_page + offset} 页转写缺失）")
        for offset in range(len(pages))
    ]
    return markdowns, tokens, None


_FIG_MARKER_RE: Final[re.Pattern[str]] = re.compile(r"\[\[FIG\s*(\d+)\s*\]\]")

_MD_IMAGE_REF_RE: Final[re.Pattern[str]] = re.compile(
    r"!\[[^\]]*\]\(\s*([^)\s]+)(?:\s+\"[^\"]*\")?\s*\)"
)

_WIKI_EMBED_RE: Final[re.Pattern[str]] = re.compile(r"!\[\[([^\]|]+)(?:\|[^\]]*)?\]\]")


def resolve_page_figures(text: str, page: int, fig_exts: dict[int, str]) -> str:
    """Rewrite one page's ``[[FIGk]]`` markers to real image references.

    v2.0.0 image fix. ``k`` is the figure's 1-based appearance order on the
    page; ``fig_exts`` maps that number to the extracted picture's extension.
    A marker whose number has no extracted picture is removed (never shipped
    as a dead link). Pictures the model did not mark are appended at the end
    of the page so no extracted figure is silently lost.

    Args:
        text: one page's transcribed markdown.
        page: 1-based page number in the original document.
        fig_exts: figure number → file extension (no dot) for this page.

    Returns:
        str: the page markdown with real ``![](images/p{page}-fig{k}.ext)``
        references.
    """
    used: set[int] = set()

    def _sub(match: re.Match[str]) -> str:
        k = int(match.group(1))
        ext = fig_exts.get(k)
        if ext is None:
            return ""
        used.add(k)
        return f"![](images/p{page}-fig{k}.{ext})"

    text = _FIG_MARKER_RE.sub(_sub, text)
    extras = [
        f"![](images/p{page}-fig{k}.{ext})" for k, ext in sorted(fig_exts.items()) if k not in used
    ]
    if extras:
        text = text.rstrip() + "\n\n" + "\n\n".join(extras) + "\n"
    return text


def strip_unbacked_image_refs(text: str, images: dict[str, bytes]) -> str:
    """Remove image references whose bytes are not in ``images``.

    v2.0.0 image fix: the transcription model sometimes invents file names
    (``image_placeholder_1.png`` was the observed failure). Any markdown or
    wiki-style picture reference without real bytes behind it is dropped here,
    so the reader never renders a "图片缺失" placeholder again.

    Args:
        text: markdown possibly carrying picture references.
        images: picture bytes keyed by the leaf name used in references
            (``images/<leaf>`` or bare ``<leaf>`` both resolve).

    Returns:
        str: the text with unbacked references removed.
    """

    def _backed(name: str) -> bool:
        leaf = name.strip().rsplit("/", 1)[-1]
        return leaf in images

    def _md_sub(match: re.Match[str]) -> str:
        return match.group(0) if _backed(match.group(1)) else ""

    def _wiki_sub(match: re.Match[str]) -> str:
        return match.group(0) if _backed(match.group(1)) else ""

    text = _MD_IMAGE_REF_RE.sub(_md_sub, text)
    return _WIKI_EMBED_RE.sub(_wiki_sub, text)


#: Per-part picture budget (count / bytes). A part is at most SPLIT_PAGES pages;
#: these ceilings keep even a picture-dense scan inside the worker memory cap.
_PART_MAX_IMAGES: Final[int] = 200
_PART_MAX_IMAGE_BYTES: Final[int] = 40 * 1024 * 1024


def extract_part_figures(data: bytes) -> tuple[dict[int, dict[int, bytes]], dict[str, str]]:
    """Extract embedded pictures for every page of one PDF part.

    v2.0.0 image fix + resilience. Returns per-page figure bytes plus the
    extension map used to rewrite ``[[FIGk]]`` markers. Bounded by per-page
    and per-part ceilings so a picture-heavy scan cannot blow the 256M
    worker-selfbuild limit; extraction failures never raise.

    Args:
        data: the PDF bytes of one split part.

    Returns:
        tuple: ``(figures, exts)`` where ``figures[page]`` maps 1-based figure
        number → bytes (page is 1-based within the part) and ``exts`` maps
        ``"p{page}-fig{k}"`` → extension. Empty dicts when the PDF cannot be
        opened or carries no usable pictures.
    """
    figures: dict[int, dict[int, bytes]] = {}
    exts: dict[str, str] = {}
    try:
        import fitz
    except ImportError:
        return figures, exts
    seen: set[int] = set()
    total_bytes = 0
    total_count = 0
    try:
        with fitz.open(stream=data, filetype="pdf") as doc:
            for page_index in range(len(doc)):
                if total_count >= _PART_MAX_IMAGES or total_bytes >= _PART_MAX_IMAGE_BYTES:
                    logger.debug("selfbuild: part image budget reached, stopping extract")
                    break
                page_figs = extract_page_images(doc, page_index, seen)
                if not page_figs:
                    continue
                page_no = page_index + 1
                kept: dict[int, bytes] = {}
                for k, raw in page_figs.items():
                    if (
                        total_count >= _PART_MAX_IMAGES
                        or total_bytes + len(raw) > _PART_MAX_IMAGE_BYTES
                    ):
                        break
                    ext = _image_ext(raw)
                    name = f"p{page_no}-fig{k}"
                    kept[k] = raw
                    exts[name] = ext
                    total_count += 1
                    total_bytes += len(raw)
                if kept:
                    figures[page_no] = kept
    except Exception:
        logger.debug("selfbuild: part figure extraction failed; continuing text-only")
    return figures, exts


def _image_ext(raw: bytes) -> str:
    """Best-effort picture extension from magic bytes (default png)."""
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if raw.startswith(b"\xff\xd8"):
        return "jpg"
    if raw.startswith(b"GIF8"):
        return "gif"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "webp"
    if raw.startswith(b"BM"):
        return "bmp"
    return "png"


async def vision_polish_markdown(
    client: httpx.AsyncClient,
    *,
    config: dict[str, Any],
    markdown: str,
    images: dict[str, bytes],
    should_cancel: Callable[[], Awaitable[bool]] | None = None,
    usage_sink: dict[str, int] | None = None,
) -> tuple[str, int, mineru_client.ParseErrorInfo | None]:
    """Polish one chunk of locally extracted deck markdown with the model.

    The local extractor is the raw material; the model fixes broken lines and
    ordering and describes the pictures it is shown. Picture references must
    survive verbatim — a guard below keeps the original chunk when the model
    drops or renames them, so the image funnel downstream never sees dead links.

    Args:
        client: shared HTTP client.
        config: build channel config.
        markdown: one chunk of extracted deck markdown.
        images: picture bytes by name (only referenced ones are sent, capped).
        should_cancel: optional async cancel predicate forwarded to the pool gate.
        usage_sink: optional dict filled with this call's prompt/completion/total
            token split (v2.0.2 cancel settlement reads it).

    Returns:
        tuple: ``(polished_markdown, tokens, error)``.
    """
    import base64

    content: list[dict[str, Any]] = [{"type": "text", "text": f"待整理的讲义草稿：\n\n{markdown}"}]
    sent = 0
    for name in sorted(images):
        if sent >= 12:  # cost control: a deck can carry hundreds of pictures
            break
        if name not in markdown:
            continue
        encoded = base64.b64encode(images[name]).decode()
        content.append({"type": "text", "text": f"图片 {name}："})
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{encoded}"},
            }
        )
        sent += 1
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _VISION_POLISH_SYSTEM},
        {"role": "user", "content": content},
    ]
    text, tokens, err = await call_pooled_model(
        client,
        config=config,
        messages=messages,
        max_tokens=_MAX_OUTPUT_TOKENS,
        should_cancel=should_cancel,
        usage_sink=usage_sink,
    )
    if err is not None:
        return "", tokens, err
    polished = text.strip()
    if polished.startswith("```"):
        polished = re.sub(r"^```[a-zA-Z]*\s*", "", polished)
        polished = re.sub(r"\s*```$", "", polished)
    original_refs = set(re.findall(r"!\[\[([^\]|]+)", markdown))
    if not polished.strip() or any(ref not in polished for ref in original_refs):
        # The model broke the reference contract: keep the raw extraction rather
        # than ship dead links. Not an error — the material is still usable.
        return markdown, tokens, None
    return polished, tokens, None


# ---------------------------------------------------------------------------
# v2.0.2：取消按已消耗 token 折算扣 Credits（毛利 40%~50%）
# ---------------------------------------------------------------------------

#: qwen3.8-flash 中国内地公开单价（元/百万 token，输入/输出）。
#: 来源：阿里云百炼模型定价页（2026-12 核验）。运维可用 site_config 覆盖。
DEFAULT_INPUT_COST_PER_M: Final[float] = 0.8
DEFAULT_OUTPUT_COST_PER_M: Final[float] = 2.7

#: 取消结算目标毛利率（钳在 0.40~0.50）。
DEFAULT_CANCEL_MARGIN: Final[float] = 0.45

#: 每 Credit 收入口径（元）：加量包Ⅰ 9.90 元 / 5000 Credits ≈ 0.00198。
#: 取目录里**最低**单价——保守口径，保证任何一档购买都不亏毛利。
_FALLBACK_YUAN_PER_CREDIT: Final[float] = 9.90 / 5000

#: 心跳新鲜度阈值（秒）：超过则视为停滞而非正常进行。
_CANCEL_HEARTBEAT_FRESH_SECONDS: Final[float] = 180.0


async def _cancel_yuan_per_credit(session: AsyncSession) -> float:
    """Lowest catalogue price per Credit (yuan), the conservative revenue base."""
    from decimal import Decimal, InvalidOperation

    from app.services import shop_service

    best: float | None = None
    try:
        for product in await shop_service.catalogue(session):
            pack_credits = int(product.get("credits") or 0)
            if pack_credits <= 0:
                continue
            try:
                price = float(Decimal(str(product.get("price") or "").strip()))
            except (InvalidOperation, ValueError):
                continue
            if price <= 0:
                continue
            unit = price / pack_credits
            if best is None or unit < best:
                best = unit
    except Exception:
        logger.debug("selfbuild: catalogue read failed for cancel pricing", exc_info=True)
    return best if best and best > 0 else _FALLBACK_YUAN_PER_CREDIT


async def _cancel_pricing(session: AsyncSession) -> dict[str, float]:
    """Read the operator-tunable cancel pricing knobs (with safe defaults)."""
    input_price = float(
        await get_config(
            session, "selfbuild_input_cost_per_m", default=DEFAULT_INPUT_COST_PER_M
        )
        or DEFAULT_INPUT_COST_PER_M
    )
    output_price = float(
        await get_config(
            session, "selfbuild_output_cost_per_m", default=DEFAULT_OUTPUT_COST_PER_M
        )
        or DEFAULT_OUTPUT_COST_PER_M
    )
    margin = float(
        await get_config(session, "selfbuild_cancel_target_margin", default=DEFAULT_CANCEL_MARGIN)
        or DEFAULT_CANCEL_MARGIN
    )
    margin = min(0.50, max(0.40, margin))
    return {
        "input_per_m": max(0.0, input_price),
        "output_per_m": max(0.0, output_price),
        "margin": margin,
        "yuan_per_credit": await _cancel_yuan_per_credit(session),
    }


def _cancel_charge_credits(
    *,
    prompt_tokens: int,
    completion_tokens: int,
    pricing: dict[str, float],
    already_charged: int,
    remaining_cap: int,
) -> tuple[int, float]:
    """Credits still owed for consumed tokens, capped by uncharged pages.

    cost = prompt/1M×输入价 + completion/1M×输出价；目标收入 = cost/(1−毛利)。
    已按页扣过的部分不重复扣；补扣帽到「未计费页数×每页价」，取消永远不超
    过整单全价。返回 (补扣 Credits, 成本元)。
    """
    cost = (
        prompt_tokens / 1_000_000 * pricing["input_per_m"]
        + completion_tokens / 1_000_000 * pricing["output_per_m"]
    )
    needed = math.ceil(cost / pricing["yuan_per_credit"] / (1.0 - pricing["margin"]))
    extra = max(0, needed - already_charged)
    extra = min(extra, max(0, remaining_cap))
    return extra, cost


async def cancel_preview(session: AsyncSession, job: Any) -> dict[str, Any]:
    """What cancelling NOW would consume and charge (no money moves).

    Args:
        session: database session.
        job: the ParseJob row.

    Returns:
        dict: ``was_running``（心跳新鲜＝正常进行）、``consumed_pages``（已计费
        页数）、``cancel_charge_credits``（预计补扣）、``cost_cny``、``message``。
    """
    from app.services import credit_service

    report = dict(job.report_json or {})
    usage = dict(report.get("usage") or {})
    prompt = int(usage.get("prompt") or 0)
    completion = int(usage.get("completion") or 0)
    if prompt + completion <= 0:
        # 旧任务没有拆分记录：总量按输出价估算（保守偏高，不低估成本）。
        completion = int(job.tokens_used or 0)
    pricing = await _cancel_pricing(session)
    rate = await credit_service.credits_per_page(session)
    charged_pages = int(job.charged_pages or 0)
    already = charged_pages * rate
    remaining_cap = max(0, int(job.page_count or 0) - charged_pages) * rate
    extra, cost = _cancel_charge_credits(
        prompt_tokens=prompt,
        completion_tokens=completion,
        pricing=pricing,
        already_charged=already,
        remaining_cap=remaining_cap,
    )
    detail = dict(report.get("progress_detail") or {})
    beat = await read_progress_heartbeat(job.id)
    if beat:
        detail = {**detail, **beat}
    was_running = False
    stamp = str(detail.get("last_progress_at") or "")
    if stamp and job.status in ("pending", "running"):
        try:
            last = datetime.fromisoformat(stamp)
            if last.tzinfo is None:
                last = last.replace(tzinfo=UTC)
            was_running = (datetime.now(UTC) - last).total_seconds() < (
                _CANCEL_HEARTBEAT_FRESH_SECONDS
            )
        except ValueError:
            was_running = False
    if was_running:
        message = (
            f"任务正常进行中，已消耗 {charged_pages} 页。"
            f"取消将按已消耗的 token 折算，预计扣除 {extra} Credits"
            "（已完成部分不退回）。"
        )
    else:
        message = (
            f"任务当前没有进展（可能已停滞）。已消耗 {charged_pages} 页，"
            f"取消将按已消耗的 token 折算，预计扣除 {extra} Credits。"
        )
    return {
        "was_running": was_running,
        "consumed_pages": charged_pages,
        "cancel_charge_credits": extra,
        "cost_cny": round(cost, 4),
        "message": message,
    }


async def settle_cancel_tokens(session: AsyncSession, job: Any) -> dict[str, Any]:
    """Charge the tokens a cancelled job consumed, idempotently (v2.0.2).

    取消不再「白嫖」已消耗的模型 token：按输入/输出两档单价算成本，除以
    (1−目标毛利) 得应收 Credits，减去已按页扣过的部分，补扣差额（帽到未计费
    页数×每页价）。``report_json["cancel_settled_tokens"]`` 记录已结算到的
    token 总量——API 先结算点击时的量，worker 在途批结束后再结增量，ref_key
    带已结算量保证幂等。余额不足时 spend 夹到 0 并记实际扣减额。

    Args:
        session: database session (caller commits).
        job: the cancelled ParseJob row.

    Returns:
        dict: ``charged``（本次实际扣减）、``cost_cny``、``total_settled_tokens``。
    """
    from app.services import credit_service

    report = dict(job.report_json or {})
    usage = dict(report.get("usage") or {})
    prompt = int(usage.get("prompt") or 0)
    completion = int(usage.get("completion") or 0)
    total = prompt + completion
    if total <= 0:
        completion = int(job.tokens_used or 0)
        total = completion
    settled_before = int(report.get("cancel_settled_tokens") or 0)
    if total <= settled_before:
        return {"charged": 0, "cost_cny": 0.0, "total_settled_tokens": settled_before}
    pricing = await _cancel_pricing(session)
    rate = await credit_service.credits_per_page(session)
    charged_pages = int(job.charged_pages or 0)
    already = charged_pages * rate + int(report.get("cancel_charged_credits") or 0)
    remaining_cap = max(0, int(job.page_count or 0) - charged_pages) * rate
    extra, cost = _cancel_charge_credits(
        prompt_tokens=prompt,
        completion_tokens=completion,
        pricing=pricing,
        already_charged=already,
        remaining_cap=remaining_cap,
    )
    charged = 0
    if extra > 0:
        epoch = int(job.retry_count or 0)
        moved = await credit_service.spend(
            session,
            user_id=job.user_id,
            amount=extra,
            reason="cancel_spend",
            ref_key=f"job:{job.id}:r{epoch}:canceltok:{settled_before}",
            detail={
                "job_id": str(job.id),
                "prompt_tokens": prompt,
                "completion_tokens": completion,
                "cost_cny": round(cost, 6),
                "target_margin": pricing["margin"],
            },
        )
        if moved:
            # spend 余额不足会夹到 0；以流水 delta 为准记实际扣减额。
            from sqlalchemy import select as _select

            from app.models.credit import CreditTransaction

            delta = await session.scalar(
                _select(CreditTransaction.delta).where(
                    CreditTransaction.user_id == job.user_id,
                    CreditTransaction.ref_key
                    == f"job:{job.id}:r{epoch}:canceltok:{settled_before}",
                )
            )
            charged = int(-(delta or 0))
    report["cancel_settled_tokens"] = total
    report["cancel_charged_credits"] = int(report.get("cancel_charged_credits") or 0) + charged
    report["cancel_cost_cny"] = round(float(report.get("cancel_cost_cny") or 0.0) + cost, 6)
    job.report_json = report
    from sqlalchemy.orm.attributes import flag_modified

    flag_modified(job, "report_json")
    logger.info(
        "selfbuild job=%s cancel settled tokens=%s charged=%s cost=%.4f",
        job.id,
        total,
        charged,
        cost,
    )
    return {"charged": charged, "cost_cny": round(cost, 4), "total_settled_tokens": total}


async def token_plaintext(session: AsyncSession, token_id: uuid.UUID) -> str:
    """Decrypt one MinerU token for an upstream call (never returned to a client).

    Args:
        session: database session.
        token_id: the picked token row.

    Returns:
        str: the plaintext token, or "" when unavailable.
    """
    row = await session.get(MinerUToken, token_id)
    if row is None or not row.token_encrypted:
        return ""
    settings = get_settings()
    try:
        return decrypt_secret(row.token_encrypted, derive_fernet_key(settings.secret_key))
    except Exception:
        logger.warning("selfbuild: token %s could not be decrypted", row.name)
        return ""


def pack_library_zip(
    payload: BuildPayload, images: dict[str, bytes], *, keep_names: set[str]
) -> bytes:
    """Pack the built file set plus kept pictures into an import-ready zip.

    Pictures go to ``<topic>/assets/`` next to the notes that embed them (S27),
    which is exactly the layout ``import_zip`` turns into folder + asset nodes.

    Args:
        payload: the validated build result.
        images: merged picture bytes by final name.
        keep_names: pictures the funnel decided to keep.

    Returns:
        bytes: the zip archive.
    """
    buffer = io.BytesIO()
    # Which folder embeds which picture, so assets land next to their note.
    owner: dict[str, str] = {}
    for file in payload.files:
        folder = file.path.rsplit("/", 1)[0] if "/" in file.path else "00-Dashboard"
        for name in re.findall(r"!\[\[([^\]|]+)(?:\|[^\]]*)?\]\]", file.content):
            leaf = name.strip().rsplit("/", 1)[-1]
            owner.setdefault(leaf, folder)

    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for file in payload.files:
            archive.writestr(file.path, file.content)
        for name in sorted(keep_names):
            data = images.get(name)
            if data is None:
                continue
            folder = owner.get(name, "00-Dashboard")
            archive.writestr(f"{folder}/assets/{name}", data)
    return buffer.getvalue()


def strip_dropped_references(markdown: str, dropped: set[str]) -> str:
    """Remove reference lines for dropped pictures (S30: no dead links).

    Args:
        markdown: a note's source.
        dropped: picture names the funnel discarded.

    Returns:
        str: the source with those reference lines removed.
    """
    if not dropped:
        return markdown
    kept_lines: list[str] = []
    for line in markdown.splitlines():
        hit = False
        for name in dropped:
            if name in line and ("![[" in line or "![" in line):
                hit = True
                break
        if not hit:
            kept_lines.append(line)
    return "\n".join(kept_lines)
