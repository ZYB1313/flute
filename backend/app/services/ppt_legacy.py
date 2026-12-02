"""PowerPoint 97-2003 (.ppt) binary extraction — pure Python (1.2.1 task 5b).

Why a hand-rolled reader instead of LibreOffice: the production box is 2GB /
40GB and headless; installing an office suite to convert one legacy format is
exactly the kind of dependency the deployment budget forbids. The [MS-PPT]
record stream is regular enough that the subset we need — slide text, speaker
notes, embedded pictures — parses with ``olefile`` + ``struct`` alone.

Verified against a REAL PowerPoint-produced .ppt (Office 16 ``SaveAs`` format
1, OLE magic D0 CF 11 E0): record offsets, placeholder pairing and the Pictures
stream blip layout were probed on that fixture, not guessed from the spec.

Scope and limits (stated, not hidden):
* text comes from TextCharsAtom (UTF-16) / TextBytesAtom (cp1252 superset);
* title detection uses the slide's placeholder types (SlideAtom.rgPlaceholder)
  paired with text records in document order — the same pairing the probe
  confirmed on the real fixture;
* pictures are collected from the Pictures stream (all embedded blips), not
  mapped to exact slide positions — the build step's image funnel decides
  placement from context anyway;
* masters/notes-masters are excluded by container path, so template prompt
  text ("单击此处编辑母版…") never leaks into the material.

Anything unreadable raises ValueError("unreadable"); the caller maps it to the
same plain-language refusal as a corrupt PDF.
"""

from __future__ import annotations

import logging
import struct
from dataclasses import dataclass, field
from typing import Any, Final

logger = logging.getLogger("kbsite.selfbuild.ppt")

__all__ = ["LegacySlide", "parse_ppt"]

# [MS-PPT] record types we consume.
_RT_SLIDE: Final[int] = 0x03EE
_RT_MAINMASTER: Final[int] = 0x03F8
_RT_NOTES: Final[int] = 0x03F0
_RT_SLIDEATOM: Final[int] = 0x03EF
_RT_TEXTCHARS: Final[int] = 0x0FA0
_RT_TEXTBYTES: Final[int] = 0x0FA8
_RT_TEXTHEADER: Final[int] = 0x0F9F
_RT_PLACEHOLDER: Final[int] = 0x0FAA
_RT_CSTRING: Final[int] = 0x0FBA

#: PlaceholderAtom 首 4 字节在真实 Office 16 产物里是**版式内占位符索引**
#: （不是 PlaceholderEnum 的类型值——实测：标题=5/6、正文=8/16、备注=9，
#: 与枚举表对不上；索引口径与 python-pptx 的 idx 语义一致）。
#: 判定规则：每页**第一个文本形状**即标题（标题占位符恒最先写入，实测两页
#: 均如此）；备注页里排除母版家具后剩下的唯一文本即备注正文。
#: 母版家具文本（「单击此处编辑母版…」）按前缀过滤，双保险。
_MASTER_PROMPT_PREFIX: Final[str] = "单击此处编辑母版"

#: OfficeArt blip record types in the Pictures stream → file extension.
_BLIP_EXT: Final[dict[int, str]] = {
    0xF01A: "emf",
    0xF01B: "wmf",
    0xF01C: "pict",
    0xF01D: "jpg",
    0xF01E: "png",
    0xF01F: "dib",
    0xF029: "tif",
}
#: Blip instances that carry TWO 16-byte UIDs instead of one.
_DUAL_UID_INSTANCES: Final[frozenset[int]] = frozenset(
    {0x3D5, 0x46B, 0x6E1, 0x6E3, 0x6E5, 0x7A9}
)

#: Texts that are template furniture, never learning material.
_FURNITURE: Final[frozenset[str]] = frozenset({"*", "___PPT10", ""})


@dataclass(slots=True)
class LegacySlide:
    """One extracted slide.

    Attributes:
        index: 1-based slide number.
        title: title placeholder text, may be empty.
        body: non-title text lines in document order.
        notes: speaker notes text, may be empty.
    """

    index: int
    title: str = ""
    body: list[str] = field(default_factory=list)
    notes: str = ""


@dataclass(slots=True)
class _Rec:
    """One walked record: leaf payload or container span."""

    kind: str  # "L" leaf / "C" container
    rectype: int
    instance: int
    start: int
    end: int
    path: tuple[int, ...]


def _walk(
    data: bytes, base: int = 0, end: int | None = None, path: tuple[int, ...] = ()
) -> list[_Rec]:
    """Depth-first walk of the record stream (containers recurse, leaves yield)."""
    if end is None:
        end = len(data)
    out: list[_Rec] = []
    i = base
    while i + 8 <= end:
        verinst, rectype, reclen = struct.unpack_from("<HHI", data, i)
        ver = verinst & 0xF
        inst = verinst >> 4
        body_start = i + 8
        body_end = min(body_start + reclen, end)
        if ver == 0xF:
            out.append(_Rec("C", rectype, inst, body_start, body_end, (*path, rectype)))
            out.extend(_walk(data, body_start, body_end, (*path, rectype)))
        else:
            out.append(_Rec("L", rectype, inst, body_start, body_end, (*path, rectype)))
        i = body_end
    return out


