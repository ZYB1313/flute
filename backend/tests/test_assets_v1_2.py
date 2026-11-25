"""1.2 regressions: pictures import as assets and render via a scoped endpoint.

The reported need: a knowledge base zip contains pictures, and notes must show
them in place. Before this iteration the importer skipped every non-md/base
file, so pictures never entered the library at all.

These tests drive the REAL import service and the REAL reader endpoint:
* a png in the zip becomes an ASSET node + a storage object, parented to its
  folder, counted in the report but NOT in the home-page entry count;
* re-importing the same bytes is idempotent (skipped, object still present);
* ``GET /spaces/{slug}/asset?path=`` serves the bytes to an entitled reader and
  refuses unknown paths / invisible books with the same 404 shape;
* the graph and the entry count ignore assets (they are parts of a note).
"""

from __future__ import annotations

import io
import uuid
import zipfile
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.session import get_db
from app.main import create_app
from app.models.enums import NodeKind, UserRole, UserStatus
from app.models.node import Node
from app.models.space import Space
from app.models.user import User
from app.services.auth import get_user_by_email
from app.services.content import list_visible_spaces, spaces_to_out
from app.services.import_service import import_zip
from app.services.scope import scope_from_context

_PREFIX = "/api/v1"

#: A minimal but real 1x1 PNG (valid header + IEND), so mime sniffing and
#: storage writes behave exactly as with a production picture.
_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00"
    b"\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _make_zip(files: dict[str, bytes]) -> io.BytesIO:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    buf.seek(0)
    return buf


@pytest.fixture
def storage_root(tmp_path, monkeypatch):
    """Point the storage backend at a per-test directory."""
    cfg = get_settings()
    root = tmp_path / "storage"
    root.mkdir()
    monkeypatch.setattr(cfg, "storage_local_root", str(root))
    return root


async def _create_space(session: AsyncSession, slug: str = "pic-book") -> uuid.UUID:
    space = Space(id=uuid.uuid4(), name="图片测试书", slug=slug)
    session.add(space)
    await session.flush()
    return space.id


@pytest.mark.asyncio
async def test_import_stores_picture_as_asset(session: AsyncSession, storage_root) -> None:
    space_id = await _create_space(session)
    book = {
        "书/01-章/笔记.md": "# 笔记\n![图](pic.png)".encode("utf-8"),
        "书/01-章/pic.png": _PNG,
    }
    _, report = await import_zip(
        session, space_id=space_id, zip_stream=_make_zip(book), label="pics.zip"
    )
    assert "书/01-章/pic.png" in report.added
    assert "书/01-章/笔记.md" in report.added

    asset = (
        await session.execute(
            select(Node).where(Node.space_id == space_id, Node.path == "书/01-章/pic.png")
        )
    ).scalar_one()
    assert asset.kind == NodeKind.ASSET
    assert asset.mime == "image/png"
    assert asset.size == len(_PNG)
    assert asset.parent_id is not None

    stored = storage_root / str(space_id) / "书/01-章/pic.png"
    assert stored.is_file()
    assert stored.read_bytes() == _PNG

    # Assets have no content row and are not entries on the home badge.
    from app.models.node import NodeContent

    assert (
        await session.scalar(
            select(NodeContent.node_id).where(NodeContent.node_id == asset.id)
        )
        is None
    )


@pytest.mark.asyncio
async def test_reimport_picture_is_idempotent(session: AsyncSession, storage_root) -> None:
    space_id = await _create_space(session, slug="pic-idem")
    book = {"pic.png": _PNG}
    await import_zip(session, space_id=space_id, zip_stream=_make_zip(book), label="a.zip")
    # Different archive (extra file) so the whole-archive digest differs.
    again = {"pic.png": _PNG, "note.md": "# n".encode("utf-8")}
    _, report = await import_zip(
        session, space_id=space_id, zip_stream=_make_zip(again), label="b.zip"
    )
    assert "pic.png" in report.skipped
    stored = storage_root / str(space_id) / "pic.png"
    assert stored.read_bytes() == _PNG


