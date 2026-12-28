"""v4.2.0 官网宣传页页脚：后台可改的联系方式与二维码。

* 没配置过时公开接口给出与静态页一致的默认内容；
* 链接只放行 http(s)/mailto，文本限长、空条目丢弃；
* 二维码按内容判定格式，上传后公开可取、换图换版本号，恢复默认后 404；
* 上传/恢复默认只对管理员开放。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.main import create_app
from app.models.enums import UserRole, UserStatus
from app.models.user import User
from app.services import landing_service
from app.services.auth import create_session_pair

_PREFIX = "/api/v1"
_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
_JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


@pytest.fixture
async def client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db] = _override_db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _qr_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(landing_service, "_qr_dir", lambda: tmp_path / "site")
    return tmp_path / "site"


async def _token(session: AsyncSession, role: UserRole) -> dict[str, str]:
    from app.services.auth import get_user_by_email

    email = f"{role.value}-landing@example.com"
    session.add(User(email=email, role=role, status=UserStatus.ACTIVE))
    await session.flush()
    user = await get_user_by_email(session, email)
    assert user is not None
    audience = "kb-site-admin" if role == UserRole.ADMIN else "kb-site-user"
    pair = await create_session_pair(
        session, user=user, audience=audience, request_ip="127.0.0.1"
    )
    return {"Authorization": f"Bearer {pair.access_token}"}


async def test_default_footer_matches_the_static_page(client: AsyncClient) -> None:
    footer = (await client.get(f"{_PREFIX}/site/config")).json()["data"]["landing_footer"]
    assert footer["title"] == "联系我们"
    assert [i["label"] for i in footer["items"]] == ["Flute 社区", "邮箱：", "B站：", "抖音："]
    assert footer["qr_url"] == ""


async def test_footer_is_sanitised(client: AsyncClient, session: AsyncSession) -> None:
    from app.services import config_service

    await config_service.set_config(
        session,
        "landing_footer",
        {
            "title": "找到我们",
            "items": [
                {"label": "官网", "value": "flutekb.cn", "url": "https://www.flutekb.cn"},
                {"label": "坏链接", "value": "x", "url": "javascript:alert(1)"},
                {"label": "邮箱", "value": "a@b.c", "url": "mailto:a@b.c"},
                {"label": "", "value": ""},
                "不是对象",
            ],
        },
    )
    footer = (await client.get(f"{_PREFIX}/site/config")).json()["data"]["landing_footer"]
    assert footer["title"] == "找到我们"
    assert [i["url"] for i in footer["items"]] == ["https://www.flutekb.cn", "", "mailto:a@b.c"]


async def test_qr_upload_serve_and_reset(client: AsyncClient, session: AsyncSession) -> None:
    admin = await _token(session, UserRole.ADMIN)
    assert (await client.get(f"{_PREFIX}/site/landing-qr")).status_code == 404

    up = await client.post(
        f"{_PREFIX}/admin/config/landing-qr", headers=admin, files={"file": ("q.png", _PNG)}
    )
    assert up.status_code == 200, up.text
    url = up.json()["data"]["qr_url"]
    assert url.startswith("/api/v1/site/landing-qr?v=")

    got = await client.get(url)
    assert got.status_code == 200
    assert got.headers["content-type"] == "image/png"
    assert got.content == _PNG

    # 换成 JPG：旧文件被清掉，类型跟着变。
    await client.post(
        f"{_PREFIX}/admin/config/landing-qr", headers=admin, files={"file": ("q.jpg", _JPG)}
    )
    got = await client.get(f"{_PREFIX}/site/landing-qr")
    assert got.headers["content-type"] == "image/jpeg"

    reset = await client.delete(f"{_PREFIX}/admin/config/landing-qr", headers=admin)
    assert reset.json()["data"]["qr_url"] == ""
    assert (await client.get(f"{_PREFIX}/site/landing-qr")).status_code == 404


async def test_qr_rejects_non_images(client: AsyncClient, session: AsyncSession) -> None:
    admin = await _token(session, UserRole.ADMIN)
    bad = await client.post(
        f"{_PREFIX}/admin/config/landing-qr",
        headers=admin,
        files={"file": ("q.png", b"<svg onload=alert(1)>")},
    )
    assert bad.status_code == 400


async def test_qr_upload_needs_admin(client: AsyncClient, session: AsyncSession) -> None:
    reader = await _token(session, UserRole.USER)
    anon = await client.post(f"{_PREFIX}/admin/config/landing-qr", files={"file": ("q.png", _PNG)})
    assert anon.status_code in (401, 403)
    resp = await client.post(
        f"{_PREFIX}/admin/config/landing-qr", headers=reader, files={"file": ("q.png", _PNG)}
    )
    assert resp.status_code in (401, 403)
