"""Every admin write operation must leave an audit row.

WHAT THIS FILE GUARDS
---------------------
Seven admin endpoints were doing real state changes with no audit record at all:
enabling/disabling an account, extending a licence, force-logging someone out,
and updating/deleting/moving a node, and revoking a share link. All of them are
operations an operator performs while handling an incident, and all of them were
invisible afterwards.

The regression this pins is a SILENT one. Removing a `write_audit` call breaks no
test, produces no error and changes no response body -- the endpoint keeps
working exactly as before. The only symptom is that a compliance question asked
months later ("who re-enabled this account?") has no answer. So each test below
asserts on the audit table rather than on the HTTP response, which is the part
that would otherwise pass regardless.

WHAT IS ALSO PINNED
-------------------
* **Verb semantics.** Disable and enable get DIFFERENT verbs (`user_disable` vs
  `user_enable`). If both were folded into one verb with a detail flag, the admin
  filter would return both directions for one dropdown value and the question
  above would need row-by-row JSON reading to answer.
* **No secrets in the payload.** The share-revoke row carries a token PREFIX, not
  the token. The audit table is readable by every admin and exportable as CSV, so
  a full bearer credential in it would be a second copy of that credential.
* **Malformed input is a 400, not a 500.** These same endpoints called
  `UserStatus(raw)` / `uuid.UUID(raw)` / `datetime.fromisoformat(raw)` directly,
  so a typo in a query parameter answered "服务器开小差了" and registered as a
  server fault in monitoring.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.main import create_app
from app.models.enums import AuditAction, NodeKind, PublishStatus, UserRole, UserStatus
from app.models.log import AuditLog
from app.models.node import Node
from app.models.space import Space
from app.models.user import User
from app.models.view import View
from app.services.auth import create_session_pair, get_user_by_email

_PREFIX = "/api/v1"

#: The client address every request in this file claims, so assertions can check
#: the audit row recorded the right one.
_IP = "203.0.113.21"


@pytest.fixture
async def client(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncClient]:
    """An ASGI client whose ``get_db`` yields the test transaction's session.

    Also turns on ``trust_proxy``, because ``client_ip`` only honours
    ``X-Forwarded-For`` when that setting is on and otherwise falls back to the
    transport's connection address -- which under ASGITransport is not a real IP.
    Without this the audit rows would record that placeholder and every IP
    assertion below would be asserting on an artefact of the test harness rather
    than on the header path production actually uses.

    Yields:
        AsyncClient: bound to a fresh app instance, seeing exactly the rows the
        test created.
    """
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "trust_proxy", True)

    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db] = _override_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as test_client:
        yield test_client

    app.dependency_overrides.clear()


async def _admin_headers(session: AsyncSession) -> tuple[dict[str, str], User]:
    """Create an admin and mint a real admin-audience bearer header.

    The returned headers carry both the token and ``X-Forwarded-For``, so every
    request in this file arrives with a known client address (see the ``client``
    fixture for why the header is what gets recorded).

    Args:
        session: the test session.

    Returns:
        tuple[dict[str, str], User]: the request headers and the admin row.
    """
    session.add(
        User(
            email="auditor-admin@example.com",
            role=UserRole.ADMIN,
            status=UserStatus.ACTIVE,
        )
    )
    await session.flush()
    admin = await get_user_by_email(session, "auditor-admin@example.com")
    assert admin is not None
    pair = await create_session_pair(
        session,
        user=admin,
        audience="kb-site-admin",
        request_ip=_IP,
    )
    return (
        {"Authorization": f"Bearer {pair.access_token}", "X-Forwarded-For": _IP},
        admin,
    )


async def _target_user(session: AsyncSession, *, email: str = "reader@example.com") -> User:
    """Create a plain reader account to act on.

    Args:
        session: the test session.
        email: unique address.

    Returns:
        User: the flushed row.
    """
    session.add(User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE))
    await session.flush()
    user = await get_user_by_email(session, email)
    assert user is not None
    return user


async def _space(session: AsyncSession) -> Space:
    """Create a library for nodes to live in.

    Args:
        session: the test session.

    Returns:
        Space: the flushed row.
    """
    space = Space(name="Audit Test Library", slug="audit-test")
    session.add(space)
    await session.flush()
    return space


async def _node(session: AsyncSession, space: Space, *, title: str = "Doc") -> Node:
    """Create a document node.

    Args:
        session: the test session.
        space: parent library.
        title: node title.

    Returns:
        Node: the flushed row.
    """
    node = Node(
        space_id=space.id,
        path=f"/{title.lower()}.md",
        title=title,
        kind=NodeKind.MD,
        published_status=PublishStatus.DRAFT,
    )
    session.add(node)
    await session.flush()
    return node


async def _audit_rows(
    session: AsyncSession, action: AuditAction
) -> list[AuditLog]:
    """Read back every audit row for one verb.

    Args:
        session: the test session.
        action: the verb to filter on.

    Returns:
        list[AuditLog]: matching rows, oldest first.
    """
    stmt = select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id.asc())
    return list((await session.execute(stmt)).scalars().all())


# ---------------------------------------------------------------------------
# user account operations
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_disabling_a_user_is_audited(
    session: AsyncSession, client: AsyncClient
) -> None:
    """Disabling an account must be attributable to an operator.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    headers, admin = await _admin_headers(session)
    target = await _target_user(session)

    response = await client.patch(
        f"{_PREFIX}/admin/users/{target.id}/status",
        params={"status": "disabled"},
        headers=headers,
    )
    assert response.status_code == 200, response.text

    rows = await _audit_rows(session, AuditAction.USER_DISABLE)
    assert rows, "disabling a user left no audit row"
    row = rows[-1]
    assert row.actor_user_id == admin.id
    assert str(row.target_id) == str(target.id)
    assert row.ip == _IP

    detail: dict[str, Any] = row.detail_json or {}
    assert detail.get("old_status") == "active"
    assert detail.get("new_status") == "disabled"


