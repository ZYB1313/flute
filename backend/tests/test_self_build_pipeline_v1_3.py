"""v1.3 self-build pipeline: splitting, merging, error wording, and the endpoints.

What is worth testing here
--------------------------
* **Splitting covers every page exactly once.** An off-by-one would silently drop
  a page of the user's book — the worst possible failure for this feature, and
  invisible unless asserted.
* **Merged pictures do not collide.** Every MinerU part emits ``image_0.jpg``; a
  naive merge overwrites them and every note but one shows the wrong picture.
* **Error codes become plain language.** The operator asked for this explicitly;
  a raw upstream string reaching the user would violate K4.
* **Endpoints are owner-scoped.** Another reader's job must 404, not 403 (403
  would confirm the job exists).
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import AsyncIterator

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.session import get_db
from app.main import create_app
from app.models.enums import UserRole, UserStatus
from app.models.self_build import ParseJob
from app.models.user import User
from app.services import mineru_client, self_build_service

_PREFIX = "/api/v1"


def _pdf(pages: int) -> bytes:
    """A real, readable PDF with ``pages`` blank pages."""
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _mineru_zip(chapter: str, image_leaf: str, payload: bytes) -> bytes:
    """A MinerU-shaped result zip: one md plus an images folder."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "doc.md", f"# {chapter}\n\n如图 1-1 所示。\n\n![](images/{image_leaf})\n"
        )
        archive.writestr(f"images/{image_leaf}", payload)
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Splitting
# ---------------------------------------------------------------------------


def test_small_pdf_is_not_re_encoded() -> None:
    """The common case must stay byte-identical (no needless work)."""
    data = _pdf(30)
    parts = self_build_service.split_pdf(data)
    assert len(parts) == 1
    assert parts[0].data == data
    assert (parts[0].first_page, parts[0].last_page) == (1, 30)


def test_split_covers_every_page_exactly_once() -> None:
    """450 pages → 200/200/50, no gaps and no overlaps."""
    parts = self_build_service.split_pdf(_pdf(450))
    assert [(p.first_page, p.last_page) for p in parts] == [(1, 200), (201, 400), (401, 450)]
    assert sum(p.pages for p in parts) == 450
    # Each part is itself a valid PDF with the expected page count.
    assert [self_build_service.count_pages(p.data) for p in parts] == [200, 200, 50]


def test_exact_threshold_is_one_part() -> None:
    """200 pages is at the limit, not above it."""
    assert len(self_build_service.split_pdf(_pdf(200))) == 1
    assert len(self_build_service.split_pdf(_pdf(201))) == 2


def test_unreadable_file_raises_for_plain_language_mapping() -> None:
    with pytest.raises(ValueError):
        self_build_service.count_pages(b"this is not a pdf")


# ---------------------------------------------------------------------------
# Merging
# ---------------------------------------------------------------------------


def test_merge_renames_colliding_images_and_rewrites_references() -> None:
    """Both parts ship image_0.jpg; both must survive with correct references."""
    zips = [
        _mineru_zip("第一章", "image_0.jpg", b"\xff\xd8\xff" + b"a" * 60),
        _mineru_zip("第二章", "image_0.jpg", b"\xff\xd8\xff" + b"b" * 60),
    ]
    markdown, images, meta = self_build_service.merge_mineru_zips(zips)
    assert set(images) == {"p1-image_0.jpg", "p2-image_0.jpg"}
    assert "images/p1-image_0.jpg" in markdown
    assert "images/p2-image_0.jpg" in markdown
    assert "# 第一章" in markdown and "# 第二章" in markdown
    # The prose says 如图 1-1, so the zero-cost funnel must see the hint.
    assert all(m["context_hint"] for m in meta)


def test_merge_deduplicates_identical_bytes() -> None:
    """A repeated header image is stored once and counted, not duplicated."""
    same = b"\xff\xd8\xff" + b"z" * 60
    zips = [
        _mineru_zip("第一章", "header.jpg", same),
        _mineru_zip("第二章", "header.jpg", same),
    ]
    _markdown, images, meta = self_build_service.merge_mineru_zips(zips)
    assert len(images) == 1
    assert meta[0]["repeat"] == 2


def test_merge_keeps_page_offsets_for_traceability() -> None:
    zips = [_mineru_zip("第一章", "a.jpg", b"\xff\xd8\xff" + b"c" * 40)]
    markdown, _images, _meta = self_build_service.merge_mineru_zips(zips, page_offsets=[201])
    assert "201" in markdown


