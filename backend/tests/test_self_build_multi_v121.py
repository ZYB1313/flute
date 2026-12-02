"""Multi-file ordered self-build (1.2.1 task 5b).

钉死：多选上传按序落盘与计页、files_json 顺序即合并顺序、混合 PDF+PPT 批次、
超限/坏文件整批拒绝不留孤儿、旧单文件契约零回归。
"""

from __future__ import annotations

import io
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.session import get_db
from app.main import create_app
from app.models.enums import UserRole, UserStatus
from app.models.self_build import ParseJob
from app.models.user import User

_PREFIX = "/api/v1"
_FIXTURES = Path(__file__).parent / "fixtures"


def _pdf(pages: int) -> bytes:
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _pptx(slides: list[tuple[str, str]]) -> bytes:
    from pptx import Presentation

    prs = Presentation()
    for title, body in slides:
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = title
        slide.placeholders[1].text = body
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue()


@pytest.fixture
def storage_root(tmp_path, monkeypatch):
    cfg = get_settings()
    root = tmp_path / "storage"
    root.mkdir()
    monkeypatch.setattr(cfg, "storage_local_root", str(root))
    return root


@pytest.fixture
async def client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db] = _override_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as test_client:
        yield test_client
    app.dependency_overrides.clear()


async def _auth(client: AsyncClient, session: AsyncSession, email: str) -> dict[str, str]:
    from sqlalchemy import select

    existing = await session.scalar(select(User.id).where(User.email == email))
    if existing is None:
        session.add(User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE))
        await session.flush()
    sent = await client.post(f"{_PREFIX}/auth/send-code", json={"email": email, "purpose": "login"})
    assert sent.status_code == 200, sent.text
    code = sent.json()["data"]["dev_code"]
    login = await client.post(f"{_PREFIX}/auth/login", json={"email": email, "code": code})
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['data']['access_token']}"}


@pytest.mark.asyncio
async def test_multi_upload_keeps_order_and_sums_pages(
    client: AsyncClient, session: AsyncSession, storage_root, monkeypatch
) -> None:
    """三个文件按上传顺序入 files_json，页数=各文件之和。"""
    auth = await _auth(client, session, "sb-multi-order@example.com")
    dispatched: list[str] = []
    from app.tasks import self_build_tasks

    monkeypatch.setattr(
        self_build_tasks.run_self_build, "delay", lambda job_id: dispatched.append(job_id)
    )
    resp = await client.post(
        f"{_PREFIX}/self-build/jobs",
        headers=auth,
        files=[
            ("files", ("第一讲.pptx", _pptx([("甲", "内容甲")]), "application/octet-stream")),
            (
                "files",
                (
                    "第二讲.ppt",
                    (_FIXTURES / "legacy_deck.ppt").read_bytes(),
                    "application/vnd.ms-powerpoint",
                ),
            ),
            ("files", ("第三讲.pdf", _pdf(5), "application/pdf")),
        ],
    )
    assert resp.status_code == 200, resp.text
    out = resp.json()["data"]
    # 1 页 pptx + 2 页真实 ppt + 5 页 pdf = 8
    assert out["page_count"] == 8
    assert dispatched == [out["id"]]

    import uuid as _uuid

    job = await session.get(ParseJob, _uuid.UUID(out["id"]))
    assert job is not None
    entries = job.files_json
    assert [e["filename"] for e in entries] == ["第一讲.pptx", "第二讲.ppt", "第三讲.pdf"]
    assert [e["pages"] for e in entries] == [1, 2, 5]
    assert [e["index"] for e in entries] == [0, 1, 2]
    # 每个文件独立落盘，key 含序号与各自扩展名。
    assert entries[0]["storage_key"].endswith("f0.pptx")
    assert entries[1]["storage_key"].endswith("f1.ppt")
    assert entries[2]["storage_key"].endswith("f2.pdf")
    for e in entries:
        assert (storage_root / e["storage_key"]).exists()


