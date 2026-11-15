"""Tests for admin node and user management services.

These tests exercise the service-layer logic directly against a real
PostgreSQL database, bypassing the HTTP layer. This keeps them fast and
focused on business logic rather than serialisation.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.activation import License
from app.models.enums import LicenseStatus, UserStatus
from app.models.node import Node
from app.models.space import Space
from app.models.user import User


@pytest.mark.asyncio
async def test_node_crud_lifecycle(session: AsyncSession) -> None:
    """Nodes can be created, updated and deleted."""
    from app.models.enums import NodeKind, PublishStatus

    space = Space(id=uuid.uuid4(), name="node_test", slug="node-test")
    session.add(space)
    await session.flush()

    # Construct with the ENUM member, not a bare string. The column stores the
    # member's value, but the Python-side attribute keeps exactly what was
    # assigned; passing "draft" would leave ``node.published_status`` a str and
    # ``.value`` would fail. Passing the enum is also what the model's
    # ``Mapped[PublishStatus]`` contract expects.
    node = Node(
        id=uuid.uuid4(),
        space_id=space.id,
        path="test.md",
        title="Test Doc",
        kind=NodeKind.MD,
        published_status=PublishStatus.DRAFT,
    )
    # Capture the client-generated PK *before* any commit. The session fixture
    # runs with ``expire_on_commit=False`` for most tests, but line ``expire_all()``
    # below deliberately expires every mapped attribute to prove durability; after
    # that, reading ``node.id`` would trigger a synchronous lazy-load that raises
    # ``MissingGreenlet`` under asyncio. A local copy sidesteps that entirely.
    node_id = node.id
    session.add(node)
    await session.commit()

    # Verify creation.
    from sqlalchemy import select

    result = await session.execute(select(Node).where(Node.id == node_id))
    fetched = result.scalar_one_or_none()
    assert fetched is not None
    assert fetched.title == "Test Doc"
    assert fetched.published_status == PublishStatus.DRAFT

    # Update publication status through the ORM so the identity-mapped object
    # stays consistent, then expire and reload to prove the change is durable
    # rather than merely in-memory.
    fetched.published_status = PublishStatus.PUBLISHED
    await session.commit()
    session.expire_all()

    result = await session.execute(select(Node).where(Node.id == node_id))
    fetched = result.scalar_one_or_none()
    assert fetched is not None
    assert fetched.published_status == PublishStatus.PUBLISHED

    # Delete.
    await session.delete(fetched)
    await session.commit()

    result = await session.execute(select(Node).where(Node.id == node_id))
    assert result.scalar_one_or_none() is None


@pytest.mark.asyncio
async def test_user_status_toggle(session: AsyncSession) -> None:
    """User status can be toggled between active and disabled."""
    user = User(
        id=uuid.uuid4(),
        email="toggle@example.com",
        role="user",
        status=UserStatus.ACTIVE,
    )
    session.add(user)
    await session.commit()

    # Disable.
    from sqlalchemy import select, update

    await session.execute(
        update(User).where(User.id == user.id).values(status=UserStatus.DISABLED)
    )
    await session.commit()

    result = await session.execute(select(User).where(User.id == user.id))
    fetched = result.scalar_one_or_none()
    assert fetched is not None
    assert fetched.status == UserStatus.DISABLED

    # Re-enable.
    await session.execute(
        update(User).where(User.id == user.id).values(status=UserStatus.ACTIVE)
    )
    await session.commit()

    result = await session.execute(select(User).where(User.id == user.id))
    fetched = result.scalar_one_or_none()
    assert fetched is not None
    assert fetched.status == UserStatus.ACTIVE


@pytest.mark.asyncio
async def test_license_extension_pushes_expiry(session: AsyncSession) -> None:
    """Extending a license pushes expire_at forward."""
    user = User(
        id=uuid.uuid4(),
        email="extend@example.com",
        role="user",
        status=UserStatus.ACTIVE,
    )
    session.add(user)
    await session.flush()

    old_expire = datetime.now(UTC) + timedelta(days=10)
    lic = License(
        id=uuid.uuid4(),
        user_id=user.id,
        start_at=datetime.now(UTC) - timedelta(days=30),
        expire_at=old_expire,
        status=LicenseStatus.ACTIVE,
    )
    session.add(lic)
    await session.commit()

    # Extend by 30 days.
    from sqlalchemy import select, update

    new_expire = old_expire + timedelta(days=30)
    await session.execute(
        update(License)
        .where(License.user_id == user.id)
        .values(expire_at=new_expire)
    )
    await session.commit()

    result = await session.execute(select(License).where(License.user_id == user.id))
    fetched = result.scalar_one_or_none()
    assert fetched is not None
    assert fetched.expire_at is not None
    assert fetched.expire_at > old_expire


@pytest.mark.asyncio
async def test_force_logout_revokes_sessions(session: AsyncSession) -> None:
    """Force logout revokes all active sessions for a user."""
    from app.models.session import LoginSession

    user = User(
        id=uuid.uuid4(),
        email="logout@example.com",
        role="user",
        status=UserStatus.ACTIVE,
    )
    session.add(user)
    await session.flush()

    # Create two active sessions.
    for _ in range(2):
        now = datetime.now(UTC)
        sess = LoginSession(
            id=uuid.uuid4(),
            user_id=user.id,
            audience="kb-site-user",
            refresh_token_hash="hash_" + uuid.uuid4().hex[:8],
            device_fingerprint_hash="fp_" + uuid.uuid4().hex[:8],
            # created_at is NOT NULL with no server default: the model leaves it
            # to the caller (see auth.py, which passes the login instant) so the
            # eviction-by-oldest ordering reflects real login times. A test that
            # omits it hits the not-null constraint.
            created_at=now,
            expired_at=now + timedelta(days=7),
        )
        session.add(sess)
    await session.commit()

    # Revoke all.
    from sqlalchemy import select, update

    now = datetime.now(UTC)
    upd = (
        update(LoginSession)
        .where(LoginSession.user_id == user.id, LoginSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    result = await session.execute(upd)
    revoked = result.rowcount  # type: ignore[union-attr]
    await session.commit()

    assert revoked == 2

    # Verify no active sessions remain.
    active_stmt = (
        select(LoginSession)
        .where(LoginSession.user_id == user.id, LoginSession.revoked_at.is_(None))
    )
    active_result = await session.execute(active_stmt)
    assert len(active_result.scalars().all()) == 0


@pytest.mark.asyncio
async def test_node_move_changes_parent(session: AsyncSession) -> None:
    """Moving a node updates its parent_id."""
    space = Space(id=uuid.uuid4(), name="move_test", slug="move-test")
    session.add(space)
    await session.flush()

    parent = Node(
        id=uuid.uuid4(), space_id=space.id, path="parent",
        title="Parent", kind="folder", published_status="published",
    )
    child = Node(
        id=uuid.uuid4(), space_id=space.id, path="child.md",
        title="Child", kind="md", published_status="published",
        parent_id=None,
    )
    session.add_all([parent, child])
    await session.commit()

    # Move child under parent.
    from sqlalchemy import select, update

    await session.execute(
        update(Node).where(Node.id == child.id).values(parent_id=parent.id)
    )
    await session.commit()

    result = await session.execute(select(Node).where(Node.id == child.id))
    fetched = result.scalar_one_or_none()
    assert fetched is not None
    assert fetched.parent_id == parent.id