def test_merge_tolerates_a_broken_part_zip() -> None:
    """One bad part must not discard the good ones."""
    good = _mineru_zip("第一章", "a.jpg", b"\xff\xd8\xff" + b"d" * 40)
    markdown, images, _meta = self_build_service.merge_mineru_zips([b"not a zip", good])
    assert "# 第一章" in markdown
    assert images


def _dup_zip() -> bytes:
    """Operator-observed shape: book-named md AND full.md re-layout of same book."""
    body_a = "# 第一章 机械运动\n\n如图 1-1 所示。\n\n![](images/fig1.jpg)\n\n" + "甲" * 400
    body_b = "# 第二章 声现象\n\n如图 2-1 所示。\n\n![](images/fig2.jpg)\n\n" + "乙" * 400
    book = body_a + "\n\n" + body_b
    # Re-layout: same headings/refs, slightly different whitespace volume.
    relayout = book.replace("甲", "甲 ").replace("乙", "乙 ")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("人教物理八上.md", book)
        archive.writestr("full.md", relayout)
        archive.writestr("images/fig1.jpg", b"\xff\xd8\xff" + b"a" * 60)
        archive.writestr("images/fig2.jpg", b"\xff\xd8\xff" + b"b" * 60)
    return buffer.getvalue()


def test_merge_excludes_relayout_duplicate_source() -> None:
    """book.md + full.md of the SAME book must merge once, not twice."""
    excluded: list[dict] = []
    markdown, images, meta = self_build_service.merge_mineru_zips(
        [_dup_zip()], duplicate_sources=excluded
    )
    assert markdown.count("# 第一章 机械运动") == 1
    assert markdown.count("# 第二章 声现象") == 1
    assert len(excluded) == 1
    assert excluded[0]["excluded"] == "full.md"
    assert excluded[0]["kept"] == "人教物理八上.md"
    assert excluded[0]["reason"] == "duplicate_source"
    # Image repeat counts must NOT be inflated by the dropped duplicate.
    assert all(m["repeat"] == 1 for m in meta)
    assert len(images) == 2


def test_merge_keeps_genuinely_different_chapter_files() -> None:
    """Negative control: two different chapters are NOT duplicates."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("ch1.md", "# 第一章\n\n![](images/a.jpg)\n\n" + "甲" * 300)
        archive.writestr("ch2.md", "# 第二章\n\n![](images/b.jpg)\n\n" + "乙" * 300)
        archive.writestr("images/a.jpg", b"\xff\xd8\xff" + b"a" * 60)
        archive.writestr("images/b.jpg", b"\xff\xd8\xff" + b"b" * 60)
    excluded: list[dict] = []
    markdown, _images, _meta = self_build_service.merge_mineru_zips(
        [buffer.getvalue()], duplicate_sources=excluded
    )
    assert "# 第一章" in markdown and "# 第二章" in markdown
    assert excluded == []


def test_merge_trims_internal_double_concat() -> None:
    """One full.md that is really the book twice keeps only the first copy."""
    half = (
        "# 第一章\n\n![](images/a.jpg)\n\n" + "甲" * 300
        + "\n\n# 第二章\n\n![](images/b.jpg)\n\n" + "乙" * 300
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("full.md", half + "\n\n" + half)
        archive.writestr("images/a.jpg", b"\xff\xd8\xff" + b"a" * 60)
        archive.writestr("images/b.jpg", b"\xff\xd8\xff" + b"b" * 60)
    excluded: list[dict] = []
    markdown, _images, meta = self_build_service.merge_mineru_zips(
        [buffer.getvalue()], duplicate_sources=excluded
    )
    assert markdown.count("# 第一章") == 1
    assert markdown.count("# 第二章") == 1
    assert len(excluded) == 1
    assert excluded[0]["reason"] == "duplicate_source_internal"
    assert all(m["repeat"] == 1 for m in meta)


def test_merge_repeat_funnel_still_counts_real_repeats() -> None:
    """Positive control: a header image repeated across parts still counts >=3."""
    same = b"\xff\xd8\xff" + b"h" * 60
    zips = [
        _mineru_zip(f"第{i}章", "header.jpg", same) for i in range(1, 4)
    ]
    _markdown, _images, meta = self_build_service.merge_mineru_zips(zips)
    assert meta[0]["repeat"] == 3


def test_chunking_never_drops_content() -> None:
    text = "# A\n" + "x" * 30000 + "\n# B\n" + "y" * 12000
    chunks = self_build_service.chunk_markdown(text)
    assert len(chunks) >= 2
    assert sum(len(c) for c in chunks) == len(text)


def test_progress_is_monotonic_and_parsing_dominates() -> None:
    stages = ["uploaded", "splitting", "parsing", "merging", "building", "importing", "done"]
    values = [self_build_service.progress_for(s, done=1, total=1) for s in stages]
    assert values == sorted(values), values
    assert values[-1] == 100
    start = self_build_service.progress_for("parsing", done=0, total=4)
    finish = self_build_service.progress_for("parsing", done=4, total=4)
    assert start < finish


# ---------------------------------------------------------------------------
# Error interpretation (K4)
# ---------------------------------------------------------------------------


def test_congestion_says_wait_and_is_retryable() -> None:
    info = mineru_client.explain_error(upstream_msg="task is in queue, please wait")
    assert info.code == "congested"
    assert info.wait is True and info.retryable is True
    assert "耐心等待" in info.message


def test_rate_limit_is_a_wait_not_a_user_fault() -> None:
    info = mineru_client.explain_error(http_status=429)
    assert info.code == "rate_limited" and info.wait is True


def test_expired_token_is_distinguished_from_invalid() -> None:
    expired = mineru_client.explain_error(http_status=401, upstream_msg="token expired")
    invalid = mineru_client.explain_error(http_status=401, upstream_msg="bad token")
    assert expired.code == "token_expired"
    assert invalid.code == "token_invalid"
    assert expired.retryable is True and invalid.retryable is False


def test_broken_file_is_not_retryable() -> None:
    """Retrying a corrupt PDF wastes the user's time; say so."""
    info = mineru_client.explain_error(upstream_msg="invalid pdf, file corrupt")
    assert info.code == "bad_file"
    assert info.retryable is False
    assert "换一份文件" in info.message