@pytest.mark.asyncio
async def test_enabling_a_user_uses_its_own_verb(
    session: AsyncSession, client: AsyncClient
) -> None:
    """Re-enabling must NOT be recorded as a disable.

    This is the assertion that would catch the cheap implementation -- reusing
    `user_disable` with a detail flag. The admin filter is a dropdown over verbs,
    so "who turned this account back on" is only answerable if enable has its own
    verb.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    headers, admin = await _admin_headers(session)
    target = await _target_user(session, email="was-disabled@example.com")
    target.status = UserStatus.DISABLED
    await session.flush()

    response = await client.patch(
        f"{_PREFIX}/admin/users/{target.id}/status",
        params={"status": "active"},
        headers=headers,
    )
    assert response.status_code == 200, response.text

    enabled = await _audit_rows(session, AuditAction.USER_ENABLE)
    assert enabled, "re-enabling a user left no audit row"
    assert enabled[-1].actor_user_id == admin.id

    detail: dict[str, Any] = enabled[-1].detail_json or {}
    assert detail.get("old_status") == "disabled"
    assert detail.get("new_status") == "active"

    # And it must not ALSO have been filed under the disable verb, which is what
    # a shared-verb implementation would do.
    disabled = await _audit_rows(session, AuditAction.USER_DISABLE)
    assert not disabled, "enabling an account was recorded as a disable"


@pytest.mark.asyncio
async def test_an_invalid_status_is_a_400_not_a_500(
    session: AsyncSession, client: AsyncClient
) -> None:
    """A typo in the status parameter must be reported as a bad request.

    `UserStatus("bogus")` raises ValueError; without catching it the last-resort
    handler answers 500 "服务器开小差了", which reads as a server fault in
    monitoring and tells the operator nothing actionable.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    headers, _ = await _admin_headers(session)
    target = await _target_user(session, email="typo@example.com")

    response = await client.patch(
        f"{_PREFIX}/admin/users/{target.id}/status",
        params={"status": "bogus"},
        headers=headers,
    )
    assert response.status_code == 400, response.text
    body = response.json()
    assert body["code"] != 0
    # The message should name the valid options rather than just saying "wrong".
    assert "active" in body["msg"], body


