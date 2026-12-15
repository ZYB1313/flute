"""v1.2.3: the build vision model parses PDFs/decks end to end.

What is worth testing here
--------------------------
* **The engine switch defaults to vision** and only the exact word ``mineru``
  falls back — a typo must not silently re-enable the failing upstream.
* **Rendering really produces one PNG per page** (PyMuPDF, no poppler), and a
  corrupt PDF raises the plain-language ValueError the pipeline maps to bad_file.
* **The transcription contract is enforced**: fenced JSON tolerated, a skipped
  page gets a visible marker instead of vanishing, broken JSON fails the part.
* **The polish reference guard**: a model reply that drops ``![[name]]`` embeds
  must fall back to the raw extraction, never ship dead links.
* **Part-level retry stays free**: a finished part is re-read from storage and
  the model is not called (nor charged) again.
* **The whole pipeline runs on the vision engine**: PDF and deck jobs reach
  ``success`` with ``parse_engine=vision`` in the report, and the deck is charged
  only AFTER its polish succeeded.
"""

from __future__ import annotations

import io
import json
import re
import uuid
import zipfile
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.enums import UserRole, UserStatus
from app.models.self_build import ParseJob
from app.models.user import User
from app.services import config_service, self_build_service
from app.services.credit_service import get_or_create_account
from app.tasks import self_build_tasks

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _pdf(pages: int) -> bytes:
    """A real, readable PDF with ``pages`` blank pages."""
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _pptx(slides: list[tuple[str, str]], *, with_picture: bool = False) -> bytes:
    """A real, readable .pptx deck (same shape as the 1.2.1 tests)."""
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    layout = prs.slide_layouts[1]
    for title, body in slides:
        slide = prs.slides.add_slide(layout)
        slide.shapes.title.text = title
        slide.placeholders[1].text = body
        if with_picture:
            from PIL import Image

            buf = io.BytesIO()
            Image.new("RGB", (120, 80), (200, 60, 60)).save(buf, format="PNG")
            slide.shapes.add_picture(
                io.BytesIO(buf.getvalue()), Inches(1), Inches(3), width=Inches(2)
            )
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue()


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


def _chat_reply(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": content}}],
            "usage": {"total_tokens": 10},
        },
    )


async def _user(session: AsyncSession, tag: str) -> User:
    user = User(
        email=f"sb-vision-{tag}-{uuid.uuid4().hex[:8]}@example.com",
        role=UserRole.USER,
        status=UserStatus.ACTIVE,
    )
    session.add(user)
    await session.flush()
    # The signup grant is enough for the handful of pages these tests charge.
    await get_or_create_account(session, user_id=user.id)
    return user


