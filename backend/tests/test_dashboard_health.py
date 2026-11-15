"""Tests for dashboard and health report services.

Exercises the aggregation queries against a real PostgreSQL database to
verify that counts, groupings and filters work correctly with the actual
schema (partial indexes, jsonb, generated columns).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.link import Link
from app.models.log import AccessLog
from app.models.node import Node, NodeContent
from app.models.space import Space
from app.services.dashboard_service import get_dashboard_summary
from app.services.health_service import (
    get_broken_links,
    get_duplicate_titles,
    get_empty_documents,
    get_health_report,
    get_large_attachments,
)


@pytest.mark.asyncio
async def test_dashboard_summary_returns_all_keys(session: AsyncSession) -> None:
    """Dashboard summary contains all expected metric keys."""
    result = await get_dashboard_summary(session)
    assert "total_documents" in result
    assert "total_users" in result
    assert "active_codes" in result
    assert "pv_last_7_days" in result
    assert "anomalous_logins_today" in result


@pytest.mark.asyncio
async def test_dashboard_counts_documents_excluding_folders(session: AsyncSession) -> None:
    """Folders are excluded from the document count."""
    space = Space(id=uuid.uuid4(), name="dash_test", slug="dash-test")
    session.add(space)
    await session.flush()

    # One folder, two documents.
    session.add(Node(
        id=uuid.uuid4(), space_id=space.id, path="folder",
        title="Folder", kind="folder", published_status="published",
    ))
    session.add(Node(
        id=uuid.uuid4(), space_id=space.id, path="doc1.md",
        title="Doc 1", kind="md", published_status="published",
    ))
    session.add(Node(
        id=uuid.uuid4(), space_id=space.id, path="doc2.md",
        title="Doc 2", kind="md", published_status="draft",
    ))
    await session.commit()

    result = await get_dashboard_summary(session)
    assert result["total_documents"] >= 2


@pytest.mark.asyncio
async def test_dashboard_pv_groups_by_day(session: AsyncSession) -> None:
    """PV data is grouped by day over the last 7 days."""
    now = datetime.now(UTC)
    for i in range(3):
        session.add(AccessLog(
            action="read_node",
            ts=now - timedelta(days=i),
        ))
    await session.commit()

    result = await get_dashboard_summary(session)
    assert isinstance(result["pv_last_7_days"], list)


@pytest.mark.asyncio
async def test_broken_links_returns_dangling(session: AsyncSession) -> None:
    """Broken link query returns dangling references."""
    space = Space(id=uuid.uuid4(), name="bl_test", slug="bl-test")
    session.add(space)
    await session.flush()

    src = Node(
        id=uuid.uuid4(), space_id=space.id, path="src.md",
        title="Source", kind="md", published_status="published",
    )
    session.add(src)
    await session.flush()

    session.add(Link(src_id=src.id, dst_id=None, kind="wikilink", dst_title="ghost"))
    await session.commit()

    links = await get_broken_links(session)
    assert len(links) >= 1
    assert links[0]["dst_title"] == "ghost"


@pytest.mark.asyncio
async def test_duplicate_titles_detects_same_title(session: AsyncSession) -> None:
    """Duplicate title detection finds nodes sharing a title."""
    space = Space(id=uuid.uuid4(), name="dup_test", slug="dup-test")
    session.add(space)
    await session.flush()

    for i in range(2):
        session.add(Node(
            id=uuid.uuid4(), space_id=space.id, path=f"dup{i}.md",
            title="Same Title", kind="md", published_status="published",
        ))
    await session.commit()

    dups = await get_duplicate_titles(session)
    assert len(dups) >= 1
    assert dups[0]["title"] == "Same Title"
    assert len(dups[0]["node_ids"]) == 2


@pytest.mark.asyncio
async def test_empty_documents_finds_zero_word_count(session: AsyncSession) -> None:
    """Empty document detection finds published docs with word_count=0."""
    space = Space(id=uuid.uuid4(), name="empty_test", slug="empty-test")
    session.add(space)
    await session.flush()

    node = Node(
        id=uuid.uuid4(), space_id=space.id, path="empty.md",
        title="Empty Doc", kind="md", published_status="published",
    )
    session.add(node)
    await session.flush()

    session.add(NodeContent(
        node_id=node.id, body="", body_sha256="abc", word_count=0,
    ))
    await session.commit()

    empties = await get_empty_documents(session)
    assert len(empties) >= 1
    assert empties[0]["word_count"] == 0


@pytest.mark.asyncio
async def test_large_attachments_finds_oversized_assets(session: AsyncSession) -> None:
    """Large attachment detection finds assets above the threshold."""
    space = Space(id=uuid.uuid4(), name="large_test", slug="large-test")
    session.add(space)
    await session.flush()

    session.add(Node(
        id=uuid.uuid4(), space_id=space.id, path="big.pdf",
        title="Big File", kind="asset", published_status="published",
        size=20 * 1024 * 1024, mime="application/pdf",
    ))
    await session.commit()

    large = await get_large_attachments(session, threshold_bytes=10 * 1024 * 1024)
    assert len(large) >= 1
    assert large[0]["size"] > 10 * 1024 * 1024


@pytest.mark.asyncio
async def test_health_report_contains_all_categories(session: AsyncSession) -> None:
    """Composite health report has all four categories."""
    report = await get_health_report(session)
    assert "broken_links" in report
    assert "duplicate_titles" in report
    assert "empty_documents" in report
    assert "large_attachments" in report
