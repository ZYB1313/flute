"""Tests for view CRUD, share links and the four D4 failure conditions.

Two service layers are tested:

1. **view_service** -- create, list, update, delete views; enable/disable
   sharing; resolve shared views with all four failure modes.
2. **share_service** -- create document share links; resolve with the same
   four failure modes; revoke.

The four D4 failure conditions are:

* Expired -- ``expire_at`` is in the past.
* Revoked -- ``revoked_at`` is set.
* Password required -- hash exists but no password supplied.
* Password wrong -- hash exists and supplied password does not match.

Each condition must return a distinct error code so the frontend can
render the appropriate prompt.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ErrorCode, Forbidden, NotFound
from app.models.enums import NodeKind, PublishStatus
from app.models.node import Node
from app.schemas.filter_dsl import Condition, ConditionGroup
from app.services import share_service, view_service

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_filter_group() -> ConditionGroup:
    """Build a minimal valid filter group for testing.

    Returns:
        ConditionGroup: a simple kind==md filter.
    """
    return ConditionGroup(
        logic="and",
        conditions=[Condition(field="_kind", op="eq", value="md")],
    )


async def _create_test_user(session: AsyncSession) -> uuid.UUID:
    """Create a minimal user row for FK satisfaction.

    Args:
        session: database session.

    Returns:
        uuid.UUID: the created user's id.
    """
    from app.models.enums import UserRole, UserStatus
    from app.models.user import User

    user = User(
        email=f"test-{uuid.uuid4().hex[:8]}@example.com",
        role=UserRole.USER,
        status=UserStatus.ACTIVE,
    )
    session.add(user)
    await session.flush()
    return user.id


async def _create_test_node(session: AsyncSession) -> Node:
    """Create a minimal published node for share-link tests.

    Args:
        session: database session.

    Returns:
        Node: the created node.
    """
    space_id = uuid.uuid4()
    # Create a space first (FK constraint).
    from app.models.enums import SpaceVisibility
    from app.models.space import Space

    space = Space(
        id=space_id,
        name="Test Space",
        slug="test-space",
        visibility=SpaceVisibility.PUBLIC,
    )
    session.add(space)
    await session.flush()

    node = Node(
        space_id=space_id,
        path="test.md",
        title="Test Document",
        kind=NodeKind.MD,
        published_status=PublishStatus.PUBLISHED,
    )
    session.add(node)
    await session.flush()
    return node


# ---------------------------------------------------------------------------
# View CRUD
# ---------------------------------------------------------------------------

class TestViewCRUD:
    """View create/read/update/delete tests."""

    @pytest.mark.asyncio
    async def test_create_and_get_view(self, session: AsyncSession) -> None:
        owner = await _create_test_user(session)
        view = await view_service.create_view(
            session,
            owner_id=owner,
            name="My Filter",
            filters=_make_filter_group(),
        )
        assert view.name == "My Filter"
        assert view.owner_id == owner

        fetched = await view_service.get_view(session, view.id, owner_id=owner)
        assert fetched.id == view.id

    @pytest.mark.asyncio
    async def test_list_user_views(self, session: AsyncSession) -> None:
        owner = await _create_test_user(session)
        await view_service.create_view(
            session, owner_id=owner, name="V1", filters=_make_filter_group()
        )
        await view_service.create_view(
            session, owner_id=owner, name="V2", filters=_make_filter_group()
        )
        views = await view_service.list_user_views(session, owner)
        assert len(views) == 2

    @pytest.mark.asyncio
    async def test_update_view(self, session: AsyncSession) -> None:
        owner = await _create_test_user(session)
        view = await view_service.create_view(
            session, owner_id=owner, name="Old", filters=_make_filter_group()
        )
        updated = await view_service.update_view(
            session, view.id, owner, name="New"
        )
        assert updated.name == "New"

    @pytest.mark.asyncio
    async def test_delete_view(self, session: AsyncSession) -> None:
        owner = await _create_test_user(session)
        view = await view_service.create_view(
            session, owner_id=owner, name="Del", filters=_make_filter_group()
        )
        await view_service.delete_view(session, view.id, owner)
        with pytest.raises(NotFound):
            await view_service.get_view(session, view.id, owner_id=owner)

    @pytest.mark.asyncio
    async def test_get_nonexistent_view_raises(self, session: AsyncSession) -> None:
        with pytest.raises(NotFound):
            await view_service.get_view(session, uuid.uuid4())

    @pytest.mark.asyncio
    async def test_wrong_owner_cannot_get_view(self, session: AsyncSession) -> None:
        owner = await _create_test_user(session)
        other = await _create_test_user(session)
        view = await view_service.create_view(
            session, owner_id=owner, name="Private", filters=_make_filter_group()
        )
        with pytest.raises(NotFound):
            await view_service.get_view(session, view.id, owner_id=other)


# ---------------------------------------------------------------------------
# View sharing
# ---------------------------------------------------------------------------

class TestViewSharing:
    """View share enable/disable and resolution tests."""

    @pytest.mark.asyncio
    async def test_enable_sharing_mints_token(self, session: AsyncSession) -> None:
        owner = await _create_test_user(session)
        view = await view_service.create_view(
            session, owner_id=owner, name="Shared", filters=_make_filter_group()
        )
        shared = await view_service.update_share_settings(
            session, view.id, owner, is_shared=True, expire_days=7
        )
        assert shared.is_shared is True
        assert shared.public_token is not None
        assert shared.expire_at is not None
        assert shared.is_share_live is True

    @pytest.mark.asyncio
    async def test_disable_sharing_clears_token(self, session: AsyncSession) -> None:
        owner = await _create_test_user(session)
        view = await view_service.create_view(
            session, owner_id=owner, name="Unshared", filters=_make_filter_group()
        )
        await view_service.update_share_settings(
            session, view.id, owner, is_shared=True
        )
        unshared = await view_service.update_share_settings(
            session, view.id, owner, is_shared=False
        )
        assert unshared.is_shared is False
        assert unshared.public_token is None

    @pytest.mark.asyncio
    async def test_resolve_shared_view_succeeds(self, session: AsyncSession) -> None:
        owner = await _create_test_user(session)
        view = await view_service.create_view(
            session, owner_id=owner, name="Live", filters=_make_filter_group()
        )
        shared = await view_service.update_share_settings(
            session, view.id, owner, is_shared=True
        )
        assert shared.public_token is not None
        resolved = await view_service.resolve_shared_view(
            session, shared.public_token
        )
        assert resolved.id == view.id

    @pytest.mark.asyncio
    async def test_resolve_expired_view_fails(self, session: AsyncSession) -> None:
        owner = await _create_test_user(session)
        view = await view_service.create_view(
            session, owner_id=owner, name="Expired", filters=_make_filter_group()
        )
        shared = await view_service.update_share_settings(
            session, view.id, owner, is_shared=True, expire_days=1
        )
        # Manually expire the share.
        shared.expire_at = datetime.now(UTC) - timedelta(hours=1)
        await session.flush()

        assert shared.public_token is not None
        with pytest.raises(Forbidden) as exc_info:
            await view_service.resolve_shared_view(session, shared.public_token)
        assert exc_info.value.code == ErrorCode.SHARE_NOT_FOUND

    @pytest.mark.asyncio
    async def test_resolve_revoked_view_fails(self, session: AsyncSession) -> None:
        owner = await _create_test_user(session)
        view = await view_service.create_view(
            session, owner_id=owner, name="Revoked", filters=_make_filter_group()
        )
        shared = await view_service.update_share_settings(
            session, view.id, owner, is_shared=True
        )
        shared.revoked_at = datetime.now(UTC)
        await session.flush()

        assert shared.public_token is not None
        with pytest.raises(Forbidden) as exc_info:
            await view_service.resolve_shared_view(session, shared.public_token)
        assert exc_info.value.code == ErrorCode.SHARE_NOT_FOUND

    @pytest.mark.asyncio
    async def test_resolve_password_required(self, session: AsyncSession) -> None:
        owner = await _create_test_user(session)
        view = await view_service.create_view(
            session, owner_id=owner, name="Protected", filters=_make_filter_group()
        )
        shared = await view_service.update_share_settings(
            session, view.id, owner, is_shared=True, password="secret123"
        )
        assert shared.public_token is not None
        with pytest.raises(Forbidden) as exc_info:
            await view_service.resolve_shared_view(session, shared.public_token)
        assert exc_info.value.code == ErrorCode.SHARE_PASSWORD_REQUIRED

    @pytest.mark.asyncio
    async def test_resolve_wrong_password(self, session: AsyncSession) -> None:
        owner = await _create_test_user(session)
        view = await view_service.create_view(
            session, owner_id=owner, name="WrongPw", filters=_make_filter_group()
        )
        shared = await view_service.update_share_settings(
            session, view.id, owner, is_shared=True, password="correct"
        )
        assert shared.public_token is not None
        with pytest.raises(Forbidden) as exc_info:
            await view_service.resolve_shared_view(
                session, shared.public_token, password="wrong"
            )
        assert exc_info.value.code == ErrorCode.SHARE_PASSWORD_WRONG

    @pytest.mark.asyncio
    async def test_resolve_correct_password(self, session: AsyncSession) -> None:
        owner = await _create_test_user(session)
        view = await view_service.create_view(
            session, owner_id=owner, name="CorrectPw", filters=_make_filter_group()
        )
        shared = await view_service.update_share_settings(
            session, view.id, owner, is_shared=True, password="mypassword"
        )
        assert shared.public_token is not None
        resolved = await view_service.resolve_shared_view(
            session, shared.public_token, password="mypassword"
        )
        assert resolved.id == view.id

    @pytest.mark.asyncio
    async def test_share_expiry_capped_at_7_days(self, session: AsyncSession) -> None:
        owner = await _create_test_user(session)
        view = await view_service.create_view(
            session, owner_id=owner, name="Capped", filters=_make_filter_group()
        )
        shared = await view_service.update_share_settings(
            session, view.id, owner, is_shared=True, expire_days=30
        )
        # Should be capped at 7 days.
        assert shared.expire_at is not None
        now = datetime.now(UTC)
        delta = shared.expire_at - now
        assert delta.days <= 7


# ---------------------------------------------------------------------------
# Document share links
# ---------------------------------------------------------------------------

class TestDocShareLinks:
    """Document share link creation and resolution tests."""

    @pytest.mark.asyncio
    async def test_create_and_resolve_doc_share(self, session: AsyncSession) -> None:
        node = await _create_test_node(session)
        link = await share_service.create_share_link(
            session, node_id=node.id, expire_days=7
        )
        assert link.token is not None
        assert link.is_live is True

        resolved = await share_service.resolve_share_link(session, link.token)
        assert resolved.node_id == node.id

    @pytest.mark.asyncio
    async def test_resolve_expired_doc_share(self, session: AsyncSession) -> None:
        node = await _create_test_node(session)
        link = await share_service.create_share_link(
            session, node_id=node.id, expire_days=1
        )
        link.expire_at = datetime.now(UTC) - timedelta(hours=1)
        await session.flush()

        with pytest.raises(Forbidden) as exc_info:
            await share_service.resolve_share_link(session, link.token)
        assert exc_info.value.code == ErrorCode.SHARE_NOT_FOUND

    @pytest.mark.asyncio
    async def test_resolve_revoked_doc_share(self, session: AsyncSession) -> None:
        node = await _create_test_node(session)
        link = await share_service.create_share_link(
            session, node_id=node.id
        )
        link.revoked_at = datetime.now(UTC)
        await session.flush()

        with pytest.raises(Forbidden) as exc_info:
            await share_service.resolve_share_link(session, link.token)
        assert exc_info.value.code == ErrorCode.SHARE_NOT_FOUND

    @pytest.mark.asyncio
    async def test_resolve_doc_share_password_required(
        self, session: AsyncSession
    ) -> None:
        node = await _create_test_node(session)
        link = await share_service.create_share_link(
            session, node_id=node.id, password="secret"
        )
        with pytest.raises(Forbidden) as exc_info:
            await share_service.resolve_share_link(session, link.token)
        assert exc_info.value.code == ErrorCode.SHARE_PASSWORD_REQUIRED

    @pytest.mark.asyncio
    async def test_resolve_doc_share_wrong_password(
        self, session: AsyncSession
    ) -> None:
        node = await _create_test_node(session)
        link = await share_service.create_share_link(
            session, node_id=node.id, password="correct"
        )
        with pytest.raises(Forbidden) as exc_info:
            await share_service.resolve_share_link(
                session, link.token, password="wrong"
            )
        assert exc_info.value.code == ErrorCode.SHARE_PASSWORD_WRONG

    @pytest.mark.asyncio
    async def test_resolve_doc_share_correct_password(
        self, session: AsyncSession
    ) -> None:
        node = await _create_test_node(session)
        link = await share_service.create_share_link(
            session, node_id=node.id, password="mypass"
        )
        resolved = await share_service.resolve_share_link(
            session, link.token, password="mypass"
        )
        assert resolved.node_id == node.id

    @pytest.mark.asyncio
    async def test_revoke_doc_share(self, session: AsyncSession) -> None:
        node = await _create_test_node(session)
        link = await share_service.create_share_link(
            session, node_id=node.id
        )
        await share_service.revoke_share_link(session, link.token)
        with pytest.raises(Forbidden):
            await share_service.resolve_share_link(session, link.token)

    @pytest.mark.asyncio
    async def test_share_page_data_returns_body(
        self, session: AsyncSession
    ) -> None:
        node = await _create_test_node(session)
        link = await share_service.create_share_link(
            session, node_id=node.id
        )
        data = await share_service.get_share_page_data(session, link.token)
        assert data["kind"] == "document"
        assert data["name"] == "Test Document"
        assert "og_title" in data

    @pytest.mark.asyncio
    async def test_nonexistent_share_token_raises(
        self, session: AsyncSession
    ) -> None:
        with pytest.raises(NotFound):
            await share_service.resolve_share_link(session, "nonexistent-token")


# ---------------------------------------------------------------------------
# Admin helpers
# ---------------------------------------------------------------------------

class TestAdminViewManagement:
    """Admin-level view share management tests."""

    @pytest.mark.asyncio
    async def test_admin_list_shared_views(self, session: AsyncSession) -> None:
        owner = await _create_test_user(session)
        view = await view_service.create_view(
            session, owner_id=owner, name="AdminList", filters=_make_filter_group()
        )
        await view_service.update_share_settings(
            session, view.id, owner, is_shared=True
        )
        views, total = await view_service.admin_list_shared_views(session)
        assert total >= 1
        assert any(v.id == view.id for v in views)

    @pytest.mark.asyncio
    async def test_admin_revoke_view_share(self, session: AsyncSession) -> None:
        owner = await _create_test_user(session)
        view = await view_service.create_view(
            session, owner_id=owner, name="AdminRevoke", filters=_make_filter_group()
        )
        await view_service.update_share_settings(
            session, view.id, owner, is_shared=True
        )
        revoked = await view_service.admin_revoke_view_share(session, view.id)
        assert revoked.revoked_at is not None