@pytest.mark.asyncio
async def test_extending_a_license_is_audited_with_both_dates(
    session: AsyncSession, client: AsyncClient
) -> None:
    """Licence extension grants paid access for free, so it must be traceable.

    Both the old and new expiry are recorded: the pair is what distinguishes
    "restarted from now because it had lapsed" from "added on top of a live
    licence" without reconstructing a timeline.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    from app.models.activation import License
    from app.models.enums import LicenseStatus

    headers, admin = await _admin_headers(session)
    target = await _target_user(session, email="licensed@example.com")

    old_expire = datetime.now(UTC) + timedelta(days=10)
    session.add(
        License(
            user_id=target.id,
            start_at=datetime.now(UTC),
            expire_at=old_expire,
            status=LicenseStatus.ACTIVE,
        )
    )
    await session.flush()

    response = await client.post(
        f"{_PREFIX}/admin/users/{target.id}/extend-license",
        params={"days": 45},
        headers=headers,
    )
    assert response.status_code == 200, response.text

    rows = await _audit_rows(session, AuditAction.LICENSE_EXTEND)
    assert rows, "extending a licence left no audit row"
    row = rows[-1]
    assert row.actor_user_id == admin.id
    assert str(row.target_id) == str(target.id)

    detail: dict[str, Any] = row.detail_json or {}
    assert detail.get("days") == 45
    assert detail.get("old_expire_at") == old_expire.isoformat()
    assert detail.get("new_expire_at"), "the new expiry was not recorded"
    # 10 days out plus 45 more, so the new date must be past the old one.
    assert detail["new_expire_at"] > detail["old_expire_at"]


@pytest.mark.asyncio
async def test_force_logout_is_audited_as_a_kick_not_a_logout(
    session: AsyncSession, client: AsyncClient
) -> None:
    """An operator ending someone else's session is not that person logging out.

    Recorded under SESSION_KICKED so the audit trail can answer "did an operator
    force anyone out" without wading through every voluntary logout.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    headers, admin = await _admin_headers(session)
    target = await _target_user(session, email="kicked@example.com")

    response = await client.post(
        f"{_PREFIX}/admin/users/{target.id}/force-logout",
        headers=headers,
    )
    assert response.status_code == 200, response.text

    rows = await _audit_rows(session, AuditAction.SESSION_KICKED)
    # The admin's own login also creates rows under LOGIN, not SESSION_KICKED, so
    # filter to the one targeting the reader.
    matching = [r for r in rows if str(r.target_id) == str(target.id)]
    assert matching, "force-logout left no audit row against the target user"
    row = matching[-1]
    assert row.actor_user_id == admin.id
    assert row.ip == _IP

    detail: dict[str, Any] = row.detail_json or {}
    assert detail.get("reason") == "admin_force_logout"
    assert "sessions_revoked" in detail


@pytest.mark.asyncio
async def test_a_malformed_user_id_is_a_4xx(session: AsyncSession, client: AsyncClient) -> None:
    """A non-UUID path parameter must not answer 500.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    headers, _ = await _admin_headers(session)

    response = await client.post(
        f"{_PREFIX}/admin/users/not-a-uuid/force-logout",
        headers=headers,
    )
    # FastAPI validates a UUID-typed path param as 422; a str-typed one reaches
    # the handler and our parse turns it into 400. Either is correct -- what must
    # not happen is a 500.
    assert response.status_code in (400, 422), response.text


# ---------------------------------------------------------------------------
# node operations
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_publishing_a_node_is_audited_with_the_transition(
    session: AsyncSession, client: AsyncClient
) -> None:
    """Publishing exposes content to readers, so the transition must be recorded.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    headers, admin = await _admin_headers(session)
    space = await _space(session)
    node = await _node(session, space, title="Publish Me")

    response = await client.patch(
        f"{_PREFIX}/admin/nodes/{node.id}",
        params={"published_status": "published"},
        headers=headers,
    )
    assert response.status_code == 200, response.text

    rows = await _audit_rows(session, AuditAction.NODE_PUBLISH)
    assert rows, "publishing a node left no audit row"
    row = rows[-1]
    assert row.actor_user_id == admin.id
    assert str(row.target_id) == str(node.id)
    assert row.ip == _IP

    detail: dict[str, Any] = row.detail_json or {}
    assert detail.get("title") == "Publish Me"
    changed = detail.get("changed") or {}
    assert changed.get("published_status") == {"old": "draft", "new": "published"}


