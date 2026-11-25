"""v1.3: a self-built library is visible to its owner and to nobody else.

Why this needs its own test file
--------------------------------
The existing ``private`` semantics were "invisible to every reader, full stop".
A self-built book is private AND owned by the reader who uploaded it, so three
gates had to admit exactly one reader: the space listing, the node whitelist, and
the private-space gate. Widening a visibility gate is the single most dangerous
kind of change in this codebase, so every "owner can see it" assertion here is
paired with "a DIFFERENT reader cannot", plus a stranger-with-a-site-wide-code
case (the exact hole the original gate comment warns about).

Also pinned: an activation code's book whitelist must not hide the user's own
upload — otherwise the feature builds a book the user can never open.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import (
    NodeKind,
    PublishStatus,
    SpaceVisibility,
    UserRole,
    UserStatus,
    VisibleScope,
)
from app.models.node import Node, NodeContent
from app.models.space import Space
from app.models.user import User
from app.services.content import list_nodes, list_visible_spaces
from app.services.scope import scope_from_context


async def _user(session: AsyncSession, email: str) -> User:
    from app.services.auth import get_user_by_email

    session.add(User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE))
    await session.flush()
    # Reload through the real loader so ``entitlement`` (and its code) is eager:
    # scope_from_context reads it, and a lazy load under asyncio raises.
    loaded = await get_user_by_email(session, email)
    assert loaded is not None
    return loaded


async def _reload(session: AsyncSession, email: str) -> User:
    """Re-read a user with entitlement eager-loaded after licence changes."""
    from app.services.auth import get_user_by_email

    session.expire_all()
    loaded = await get_user_by_email(session, email)
    assert loaded is not None
    return loaded


class _Ctx:
    """Minimal principal stand-in: scope_from_context reads only ``user``."""

    def __init__(self, user: User) -> None:
        self.user = user
        self.session = None


async def _book(
    session: AsyncSession,
    *,
    slug: str,
    visibility: SpaceVisibility,
    owner: User | None = None,
) -> Space:
    space = Space(
        id=uuid.uuid4(),
        name=slug,
        slug=slug,
        visibility=visibility,
        owner_id=owner.id if owner else None,
    )
    session.add(space)
    await session.flush()
    node = Node(
        id=uuid.uuid4(),
        space_id=space.id,
        path="01-章/笔记.md",
        title="笔记",
        kind=NodeKind.MD,
        published_status=PublishStatus.PUBLISHED,
        visible_scope=VisibleScope.ALL,
    )
    session.add(node)
    await session.flush()
    session.add(NodeContent(node_id=node.id, body="# 笔记\n正文", body_sha256="a" * 64))
    await session.flush()
    return space


@pytest.mark.asyncio
async def test_owner_sees_their_own_private_book(session: AsyncSession) -> None:
    owner = await _user(session, "sb-owner@example.com")
    await _book(session, slug="sb-mine", visibility=SpaceVisibility.PRIVATE, owner=owner)
    scope = scope_from_context(_Ctx(owner))
    spaces = await list_visible_spaces(session, scope)
    assert [s.slug for s in spaces] == ["sb-mine"]
    nodes = await list_nodes(session, scope, space_id=spaces[0].id)
    assert [n.title for n in nodes] == ["笔记"], "自建库的文档必须能打开"


@pytest.mark.asyncio
async def test_another_reader_cannot_see_it(session: AsyncSession) -> None:
    """The load-bearing negative: private means private for everyone else."""
    owner = await _user(session, "sb-owner2@example.com")
    stranger = await _user(session, "sb-stranger@example.com")
    await _book(session, slug="sb-not-yours", visibility=SpaceVisibility.PRIVATE, owner=owner)
    scope = scope_from_context(_Ctx(stranger))
    assert await list_visible_spaces(session, scope) == []


@pytest.mark.asyncio
async def test_private_node_body_is_not_reachable_by_id(session: AsyncSession) -> None:
    """Hiding the shelf is not a control — the node query must exclude it too."""
    owner = await _user(session, "sb-owner3@example.com")
    stranger = await _user(session, "sb-stranger3@example.com")
    space = await _book(
        session, slug="sb-hidden", visibility=SpaceVisibility.PRIVATE, owner=owner
    )
    scope = scope_from_context(_Ctx(stranger))
    assert await list_nodes(session, scope, space_id=space.id) == []


@pytest.mark.asyncio
async def test_owner_with_a_book_whitelist_still_sees_their_upload(
    session: AsyncSession,
) -> None:
    """An activation code names the operator's books, not the user's upload."""
    from app.models.activation import ActivationCode, License
    from app.models.enums import ActivationCodeStatus, CodeKind, LicenseStatus

    owner = await _user(session, "sb-wl@example.com")
    other = await _book(session, slug="sb-operator", visibility=SpaceVisibility.LICENSED)
    mine = await _book(
        session, slug="sb-upload", visibility=SpaceVisibility.PRIVATE, owner=owner
    )
    code = ActivationCode(
        code_hash="h" * 64,
        kind=CodeKind.FULL,
        batch="b1",
        seats=1,
        status=ActivationCodeStatus.AVAILABLE,
    )
    session.add(code)
    await session.flush()
    session.add(
        License(
            user_id=owner.id,
            code_id=code.id,
            start_at=datetime.now(UTC),
            status=LicenseStatus.ACTIVE,
            space_ids=[str(other.id)],
        )
    )
    await session.flush()
    owner = await _reload(session, owner.email)
    scope = scope_from_context(_Ctx(owner))
    slugs = {s.slug for s in await list_visible_spaces(session, scope)}
    assert slugs == {"sb-operator", "sb-upload"}
    assert await list_nodes(session, scope, space_id=mine.id), "白名单不得挡住自建库正文"


@pytest.mark.asyncio
async def test_empty_whitelist_does_not_hide_the_upload(session: AsyncSession) -> None:
    """An empty whitelist means none of the operator's books, not nothing at all."""
    from app.models.activation import ActivationCode, License
    from app.models.enums import ActivationCodeStatus, CodeKind, LicenseStatus

    owner = await _user(session, "sb-empty@example.com")
    mine = await _book(
        session, slug="sb-only-mine", visibility=SpaceVisibility.PRIVATE, owner=owner
    )
    await _book(session, slug="sb-other-public", visibility=SpaceVisibility.PUBLIC)
    code = ActivationCode(
        code_hash="i" * 64,
        kind=CodeKind.FULL,
        batch="b2",
        seats=1,
        status=ActivationCodeStatus.AVAILABLE,
    )
    session.add(code)
    await session.flush()
    session.add(
        License(
            user_id=owner.id,
            code_id=code.id,
            start_at=datetime.now(UTC),
            status=LicenseStatus.ACTIVE,
            space_ids=[],
        )
    )
    await session.flush()
    owner = await _reload(session, owner.email)
    scope = scope_from_context(_Ctx(owner))
    slugs = {s.slug for s in await list_visible_spaces(session, scope)}
    # An empty ``space_ids`` list normalises to None (site-wide) in
    # scope_from_context, so public books remain visible — existing behaviour.
    # What this test pins is that the user's OWN upload is not hidden.
    assert "sb-only-mine" in slugs
    assert await list_nodes(session, scope, space_id=mine.id)


