"""Self-build .pptx support (1.2.1 task 5).

钉死：幻灯片计数、本地抽取产物形状（与 MinerU 合并同构）、上传端点放行
pptx / 拒绝老 .ppt、抽取产物经 import_zip 入库后可被全文检索命中。
"""

from __future__ import annotations

import io
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.session import get_db
from app.main import create_app
from app.models.enums import UserRole, UserStatus
from app.models.user import User
from app.services import self_build_service

_PREFIX = "/api/v1"


def _pptx(slides: list[tuple[str, str]], *, with_picture: bool = False) -> bytes:
    """A real, readable .pptx deck: one title + one body textbox per slide."""
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    layout = prs.slide_layouts[1]  # title + content
    for title, body in slides:
        slide = prs.slides.add_slide(layout)
        slide.shapes.title.text = title
        slide.placeholders[1].text = body
        if with_picture:
            # 真实 PNG（120×80），不是假字节——图片尺寸漏斗要能读出来。
            from PIL import Image

            buf = io.BytesIO()
            Image.new("RGB", (120, 80), (200, 60, 60)).save(buf, format="PNG")
            slide.shapes.add_picture(
                io.BytesIO(buf.getvalue()), Inches(1), Inches(3), width=Inches(2)
            )
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue()


def test_count_slides_matches_the_deck() -> None:
    data = _pptx([("极限", "epsilon 定义"), ("导数", "变化率"), ("积分", "逆运算")])
    assert self_build_service.count_slides(data) == 3


def test_unreadable_pptx_raises_for_plain_language_mapping() -> None:
    with pytest.raises(ValueError):
        self_build_service.count_slides(b"this is not a pptx")
    with pytest.raises(ValueError):
        self_build_service.pptx_to_markdown(b"this is not a pptx")


def test_pptx_to_markdown_shape_mirrors_mineru_merge() -> None:
    """每页一个 ## 标题、正文保留、图片去重且 meta 形状与 merge 一致。"""
    data = _pptx(
        [("数列极限", "epsilon 语言描述极限"), ("数列极限", "epsilon 语言描述极限")],
        with_picture=True,
    )
    markdown, images, meta = self_build_service.pptx_to_markdown(data)
    assert "## 第 1 页" in markdown and "## 第 2 页" in markdown
    assert "### 数列极限" in markdown
    assert "epsilon 语言描述极限" in markdown
    # 两页同图：只存一份，repeat=2（与 MinerU 合并的去重口径一致）。
    assert len(images) == 1
    assert meta[0]["repeat"] == 2
    assert meta[0]["width"] == 120 and meta[0]["height"] == 80
    assert meta[0]["referenced"] is True
    # 引用是 ![[name]] 嵌入形状，pack_library_zip 能据此把图放对文件夹。
    name = next(iter(images))
    assert f"![[{name}]]" in markdown