def test_timeout_and_network_are_retryable() -> None:
    assert mineru_client.explain_error(exc=httpx.TimeoutException("t")).code == "timeout"
    assert mineru_client.explain_error(exc=httpx.ConnectError("c")).code == "network"


def test_no_upstream_text_leaks_into_messages() -> None:
    """K4: our sentence, never the upstream JSON or a token."""
    secret = "sk-supersecret-token-value traceback line 42"
    info = mineru_client.explain_error(http_status=500, upstream_msg=secret)
    assert "sk-supersecret" not in info.message
    assert "traceback" not in info.message


def test_every_error_has_a_chinese_explanation() -> None:
    for code, info in mineru_client.PARSE_ERRORS.items():
        assert info.code == code
        assert info.message and any("\u4e00" <= ch <= "\u9fff" for ch in info.message)


# ---------------------------------------------------------------------------
# Packing
# ---------------------------------------------------------------------------


def test_pack_puts_kept_images_next_to_their_note() -> None:
    from app.services.setup_service import BuildFile, BuildPayload, ImageDecision

    payload = BuildPayload(
        files=(
            BuildFile(path="01-极限/笔记.md", content="# 笔记\n\n![[fig.png]]\n"),
        ),
        image_decisions=(
            ImageDecision(name="fig.png", keep=True),
            ImageDecision(name="logo.png", keep=False),
        ),
    )
    blob = self_build_service.pack_library_zip(
        payload,
        {"fig.png": b"figbytes", "logo.png": b"logobytes"},
        keep_names={"fig.png"},
    )
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        names = set(archive.namelist())
    assert "01-极限/笔记.md" in names
    assert "01-极限/assets/fig.png" in names
    assert not any("logo" in n for n in names)


def test_strip_dropped_references_removes_dead_links() -> None:
    source = "# 笔记\n\n![[logo.png]]\n\n正文保留\n\n![[fig.png]]\n"
    cleaned = self_build_service.strip_dropped_references(source, {"logo.png"})
    assert "logo.png" not in cleaned
    assert "fig.png" in cleaned
    assert "正文保留" in cleaned


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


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
async def test_quota_endpoint_reports_the_ratified_defaults(
    client: AsyncClient, session: AsyncSession
) -> None:
    auth = await _auth(client, session, "sb-api-quota@example.com")
    resp = await client.get(f"{_PREFIX}/self-build/quota", headers=auth)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["lifetime_pages"] == 1500
    assert data["month_cap"] == 500
    assert data["remaining_pages"] == 1500
    assert data["split_pages"] == 200


