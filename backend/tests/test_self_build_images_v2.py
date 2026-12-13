"""v2.0.0 image fix: vision parts ship real picture bytes, never dead links.

What is worth testing here
--------------------------
* **Local extraction finds embedded pictures** (PyMuPDF ``get_images`` +
  ``extract_image``), skips tiny decorations, dedups repeated xrefs across
  pages, and NEVER raises on a corrupt picture.
* **The transcription contract's ``[[FIGk]]`` markers are rewritten** to real
  ``images/p{page}-fig{k}.ext`` references; an out-of-range marker is removed;
  an unmarked extracted picture is appended at the page end (nothing lost).
* **Invented references die at the part boundary**: ``image_placeholder_N.png``
  (the observed production failure) and any other unbacked picture reference
  are stripped before the zip is written.
* **The vpart zip carries images/** and the downstream merge prefixes names
  exactly like MinerU parts, so the existing import funnel is reused unchanged.
* **Resilience**: extraction failure degrades to text-only, the part still
  succeeds and charges normally; per-part budgets bound memory.
"""

from __future__ import annotations

import io
import json
import re
import uuid
import zipfile
from typing import Any

import httpx

# PyMuPDF must be imported before pytest collects/runs anything else in this
# module: importing it late inside a running loop segfaulted on this box.
import pymupdf
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.enums import UserRole, UserStatus
from app.models.self_build import ParseJob
from app.models.user import User
from app.services import self_build_service
from app.services.credit_service import get_or_create_account
from app.tasks import self_build_tasks

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _png(width: int, height: int, color: tuple[int, int, int]) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


def _pdf_with_images(specs: list[list[bytes]]) -> bytes:
    """A real PDF: one page per spec entry, each embedding the given PNGs."""
    doc = pymupdf.open()
    for pictures in specs:
        page = doc.new_page(width=400, height=500)
        y = 40.0
        for png in pictures:
            page.insert_image(pymupdf.Rect(40, y, 240, y + 120), stream=png, keep_proportion=False)
            y += 140.0
    data = doc.tobytes()
    doc.close()
    return data


def _config(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "model": "qwen3.8-flash",
        "base_url": "https://dashscope.example/compatible-mode/v1",
        "api_key": "sk-test",
        "vision": True,
        "split_pages": 200,
        "engine": "vision",
    }
    base.update(overrides)
    return base


async def _user(session: AsyncSession, tag: str) -> User:
    user = User(
        email=f"sb-img-{tag}-{uuid.uuid4().hex[:8]}@example.com",
        role=UserRole.USER,
        status=UserStatus.ACTIVE,
    )
    session.add(user)
    await session.flush()
    await get_or_create_account(session, user_id=user.id)
    return user


def _job(user: User, *, key: str, pages: int) -> ParseJob:
    return ParseJob(
        user_id=user.id,
        title="图片用例",
        filename="书.pdf",
        storage_key=key,
        page_count=pages,
        error_code="",
        error_detail="",
    )


@pytest.fixture
def storage_root(tmp_path, monkeypatch):
    cfg = get_settings()
    root = tmp_path / "storage"
    root.mkdir()
    monkeypatch.setattr(cfg, "storage_local_root", str(root))
    return root


def _fig_fake(markdown_by_page: dict[int, str]) -> Any:
    """call_build_model stand-in answering the transcription contract."""

    async def fake(client: Any, **kwargs: Any) -> tuple[str, int, None]:
        messages = kwargs["messages"]
        numbers = [
            int(m.group(1))
            for item in messages[1]["content"]
            if item.get("type") == "text"
            for m in [re.match(r"第 (\d+) 页：", str(item.get("text") or ""))]
            if m
        ]
        payload = {
            "pages": [
                {"page": n, "markdown": markdown_by_page.get(n, f"第 {n} 页正文")} for n in numbers
            ]
        }
        return json.dumps(payload, ensure_ascii=False), 10, None

    return fake


# ---------------------------------------------------------------------------
# Local extraction
# ---------------------------------------------------------------------------


def test_extract_page_images_finds_embedded_pictures() -> None:
    big = _png(160, 120, (200, 60, 60))
    data = _pdf_with_images([[big], []])
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        figs = self_build_service.extract_page_images(doc, 0)
        assert set(figs) == {1}
        assert figs[1].startswith(b"\x89PNG\r\n\x1a\n")
        # Page 2 has no pictures.
        assert self_build_service.extract_page_images(doc, 1) == {}