def _job(user: User, *, filename: str, key: str, pages: int) -> ParseJob:
    return ParseJob(
        user_id=user.id,
        title="视觉用例",
        filename=filename,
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


# ---------------------------------------------------------------------------
# Engine switch
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_engine_defaults_to_vision(session: AsyncSession) -> None:
    config = await self_build_service.build_config(session)
    assert config["engine"] == "vision"


@pytest.mark.asyncio
async def test_engine_falls_back_only_on_the_exact_word_mineru(
    session: AsyncSession,
) -> None:
    await config_service.set_config(session, "selfbuild_parse_engine", "mineru")
    assert (await self_build_service.build_config(session))["engine"] == "mineru"
    # A typo must NOT silently re-enable the failing upstream.
    await config_service.set_config(session, "selfbuild_parse_engine", "MinerU ")
    assert (await self_build_service.build_config(session))["engine"] == "mineru"
    await config_service.set_config(session, "selfbuild_parse_engine", "visio")
    assert (await self_build_service.build_config(session))["engine"] == "vision"


def test_parse_engine_key_is_whitelisted() -> None:
    from app.models.site_config import CONFIG_KEYS

    assert "selfbuild_parse_engine" in CONFIG_KEYS


@pytest.mark.asyncio
async def test_engine_accepts_hybrid_mineru_vision(session: AsyncSession) -> None:
    """v1.2.4: mineru_vision（及其 + 写法变体）是合法的第三态。"""
    await config_service.set_config(session, "selfbuild_parse_engine", "mineru_vision")
    assert (await self_build_service.build_config(session))["engine"] == "mineru_vision"
    await config_service.set_config(session, "selfbuild_parse_engine", "mineru+vision")
    assert (await self_build_service.build_config(session))["engine"] == "mineru_vision"
    await config_service.set_config(session, "selfbuild_parse_engine", "MinerU_Vision ")
    assert (await self_build_service.build_config(session))["engine"] == "mineru_vision"


@pytest.mark.asyncio
async def test_hybrid_falls_back_to_vision_when_mineru_has_no_token(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    """混合引擎：MinerU 通道失败（此处无令牌）必须自动改走视觉并成功建库。"""
    await config_service.set_config(session, "selfbuild_parse_engine", "mineru_vision")
    job = await _seed_job(session, storage_root, filename="书.pdf", data=_pdf(2), pages=2)
    calls: list[str] = []
    monkeypatch.setattr(self_build_service, "call_build_model", _pipeline_fake(calls))
    monkeypatch.setattr(
        self_build_tasks, "get_session_factory", lambda: (lambda: session)
    )
    result = await self_build_tasks._run(job.id)
    assert result["ok"] is True, result
    assert job.status == "success"
    assert job.report_json["parse_engine"] == "mineru_vision"
    assert job.charged_pages == 2
    assert "transcribe" in calls and "build" in calls
    # 回退痕迹留在文件条目上，运维可查。
    assert job.files_json[0]["mineru_failed"] is True


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def test_render_pdf_pages_produces_one_png_per_page() -> None:
    pages = self_build_service.render_pdf_pages(_pdf(3))
    assert len(pages) == 3
    assert all(p.startswith(b"\x89PNG\r\n\x1a\n") for p in pages)


def test_render_corrupt_pdf_raises_value_error() -> None:
    with pytest.raises(ValueError):
        self_build_service.render_pdf_pages(b"this is not a pdf")


# ---------------------------------------------------------------------------
# Transcription contract
# ---------------------------------------------------------------------------


def test_parse_transcription_tolerates_fences_and_skips_junk() -> None:
    good = '{"pages":[{"page":1,"markdown":"甲"},{"page":2,"markdown":"乙"}]}'
    assert self_build_service._parse_transcription(good) == {1: "甲", 2: "乙"}
    fenced = f"```json\n{good}\n```"
    assert self_build_service._parse_transcription(fenced) == {1: "甲", 2: "乙"}
    # Junk entries are skipped, usable ones survive.
    mixed = '{"pages":[{"page":0,"markdown":"x"},{"page":3,"markdown":" "},"丙"]}'
    assert self_build_service._parse_transcription(mixed) is None
    assert self_build_service._parse_transcription("不是 JSON") is None
    assert self_build_service._parse_transcription('{"pages":[]}') is None
    assert self_build_service._parse_transcription('["pages"]') is None


@pytest.mark.asyncio
async def test_transcribe_batch_maps_pages_and_marks_missing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["stream"] is False
        # Only page 5 comes back; page 4 must get a visible marker, not vanish.
        return _chat_reply('{"pages":[{"page":5,"markdown":"第五页正文"}]}')

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        texts, tokens, err = await self_build_service.vision_transcribe_batch(
            client, config=_config(), pages=[b"png4", b"png5"], first_page=4
        )
    assert err is None
    assert tokens == 10
    assert texts[1] == "第五页正文"
    assert "4" in texts[0] and "缺失" in texts[0]


@pytest.mark.asyncio
async def test_transcribe_batch_broken_json_is_contract_failed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _chat_reply("我觉得这一页讲的是极限。")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        texts, _tokens, err = await self_build_service.vision_transcribe_batch(
            client, config=_config(), pages=[b"png"], first_page=1
        )
    assert texts == []
    assert err is not None and err.code == "contract_failed"


# ---------------------------------------------------------------------------
# Polish reference guard
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_polish_keeps_reply_when_references_survive() -> None:
    source = "## 第 1 页\n\n正文断行\n\n![[fig.png]]\n"
    polished = "## 第 1 页\n\n正文通顺。\n\n![[fig.png]]\n"

    def handler(request: httpx.Request) -> httpx.Response:
        return _chat_reply(polished)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        text, _tokens, err = await self_build_service.vision_polish_markdown(
            client, config=_config(), markdown=source, images={"fig.png": b"png"}
        )
    assert err is None
    assert text == polished.strip()


@pytest.mark.asyncio
async def test_polish_falls_back_to_raw_when_references_are_dropped() -> None:
    source = "## 第 1 页\n\n正文\n\n![[fig.png]]\n"

    def handler(request: httpx.Request) -> httpx.Response:
        # The model renamed the picture — downstream would see a dead link.
        return _chat_reply("## 第 1 页\n\n正文\n\n![[renamed.png]]\n")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        text, _tokens, err = await self_build_service.vision_polish_markdown(
            client, config=_config(), markdown=source, images={"fig.png": b"png"}
        )
    # Not an error: the raw extraction is still usable material.
    assert err is None
    assert text == source


# ---------------------------------------------------------------------------
# Part-level parsing: zip shape, charging, free retry
# ---------------------------------------------------------------------------


def _transcription_fake(calls: list[int]) -> Any:
    """A call_build_model stand-in that answers the transcription contract."""

    async def fake(
        client: Any,
        *,
        base_url: str,
        api_key: str,
        model: str,
        messages: list[dict[str, Any]],
        max_tokens: int = 16000,
        usage_sink: dict[str, int] | None = None,
        retry_after_sink: dict[str, float] | None = None,
    ) -> tuple[str, int, None]:
        calls.append(1)
        numbers = [
            int(m.group(1))
            for item in messages[1]["content"]
            if item.get("type") == "text"
            for m in [re.match(r"第 (\d+) 页：", str(item.get("text") or ""))]
            if m
        ]
        payload = {
            "pages": [{"page": n, "markdown": f"第 {n} 页转写正文"} for n in numbers]
        }
        return json.dumps(payload, ensure_ascii=False), 10, None

    return fake


@pytest.mark.asyncio
async def test_vision_parts_zip_charges_and_retry_is_free(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await _user(session, "parts")
    job = _job(user, filename="书.pdf", key="selfbuild/x/book.pdf", pages=2)
    session.add(job)
    await session.flush()

    calls: list[int] = []
    monkeypatch.setattr(
        self_build_service, "call_build_model", _transcription_fake(calls)
    )
    parts = self_build_service.split_pdf(_pdf(2))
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
    assert len(calls) == 1  # 2 pages fit one batch of 4
    assert state[0]["done"] is True
    assert state[0]["zip_key"] == f"selfbuild/{user.id}/{job.id}/vpart-0.zip"
    assert job.charged_pages == 2
    # The zip is MinerU-shaped: one markdown, one heading per page.
    with zipfile.ZipFile(io.BytesIO(zips[0])) as archive:
        text = archive.read("part-1.md").decode("utf-8")
    assert "## 第 1 页" in text and "## 第 2 页" in text
    assert "第 1 页转写正文" in text
    # Downstream merge accepts it unchanged.
    merged, _images, _meta = self_build_service.merge_mineru_zips(zips)
    assert "第 2 页转写正文" in merged
    # The bytes really landed in storage for the retry path.
    assert (storage_root / state[0]["zip_key"]).is_file()

    # Retry with the finished state: zero model calls, zero extra charging.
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
    assert job.charged_pages == 2


# ---------------------------------------------------------------------------
# Deck polish caching
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_deck_polish_is_cached_in_storage(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await _user(session, "deck")
    job = _job(user, filename="讲义.pptx", key="selfbuild/x/deck.pptx", pages=2)
    session.add(job)
    await session.flush()

    md, images, _meta = self_build_service.pptx_to_markdown(
        _pptx([("极限", "epsilon 定义"), ("导数", "变化率")], with_picture=True)
    )
    calls: list[int] = []

    async def fake(
        client: Any,
        *,
        base_url: str,
        api_key: str,
        model: str,
        messages: list[dict[str, Any]],
        max_tokens: int = 16000,
        usage_sink: dict[str, int] | None = None,
        retry_after_sink: dict[str, float] | None = None,
    ) -> tuple[str, int, None]:
        calls.append(1)
        # Echo the draft back: every reference survives by construction.
        draft = str(messages[1]["content"][0]["text"])
        return draft.split("待整理的讲义草稿：\n\n", 1)[1], 10, None

    monkeypatch.setattr(self_build_service, "call_build_model", fake)
    item: dict[str, Any] = {"markdown": md, "images": images, "entry": {}}
    async with httpx.AsyncClient() as client:
        text, err = await self_build_tasks._vision_polish_deck(
            session, job, item, client, config=_config(), storage_key="deck-0.md"
        )
    assert err is None
    assert "## 第 1 页" in text and "## 第 2 页" in text
    assert len(calls) == 1
    key = f"selfbuild/{user.id}/{job.id}/deck-0.md"
    assert item["entry"]["vision_md_key"] == key
    assert (storage_root / key).is_file()

    # Second pass hits the cache: the model is not paid again.
    async with httpx.AsyncClient() as client:
        text2, err2 = await self_build_tasks._vision_polish_deck(
            session, job, item, client, config=_config(), storage_key="deck-0.md"
        )
    assert err2 is None
    assert text2 == text
    assert len(calls) == 1


# ---------------------------------------------------------------------------
# End-to-end _run on the vision engine
# ---------------------------------------------------------------------------


def _build_payload_json() -> str:
    """A build reply that passes every machine check (zero findings)."""
    questions: list[str] = []
    kinds = ["[回忆]"] * 6 + ["[应用]"] * 2 + ["[分析]"] * 2
    for i, kind in enumerate(kinds, start=1):
        questions.append(
            f"## 第 {i} 题 {kind}\n\n题干 {i}。\n\n> [!answer]- 查看答案\n> 答案 {i}。\n"
        )
    practice = (
        "---\nsource_pdf: 书.pdf\npart: 1\nkeywords: [极限]\n---\n\n"
        + "\n".join(questions)
        + "\n## 相关概念\n\n- [[极限]]\n"
    )
    files = [
        {"path": "00-Dashboard/内容地图.md", "content": "# 内容地图\n\n- [[极限]]\n"},
        {"path": "00-Dashboard/快速参考.md", "content": "# 快速参考\n\n定义速查。\n"},
        {"path": "00-Dashboard/易错陷阱.md", "content": "# 易错陷阱\n\n常见错误。\n"},
        {
            "path": "01-极限/极限.md",
            "content": (
                "---\nsource_pdf: 书.pdf\npart: 1\nkeywords: [极限]\n---\n\n"
                "# 极限\n\nepsilon 语言是极限的严格定义。\n"
            ),
        },
        {"path": "01-极限/练习.md", "content": practice},
    ]
    return json.dumps({"files": files, "tags": []}, ensure_ascii=False)


def _pipeline_fake(calls: list[str]) -> Any:
    """Dispatch by system prompt: transcribe / polish / build / image verdict."""

    async def fake(
        client: Any,
        *,
        base_url: str,
        api_key: str,
        model: str,
        messages: list[dict[str, Any]],
        max_tokens: int = 16000,
        usage_sink: dict[str, int] | None = None,
        retry_after_sink: dict[str, float] | None = None,
    ) -> tuple[str, int, None]:
        system = str(messages[0]["content"])
        if "文档转写引擎" in system:
            calls.append("transcribe")
            numbers = [
                int(m.group(1))
                for item in messages[1]["content"]
                if item.get("type") == "text"
                for m in [re.match(r"第 (\d+) 页：", str(item.get("text") or ""))]
                if m
            ]
            payload = {
                "pages": [
                    {"page": n, "markdown": f"第 {n} 页：epsilon 语言是极限的严格定义。"}
                    for n in numbers
                ]
            }
            return json.dumps(payload, ensure_ascii=False), 10, None
        if "讲义整理引擎" in system:
            calls.append("polish")
            draft = str(messages[1]["content"][0]["text"])
            return draft.split("待整理的讲义草稿：\n\n", 1)[1], 10, None
        if "教学价值" in system:
            calls.append("image")
            return '{"keep":true,"category":"原理图"}', 10, None
        calls.append("build")
        return _build_payload_json(), 10, None

    return fake


async def _seed_job(
    session: AsyncSession, storage_root, *, filename: str, data: bytes, pages: int
) -> ParseJob:
    from app.services.storage import get_storage

    user = await _user(session, "run")
    key = f"selfbuild/{user.id}/{uuid.uuid4().hex}/{filename}"
    await get_storage().put(key, io.BytesIO(data))
    job = _job(user, filename=filename, key=key, pages=pages)
    session.add(job)
    await session.commit()
    await config_service.set_config(session, "selfbuild_api_key", "sk-test")
    await session.commit()
    return job


@pytest.mark.asyncio
async def test_run_pdf_end_to_end_on_vision(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = await _seed_job(session, storage_root, filename="书.pdf", data=_pdf(2), pages=2)
    calls: list[str] = []
    monkeypatch.setattr(self_build_service, "call_build_model", _pipeline_fake(calls))
    # _run opens its own session in production; point the factory at the test
    # session so everything stays inside the rolled-back scratch transaction.
    monkeypatch.setattr(
        self_build_tasks, "get_session_factory", lambda: (lambda: session)
    )
    result = await self_build_tasks._run(job.id)
    assert result["ok"] is True, result
    assert job.status == "success"
    assert job.report_json["parse_engine"] == "vision"
    assert job.charged_pages == 2
    assert job.space_id is not None
    assert "transcribe" in calls and "build" in calls
    # The vision path must never touch the MinerU upstream.
    assert not any(c.startswith("mineru") for c in calls)


@pytest.mark.asyncio
async def test_run_deck_end_to_end_charges_after_polish(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _pptx([("极限", "epsilon 定义"), ("导数", "变化率")], with_picture=True)
    job = await _seed_job(
        session, storage_root, filename="讲义.pptx", data=data, pages=2
    )
    calls: list[str] = []
    monkeypatch.setattr(self_build_service, "call_build_model", _pipeline_fake(calls))
    monkeypatch.setattr(
        self_build_tasks, "get_session_factory", lambda: (lambda: session)
    )
    result = await self_build_tasks._run(job.id)
    assert result["ok"] is True, result
    assert job.status == "success"
    assert job.report_json["parse_engine"] == "vision"
    assert job.charged_pages == 2
    # Polish happened, and the deck cache key was recorded on the file entry.
    assert "polish" in calls
    entry = job.files_json[0]
    assert entry["done"] is True
    assert entry["vision_md_key"] == f"selfbuild/{job.user_id}/{job.id}/deck-0.md"
    assert (storage_root / entry["vision_md_key"]).is_file()


# ---------------------------------------------------------------------------
# v1.2.4: truncation awareness, batch resume, chunk cache, line-boundary cuts
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_truncated_reply_maps_to_output_truncated() -> None:
    """finish_reason=length is a length overflow, never "质量不达标"."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": '{"files":['}, "finish_reason": "length"}
                ],
                "usage": {"total_tokens": 10},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        text, tokens, err = await self_build_service.call_build_model(
            client,
            base_url="https://dashscope.example/compatible-mode/v1",
            api_key="sk-test",
            model="qwen3.8-flash",
            messages=[{"role": "user", "content": "x"}],
        )
    assert err is not None and err.code == "output_truncated"
    assert err.retryable is True
    assert tokens == 10
    assert text == '{"files":['


@pytest.mark.asyncio
async def test_vision_part_resumes_from_finished_batches(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed batch must not re-transcribe (re-pay for) finished batches."""
    user = await _user(session, "resume")
    job = _job(user, filename="书.pdf", key="selfbuild/x/book.pdf", pages=5)
    session.add(job)
    await session.flush()

    calls: list[list[int]] = []
    base_fake = _transcription_fake([])
    failures_left = [1]  # the [3,4] batch dies exactly once, transiently

    async def flaky(client: Any, **kwargs: Any) -> tuple[str, int, Any]:
        messages = kwargs["messages"]
        numbers = [
            int(m.group(1))
            for item in messages[1]["content"]
            if item.get("type") == "text"
            for m in [re.match(r"第 (\d+) 页：", str(item.get("text") or ""))]
            if m
        ]
        calls.append(numbers)
        if numbers == [3, 4] and failures_left[0] > 0:
            failures_left[0] -= 1
            from app.services import mineru_client

            return "", 0, mineru_client.PARSE_ERRORS["network"]
        return await base_fake(client, **kwargs)

    monkeypatch.setattr(self_build_service, "call_build_model", flaky)
    monkeypatch.setattr(self_build_service, "_VISION_BATCH_PAGES", 2)

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(self_build_tasks.asyncio, "sleep", no_sleep)

    parts = self_build_service.split_pdf(_pdf(5))
    state: list[dict[str, Any]] = []
    async with httpx.AsyncClient() as client:
        _zips, err = await self_build_tasks._vision_parse_parts_for_file(
            session,
            job,
            parts,
            client,
            state=state,
            ref_prefix=f"job:{job.id}:file:0",
            config=_config(),
        )
    assert err is None
    # batches [1,2] [3,4] (dies) [3,4] (retry) [5] — page 1/2 never re-paid.
    assert calls == [[1, 2], [3, 4], [3, 4], [5]]
    assert state[0]["done"] is True
    assert len(state[0]["texts"]) == 5

    # Cross-job resume: a fresh attempt with the persisted state skips the
    # finished batches entirely and only re-pays the unfinished tail.
    state[0]["done"] = False
    state[0]["texts"] = state[0]["texts"][:2]
    calls.clear()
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
    assert calls == [[3, 4], [5]]
    with zipfile.ZipFile(io.BytesIO(zips2[0])) as archive:
        text = archive.read("part-1.md").decode("utf-8")
    for n in range(1, 6):
        assert f"## 第 {n} 页" in text


@pytest.mark.asyncio
async def test_build_chunk_cache_makes_retry_free(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await _user(session, "cache")
    job = _job(user, filename="书.pdf", key="selfbuild/x/book.pdf", pages=2)
    session.add(job)
    await session.flush()

    calls: list[int] = []

    async def fake(
        client: Any,
        *,
        base_url: str,
        api_key: str,
        model: str,
        messages: list[dict[str, Any]],
        max_tokens: int = 16000,
        usage_sink: dict[str, int] | None = None,
        retry_after_sink: dict[str, float] | None = None,
    ) -> tuple[str, int, None]:
        calls.append(1)
        return _build_payload_json(), 10, None

    monkeypatch.setattr(self_build_service, "call_build_model", fake)
    material = "# 极限\n\nepsilon 语言是极限的严格定义。\n"
    async with httpx.AsyncClient() as client:
        payload, findings, tokens, err = await self_build_tasks._build_files(
            session, job, markdown=material, image_meta=[], config=_config(), client=client
        )
    assert err is None and payload is not None
    assert len(calls) == 1
    assert tokens == 10
    # Second pass (a job retry) hits the storage cache: zero model calls.
    async with httpx.AsyncClient() as client:
        payload2, _f2, tokens2, err2 = await self_build_tasks._build_files(
            session, job, markdown=material, image_meta=[], config=_config(), client=client
        )
    assert err2 is None and payload2 is not None
    assert len(calls) == 1
    assert tokens2 == 0
    assert [f.path for f in payload2.files] == [f.path for f in payload.files]


@pytest.mark.asyncio
async def test_truncated_build_halves_the_chunk_instead_of_failing(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await _user(session, "halve")
    job = _job(user, filename="书.pdf", key="selfbuild/x/book.pdf", pages=2)
    session.add(job)
    await session.flush()

    from app.services import mineru_client

    calls: list[int] = []

    async def fake(
        client: Any,
        *,
        base_url: str,
        api_key: str,
        model: str,
        messages: list[dict[str, Any]],
        max_tokens: int = 16000,
        usage_sink: dict[str, int] | None = None,
    ) -> tuple[str, int, Any]:
        calls.append(len(str(messages[1]["content"])))
        if len(calls) == 1:  # the full chunk overflows the output ceiling
            return '{"files":[', 10, mineru_client.PARSE_ERRORS["output_truncated"]
        return _build_payload_json(), 10, None

    monkeypatch.setattr(self_build_service, "call_build_model", fake)
    material = "# 极限\n" + ("epsilon 语言是极限的严格定义。\n" * 400)
    async with httpx.AsyncClient() as client:
        payload, _findings, _tokens, err = await self_build_tasks._build_files(
            session, job, markdown=material, image_meta=[], config=_config(), client=client
        )
    assert err is None and payload is not None
    assert len(calls) == 3  # one truncated + two halves
    assert calls[1] < calls[0] and calls[2] < calls[0]
    # Both halves contributed files; same-path collisions were suffixed.
    assert len(payload.files) >= 2
    assert len({f.path for f in payload.files}) == len(payload.files)


def test_hard_cuts_end_on_line_boundaries_without_losing_content() -> None:
    text = "无标题长文\n" + ("第一行内容。\n第二行内容。\n" * 2000)
    chunks = self_build_service.chunk_markdown(text, max_chars=500)
    assert "".join(chunks) == text
    assert all(c.endswith("\n") for c in chunks[:-1])
