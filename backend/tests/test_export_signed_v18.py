"""Signed export downloads and crash-error visibility (v1.8).

Two regressions are locked here:

* **Browser downloads cannot send an Authorization header.** ``<a download>``
  and ``window.open`` hit the export endpoints bare, so a Bearer-only endpoint
  answers 401 and the browser shows "needs authorization". The fix is the
  attachment pattern: a Bearer-authed ``/export/sign`` issues a short-lived
  signed URL (query-bound, single-use nonce) and the GET export accepts either
  a Bearer header or that signature. These tests drive the real routes with no
  header on the download leg.
* **A worker crash is not an upstream outage.** The catch-all handler used to
  label every unexpected exception ``upstream_error`` ("解析服务暂时出错"),
  which misdirects both the reader and the operator. Crashes now carry their
  own code and message, and terminal failures record the stage they died in.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.asyncio

_BODY = "# 导数\n\n第一节讲背景。导数刻画变化率。这里给出几何解释。\n"


async def _user(session: AsyncSession, email: str) -> Any:
    """建一个普通读者账号。"""
    from app.models.enums import UserRole, UserStatus
    from app.models.user import User

    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    return user


async def _licence(session: AsyncSession, user: Any) -> None:
    """给读者一张全站有效的许可证。"""
    from datetime import UTC, datetime, timedelta

    from app.models.activation import License
    from app.models.enums import LicenseStatus

    session.add(
        License(
            user_id=user.id,
            start_at=datetime.now(UTC),
            expire_at=datetime.now(UTC) + timedelta(days=30),
            status=LicenseStatus.ACTIVE,
            space_ids=None,
        )
    )
    await session.flush()
    await session.refresh(user, ["entitlement"])


async def _book(session: AsyncSession, slug: str, name: str) -> Any:
    """建一本书。"""
    from app.models.enums import SpaceVisibility
    from app.models.space import Space

    space = Space(name=name, slug=slug, visibility=SpaceVisibility.LICENSED)
    session.add(space)
    await session.flush()
    return space


async def _doc(session: AsyncSession, space: Any, path: str, body: str) -> Any:
    """建一篇已发布文档。"""
    import hashlib

    from app.models.enums import NodeKind, PublishStatus, VisibleScope
    from app.models.node import Node, NodeContent

    node = Node(
        id=uuid.uuid4(),
        space_id=space.id,
        path=path,
        title=path.rsplit("/", 1)[-1].removesuffix(".md"),
        kind=NodeKind.MD,
        published_status=PublishStatus.PUBLISHED,
        visible_scope=VisibleScope.ALL,
    )
    session.add(node)
    await session.flush()
    session.add(
        NodeContent(
            node_id=node.id,
            body=body,
            body_sha256=hashlib.sha256(body.encode()).hexdigest(),
            word_count=len(body),
        )
    )
    await session.flush()
    return node


def _app(session: AsyncSession, user: Any) -> Any:
    """装配挂画线+学习路由、带真实异常处理器的应用（Bearer 路径走覆写）。"""
    from fastapi import FastAPI

    from app.api.deps import get_user_context
    from app.api.v1 import highlights, learning
    from app.core.errors import register_exception_handlers
    from app.db.session import get_db
    from app.services.auth import AuthContext

    application = FastAPI()
    register_exception_handlers(application)

    async def _current() -> AuthContext:
        return AuthContext(user=user, session=None, audience="kb-site-user")  # type: ignore[arg-type]

    async def _db() -> AsyncIterator[AsyncSession]:
        yield session

    application.dependency_overrides[get_user_context] = _current
    application.dependency_overrides[get_db] = _db
    # 与生产 nginx 同口径：签名 URL 自带 /api/v1 前缀（见 assets.sign_asset_url）。
    application.include_router(highlights.router, prefix="/api/v1")
    application.include_router(learning.router, prefix="/api/v1")
    return application


def _client(application: Any) -> AsyncClient:
    """绑定到应用的 ASGI 客户端。"""
    return AsyncClient(transport=ASGITransport(app=application), base_url="http://test")


@pytest.fixture(autouse=True)
async def _wipe(session: AsyncSession) -> AsyncIterator[None]:
    """用例结束后清掉画线行，避免污染下一个用例。"""
    from app.models.highlight import Highlight

    yield
    await session.execute(delete(Highlight))
    await session.commit()


async def _seed(session: AsyncSession) -> tuple[Any, Any]:
    """读者+书+一篇文档+一条画线。"""
    from app.services.highlight_service import create_highlight

    user = await _user(session, f"exp{uuid.uuid4().hex[:8]}@example.com")
    await _licence(session, user)
    space = await _book(session, f"calc{uuid.uuid4().hex[:6]}", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)
    await create_highlight(
        session,
        user_id=user.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="导数刻画变化率。",
        highlighted_text="导数刻画变化率。",
        annotation="批注",
    )
    await session.commit()
    return user, space


# ---------------------------------------------------------------------------
# 画线导出：签发 + 无头下载
# ---------------------------------------------------------------------------


async def test_export_sign_then_download_without_header(session: AsyncSession) -> None:
    """签发后的 URL 不带任何 Authorization 头也能下载（浏览器直连场景）。"""
    user, space = await _seed(session)
    async with _client(_app(session, user)) as client:
        signed = await client.post(
            "/api/v1/highlights/export/sign", json={"book": space.slug}
        )
        assert signed.status_code == 200, signed.text
        url = signed.json()["data"]["url"]
        assert "/highlights/export" in url
        assert "s=" in url and "n=" in url

        downloaded = await client.get(url)
        assert downloaded.status_code == 200, downloaded.text
        assert downloaded.headers["content-type"].startswith("text/plain")
        assert "attachment" in downloaded.headers["content-disposition"]
        assert "语句：导数刻画变化率。" in downloaded.text


async def test_export_download_without_credentials_is_401(session: AsyncSession) -> None:
    """裸 GET（无头无签名）必须 401——签名才是传输层授权。"""
    user, space = await _seed(session)
    async with _client(_app(session, user)) as client:
        response = await client.get("/api/v1/highlights/export", params={"book": space.slug})
    assert response.status_code == 401


async def test_export_signature_is_query_bound(session: AsyncSession) -> None:
    """签名绑定查询串：换筛选条件重放同一签名必须被拒。"""
    user, space = await _seed(session)
    async with _client(_app(session, user)) as client:
        signed = await client.post("/api/v1/highlights/export/sign", json={"book": space.slug})
        url = signed.json()["data"]["url"]
        tampered = url + "&q=别的关键词"
        response = await client.get(tampered)
    assert response.status_code == 403


async def test_export_signature_single_use(session: AsyncSession) -> None:
    """nonce 单次消费：同一签名第二次下载被拒（Redis 可用时）。"""
    from app.core.cache import get_cache

    if get_cache().client is None:
        pytest.skip("Redis 不可用，nonce 降级放行，本用例不适用")
    user, space = await _seed(session)
    async with _client(_app(session, user)) as client:
        signed = await client.post("/api/v1/highlights/export/sign", json={"book": space.slug})
        url = signed.json()["data"]["url"]
        first = await client.get(url)
        assert first.status_code == 200
        second = await client.get(url)
    assert second.status_code == 403


# ---------------------------------------------------------------------------
# 学习导出：同病同修
# ---------------------------------------------------------------------------


async def test_learning_export_sign_then_download_without_header(session: AsyncSession) -> None:
    """学习数据导出同样支持签发+无头下载。"""
    user, space = await _seed(session)
    async with _client(_app(session, user)) as client:
        signed = await client.post(f"/api/v1/learning/spaces/{space.slug}/export/sign")
        assert signed.status_code == 200, signed.text
        url = signed.json()["data"]["url"]
        downloaded = await client.get(url)
        assert downloaded.status_code == 200, downloaded.text
        assert downloaded.headers["content-type"].startswith("application/json")
        assert "attachment" in downloaded.headers["content-disposition"]


# ---------------------------------------------------------------------------
# 崩溃错误细分
# ---------------------------------------------------------------------------


def test_internal_error_is_not_upstream_error() -> None:
    """平台内部异常要有自己的代码与文案，不能冒充上游故障。"""
    from app.services import mineru_client

    info = mineru_client.PARSE_ERRORS["internal_error"]
    assert info.code == "internal_error"
    assert info.code != "upstream_error"
    assert info.retryable is True
    assert "平台" in info.message


async def test_mark_aborted_records_failure_stage(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """中断标记要把死亡阶段写进 error_detail，用户与运维才看得懂死在哪。"""
    from app.models.self_build import ParseJob
    from app.tasks import self_build_tasks

    # _mark_aborted 刻意开独立会话（生产语义）；测试里把工厂指回本会话，
    # 否则它连的是真实业务库而不是 scratch 库。
    monkeypatch.setattr(self_build_tasks, "get_session_factory", lambda: (lambda: session))

    user = await _user(session, f"stage{uuid.uuid4().hex[:8]}@example.com")
    job = ParseJob(
        user_id=user.id,
        title="阶段用例",
        filename="stage.pdf",
        storage_key=f"selfbuild/{uuid.uuid4().hex}.pdf",
        page_count=3,
        status="running",
        stage="building",
    )
    session.add(job)
    await session.commit()
    job_id = job.id

    from app.services import mineru_client

    await self_build_tasks._mark_aborted(
        job_id, mineru_client.PARSE_ERRORS["internal_error"]
    )
    from sqlalchemy import select

    fresh = (
        await session.execute(select(ParseJob).where(ParseJob.id == job_id))
    ).scalar_one()
    assert fresh.status == "failed"
    assert fresh.error_code == "internal_error"
    assert "建库" in (fresh.error_detail or "")


def test_crash_handler_uses_internal_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """任务兜底崩溃路径必须用 internal_error，而不是 upstream_error。"""
    from app.services import mineru_client
    from app.tasks import self_build_tasks

    async def _crashing_run(_jid: uuid.UUID) -> Any:
        raise RuntimeError("模拟崩溃")

    captured: list[mineru_client.ParseErrorInfo] = []

    async def _capture(jid: uuid.UUID, info: mineru_client.ParseErrorInfo) -> None:
        captured.append(info)

    monkeypatch.setattr(self_build_tasks, "_run", _crashing_run)
    monkeypatch.setattr(self_build_tasks, "_mark_aborted", _capture)
    result = self_build_tasks.run_self_build(str(uuid.uuid4()))
    assert result == {"ok": False, "reason": "crashed"}
    assert len(captured) == 1
    assert captured[0].code == "internal_error"