@pytest.mark.asyncio
async def test_a_visibility_only_edit_uses_the_update_verb(
    session: AsyncSession, client: AsyncClient
) -> None:
    """Widening visibility is audited, but not filed under the publish verb.

    An operator asking "what got published today" needs that filter to mean
    publication; a visibility edit that never changed published_status belongs in
    the same audit trail under a different verb.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    headers, _ = await _admin_headers(session)
    space = await _space(session)
    node = await _node(session, space, title="Scope Me")

    response = await client.patch(
        f"{_PREFIX}/admin/nodes/{node.id}",
        params={"visible_scope": "batch", "visible_batch": "2026-q1"},
        headers=headers,
    )
    assert response.status_code == 200, response.text

    updates = await _audit_rows(session, AuditAction.NODE_UPDATE)
    matching = [r for r in updates if str(r.target_id) == str(node.id)]
    assert matching, "a visibility edit left no audit row"

    detail: dict[str, Any] = matching[-1].detail_json or {}
    changed = detail.get("changed") or {}
    assert changed.get("visible_scope") == {"old": "all", "new": "batch"}
    assert changed.get("visible_batch") == {"old": None, "new": "2026-q1"}

    # And it must not have been double-filed as a publication.
    publishes = await _audit_rows(session, AuditAction.NODE_PUBLISH)
    assert not [r for r in publishes if str(r.target_id) == str(node.id)], (
        "a visibility-only edit was recorded as a publish"
    )


@pytest.mark.asyncio
async def test_deleting_a_node_records_what_was_deleted(
    session: AsyncSession, client: AsyncClient
) -> None:
    """The audit row must describe WHAT was deleted, not just its id.

    Since I13 the delete is soft, so the node row survives -- but the requirement
    is unchanged and arguably stronger: the operator may later restore it, and the
    log has to say which document was taken out and by whom. The detail payload
    still carries title, path, kind, publication state and space.

    The verb is now NODE_SOFT_DELETE rather than NODE_DELETE. They are deliberately
    distinct (I19): "can this document still be restored?" must be answerable from
    the log alone, and one verb covering both soft and hard deletion cannot.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    headers, admin = await _admin_headers(session)
    space = await _space(session)
    node = await _node(session, space, title="Delete Me")
    node_id = node.id

    response = await client.delete(
        f"{_PREFIX}/admin/nodes/{node_id}",
        headers=headers,
    )
    assert response.status_code == 200, response.text

    rows = await _audit_rows(session, AuditAction.NODE_SOFT_DELETE)
    assert rows, "deleting a node left no audit row"
    row = rows[-1]
    assert row.actor_user_id == admin.id
    assert str(row.target_id) == str(node_id)

    detail: dict[str, Any] = row.detail_json or {}
    assert detail.get("title") == "Delete Me"
    assert detail.get("path") == "/delete me.md"
    assert detail.get("kind") == "md"
    assert detail.get("published_status") == "draft"
    assert str(detail.get("space_id")) == str(space.id)


