"""Tests for maintenance tasks.

These tests call the **async helper functions** directly rather than going
through Celery's ``.delay()`` or ``.apply()`` machinery. This avoids the
need for a running broker/worker while still exercising the actual database
logic. The sync task wrappers are thin shells around these helpers.

The test database is a real PostgreSQL instance (see conftest.py), so
partial indexes, jsonb columns and generated columns all behave as they
would in production.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.activation import ActivationCode, License
from app.models.enums import CodeKind, LicenseStatus
from app.models.link import Link
from app.models.log import AccessLog
from app.models.node import Node, NodeVersion
from app.models.space import Space
from app.tasks.maintenance_tasks import (
    _cleanup_expired_codes_async,
    _prune_old_versions_async,
    _purge_access_logs_async,
    _refresh_expired_licenses_async,
    _scan_broken_links_async,
)


@pytest.mark.asyncio
async def test_scan_broken_links_counts_dangling(session: AsyncSession) -> None:
    """Dangling links (dst_id IS NULL) are counted correctly."""
    # Create a space and two nodes.
    space = Space(id=uuid.uuid4(), name="test", slug="test")
    session.add(space)
    await session.flush()

    src = Node(
        id=uuid.uuid4(),
        space_id=space.id,
        path="src.md",
        title="Source",
        kind="md",
        published_status="published",
    )
    dst = Node(
        id=uuid.uuid4(),
        space_id=space.id,
        path="dst.md",
        title="Target",
        kind="md",
        published_status="published",
    )
    session.add_all([src, dst])
    await session.flush()

    # One valid link, one dangling.
    session.add(Link(src_id=src.id, dst_id=dst.id, kind="wikilink"))
    session.add(Link(src_id=src.id, dst_id=None, kind="wikilink", dst_title="missing"))
    await session.commit()

    # Pass the fixture session so the scan sees THIS test's rows rather than
    # opening a worker-engine connection to the real database.
    result = await _scan_broken_links_async(session)
    assert result["dangling_count"] >= 1


@pytest.mark.asyncio
async def test_cleanup_expired_codes_counts_correctly(session: AsyncSession) -> None:
    """Expired unredeemed codes are counted."""
    past = datetime.now(UTC) - timedelta(days=1)
    future = datetime.now(UTC) + timedelta(days=30)

    code_expired = ActivationCode(
        id=uuid.uuid4(),
        code_hash="hash_expired",
        code_prefix="KBEXP",
        batch="test",
        kind=CodeKind.FULL,
        expire_at=past,
    )
    code_valid = ActivationCode(
        id=uuid.uuid4(),
        code_hash="hash_valid",
        code_prefix="KBVAL",
        batch="test",
        kind=CodeKind.FULL,
        expire_at=future,
    )
    session.add_all([code_expired, code_valid])
    await session.commit()

    result = await _cleanup_expired_codes_async(session)
    assert result["marked_count"] >= 1


@pytest.mark.asyncio
async def test_refresh_expired_licenses_updates_status(session: AsyncSession) -> None:
    """Active licenses past their expire_at are updated to expired."""
    from app.models.user import User

    user = User(
        id=uuid.uuid4(),
        email="lic_test@example.com",
        role="user",
        status="active",
    )
    session.add(user)
    await session.flush()

    lic = License(
        id=uuid.uuid4(),
        user_id=user.id,
        start_at=datetime.now(UTC) - timedelta(days=60),
        expire_at=datetime.now(UTC) - timedelta(days=1),
        status=LicenseStatus.ACTIVE,
    )
    session.add(lic)
    await session.commit()

    result = await _refresh_expired_licenses_async(session)
    assert result["refreshed_count"] >= 1


@pytest.mark.asyncio
async def test_prune_old_versions_keeps_newest_ten(session: AsyncSession) -> None:
    """Only the 10 most recent versions per node are retained."""
    space = Space(id=uuid.uuid4(), name="prune_test", slug="prune-test")
    session.add(space)
    await session.flush()

    node = Node(
        id=uuid.uuid4(),
        space_id=space.id,
        path="prune.md",
        title="Prune Test",
        kind="md",
        published_status="published",
    )
    session.add(node)
    await session.flush()

    # Create 15 versions.
    for i in range(15):
        v = NodeVersion(
            id=uuid.uuid4(),
            node_id=node.id,
            body=f"version {i}",
            sha256=f"sha_{i:02d}",
            version_no=i + 1,
            created_at=datetime.now(UTC) + timedelta(seconds=i),
        )
        session.add(v)
    await session.commit()

    result = await _prune_old_versions_async(max_versions=10, session=session)
    assert result["pruned_count"] == 5


@pytest.mark.asyncio
async def test_purge_access_logs_deletes_old_entries(session: AsyncSession) -> None:
    """Access logs older than the retention period are deleted."""
    old_ts = datetime.now(UTC) - timedelta(days=60)
    recent_ts = datetime.now(UTC) - timedelta(hours=1)

    session.add(AccessLog(action="read_node", ts=old_ts))
    session.add(AccessLog(action="read_node", ts=recent_ts))
    await session.commit()

    result = await _purge_access_logs_async(retention_days=30, session=session)
    assert result["deleted_count"] >= 1
