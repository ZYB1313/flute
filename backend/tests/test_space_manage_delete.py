"""V2.0.0 T3 gates: owner-side batch delete of self-built libraries.

What each case pins down:

* **Ownership is the only gate** -- another user's book (or an unowned one)
  answers 404 with the same wording as a missing id, so existence never leaks.
* **All-or-nothing batches** -- a mixed batch is refused BEFORE the first
  delete; the caller's own book in that batch must survive.
* **The wipe really cascades** -- nodes, contents, highlights, learning
  entries and property rows are gone; parse jobs keep their audit trail with
  ``space_id`` NULLed.
* **Audit** -- one ``space_delete`` row per deleted book, actor = the owner.
* **Bounds** -- empty / >20 ids and malformed ids are 400; no auth is 401.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import (
    AuditAction,
    EntryType,
    NodeKind,
    PublishStatus,
    SpaceVisibility,
    UserRole,
    UserStatus,
    VisibleScope,
)
from app.models.highlight import Highlight
from app.models.learning import LearningEntry
from app.models.log import AuditLog
from app.models.node import Node, NodeContent
from app.models.property_index import PropertyValue
from app.models.self_build import ParseJob
from app.models.space import Space
from app.models.user import User

pytestmark = pytest.mark.asyncio


async def _user(session: AsyncSession, email: str) -> User:
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    return user


async def _book(
    session: AsyncSession,
    owner: User | None,
    slug: str,
    *,
    with_rows: bool = False,
    visibility: SpaceVisibility = SpaceVisibility.PRIVATE,
) -> Space:
    """One self-built-style book; optionally seeded with child rows."""
    space = Space(
        name=f"书-{slug}",
        slug=slug,
        visibility=visibility,
        owner_id=owner.id if owner is not None else None,
    )
    session.add(space)
    await session.flush()
    if with_rows:
        node = Node(
            id=uuid.uuid4(),
            space_id=space.id,
            path="a.md",
            title="章",
            kind=NodeKind.MD,
            published_status=PublishStatus.PUBLISHED,
            visible_scope=VisibleScope.ALL,
        )
        session.add(node)
        await session.flush()
        body = "# 导数\n\n一句话。\n"
        session.add(
            NodeContent(
                node_id=node.id,
                body=body,
                body_sha256=hashlib.sha256(body.encode()).hexdigest(),
                word_count=len(body),
            )
        )
        session.add(
            Highlight(
                id=uuid.uuid4(),
                user_id=owner.id if owner is not None else uuid.uuid4(),
                space_id=space.id,
                node_id=node.id,
                chapter_path="a",
                anchor_text="一句话",
                highlighted_text="一句话",
            )
        )
        session.add(
            LearningEntry(
                id=uuid.uuid4(),
                user_id=owner.id if owner is not None else uuid.uuid4(),
                space_id=space.id,
                entry_type=EntryType.QUIZ,
                concept_name="概念",
                payload={},
            )
        )
        session.add(
            PropertyValue(
                node_id=node.id,
                space_id=space.id,
                prop_name="难度",
                value_text="中",
            )
        )
        session.add(
            ParseJob(
                id=uuid.uuid4(),
                user_id=owner.id if owner is not None else uuid.uuid4(),
                space_id=space.id,
                title="上传",
                filename="book.pdf",
                storage_key="uploads/book.pdf",
            )
        )
        await session.flush()
    return space


def _app(session: AsyncSession, user: User | None) -> Any:
    """Content router only; identity injected, or left real when user=None."""
    from fastapi import FastAPI

    from app.api.deps import get_user_context
    from app.api.v1.content import router
    from app.core.errors import register_exception_handlers
    from app.db.session import get_db
    from app.services.auth import AuthContext

    application = FastAPI()
    register_exception_handlers(application)

    async def _db() -> AsyncIterator[AsyncSession]:
        yield session

    application.dependency_overrides[get_db] = _db
    if user is not None:

        async def _current() -> AuthContext:
            return AuthContext(user=user, session=None, audience="kb-site-user")  # type: ignore[arg-type]

        application.dependency_overrides[get_user_context] = _current
    application.include_router(router, prefix="/api/v1")
    return application


def _client(application: Any) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=application), base_url="http://test")


async def _count(session: AsyncSession, model: Any, **where: Any) -> int:
    stmt = select(func.count()).select_from(model)
    for key, value in where.items():
        stmt = stmt.where(getattr(model, key) == value)
    return int(await session.scalar(stmt) or 0)


async def test_owner_batch_delete_cascades_and_audits(session: AsyncSession) -> None:
    """两本自己的书一次删净：子表清空、parse job 留痕、审计逐本落库。"""
    owner = await _user(session, f"t3-owner-{uuid.uuid4().hex[:6]}@example.com")
    a = await _book(session, owner, f"t3-a-{uuid.uuid4().hex[:6]}", with_rows=True)
    b = await _book(session, owner, f"t3-b-{uuid.uuid4().hex[:6]}", with_rows=True)
    await session.commit()
    a_id, b_id = a.id, b.id

    async with _client(_app(session, owner)) as client:
        resp = await client.post(
            "/api/v1/spaces/manage/delete", json={"space_ids": [str(a_id), str(b_id)]}
        )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["count"] == 2
    assert {d["id"] for d in data["deleted"]} == {str(a_id), str(b_id)}

    for sid in (a_id, b_id):
        assert await _count(session, Space, id=sid) == 0
        assert await _count(session, Node, space_id=sid) == 0
        assert await _count(session, Highlight, space_id=sid) == 0
        assert await _count(session, LearningEntry, space_id=sid) == 0
        assert await _count(session, PropertyValue, space_id=sid) == 0
    jobs = (
        await session.execute(select(ParseJob).where(ParseJob.user_id == owner.id))
    ).scalars().all()
    assert len(jobs) == 2
    assert all(j.space_id is None for j in jobs), "解析任务必须保留审计，space_id 置空"

    rows = (
        await session.execute(
            select(AuditLog).where(AuditLog.action == AuditAction.SPACE_DELETE)
        )
    ).scalars().all()
    targets = {r.target_id for r in rows}
    assert {str(a_id), str(b_id)} <= targets
    assert all(r.actor_user_id == owner.id for r in rows if r.target_id in targets)


async def test_foreign_book_404_and_batch_atomic(session: AsyncSession) -> None:
    """他人库 404 不泄露存在性；混入他人库时整批拒绝，自己的书也不删。"""
    owner = await _user(session, f"t3-mine-{uuid.uuid4().hex[:6]}@example.com")
    other = await _user(session, f"t3-other-{uuid.uuid4().hex[:6]}@example.com")
    mine = await _book(session, owner, f"t3-mine-{uuid.uuid4().hex[:6]}")
    theirs = await _book(session, other, f"t3-theirs-{uuid.uuid4().hex[:6]}")
    unowned = await _book(session, None, f"t3-unowned-{uuid.uuid4().hex[:6]}")
    await session.commit()
    mine_id, theirs_id, unowned_id = mine.id, theirs.id, unowned.id

    async with _client(_app(session, owner)) as client:
        solo = await client.post(
            "/api/v1/spaces/manage/delete", json={"space_ids": [str(theirs_id)]}
        )
        assert solo.status_code == 404
        missing = await client.post(
            "/api/v1/spaces/manage/delete", json={"space_ids": [str(uuid.uuid4())]}
        )
        assert missing.status_code == 404
        assert missing.json()["msg"] == solo.json()["msg"], "不存在与无权必须同一文案"
        anon_book = await client.post(
            "/api/v1/spaces/manage/delete", json={"space_ids": [str(unowned_id)]}
        )
        assert anon_book.status_code == 404
        mixed = await client.post(
            "/api/v1/spaces/manage/delete",
            json={"space_ids": [str(mine_id), str(theirs_id)]},
        )
        assert mixed.status_code == 404

    assert await _count(session, Space, id=mine_id) == 1, "混批必须整批拒绝，自己的书保留"
    assert await _count(session, Space, id=theirs_id) == 1
    assert await _count(session, Space, id=unowned_id) == 1


async def test_bounds_and_auth(session: AsyncSession) -> None:
    """空批/超 20/坏 id → 400；未登录 → 401。"""
    owner = await _user(session, f"t3-bounds-{uuid.uuid4().hex[:6]}@example.com")
    await session.commit()
    async with _client(_app(session, owner)) as client:
        empty = await client.post("/api/v1/spaces/manage/delete", json={"space_ids": []})
        assert empty.status_code == 400
        too_many = await client.post(
            "/api/v1/spaces/manage/delete",
            json={"space_ids": [str(uuid.uuid4()) for _ in range(21)]},
        )
        assert too_many.status_code == 400
        bad = await client.post(
            "/api/v1/spaces/manage/delete", json={"space_ids": ["not-a-uuid"]}
        )
        assert bad.status_code == 400
    async with _client(_app(session, None)) as client:
        anon = await client.post(
            "/api/v1/spaces/manage/delete", json={"space_ids": [str(uuid.uuid4())]}
        )
        assert anon.status_code == 401


async def test_spaces_list_marks_ownership(session: AsyncSession) -> None:
    """GET /spaces 的 is_owner 按访问者计算：自己的自建库 True，他人/无主 False。"""
    from app.services.auth import AuthContext, get_user_by_email
    from app.services.content import list_visible_spaces, spaces_to_out
    from app.services.scope import scope_from_context

    email = f"t3-flag-{uuid.uuid4().hex[:6]}@example.com"
    owner = await _user(session, email)
    other = await _user(session, f"t3-flag2-{uuid.uuid4().hex[:6]}@example.com")
    mine = await _book(session, owner, f"t3-flag-mine-{uuid.uuid4().hex[:6]}")
    theirs = await _book(
        session,
        other,
        f"t3-flag-theirs-{uuid.uuid4().hex[:6]}",
        visibility=SpaceVisibility.LICENSED,
    )
    unowned = await _book(
        session,
        None,
        f"t3-flag-anon-{uuid.uuid4().hex[:6]}",
        visibility=SpaceVisibility.LICENSED,
    )
    hidden = await _book(session, other, f"t3-flag-hidden-{uuid.uuid4().hex[:6]}")
    await session.commit()

    # get_user_by_email eager-loads entitlement; a bare ORM user would trigger
    # a sync lazy load inside async scope resolution (MissingGreenlet).
    loaded = await get_user_by_email(session, email)
    assert loaded is not None
    ctx = AuthContext(user=loaded, session=None, audience="kb-site-user")  # type: ignore[arg-type]
    scope = scope_from_context(ctx)
    rows = await list_visible_spaces(session, scope)
    out = {s.slug: s for s in await spaces_to_out(session, scope, rows)}
    assert out[mine.slug].is_owner is True
    assert out[theirs.slug].is_owner is False
    assert out[unowned.slug].is_owner is False
    assert hidden.slug not in out, "他人的私有库根本不应出现在可见列表"