@pytest.mark.asyncio
async def test_upload_creates_a_job_and_dispatches(
    client: AsyncClient, session: AsyncSession, storage_root, monkeypatch
) -> None:
    auth = await _auth(client, session, "sb-api-upload@example.com")
    dispatched: list[str] = []

    from app.tasks import self_build_tasks

    monkeypatch.setattr(
        self_build_tasks.run_self_build, "delay", lambda job_id: dispatched.append(job_id)
    )
    resp = await client.post(
        f"{_PREFIX}/self-build/jobs",
        headers=auth,
        files={"file": ("我的教材.pdf", _pdf(12), "application/pdf")},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["page_count"] == 12
    assert data["title"] == "我的教材"
    assert data["status"] == "pending"
    assert dispatched == [data["id"]]
    # The bytes really landed in storage under the user's own prefix.
    assert (storage_root / "selfbuild").is_dir()


@pytest.mark.asyncio
async def test_non_pdf_is_refused(
    client: AsyncClient, session: AsyncSession, storage_root
) -> None:
    auth = await _auth(client, session, "sb-api-type@example.com")
    resp = await client.post(
        f"{_PREFIX}/self-build/jobs",
        headers=auth,
        files={"file": ("note.txt", b"hello", "text/plain")},
    )
    assert resp.status_code == 400
    assert "PDF" in resp.json()["msg"]


@pytest.mark.asyncio
async def test_corrupt_pdf_is_refused_before_any_job(
    client: AsyncClient, session: AsyncSession, storage_root
) -> None:
    """A refused upload must leave no phantom job in the user's list."""
    auth = await _auth(client, session, "sb-api-bad@example.com")
    resp = await client.post(
        f"{_PREFIX}/self-build/jobs",
        headers=auth,
        files={"file": ("broken.pdf", b"not a pdf at all", "application/pdf")},
    )
    assert resp.status_code == 400
    listing = await client.get(f"{_PREFIX}/self-build/jobs", headers=auth)
    assert listing.json()["data"] == []


@pytest.mark.asyncio
async def test_over_quota_upload_is_refused_with_a_clear_reason(
    client: AsyncClient, session: AsyncSession, storage_root
) -> None:
    from app.services.auth import get_user_by_email
    from app.services.credit_service import get_or_create_account

    auth = await _auth(client, session, "sb-api-full@example.com")
    user = await get_user_by_email(session, "sb-api-full@example.com")
    assert user is not None
    # v1.4: Credits are the ledger, so drain the wallet rather than the old page
    # row. The user-facing promise is unchanged: a refused upload leaves no job.
    wallet = await get_or_create_account(session, user_id=user.id)
    wallet.balance = 0
    wallet.spent_total = 15000
    await session.flush()
    resp = await client.post(
        f"{_PREFIX}/self-build/jobs",
        headers=auth,
        files={"file": ("book.pdf", _pdf(10), "application/pdf")},
    )
    assert resp.status_code == 400
    assert "Credits" in resp.json()["msg"]


@pytest.mark.asyncio
async def test_another_users_job_is_not_found(
    client: AsyncClient, session: AsyncSession
) -> None:
    """404, not 403 — a 403 would confirm the job exists."""
    owner = User(email="sb-api-owner@example.com", role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(owner)
    await session.flush()
    job = ParseJob(
        user_id=owner.id,
        title="别人的书",
        filename="x.pdf",
        storage_key="selfbuild/x/x.pdf",
        error_code="",
        error_detail="",
    )
    session.add(job)
    await session.flush()
    intruder = await _auth(client, session, "sb-api-intruder@example.com")
    resp = await client.get(f"{_PREFIX}/self-build/jobs/{job.id}", headers=intruder)
    assert resp.status_code == 404
    retry = await client.post(f"{_PREFIX}/self-build/jobs/{job.id}/retry", headers=intruder)
    assert retry.status_code == 404


@pytest.mark.asyncio
async def test_retry_keeps_finished_parts_and_counts_attempts(
    client: AsyncClient, session: AsyncSession, monkeypatch
) -> None:
    from app.services.auth import get_user_by_email
    from app.tasks import self_build_tasks

    auth = await _auth(client, session, "sb-api-retry@example.com")
    user = await get_user_by_email(session, "sb-api-retry@example.com")
    assert user is not None
    job = ParseJob(
        user_id=user.id,
        title="重试书",
        filename="r.pdf",
        storage_key="selfbuild/r/r.pdf",
        status="failed",
        stage="parsing",
        error_code="congested",
        error_detail="排队中",
        parts_json=[
            {"index": 0, "pages": 200, "done": True, "zip_url": "u"},
            {"index": 1, "pages": 50, "done": False, "error": "congested"},
        ],
        charged_pages=200,
    )
    session.add(job)
    await session.flush()
    dispatched: list[str] = []
    monkeypatch.setattr(
        self_build_tasks.run_self_build, "delay", lambda job_id: dispatched.append(job_id)
    )
    resp = await client.post(f"{_PREFIX}/self-build/jobs/{job.id}/retry", headers=auth)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["retry_count"] == 1
    assert data["status"] == "pending"
    assert data["error_code"] == ""
    # The finished part is still finished — that is what makes retry cheap.
    assert data["parts"][0]["done"] is True
    assert data["charged_pages"] == 200
    assert dispatched == [str(job.id)]


@pytest.mark.asyncio
async def test_retry_of_a_running_job_is_refused(
    client: AsyncClient, session: AsyncSession
) -> None:
    from app.services.auth import get_user_by_email

    auth = await _auth(client, session, "sb-api-running@example.com")
    user = await get_user_by_email(session, "sb-api-running@example.com")
    assert user is not None
    job = ParseJob(
        user_id=user.id,
        title="进行中",
        filename="r.pdf",
        storage_key="k",
        status="running",
        error_code="",
        error_detail="",
    )
    session.add(job)
    await session.flush()
    resp = await client.post(f"{_PREFIX}/self-build/jobs/{job.id}/retry", headers=auth)
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_job_projection_never_leaks_storage_key(
    client: AsyncClient, session: AsyncSession
) -> None:
    from app.services.auth import get_user_by_email

    auth = await _auth(client, session, "sb-api-leak@example.com")
    user = await get_user_by_email(session, "sb-api-leak@example.com")
    assert user is not None
    job = ParseJob(
        user_id=user.id,
        title="不泄漏",
        filename="s.pdf",
        storage_key="selfbuild/secret/path.pdf",
        error_code="",
        error_detail="",
    )
    session.add(job)
    await session.flush()
    resp = await client.get(f"{_PREFIX}/self-build/jobs/{job.id}", headers=auth)
    assert resp.status_code == 200
    assert "storage_key" not in resp.json()["data"]
    assert "secret/path" not in resp.text


@pytest.mark.asyncio
async def test_admin_can_download_the_uploaded_source_file(
    client: AsyncClient, session: AsyncSession, storage_root
) -> None:
    """图1回归：download_file 曾把未 await 的协程当路径传给 FileResponse → 500。

    走完整链路：管理员签名 → 浏览器直连签名 URL → 字节与上传一致。
    """
    from app.services.auth import create_session_pair, get_user_by_email

    session.add(
        User(
            email="sb-admin-dl@example.com",
            role=UserRole.ADMIN,
            status=UserStatus.ACTIVE,
        )
    )
    await session.flush()
    admin = await get_user_by_email(session, "sb-admin-dl@example.com")
    assert admin is not None
    pair = await create_session_pair(
        session, user=admin, audience="kb-site-admin", request_ip="127.0.0.1"
    )
    headers = {"Authorization": f"Bearer {pair.access_token}"}

    key = "selfbuild/u/j/source.pdf"
    payload = _pdf(2)
    target = storage_root / key
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    job = ParseJob(
        user_id=admin.id,
        title="下载",
        filename="source.pdf",
        storage_key=key,
        error_code="",
        error_detail="",
    )
    session.add(job)
    await session.flush()

    signed = await client.post(
        f"{_PREFIX}/admin/self-build/jobs/{job.id}/files/0/sign", headers=headers
    )
    assert signed.status_code == 200, signed.text
    url = signed.json()["data"]["url"]
    got = await client.get(url)
    assert got.status_code == 200, got.text
    assert got.content == payload
    assert "attachment" in got.headers["content-disposition"]