@pytest.mark.asyncio
async def test_moving_a_node_records_both_parents(
    session: AsyncSession, client: AsyncClient
) -> None:
    """A move is an update to one column, recorded with the before/after parent.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    headers, _ = await _admin_headers(session)
    space = await _space(session)
    folder = await _node(session, space, title="Folder")
    node = await _node(session, space, title="Movable")

    response = await client.post(
        f"{_PREFIX}/admin/nodes/{node.id}/move",
        params={"parent_id": str(folder.id)},
        headers=headers,
    )
    assert response.status_code == 200, response.text

    updates = await _audit_rows(session, AuditAction.NODE_UPDATE)
    matching = [r for r in updates if str(r.target_id) == str(node.id)]
    assert matching, "moving a node left no audit row"

    detail: dict[str, Any] = matching[-1].detail_json or {}
    assert detail.get("change") == "move"
    assert detail.get("old_parent_id") is None
    assert detail.get("new_parent_id") == str(folder.id)


@pytest.mark.asyncio
async def test_a_malformed_node_id_is_a_400(
    session: AsyncSession, client: AsyncClient
) -> None:
    """A non-UUID node id must be a client error, not a server fault.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    headers, _ = await _admin_headers(session)

    response = await client.delete(f"{_PREFIX}/admin/nodes/not-a-uuid", headers=headers)
    assert response.status_code == 400, response.text
    assert "UUID" in response.json()["msg"]


@pytest.mark.asyncio
async def test_invalid_enum_and_timestamp_are_400s(
    session: AsyncSession, client: AsyncClient
) -> None:
    """Bad enum values and bad timestamps must be reported as bad requests.

    Both used to raise ValueError straight out of the handler.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    headers, _ = await _admin_headers(session)
    space = await _space(session)
    node = await _node(session, space, title="Bad Input")

    bad_enum = await client.patch(
        f"{_PREFIX}/admin/nodes/{node.id}",
        params={"published_status": "sideways"},
        headers=headers,
    )
    assert bad_enum.status_code == 400, bad_enum.text
    assert "published_status" in bad_enum.json()["msg"]

    bad_ts = await client.patch(
        f"{_PREFIX}/admin/nodes/{node.id}",
        params={"publish_at": "not-a-date"},
        headers=headers,
    )
    assert bad_ts.status_code == 400, bad_ts.text
    assert "publish_at" in bad_ts.json()["msg"]

    bad_parent = await client.post(
        f"{_PREFIX}/admin/nodes/{node.id}/move",
        params={"parent_id": "also-not-a-uuid"},
        headers=headers,
    )
    assert bad_parent.status_code == 400, bad_parent.text


# ---------------------------------------------------------------------------
# share revocation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_revoking_a_share_is_audited_under_its_own_verb(
    session: AsyncSession, client: AsyncClient
) -> None:
    """Killing a share link must be findable without reading creation rows.

    "Which share links did an operator revoke" is a security question -- usually
    asked because a link leaked. Filing it under the same verb as creating a
    share would require reading every detail payload to answer.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    headers, admin = await _admin_headers(session)
    owner = await _target_user(session, email="sharer@example.com")
    view = View(
        name="Leaked View",
        owner_id=owner.id,
        is_shared=True,
        public_token="tok_abcdef123456789",
        visit_count=7,
    )
    session.add(view)
    await session.flush()

    response: Response = await client.post(
        f"{_PREFIX}/admin/views/{view.id}/revoke",
        headers=headers,
    )
    assert response.status_code == 200, response.text

    rows = await _audit_rows(session, AuditAction.VIEW_SHARE_REVOKED)
    assert rows, "revoking a share left no audit row"
    row = rows[-1]
    assert row.actor_user_id == admin.id
    assert str(row.target_id) == str(view.id)
    assert row.ip == _IP

    detail: dict[str, Any] = row.detail_json or {}
    assert detail.get("name") == "Leaked View"
    assert detail.get("visit_count") == 7
    assert str(detail.get("owner_id")) == str(owner.id)

    # And NOT filed as a share creation.
    created = await _audit_rows(session, AuditAction.VIEW_SHARE)
    assert not created, "a revocation was recorded as a share creation"