def test_extract_skips_tiny_decorations() -> None:
    tiny = _png(20, 20, (0, 0, 0))
    big = _png(160, 120, (60, 60, 200))
    data = _pdf_with_images([[tiny, big]])
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        figs = self_build_service.extract_page_images(doc, 0)
    assert len(figs) == 1  # the 20px decoration is not a study figure


def test_extract_dedups_repeated_xref_across_pages() -> None:
    logo = _png(100, 100, (90, 90, 90))
    # Same bytes on both pages: PyMuPDF reuses one xref; the second page must
    # not ship the header logo again.
    data = _pdf_with_images([[logo], [logo]])
    seen: set[int] = set()
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        first = self_build_service.extract_page_images(doc, 0, seen)
        second = self_build_service.extract_page_images(doc, 1, seen)
    assert len(first) == 1
    assert second == {}


def test_extract_never_raises_on_broken_document() -> None:
    class Broken:
        def __getitem__(self, _index: int) -> Any:
            raise RuntimeError("page tree corrupt")

    assert self_build_service.extract_page_images(Broken(), 0) == {}


def test_extract_part_figures_corrupt_pdf_returns_empty() -> None:
    figures, exts = self_build_service.extract_part_figures(b"not a pdf at all")
    assert figures == {} and exts == {}


def test_extract_part_figures_respects_count_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pics = [_png(120, 90, (i * 20 % 255, 40, 40)) for i in range(4)]
    data = _pdf_with_images([pics])
    monkeypatch.setattr(self_build_service, "_PART_MAX_IMAGES", 2)
    figures, exts = self_build_service.extract_part_figures(data)
    assert sum(len(v) for v in figures.values()) == 2
    assert len(exts) == 2


# ---------------------------------------------------------------------------
# Marker rewrite + unbacked-reference cleanup
# ---------------------------------------------------------------------------


def test_resolve_page_figures_rewrites_markers_and_appends_extras() -> None:
    text = "密度计原理。\n\n[[FIG1]]\n\n如图 10.3-9 所示。"
    out = self_build_service.resolve_page_figures(text, 3, {1: "png", 2: "jpg"})
    assert "![](images/p3-fig1.png)" in out
    assert "[[FIG1]]" not in out
    # fig2 was extracted but never marked: appended, not lost.
    assert "![](images/p3-fig2.jpg)" in out
    assert out.index("p3-fig2.jpg") > out.index("如图")


def test_resolve_page_figures_drops_out_of_range_marker() -> None:
    out = self_build_service.resolve_page_figures("正文 [[FIG9]] 尾", 1, {1: "png"})
    assert "[[FIG9]]" not in out
    assert "正文" in out and "尾" in out


def test_strip_unbacked_image_refs_kills_invented_names() -> None:
    text = (
        "结构特点\n\n![](images/image_placeholder_1.png)\n\n"
        "![](images/p1-fig1.png)\n\n![[ghost.jpg]]\n\n![[p1-fig2.png|200]]\n"
    )
    images = {"p1-fig1.png": b"x", "p1-fig2.png": b"y"}
    out = self_build_service.strip_unbacked_image_refs(text, images)
    assert "image_placeholder" not in out
    assert "ghost.jpg" not in out
    assert "![](images/p1-fig1.png)" in out
    assert "![[p1-fig2.png|200]]" in out
    assert "结构特点" in out


