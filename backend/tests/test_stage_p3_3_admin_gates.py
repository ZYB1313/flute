"""P3-3（I7–I19）后台五条验收门禁。

每条都对应一句「看起来做了其实没做」很容易蒙混过去的要求：

1. **抓包与 DOM 内不存在 Key 与 base_url**：不只查明文字段，还要查**响应体全文**
   与掩码形状——把 Key 换个字段名塞进去一样是泄漏。
2. **改 Key 免重启生效**：改完之后**不重建应用、不重置任何单例**，直接问网关
   拿到的 Key 是不是新的。
3. **同 sha256 二次上传秒回「已导入，无变更」**：断言不重跑管道（节点数、
   版本数不变），而不只是断言响应文案。
4. **删除文档触发该书图谱与标签计数重算，另一本书不受影响**：正对照 + 反对照
   都要有，否则「两本都查不到」这种空跑也会绿。
5. **后台任何页面都读不到用户私有学习数据**：造另一个账号的画线与学习记录，
   逐个后台端点扫，断言响应体里不出现那些内容。

运行：见文件末尾注释。需要本机 pg（kbsite-d-pg）。
"""

from __future__ import annotations

import hashlib
import io
import json
import uuid
import zipfile
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from tests._migrated_db import (
    build_migrated_url,
    create_database,
    drop_database,
    migrate_blocking,
)

pytestmark = pytest.mark.asyncio

_PREFIX = "kbsite_p33_"

#: Wiped between tests. Ordered children-first so FK constraints never block.
_WIPED = (
    "audit_logs",
    "highlights",
    "learning_entries",
    "channel_usage",
    "model_channels",
    "activation_codes",
    "upload_batches",
    "node_tags",
    "links",
    "node_versions",
    "node_contents",
    "frontmatters",
    "nodes",
    "login_sessions",
    "licenses",
    "tags",
    "site_config",
    "spaces",
    "users",
)


@pytest.fixture(scope="module")
def migrated_url() -> Any:
    """Scratch database built by ``alembic upgrade head``.

    Must be the MIGRATED database, not ``create_all``: full-text search depends
    on ``kb_bigram_tokenize`` and the generated ``search_vector`` column, both of
    which only exist in migration 0002. With ``create_all`` every search test
    fails with UndefinedFunctionError -- a fixture problem masquerading as a
    product bug.
    """
    import asyncio

    admin, name, url = build_migrated_url(_PREFIX)
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def engine(migrated_url: str) -> Any:
    """Engine bound to the migrated scratch database."""
    eng = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest.fixture
async def session(engine: AsyncEngine, monkeypatch: Any) -> Any:
    """Session that wipes its rows afterwards (these tests commit deliberately).

    Also points the process-wide session factory at this scratch database and
    resets the gateway singleton. The gateway builds its OWN sessions from
    ``get_session_factory()`` (it must: admission happens outside any request),
    so without this it would query the default database, find no ``model_channels``
    table and turn ``/admin/ai/status`` into a 500 -- a fixture artefact, not a
    product defect.
    """
    import app.db.session as db_session
    from app.api.v1.ai import reset_gateway
    from app.db.base import Base

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(db_session, "get_session_factory", lambda: factory)
    reset_gateway()

    async with factory() as test_session:
        yield test_session
    reset_gateway()
    async with factory() as cleanup:
        for table in _WIPED:
            await cleanup.execute(delete(Base.metadata.tables[table]))
        await cleanup.commit()


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


async def _user(session: AsyncSession, email: str, *, admin: bool = False) -> Any:
    """建账号；admin=True 时给管理员角色。"""
    from app.models.enums import UserRole, UserStatus
    from app.models.user import User
    from app.services.auth import get_user_by_email

    session.add(
        User(
            email=email,
            role=UserRole.ADMIN if admin else UserRole.USER,
            status=UserStatus.ACTIVE,
        )
    )
    await session.flush()
    # 重取以 eager-load entitlement，否则 scope_from_context 会同步懒加载。
    return await get_user_by_email(session, email)


async def _book(session: AsyncSession, slug: str, name: str) -> Any:
    """建一本书。"""
    from app.models.enums import SpaceVisibility
    from app.models.space import Space

    space = Space(name=name, slug=slug, visibility=SpaceVisibility.LICENSED)
    session.add(space)
    await session.flush()
    return space