@pytest.mark.asyncio
async def test_the_revocation_audit_never_carries_the_full_token(
    session: AsyncSession, client: AsyncClient
) -> None:
    """The public token is a bearer credential; the audit table is exportable.

    A full token in an audit row is a second copy of a credential, sitting in a
    table every admin can read and download as CSV. A prefix identifies which
    link was killed without being usable.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    headers, _ = await _admin_headers(session)
    token = "tok_SECRETVALUE987654321"
    view = View(name="Token View", is_shared=True, public_token=token, visit_count=0)
    session.add(view)
    await session.flush()

    response = await client.post(f"{_PREFIX}/admin/views/{view.id}/revoke", headers=headers)
    assert response.status_code == 200, response.text

    rows = await _audit_rows(session, AuditAction.VIEW_SHARE_REVOKED)
    assert rows
    blob = str(rows[-1].detail_json or {})

    assert token not in blob, "the full public token was written to the audit log"
    assert rows[-1].detail_json is not None
    prefix = (rows[-1].detail_json or {}).get("public_token_prefix")
    assert prefix == token[:8], f"expected an 8-char prefix, got {prefix!r}"
    assert len(str(prefix)) < len(token)


# ---------------------------------------------------------------------------
# the endpoints still work -- auditing must not change behaviour
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_audited_endpoints_still_return_their_normal_payloads(
    session: AsyncSession, client: AsyncClient
) -> None:
    """Adding audit rows must not change what a caller receives.

    A separate assertion from the ones above on purpose: those check the audit
    table, this checks the response bodies. Auditing that silently altered a
    return shape would break the console while every audit assertion passed.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    headers, _ = await _admin_headers(session)
    space = await _space(session)
    node = await _node(session, space, title="Payload Check")
    reader = await _target_user(session, email="payload-reader@example.com")

    status_resp = await client.patch(
        f"{_PREFIX}/admin/users/{reader.id}/status",
        params={"status": "disabled"},
        headers=headers,
    )
    assert status_resp.status_code == 200
    assert status_resp.json()["data"] == {"id": str(reader.id), "status": "disabled"}

    node_resp = await client.patch(
        f"{_PREFIX}/admin/nodes/{node.id}",
        params={"published_status": "published"},
        headers=headers,
    )
    assert node_resp.status_code == 200
    data = node_resp.json()["data"]
    assert data["title"] == "Payload Check"
    assert data["published_status"] == "published"

    # Move under a REAL parent. The invented-id case is a separate test below:
    # it deliberately provokes a foreign-key violation, which aborts the shared
    # transaction and would make every statement after it fail.
    parent = await _node(session, space, title="Payload Parent")
    move_resp = await client.post(
        f"{_PREFIX}/admin/nodes/{node.id}/move",
        params={"parent_id": str(parent.id)},
        headers=headers,
    )
    assert move_resp.status_code == 200, move_resp.text
    assert move_resp.json()["data"]["id"] == str(node.id)
    assert move_resp.json()["data"]["parent_id"] == str(parent.id)

    view = View(name="Payload View", is_shared=True, public_token="tok_payload0001")
    session.add(view)
    await session.flush()
    revoke_resp = await client.post(f"{_PREFIX}/admin/views/{view.id}/revoke", headers=headers)
    assert revoke_resp.status_code == 200
    assert revoke_resp.json()["code"] == 0


@pytest.mark.asyncio
async def test_moving_under_a_nonexistent_parent_is_a_409(
    session: AsyncSession, client: AsyncClient
) -> None:
    """A move to a parent that does not exist must answer 409, not 500.

    The endpoint does not pre-check the parent, so the foreign key rejects the
    write and the IntegrityError handler turns that into a 409. Worth pinning
    because "move this note under an id I mistyped" is a plausible operator
    mistake, and a 500 there would read as an application fault in monitoring.

    ISOLATED IN ITS OWN TEST ON PURPOSE. The rejection is a real database error,
    and PostgreSQL marks the surrounding transaction aborted -- every statement
    after it fails with InFailedSQLTransactionError. These tests share one
    rolled-back transaction, so running this inside another test would break
    whatever followed it. As the only statement set in its own test, the aborted
    transaction is discarded with the fixture.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    headers, _ = await _admin_headers(session)
    space = await _space(session)
    node = await _node(session, space, title="Orphan Move")

    response = await client.post(
        f"{_PREFIX}/admin/nodes/{node.id}/move",
        params={"parent_id": str(uuid.uuid4())},
        headers=headers,
    )
    assert response.status_code == 409, response.text
    assert response.json()["code"] == 40900
