"""Tests for the version history service (batch 8).

Covers version saving, the 10-version cap, diff computation, and rollback.
Requires a database session for the persistence tests.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound
from app.models.enums import NodeKind, PublishStatus, VisibleScope
from app.models.node import Node, NodeContent
from app.models.space import Space
from app.services.version_service import (
    MAX_VERSIONS,
    compute_diff,
    get_version,
    list_versions,
    rollback_to_version,
    save_version,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

async def _make_node(session: AsyncSession) -> uuid.UUID:
    """Create a test space + node + content and return the node id."""
    space = Space(id=uuid.uuid4(), name="测试", slug="test-ver")
    session.add(space)
    await session.flush()

    node = Node(
        id=uuid.uuid4(),
        space_id=space.id,
        path="test.md",
        title="Test",
        kind=NodeKind.MD,
        published_status=PublishStatus.DRAFT,
        visible_scope=VisibleScope.ALL,
    )
    session.add(node)
    await session.flush()

    content = NodeContent(node_id=node.id, body="initial", body_sha256="abc123")
    session.add(content)
    await session.flush()
    return node.id


# ---------------------------------------------------------------------------
# Pure-function tests
# ---------------------------------------------------------------------------

def test_compute_diff_identical() -> None:
    assert compute_diff("hello", "hello") == ""


def test_compute_diff_changed() -> None:
    diff = compute_diff("line1\nline2\n", "line1\nline3\n")
    assert "-line2" in diff
    assert "+line3" in diff


# ---------------------------------------------------------------------------
# Database tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_save_version_creates_row(session: AsyncSession) -> None:
    node_id = await _make_node(session)
    v = await save_version(session, node_id=node_id, body="v1", sha256="sha1")
    assert v.version_no == 1
    assert v.body == "v1"


@pytest.mark.asyncio
async def test_save_version_increments_number(session: AsyncSession) -> None:
    node_id = await _make_node(session)
    v1 = await save_version(session, node_id=node_id, body="v1", sha256="s1")
    v2 = await save_version(session, node_id=node_id, body="v2", sha256="s2")
    assert v2.version_no == v1.version_no + 1


@pytest.mark.asyncio
async def test_version_cap_at_max(session: AsyncSession) -> None:
    """Only the most recent MAX_VERSIONS should be retained."""
    node_id = await _make_node(session)
    for i in range(MAX_VERSIONS + 5):
        await save_version(session, node_id=node_id, body=f"v{i}", sha256=f"s{i}")

    versions = await list_versions(session, node_id=node_id)
    assert len(versions) <= MAX_VERSIONS


@pytest.mark.asyncio
async def test_list_versions_newest_first(session: AsyncSession) -> None:
    node_id = await _make_node(session)
    await save_version(session, node_id=node_id, body="v1", sha256="s1")
    await save_version(session, node_id=node_id, body="v2", sha256="s2")
    versions = await list_versions(session, node_id=node_id)
    assert versions[0]["version_no"] > versions[-1]["version_no"]


@pytest.mark.asyncio
async def test_get_version_not_found(session: AsyncSession) -> None:
    node_id = await _make_node(session)
    with pytest.raises(NotFound):
        await get_version(session, version_id=uuid.uuid4(), node_id=node_id)


@pytest.mark.asyncio
async def test_rollback_restores_body(session: AsyncSession) -> None:
    node_id = await _make_node(session)

    # Save v1.
    await save_version(session, node_id=node_id, body="original", sha256="orig_sha")

    # Update current content to something else.
    from sqlalchemy import select
    stmt = select(NodeContent).where(NodeContent.node_id == node_id)
    content = (await session.execute(stmt)).scalar_one()
    content.body = "modified"
    content.body_sha256 = "mod_sha"
    await session.flush()

    # Get v1 id.
    versions = await list_versions(session, node_id=node_id)
    v1_id = uuid.UUID(versions[0]["id"])

    # Rollback.
    result = await rollback_to_version(session, node_id=node_id, version_id=v1_id)
    assert result["new_sha"] == "orig_sha"

    # Verify content was restored.
    content2 = (await session.execute(stmt)).scalar_one()
    assert content2.body == "original"