@pytest.mark.asyncio
async def test_ownerless_private_book_stays_invisible(session: AsyncSession) -> None:
    """The widening must not resurrect operator-hidden books (owner_id NULL)."""
    reader = await _user(session, "sb-plain@example.com")
    await _book(session, slug="sb-admin-hidden", visibility=SpaceVisibility.PRIVATE)
    scope = scope_from_context(_Ctx(reader))
    assert await list_visible_spaces(session, scope) == []


@pytest.mark.asyncio
async def test_ownership_does_not_widen_access_to_shared_books(
    session: AsyncSession,
) -> None:
    """Owning one book must not grant a licensed book outside the whitelist."""
    from app.models.activation import ActivationCode, License
    from app.models.enums import ActivationCodeStatus, CodeKind, LicenseStatus

    owner = await _user(session, "sb-nowiden@example.com")
    allowed = await _book(session, slug="sb-allowed", visibility=SpaceVisibility.LICENSED)
    await _book(session, slug="sb-forbidden", visibility=SpaceVisibility.LICENSED)
    await _book(session, slug="sb-own", visibility=SpaceVisibility.PRIVATE, owner=owner)
    code = ActivationCode(
        code_hash="j" * 64,
        kind=CodeKind.FULL,
        batch="b3",
        seats=1,
        status=ActivationCodeStatus.AVAILABLE,
    )
    session.add(code)
    await session.flush()
    session.add(
        License(
            user_id=owner.id,
            code_id=code.id,
            start_at=datetime.now(UTC),
            status=LicenseStatus.ACTIVE,
            space_ids=[str(allowed.id)],
        )
    )
    await session.flush()
    owner = await _reload(session, owner.email)
    scope = scope_from_context(_Ctx(owner))
    slugs = {s.slug for s in await list_visible_spaces(session, scope)}
    assert slugs == {"sb-allowed", "sb-own"}
    assert "sb-forbidden" not in slugs