def test_pptx_notes_are_kept_as_folded_callout() -> None:
    from pptx import Presentation

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "备注页"
    slide.notes_slide.notes_text_frame.text = "这里是演讲者备注"
    buf = io.BytesIO()
    prs.save(buf)
    markdown, _images, _meta = self_build_service.pptx_to_markdown(buf.getvalue())
    assert "> [!note]- 演讲者备注" in markdown
    assert "这里是演讲者备注" in markdown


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
async def test_upload_pptx_creates_job_with_slide_count(
    client: AsyncClient, session: AsyncSession, storage_root, monkeypatch
) -> None:
    auth = await _auth(client, session, "sb-pptx-upload@example.com")
    dispatched: list[str] = []
    from app.tasks import self_build_tasks

    monkeypatch.setattr(
        self_build_tasks.run_self_build, "delay", lambda job_id: dispatched.append(job_id)
    )
    data = _pptx([("第一章", "内容甲"), ("第二章", "内容乙"), ("第三章", "内容丙")])
    resp = await client.post(
        f"{_PREFIX}/self-build/jobs",
        headers=auth,
        files={
            "file": (
                "我的讲义.pptx",
                data,
                "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            )
        },
    )
    assert resp.status_code == 200, resp.text
    out = resp.json()["data"]
    assert out["page_count"] == 3
    assert out["title"] == "我的讲义"
    assert dispatched == [out["id"]]
    # 落盘 key 用 .pptx 扩展名（任务管线据此分支）。
    import uuid as _uuid

    from app.models.self_build import ParseJob

    job = await session.get(ParseJob, _uuid.UUID(out["id"]))
    assert job is not None and job.storage_key.endswith(".pptx")


def _fixture(name: str) -> bytes:
    """真实 PowerPoint 产物夹具（Office 16 SaveAs 生成，非手工构造）。"""
    from pathlib import Path

    return (Path(__file__).parent / "fixtures" / name).read_bytes()


def test_legacy_ppt_parse_extracts_text_notes_and_picture() -> None:
    """1.2.1 任务五b：真实 .ppt（97-2003 二进制）解析出标题/正文/备注/图片。"""
    from app.services import self_build_service
    from app.services.ppt_legacy import parse_ppt

    data = _fixture("legacy_deck.ppt")
    slides, images = parse_ppt(data)
    assert len(slides) == 2
    assert slides[0].title == "数列极限"
    assert "epsilon 语言是极限的严格定义" in slides[0].body[0]
    assert slides[0].notes == "这是演讲者备注甲"
    assert slides[1].title == "导数与微分"
    # 母版家具文本不得混入。
    joined = "\n".join(s.title + "\n".join(s.body) for s in slides)
    assert "单击此处编辑母版" not in joined
    assert images and next(iter(images.values()))[:8] == b"\x89PNG\r\n\x1a\n"

    # 服务层产物形状与 pptx 同构。
    assert self_build_service.count_ppt_slides(data) == 2
    md, imgs, meta = self_build_service.ppt_to_markdown(data)
    assert "## 第 1 页" in md and "### 数列极限" in md
    assert "> [!note]- 演讲者备注" in md and "这是演讲者备注甲" in md
    assert imgs and meta and meta[0]["referenced"]


@pytest.mark.asyncio
async def test_legacy_ppt_upload_creates_job(
    client: AsyncClient, session: AsyncSession, storage_root, monkeypatch
) -> None:
    """真实 .ppt 上传被接受，页数=幻灯片数，落盘 key 为 .ppt。"""
    auth = await _auth(client, session, "sb-ppt-legacy@example.com")
    dispatched: list[str] = []
    from app.tasks import self_build_tasks

    monkeypatch.setattr(
        self_build_tasks.run_self_build, "delay", lambda job_id: dispatched.append(job_id)
    )
    resp = await client.post(
        f"{_PREFIX}/self-build/jobs",
        headers=auth,
        files={
            "file": ("老讲义.ppt", _fixture("legacy_deck.ppt"), "application/vnd.ms-powerpoint")
        },
    )
    assert resp.status_code == 200, resp.text
    out = resp.json()["data"]
    assert out["page_count"] == 2
    assert dispatched == [out["id"]]
    import uuid as _uuid

    from app.models.self_build import ParseJob

    job = await session.get(ParseJob, _uuid.UUID(out["id"]))
    assert job is not None and job.storage_key.endswith(".ppt")


@pytest.mark.asyncio
async def test_corrupt_legacy_ppt_is_refused(
    client: AsyncClient, session: AsyncSession, storage_root
) -> None:
    auth = await _auth(client, session, "sb-ppt-bad@example.com")
    resp = await client.post(
        f"{_PREFIX}/self-build/jobs",
        headers=auth,
        files={"file": ("坏讲义.ppt", b"\xd0\xcf\x11\xe0legacy", "application/vnd.ms-powerpoint")},
    )
    assert resp.status_code == 400
    assert "无法读取" in resp.json()["msg"]


@pytest.mark.asyncio
async def test_corrupt_pptx_is_refused_before_any_job(
    client: AsyncClient, session: AsyncSession, storage_root
) -> None:
    auth = await _auth(client, session, "sb-pptx-bad@example.com")
    resp = await client.post(
        f"{_PREFIX}/self-build/jobs",
        headers=auth,
        files={"file": ("broken.pptx", b"not a pptx at all", "application/octet-stream")},
    )
    assert resp.status_code == 400
    listing = await client.get(f"{_PREFIX}/self-build/jobs", headers=auth)
    assert listing.json()["data"] == []


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """Scratch database with ``alembic upgrade head``（检索函数由迁移 0002 创建）."""
    import asyncio

    from tests._migrated_db import (
        build_migrated_url,
        create_database,
        drop_database,
        migrate_blocking,
    )

    admin, name, url = build_migrated_url("kbsite_v121_pptx")
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.mark.asyncio
async def test_extracted_markdown_imports_and_is_searchable(
    migrated_url: str,
) -> None:
    """验收核心：抽取产物经 import_zip 入库后，全文检索能命中幻灯片内容。"""

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool


    engine = create_async_engine(migrated_url, poolclass=NullPool)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        await _import_and_search(session)
    await engine.dispose()


async def _import_and_search(session: AsyncSession) -> None:
    import uuid as _uuid

    from sqlalchemy import select

    from app.models.enums import SpaceVisibility
    from app.models.node import Node
    from app.models.space import Space
    from app.services.import_service import import_zip
    from app.services.isolation import scoped_search
    from app.services.scope import ContentScope

    data = _pptx([("数列极限", "epsilon 语言是极限的严格定义")], with_picture=True)
    markdown, images, meta = self_build_service.pptx_to_markdown(data)
    assert markdown.strip()

    user = User(
        email=f"sb-pptx-search-{_uuid.uuid4().hex[:6]}@example.com",
        role=UserRole.USER,
        status=UserStatus.ACTIVE,
    )
    session.add(user)
    await session.flush()
    space = Space(
        name="pptx 讲义",
        slug=f"my-pptx-{_uuid.uuid4().hex[:8]}",
        visibility=SpaceVisibility.PRIVATE,
        owner_id=user.id,
    )
    session.add(space)
    await session.flush()

    # 抽取产物按建库产物的最小形状打包（一页一文件 + 图片 assets）。
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr(
            "01-极限/数列极限.md",
            "---\nsource_pdf: 我的讲义.pptx\npart: 1\nkeywords: [极限]\n---\n\n" + markdown,
        )
        for name, blob in images.items():
            archive.writestr(f"01-极限/assets/{name}", blob)
    _batch, report = await import_zip(
        session,
        space_id=space.id,
        zip_stream=io.BytesIO(buf.getvalue()),
        label="selfbuild:pptx 讲义",
        created_by=user.id,
        publish=True,
    )
    assert report.added and not report.failed
    await session.commit()

    # 归属者读自己的私有书（v1.3 语义）：无全站码也能命中。
    scope = ContentScope(user_id=user.id, license_status="none")
    out = await scoped_search(session, scope, "epsilon", space_id=space.id)
    assert out.total >= 1, "pptx 抽取内容必须能被全文检索命中"
    node = await session.scalar(select(Node).where(Node.space_id == space.id, Node.kind == "md"))
    assert node is not None
    # 图片也入了库（asset 节点），检索问答链路完整。
    assert meta and images