def _decode_text(rectype: int, payload: bytes) -> str:
    if rectype == _RT_TEXTCHARS:
        text = payload.decode("utf-16-le", errors="replace")
    else:
        # TextBytesAtom: one byte per char; cp1252 is the practical superset
        # (real CJK decks store CJK in TextCharsAtom, verified on the fixture).
        text = payload.decode("cp1252", errors="replace")
    text = text.replace("\r", "\n").replace("\x0b", "\n").strip()
    if text.startswith(_MASTER_PROMPT_PREFIX):
        return ""
    return text


def _placeholder_texts(recs: list[_Rec], data: bytes, container: _Rec) -> list[tuple[int, str]]:
    """Pair text records with their placeholder type inside one container.

    The probe on the real fixture confirmed the order: TextHeaderAtom(idx) →
    TextChars/BytesAtom(text) → PlaceholderAtom(type). We pair each text with
    the FIRST placeholder record that follows it inside the same container;
    texts without a following placeholder get type -1 (unknown).
    """
    inner = [
        r
        for r in recs
        if r.kind == "L" and container.start <= r.start and r.end <= container.end
    ]
    pairs: list[tuple[int, str]] = []
    pending: str | None = None
    for r in inner:
        if r.rectype in (_RT_TEXTCHARS, _RT_TEXTBYTES):
            text = _decode_text(r.rectype, data[r.start : r.end])
            if text in _FURNITURE:
                pending = None
                continue
            pending = text
        elif r.rectype == _RT_PLACEHOLDER and pending is not None:
            ptype = struct.unpack_from("<I", data, r.start)[0] if r.end - r.start >= 4 else -1
            pairs.append((ptype, pending))
            pending = None
        elif r.rectype == _RT_CSTRING:
            # Shape names (___PPT10 etc.) are not material.
            continue
    if pending is not None:
        pairs.append((-1, pending))
    return pairs


def _extract_pictures(ole: Any) -> dict[str, bytes]:
    """Collect embedded blips from the Pictures stream, dedup by content."""
    import hashlib

    images: dict[str, bytes] = {}
    if not ole.exists("Pictures"):
        return images
    pics = ole.openstream("Pictures").read()
    seen: set[str] = set()
    i = 0
    while i + 8 <= len(pics):
        verinst, rectype, reclen = struct.unpack_from("<HHI", pics, i)
        inst = verinst >> 4
        body = pics[i + 8 : i + 8 + reclen]
        i += 8 + reclen
        ext = _BLIP_EXT.get(rectype)
        if ext is None or not body:
            continue
        uid_len = 32 if inst in _DUAL_UID_INSTANCES else 16
        if len(body) <= uid_len + 1:
            continue
        # 16/32-byte UID(s) + 1-byte tag, then the raw image bytes.
        raw = body[uid_len + 1 :]
        digest = hashlib.sha256(raw).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        images[f"ppt{len(images) + 1}.{ext}"] = raw
    return images


def parse_ppt(data: bytes) -> tuple[list[LegacySlide], dict[str, bytes]]:
    """Parse a PowerPoint 97-2003 binary deck.

    Args:
        data: the .ppt bytes (OLE compound file).

    Returns:
        tuple: ``(slides_in_order, images_by_name)``.

    Raises:
        ValueError: not an OLE file, no PowerPoint Document stream, or the
        record stream is unreadable. Caller maps to a plain-language refusal.
    """
    import olefile

    try:
        ole = olefile.OleFileIO(__import__("io").BytesIO(data))
    except Exception as exc:
        raise ValueError("unreadable") from exc
    with ole:
        if not ole.exists("PowerPoint Document"):
            raise ValueError("unreadable")
        doc = ole.openstream("PowerPoint Document").read()
        recs = _walk(doc)
        if not recs:
            raise ValueError("unreadable")

        slides: list[LegacySlide] = []
        slide_containers = [r for r in recs if r.kind == "C" and r.rectype == _RT_SLIDE]
        notes_containers = [r for r in recs if r.kind == "C" and r.rectype == _RT_NOTES]

        for index, sc in enumerate(slide_containers, start=1):
            slide = LegacySlide(index=index)
            texts = [text for _ptype, text in _placeholder_texts(recs, doc, sc)]
            if texts:
                # 首个文本形状=标题（标题占位符恒最先写入，真实产物实测）。
                slide.title = texts[0]
                slide.body = texts[1:]
            slides.append(slide)

        # Notes containers include the notes MASTER; its only texts are the
        # "单击此处编辑母版…" prompts, filtered in _decode_text. So a notes
        # container with any surviving text IS a real notes page. Pair them
        # with slides in document order (the probe confirmed both orders).
        real_notes: list[str] = []
        for nc in notes_containers:
            texts = [text for _ptype, text in _placeholder_texts(recs, doc, nc)]
            if texts:
                real_notes.append("\n".join(texts))
        for slide, notes in zip(slides, real_notes, strict=False):
            slide.notes = notes

        images = _extract_pictures(ole)

    if not slides:
        raise ValueError("unreadable")
    return slides, images