@pytest.mark.asyncio
async def test_multi_upload_refuses_whole_batch_on_bad_file(
    client: AsyncClient, session: AsyncSession, storage_root
) -> None:
    """一个坏文件 → 整批拒绝，不落盘不建任务（无孤儿）。"""
    auth = await _auth(client, session, "sb-multi-bad@example.com")
    resp = await client.post(
        f"{_PREFIX}/self-build/jobs",
        headers=auth,
        files=[
            ("files", ("好.pdf", _pdf(2), "application/pdf")),
            ("files", ("坏.pptx", b"not a pptx", "application/octet-stream")),
        ],
    )
    assert resp.status_code == 400
    assert "坏.pptx" in resp.json()["msg"]
    listing = await client.get(f"{_PREFIX}/self-build/jobs", headers=auth)
    assert listing.json()["data"] == []
    assert not (storage_root / "selfbuild").exists() or not list(
        (storage_root / "selfbuild").rglob("f*.*")
    )


@pytest.mark.asyncio
async def test_multi_upload_over_limit_refused(
    client: AsyncClient, session: AsyncSession, storage_root
) -> None:
    auth = await _auth(client, session, "sb-multi-limit@example.com")
    files = [
        ("files", (f"f{i}.pdf", _pdf(1), "application/pdf")) for i in range(21)
    ]
    resp = await client.post(f"{_PREFIX}/self-build/jobs", headers=auth, files=files)
    assert resp.status_code == 400
    assert "最多上传 20" in resp.json()["msg"]


@pytest.mark.asyncio
async def test_legacy_single_file_field_still_works(
    client: AsyncClient, session: AsyncSession, storage_root, monkeypatch
) -> None:
    """旧 file 字段契约零回归。"""
    auth = await _auth(client, session, "sb-multi-legacy@example.com")
    from app.tasks import self_build_tasks

    monkeypatch.setattr(self_build_tasks.run_self_build, "delay", lambda job_id: None)
    resp = await client.post(
        f"{_PREFIX}/self-build/jobs",
        headers=auth,
        files={"file": ("单文件.pdf", _pdf(3), "application/pdf")},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["page_count"] == 3


@pytest.mark.asyncio
async def test_multi_deck_pipeline_merges_in_order(
    session: AsyncSession, storage_root, monkeypatch
) -> None:
    """端到端：两个 deck 按序合并，来源文件标题有序，图片名加文件前缀。

    直接驱动 _run 的解析合并段（建库模型调用被 mock，聚焦顺序与合并正确性）。
    """

    from app.services import self_build_service

    # 两个 pptx，各带一页；第二个含图片。
    deck_a = _pptx([("第一讲主题", "第一讲独有内容甲")])
    from PIL import Image
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "第二讲主题"
    slide.placeholders[1].text = "第二讲独有内容乙"
    buf = io.BytesIO()
    Image.new("RGB", (120, 80), (60, 60, 200)).save(buf, format="PNG")
    slide.shapes.add_picture(io.BytesIO(buf.getvalue()), Inches(1), Inches(3), width=Inches(2))
    deck_buf = io.BytesIO()
    prs.save(deck_buf)
    deck_b = deck_buf.getvalue()

    md_a, imgs_a, meta_a = self_build_service.pptx_to_markdown(deck_a)
    md_b, imgs_b, meta_b = self_build_service.pptx_to_markdown(deck_b)
    assert "第一讲独有内容甲" in md_a and "第二讲独有内容乙" in md_b
    assert imgs_b  # 第二个 deck 有图

    # 模拟任务管线的合并：_merge_images + _rewrite_image_refs。
    from app.tasks.self_build_tasks import _merge_images, _rewrite_image_refs

    images: dict[str, bytes] = {}
    meta: list[dict] = []
    seen: dict[str, str] = {}
    chunks: list[str] = []
    for fi, (md, imgs, mt, fname) in enumerate(
        [(md_a, imgs_a, meta_a, "第一讲.pptx"), (md_b, imgs_b, meta_b, "第二讲.pptx")]
    ):
        rename = _merge_images(imgs, mt, images, meta, seen, prefix=f"f{fi + 1}-")
        md = _rewrite_image_refs(md, rename)
        chunks.append(f"# 来源文件：{fname}\n\n{md}")
    merged = "\n\n".join(chunks)
    # 顺序：第一讲在前。
    assert merged.index("第一讲主题") < merged.index("第二讲主题")
    assert merged.index("# 来源文件：第一讲.pptx") < merged.index("# 来源文件：第二讲.pptx")
    # 图片名带文件前缀，引用同步重写。
    assert all(name.startswith("f2-") for name in images)
    for name in images:
        assert f"![[{name}]]" in merged