# ---------------------------------------------------------------------------
# Part-level pipeline: zip shape, merge compatibility, resilience
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_vision_part_ships_images_and_rewrites_markers(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await _user(session, "zip")
    job = _job(user, key="selfbuild/x/book.pdf", pages=2)
    session.add(job)
    await session.flush()

    pic1 = _png(160, 120, (200, 60, 60))
    pic2 = _png(150, 110, (60, 160, 60))
    data = _pdf_with_images([[pic1], [pic2]])
    parts = self_build_service.split_pdf(data)

    monkeypatch.setattr(
        self_build_service,
        "call_build_model",
        _fig_fake(
            {
                1: "密度计原理。\n\n[[FIG1]]\n\n![](images/image_placeholder_1.png)",
                2: "工作原理正文。",  # no marker: fig must be appended
            }
        ),
    )
    state: list[dict[str, Any]] = []
    async with httpx.AsyncClient() as client:
        zips, err = await self_build_tasks._vision_parse_parts_for_file(
            session,
            job,
            parts,
            client,
            state=state,
            ref_prefix=f"job:{job.id}:file:0",
            config=_config(),
        )
    assert err is None
    assert state[0]["done"] is True
    with zipfile.ZipFile(io.BytesIO(zips[0])) as archive:
        names = set(archive.namelist())
        text = archive.read("part-1.md").decode("utf-8")
        assert "images/p1-fig1.png" in names
        assert "images/p2-fig1.png" in names
        # PyMuPDF may re-encode on embed: assert real non-empty PNG bytes,
        # not byte-identity with the source picture.
        got1 = archive.read("images/p1-fig1.png")
        got2 = archive.read("images/p2-fig1.png")
        assert got1.startswith(b"\x89PNG\r\n\x1a\n") and len(got1) > 100
        assert got2.startswith(b"\x89PNG\r\n\x1a\n") and len(got2) > 100
    assert "![](images/p1-fig1.png)" in text
    assert "![](images/p2-fig1.png)" in text  # unmarked figure appended
    assert "image_placeholder" not in text  # invented reference stripped
    assert "[[FIG" not in text

    # Downstream merge accepts the new shape unchanged: part-prefixed names.
    merged, images, _meta = self_build_service.merge_mineru_zips(zips)
    assert "images/p1-p1-fig1.png" in merged
    assert "images/p1-p2-fig1.png" in merged
    assert images["p1-p1-fig1.png"].startswith(b"\x89PNG\r\n\x1a\n")
    assert images["p1-p2-fig1.png"].startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.asyncio
async def test_extraction_failure_degrades_to_text_only(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await _user(session, "degrade")
    job = _job(user, key="selfbuild/x/book.pdf", pages=1)
    session.add(job)
    await session.flush()

    data = _pdf_with_images([[_png(160, 120, (10, 10, 10))]])
    parts = self_build_service.split_pdf(data)

    def broken_extract(_data: bytes) -> tuple[dict, dict]:
        raise RuntimeError("renderer exploded")

    monkeypatch.setattr(self_build_service, "extract_part_figures", broken_extract)
    monkeypatch.setattr(
        self_build_service,
        "call_build_model",
        _fig_fake({1: "正文 [[FIG1]] 与 ![](images/image_placeholder_1.png)"}),
    )
    state: list[dict[str, Any]] = []
    async with httpx.AsyncClient() as client:
        zips, err = await self_build_tasks._vision_parse_parts_for_file(
            session,
            job,
            parts,
            client,
            state=state,
            ref_prefix=f"job:{job.id}:file:0",
            config=_config(),
        )
    # The part must NOT fail because picture extraction broke: text survives,
    # markers/invented refs are cleaned, charging proceeds.
    assert err is None
    assert state[0]["done"] is True
    assert job.charged_pages == 1
    with zipfile.ZipFile(io.BytesIO(zips[0])) as archive:
        text = archive.read("part-1.md").decode("utf-8")
        assert not any(n.startswith("images/") for n in archive.namelist())
    assert "[[FIG" not in text
    assert "image_placeholder" not in text
    assert "正文" in text


@pytest.mark.asyncio
async def test_retry_rereads_part_zip_with_images_free(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await _user(session, "retry")
    job = _job(user, key="selfbuild/x/book.pdf", pages=1)
    session.add(job)
    await session.flush()

    pic = _png(160, 120, (120, 30, 30))
    data = _pdf_with_images([[pic]])
    parts = self_build_service.split_pdf(data)
    calls: list[int] = []
    base_fake = _fig_fake({1: "正文 [[FIG1]]"})

    async def counting(client: Any, **kwargs: Any) -> tuple[str, int, None]:
        calls.append(1)
        return await base_fake(client, **kwargs)

    monkeypatch.setattr(self_build_service, "call_build_model", counting)
    state: list[dict[str, Any]] = []
    async with httpx.AsyncClient() as client:
        zips, err = await self_build_tasks._vision_parse_parts_for_file(
            session,
            job,
            parts,
            client,
            state=state,
            ref_prefix=f"job:{job.id}:file:0",
            config=_config(),
        )
    assert err is None and len(calls) == 1
    # Retry with the finished state: the stored zip (images included) is
    # re-read without paying the model again.
    async with httpx.AsyncClient() as client:
        zips2, err2 = await self_build_tasks._vision_parse_parts_for_file(
            session,
            job,
            parts,
            client,
            state=state,
            ref_prefix=f"job:{job.id}:file:0",
            config=_config(),
        )
    assert err2 is None
    assert len(calls) == 1
    assert zips2[0] == zips[0]
    with zipfile.ZipFile(io.BytesIO(zips2[0])) as archive:
        got = archive.read("images/p1-fig1.png")
        assert got.startswith(b"\x89PNG\r\n\x1a\n") and len(got) > 100