@pytest.mark.asyncio
async def test_entry_count_and_graph_ignore_assets(session: AsyncSession, storage_root) -> None:
    space_id = await _create_space(session, slug="pic-count")
    book = {
        "note.md": "# n\n参见 [[other]]".encode("utf-8"),
        "other.md": "# o".encode("utf-8"),
        "pic.png": _PNG,
    }
    await import_zip(session, space_id=space_id, zip_stream=_make_zip(book), label="c.zip")

    reader = User(email="piccount@example.com", role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(reader)
    await session.flush()
    loaded = await get_user_by_email(session, "piccount@example.com")
    assert loaded is not None

    class _Ctx:
        user = loaded
        session = None

    scope = scope_from_context(_Ctx())  # type: ignore[arg-type]
    rows = await list_visible_spaces(session, scope)
    out = await spaces_to_out(session, scope, rows)
    match = next(s for s in out if s.slug == "pic-count")
    assert match.node_count == 2, "图片不是条目，计数只数文档"

    from app.services.content import build_graph

    graph = await build_graph(session, scope, limit=300)
    titles = {n.title for n in graph.nodes}
    assert "pic" not in titles and "pic.png" not in titles
    assert {"note", "other"} <= titles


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


async def _reader_auth(client: AsyncClient, session: AsyncSession, email: str) -> dict[str, str]:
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
async def test_asset_endpoint_serves_and_gates(
    client: AsyncClient, session: AsyncSession, storage_root
) -> None:
    space_id = await _create_space(session, slug="pic-serve")
    book = {"章/pic.png": _PNG, "章/note.md": "# n".encode("utf-8")}
    await import_zip(session, space_id=space_id, zip_stream=_make_zip(book), label="s.zip")
    auth = await _reader_auth(client, session, "picserve@example.com")

    ok_resp = await client.get(
        f"{_PREFIX}/spaces/pic-serve/asset", params={"path": "章/pic.png"}, headers=auth
    )
    assert ok_resp.status_code == 200, ok_resp.text
    assert ok_resp.headers["content-type"].startswith("image/png")
    assert ok_resp.content == _PNG
    assert "private" in ok_resp.headers.get("cache-control", "")

    # Unknown path: same 404 shape as a missing document.
    missing = await client.get(
        f"{_PREFIX}/spaces/pic-serve/asset", params={"path": "章/nope.png"}, headers=auth
    )
    assert missing.status_code == 404

    # A document path is not an asset: refused.
    not_asset = await client.get(
        f"{_PREFIX}/spaces/pic-serve/asset", params={"path": "章/note.md"}, headers=auth
    )
    assert not_asset.status_code == 404

    # Unknown book: refused without leaking existence.
    no_book = await client.get(
        f"{_PREFIX}/spaces/no-such/asset", params={"path": "章/pic.png"}, headers=auth
    )
    assert no_book.status_code == 404

    # Anonymous: refused.
    anon = await client.get(
        f"{_PREFIX}/spaces/pic-serve/asset", params={"path": "章/pic.png"}
    )
    assert anon.status_code == 401


@pytest.mark.asyncio
async def test_asset_signed_url_loads_without_header(
    client: AsyncClient, session: AsyncSession, storage_root
) -> None:
    """1.2 修复：<img> 不带 Authorization 头，必须靠可重复签名 URL 加载。

    树接口为资产下发 asset_url；该 URL 无头可取、可重复取（滚动回看/重渲染），
    过期或被篡改则拒，且不能换到另一本书。
    """
    from app.services.asset_url import build_asset_url, verify_asset_url

    space_id = await _create_space(session, slug="pic-sign")
    book = {"章/pic.png": _PNG, "章/note.md": "# n".encode("utf-8")}
    await import_zip(session, space_id=space_id, zip_stream=_make_zip(book), label="sign.zip")
    auth = await _reader_auth(client, session, "picsign@example.com")

    # The tree hands the asset a signed URL.
    tree = await client.get(f"{_PREFIX}/spaces/pic-sign/tree", headers=auth)
    assert tree.status_code == 200, tree.text
    nodes = tree.json()["data"]["nodes"]
    asset = next(n for n in nodes if n["kind"] == "asset")
    url = asset["asset_url"]
    assert url and "/asset?" in url and "s=" in url

    # Load it with NO Authorization header — exactly what an <img> does.
    from urllib.parse import parse_qs, urlparse

    parsed = urlparse(url)
    params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    no_header = await client.get(parsed.path, params=params)
    assert no_header.status_code == 200, no_header.text
    assert no_header.content == _PNG
    assert no_header.headers["content-type"].startswith("image/png")

    # Reusable: a second fetch (scroll-back / re-render) still works, no nonce burn.
    again = await client.get(parsed.path, params=params)
    assert again.status_code == 200

    # Tampered signature: refused.
    bad = dict(params, s="x" + params["s"][1:])
    tampered = await client.get(parsed.path, params=bad)
    assert tampered.status_code == 401

    # Expired signature: refused.
    expired = dict(params, e="1")
    exp_resp = await client.get(parsed.path, params=expired)
    assert exp_resp.status_code == 401

    # The signed key is bound to this book: pointing it at another slug is refused.
    other = await _create_space(session, slug="pic-sign-other")
    await import_zip(
        session, space_id=other, zip_stream=_make_zip({"章/pic.png": _PNG}), label="o.zip"
    )
    cross = await client.get(f"{_PREFIX}/spaces/pic-sign-other/asset", params=params)
    assert cross.status_code == 404

    # verify_asset_url helper agrees with the endpoint.
    ok_sig, _ = verify_asset_url(
        resource_key=params["key"],
        expires=int(params["e"]),
        user_id=params["u"],
        signature=params["s"],
    )
    assert ok_sig
    built = build_asset_url(
        slug="pic-sign", path="章/pic.png", resource_key=f"{space_id}/章/pic.png", user_id=params["u"]
    )
    assert "/asset?" in built