async def _doc(
    session: AsyncSession, space: Any, path: str, body: str, *, tags: list[str] | None = None
) -> Any:
    """建一篇已发布文档，走真实解析管道（标签与 wikilink 都要真建）。"""
    from app.models.enums import NodeKind, PublishStatus, VisibleScope
    from app.models.node import Node, NodeContent
    from app.models.tag import NodeTag, Tag
    from app.services.parse_pipeline import persist_parse_result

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
    await persist_parse_result(session, node=node, raw_text=body)
    for tag_name in tags or []:
        if await session.get(Tag, tag_name) is None:
            session.add(Tag(name=tag_name, slug=tag_name.replace("/", "--")))
        session.add(NodeTag(node_id=node.id, tag_name=tag_name, source="inline"))
    await session.flush()
    return node


def _zip_bytes(files: dict[str, str]) -> bytes:
    """造一个内存 zip。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return buffer.getvalue()


@pytest.fixture
async def admin_client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """带真实中间件与异常处理器的后台客户端（管理员已登录）。"""
    from app.core.deps import get_db
    from app.main import create_app

    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db] = _override_db
    admin = await _user(session, "console-admin@example.com", admin=True)
    await session.commit()

    from app.services.auth import create_session_pair

    pair = await create_session_pair(
        session, user=admin, audience="kb-site-admin", request_ip="127.0.0.1"
    )
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"Authorization": f"Bearer {pair.access_token}"},
    ) as client:
        client.admin_user = admin  # type: ignore[attr-defined]
        yield client
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# 门禁一：抓包与 DOM 内不存在 Key 与 base_url
# ---------------------------------------------------------------------------

#: 一个形状真实、便于全文搜索的假 Key。绝不使用任何真实凭据。
_FAKE_KEY = "sk-test-0123456789abcdef0123456789abcdef"
_FAKE_BASE_URL = "https://upstream-secret.example.internal/v1"


def _fernet_key() -> bytes:
    """取应用 SECRET_KEY 派生出的 Fernet key（与生产同一条路径）。"""
    from app.core.config import get_settings
    from app.core.security import derive_fernet_key

    return derive_fernet_key(get_settings().secret_key)


async def _make_channel(session: AsyncSession, *, name: str = "测试通道") -> Any:
    """建一条启用中的通道，Key 加密入库。"""
    from app.core.security import encrypt_secret
    from app.models.ai_channel import ModelChannel

    channel = ModelChannel(
        name=name,
        provider="zhipu",
        model="glm-4-flash",
        base_url=_FAKE_BASE_URL,
        key_encrypted=encrypt_secret(_FAKE_KEY, _fernet_key()),
        upstream_max_concurrency=1,
        upstream_max_rpm=60,
        upstream_max_tpm=10000,
        weight=1,
        enabled=True,
    )
    session.add(channel)
    await session.flush()
    return channel


async def test_channel_list_never_leaks_key_or_base_url(
    admin_client: AsyncClient, session: AsyncSession
) -> None:
    """通道列表的响应体全文里不得出现 Key 或 base_url，掩码形状要对。"""
    channel = await _make_channel(session)
    await session.commit()

    response = await admin_client.get("/api/v1/admin/channels")
    assert response.status_code == 200, response.text

    body = response.text
    assert _FAKE_KEY not in body, "响应体泄漏了明文 Key"
    assert _FAKE_BASE_URL not in body, "响应体泄漏了 base_url"
    assert "upstream-secret" not in body, "响应体泄漏了上游主机名"
    # 密文也不许出现：它虽不是明文，但泄漏密文等于把离线爆破的材料交出去。
    assert channel.key_encrypted not in body, "响应体泄漏了 Key 密文"

    rows = response.json()["data"]["items"]
    row = next(r for r in rows if r["id"] == str(channel.id))
    assert row["key_mask"].startswith("sk-") and "****" in row["key_mask"]
    assert _FAKE_KEY not in row["key_mask"]
    # base_url 连字段都不该有——不是置空，是根本不存在。
    assert "base_url" not in row


async def test_channel_detail_and_status_never_leak_either(
    admin_client: AsyncClient, session: AsyncSession
) -> None:
    """通道列表不得泄漏 Key / base_url。

    原先并扫的 ``/admin/ai/status`` 已随零调用接口移除（v1.4）；其纯函数
    ``describe_status`` 的「不泄漏」断言仍由 test_ai_gateway_api / test_stage_p1_3_gates
    直接对函数验证，覆盖面不缩水。
    """
    await _make_channel(session, name="详情通道")
    await session.commit()

    for path in ("/api/v1/admin/channels",):
        response = await admin_client.get(path)
        assert response.status_code == 200, f"{path}: {response.text}"
        assert _FAKE_KEY not in response.text, f"{path} 泄漏 Key"
        assert _FAKE_BASE_URL not in response.text, f"{path} 泄漏 base_url"


async def test_config_endpoint_masks_base_url(
    admin_client: AsyncClient, session: AsyncSession
) -> None:
    """站点配置里的 ai_base_url 曾是明文 text 控件，必须改成掩码 secret。

    这是调查阶段发现的**现存泄漏点**：``AdminConfigView.vue`` 把 ai_base_url
    列成 text，后端也就明文回显。门禁一要求 DOM 内不存在 base_url，
    所以它必须与 Key 同等对待。
    """
    from app.models.site_config import SECRET_KEYS, SiteConfig

    assert "ai_base_url" in SECRET_KEYS, "ai_base_url 必须被当作敏感项掩码"
    session.add(
        SiteConfig(key="ai_base_url", value_json=SiteConfig.wrap(_FAKE_BASE_URL), is_secret=True)
    )
    session.add(
        SiteConfig(key="ai_api_key", value_json=SiteConfig.wrap(_FAKE_KEY), is_secret=True)
    )
    await session.commit()

    response = await admin_client.get("/api/v1/admin/config")
    assert response.status_code == 200, response.text
    assert _FAKE_BASE_URL not in response.text, "配置接口明文回显了 base_url"
    assert _FAKE_KEY not in response.text, "配置接口明文回显了 Key"


# ---------------------------------------------------------------------------
# 门禁二：改 Key 免重启生效
# ---------------------------------------------------------------------------


async def test_rotating_key_takes_effect_without_restart(
    admin_client: AsyncClient, session: AsyncSession
) -> None:
    """改 Key 后**不重建应用、不重置单例**，网关立刻拿到新 Key。"""
    from contextlib import asynccontextmanager

    from app.services.ai_gateway.wiring import build_channel_loader

    # 装载器只持有会话工厂，不持有通道数据 —— 这正是「免重启」的结构基础。
    @asynccontextmanager
    async def _factory() -> AsyncIterator[AsyncSession]:
        yield session

    loader = build_channel_loader(_factory)

    channel = await _make_channel(session, name="轮换通道")
    await session.commit()

    before = await loader()
    assert any(s.api_key == _FAKE_KEY for s in before), "基线：网关应能读到原 Key"

    new_key = "sk-test-rotated-fedcba9876543210fedcba9876543210"
    response = await admin_client.put(
        f"/api/v1/admin/channels/{channel.id}/key", json={"api_key": new_key}
    )
    assert response.status_code == 200, response.text
    await session.commit()

    # 关键：这里没有 create_app()、没有清缓存、没有重启任何东西，
    # 连 loader 都是改 Key 之前造好的那一个。
    after = await loader()
    assert any(s.api_key == new_key for s in after), "改 Key 后网关仍拿到旧 Key"
    assert not any(s.api_key == _FAKE_KEY for s in after), "旧 Key 仍在生效"

    # 响应体不得回显新 Key。
    assert new_key not in response.text


async def test_key_rotation_is_audited_without_content(
    admin_client: AsyncClient, session: AsyncSession
) -> None:
    """改 Key 要记审计，但**只记操作不记内容**（I19）。"""
    from app.models.enums import AuditAction
    from app.models.log import AuditLog

    channel = await _make_channel(session, name="审计通道")
    await session.commit()
    new_key = "sk-test-audit-aaaaaaaaaaaaaaaaaaaaaaaaaaaa"

    response = await admin_client.put(
        f"/api/v1/admin/channels/{channel.id}/key", json={"api_key": new_key}
    )
    assert response.status_code == 200, response.text
    await session.commit()

    rows = (
        await session.scalars(
            select(AuditLog).where(AuditLog.action == AuditAction.CHANNEL_KEY_ROTATE)
        )
    ).all()
    assert rows, "改 Key 没有写审计"
    dumped = json.dumps([r.detail_json for r in rows], ensure_ascii=False)
    assert new_key not in dumped, "审计记了 Key 内容，违反 I19"


# ---------------------------------------------------------------------------
# 门禁三：同 sha256 二次上传秒回「已导入，无变更」
# ---------------------------------------------------------------------------


async def test_same_archive_twice_returns_no_change_without_rerun(
    admin_client: AsyncClient, session: AsyncSession
) -> None:
    """同一个 zip 二次上传：文案正确，且**没有重跑管道**。"""
    from app.models.node import Node, NodeVersion

    space = await _book(session, "idempotent", "幂等书")
    await session.commit()
    payload = _zip_bytes({"章/甲.md": "# 甲\n\n甲的正文。\n", "章/乙.md": "# 乙\n\n乙的正文。\n"})

    first = await admin_client.post(
        "/api/v1/admin/imports",
        params={"space_id": str(space.id), "sync": "true"},
        files={"file": ("book.zip", payload, "application/zip")},
    )
    assert first.status_code == 200, first.text
    nodes_after_first = await session.scalar(
        select(func.count()).select_from(Node).where(Node.space_id == space.id)
    )

    second = await admin_client.post(
        "/api/v1/admin/imports",
        params={"space_id": str(space.id), "sync": "true"},
        files={"file": ("book.zip", payload, "application/zip")},
    )
    assert second.status_code == 200, second.text
    data = second.json()["data"]
    assert data.get("unchanged") is True, f"未返回「已导入，无变更」：{data}"
    assert "已导入" in data.get("message", "")

    nodes_after_second = await session.scalar(
        select(func.count()).select_from(Node).where(Node.space_id == space.id)
    )
    assert nodes_after_second == nodes_after_first, "二次上传改变了节点数，说明重跑了管道"
    versions = await session.scalar(select(func.count()).select_from(NodeVersion))
    assert versions == 0, "二次上传写了版本，说明重跑了管道"


async def test_different_archive_is_imported_normally(
    admin_client: AsyncClient, session: AsyncSession
) -> None:
    """正对照：内容不同的包必须正常导入，不能被幂等误判成「无变更」。"""
    space = await _book(session, "changed", "变更书")
    await session.commit()

    first = await admin_client.post(
        "/api/v1/admin/imports",
        params={"space_id": str(space.id), "sync": "true"},
        files={"file": ("a.zip", _zip_bytes({"甲.md": "# 甲\n\n原文。\n"}), "application/zip")},
    )
    assert first.status_code == 200, first.text

    second = await admin_client.post(
        "/api/v1/admin/imports",
        params={"space_id": str(space.id), "sync": "true"},
        files={
            "file": ("b.zip", _zip_bytes({"甲.md": "# 甲\n\n改过的正文。\n"}), "application/zip")
        },
    )
    assert second.status_code == 200, second.text
    assert second.json()["data"].get("unchanged") is not True


# ---------------------------------------------------------------------------
# 门禁四：删除文档触发该书法线与标签计数重算，另一本书不受影响
# ---------------------------------------------------------------------------


async def test_soft_delete_recomputes_graph_and_tags_in_that_book_only(
    admin_client: AsyncClient, session: AsyncSession
) -> None:
    """删 A 书一篇文档：A 的图谱与标签计数变化，B 完全不变。"""
    from app.services.isolation import narrow_scope_to_space, scoped_graph, scoped_tags
    from app.services.scope import ContentScope

    book_a = await _book(session, "graph-a", "书 A")
    book_b = await _book(session, "graph-b", "书 B")
    doc_a = await _doc(
        session, book_a, "章/甲.md", "# 甲\n\n甲的正文。参见 [[乙]]。\n", tags=["数学"]
    )
    await _doc(session, book_a, "章/乙.md", "# 乙\n\n乙的正文。\n", tags=["数学"])
    doc_b = await _doc(
        session, book_b, "章/丙.md", "# 丙\n\n丙的正文。参见 [[丁]]。\n", tags=["物理"]
    )
    await _doc(session, book_b, "章/丁.md", "# 丁\n\n丁的正文。\n", tags=["物理"])
    await session.commit()

    scope = ContentScope(is_admin=True, license_status="active")

    async def snapshot(space: Any) -> tuple[int, dict[str, int]]:
        pinned = narrow_scope_to_space(scope, space.id)
        graph = await scoped_graph(session, pinned, space_id=space.id)
        tags = await scoped_tags(session, pinned, space_id=space.id)
        return len(graph.nodes), {t.name: t.node_count for t in tags}

    a_before = await snapshot(book_a)
    b_before = await snapshot(book_b)
    assert a_before[1].get("数学") == 2, "基线：A 书数学标签应有 2 篇"
    assert b_before[1].get("物理") == 2, "基线：B 书物理标签应有 2 篇"

    response = await admin_client.delete(f"/api/v1/admin/nodes/{doc_a.id}")
    assert response.status_code == 200, response.text
    await session.commit()

    a_after = await snapshot(book_a)
    b_after = await snapshot(book_b)

    assert a_after[0] < a_before[0], "A 书图谱节点数没有减少"
    assert a_after[1].get("数学") == 1, f"A 书标签计数没有重算：{a_after[1]}"
    assert b_after == b_before, f"B 书受到了影响：{b_before} → {b_after}"
    b_graph = await scoped_graph(
        session, narrow_scope_to_space(scope, book_b.id), space_id=book_b.id
    )
    assert str(doc_b.id) in {n.id for n in b_graph.nodes}


async def test_soft_deleted_doc_is_hidden_from_search_and_ai_body(
    admin_client: AsyncClient, session: AsyncSession
) -> None:
    """软删文档不得出现在检索结果里（I13 的否定清单之一）。"""
    from app.services.isolation import narrow_scope_to_space, scoped_search
    from app.services.scope import ContentScope

    book = await _book(session, "hidden", "隐藏书")
    doc = await _doc(session, book, "章/秘密.md", "# 秘密\n\n独一无二的检索词 zqxwce。\n")
    await _doc(session, book, "章/正常.md", "# 正常\n\n正常内容。\n")
    await session.commit()

    scope = narrow_scope_to_space(ContentScope(is_admin=True, license_status="active"), book.id)
    before = await scoped_search(session, scope, "zqxwce", space_id=book.id)
    assert {i.id for i in before.items} >= {str(doc.id)}, "基线：删除前应能检索到"

    response = await admin_client.delete(f"/api/v1/admin/nodes/{doc.id}")
    assert response.status_code == 200, response.text
    await session.commit()

    after = await scoped_search(session, scope, "zqxwce", space_id=book.id)
    assert str(doc.id) not in {i.id for i in after.items}, "软删文档仍出现在检索结果里"


async def test_restore_brings_the_doc_back(
    admin_client: AsyncClient, session: AsyncSession
) -> None:
    """恢复后检索与图谱重新出现（I13 的正对照）。"""
    from app.services.isolation import narrow_scope_to_space, scoped_search
    from app.services.scope import ContentScope

    book = await _book(session, "restore", "恢复书")
    doc = await _doc(
        session, book, "章/回归.md", "# 回归\n\n独一无二的检索词 plmqaz。\n", tags=["回归"]
    )
    await session.commit()

    scope = narrow_scope_to_space(ContentScope(is_admin=True, license_status="active"), book.id)
    await admin_client.delete(f"/api/v1/admin/nodes/{doc.id}")
    await session.commit()
    assert str(doc.id) not in {
        i.id for i in (await scoped_search(session, scope, "plmqaz", space_id=book.id)).items
    }

    response = await admin_client.post(f"/api/v1/admin/nodes/{doc.id}/restore")
    assert response.status_code == 200, response.text
    await session.commit()

    assert str(doc.id) in {
        i.id for i in (await scoped_search(session, scope, "plmqaz", space_id=book.id)).items
    }, "恢复后检索仍查不到"


async def test_soft_delete_preserves_highlights(
    admin_client: AsyncClient, session: AsyncSession
) -> None:
    """软删不得销毁读者画线——这正是软删存在的理由。"""
    from app.models.highlight import Highlight
    from app.services.highlight_service import create_highlight

    book = await _book(session, "keep-hl", "保画线书")
    doc = await _doc(session, book, "章/有批注.md", "# 有批注\n\n值得记下来的一句话。\n")
    reader = await _user(session, "reader-hl@example.com")
    row = await create_highlight(
        session,
        user_id=reader.id,
        space_id=book.id,
        node_id=doc.id,
        anchor_text="值得记下来的一句话。",
        highlighted_text="值得记下来的一句话。",
        annotation="我的批注",
    )
    await session.commit()

    response = await admin_client.delete(f"/api/v1/admin/nodes/{doc.id}")
    assert response.status_code == 200, response.text
    await session.commit()

    alive = await session.get(Highlight, row.id)
    assert alive is not None, "软删把读者画线一起删了"
    assert alive.annotation == "我的批注"


# ---------------------------------------------------------------------------
# 门禁五：后台任何页面都读不到用户私有学习数据
# ---------------------------------------------------------------------------


async def test_no_admin_endpoint_leaks_private_learning_data(
    admin_client: AsyncClient, session: AsyncSession
) -> None:
    """逐个**通用**后台端点扫，响应体里不得出现另一账号的画线/批注/学习记录内容。

    1.2.1 任务B 站主改约 I20：新增**专用**端点 /admin/ai-content*（用户发给 AI
    的原话）与 /admin/self-build/jobs/{id}/files/*（上传原件下载），它们**有意**
    暴露这些内容、每次访问写审计，不在本扫描样本里。本测试守的是其余通用端点
    （users/nodes/audit/spaces/config 等）仍不泄漏——改约只开了那两扇专用门，
    没有把通用列表的墙拆掉。
    """
    from app.models.enums import EntryType
    from app.models.learning import LearningEntry
    from app.services.highlight_service import create_highlight

    book = await _book(session, "private", "私有书")
    doc = await _doc(session, book, "章/私.md", "# 私\n\n私密正文。\n")
    reader = await _user(session, "private-reader@example.com")

    secret_text = "绝密画线内容ZXQW"
    secret_note = "绝密批注内容PLMQ"
    secret_concept = "绝密薄弱概念OKMN"
    await create_highlight(
        session,
        user_id=reader.id,
        space_id=book.id,
        node_id=doc.id,
        anchor_text=secret_text,
        highlighted_text=secret_text,
        annotation=secret_note,
    )
    session.add(
        LearningEntry(
            user_id=reader.id,
            space_id=book.id,
            chapter="第一章",
            entry_type=EntryType.WEAKNESS,
            concept_name=secret_concept,
            severity="错误",
            payload={"evidence": secret_note},
        )
    )
    await session.commit()

    # 样本只列**现存**端点。dashboard / health/report / ai/status 三个前端零调用
    # 接口已移除（v1.4），用 self-build 的 credits / economics 与 system/status
    # 顶上，保持「≥10 个端点都不得泄漏用户私有学习数据」的覆盖面不缩水。
    endpoints = [
        "/api/v1/admin/spaces",
        "/api/v1/admin/users",
        "/api/v1/admin/nodes",
        "/api/v1/admin/imports",
        "/api/v1/admin/config",
        "/api/v1/admin/audit",
        "/api/v1/admin/channels",
        "/api/v1/admin/channels/usage",
        "/api/v1/admin/activation-codes/batches",
        "/api/v1/admin/system/status",
        "/api/v1/admin/self-build/credits",
        "/api/v1/admin/self-build/economics",
        f"/api/v1/admin/spaces/{book.id}",
        f"/api/v1/admin/spaces/{book.id}/tags",
        f"/api/v1/admin/spaces/{book.id}/tree",
    ]
    leaks: list[str] = []
    checked = 0
    for path in endpoints:
        response = await admin_client.get(path)
        # 404/405 说明该端点不存在或不接受 GET，跳过但计数，避免空跑假绿。
        if response.status_code in (404, 405):
            continue
        checked += 1
        assert response.status_code == 200, f"{path}: {response.status_code} {response.text[:200]}"
        for secret in (secret_text, secret_note, secret_concept):
            if secret in response.text:
                leaks.append(f"{path} 泄漏了 {secret}")

    assert checked >= 10, f"只扫到 {checked} 个端点，覆盖面不足，可能是空跑"
    assert not leaks, "后台泄漏了用户私有学习数据：\n" + "\n".join(leaks)


async def test_admin_endpoints_reject_a_plain_user_token(session: AsyncSession) -> None:
    """I7 强制测试：普通用户 token 请求后台任意端点 → 403。"""
    from app.core.deps import get_db
    from app.main import create_app
    from app.services.auth import create_session_pair

    reader = await _user(session, "plain-reader@example.com")
    await session.commit()
    pair = await create_session_pair(
        session, user=reader, audience="kb-site-user", request_ip="127.0.0.1"
    )
    await session.commit()

    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db] = _override_db
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"Authorization": f"Bearer {pair.access_token}"},
    ) as client:
        for path in (
            "/api/v1/admin/self-build/credits",
            "/api/v1/admin/channels",
            "/api/v1/admin/system/status",
            "/api/v1/admin/spaces",
        ):
            response = await client.get(path)
            assert response.status_code == 403, f"{path} 返回 {response.status_code}，应为 403"
    app.dependency_overrides.clear()
