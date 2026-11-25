"""Row-level content scope (F2).

This module is the ONLY place that decides which nodes a given principal may
read. Every content query in the project calls :func:`apply_node_scope`; no
handler ever writes its own ``WHERE`` for visibility.

Why that rule is worth enforcing:

* **ID traversal is impossible by construction.** A user who guesses a node
  UUID still gets 404/403, because the lookup query carries the scope. There
  is no "fetch then check" window to forget the check in.
* **"Hide the menu" is not a control.** The frontend may hide links, but the
  server never trusts that. The spec calls this out explicitly and it is the
  single most common real-world leak in content products.
* **One auditable place.** When the entitlement rules change (new tier, new
  space kind), this file changes -- not forty handlers.

The scope combines four independent gates:

1. **Licence** (A6) -- an expired or revoked licence blocks ALL content, while
   still permitting login. Enforced first, so an expired user cannot even
   enumerate titles.
2. **Space** -- a licence may name a subset of spaces (``License.space_ids``).
   ``None`` means "every licensed space".
3. **Publication state** (E4) -- non-admins see only ``published`` rows.
4. **Visible scope** (E4) -- ``all`` / ``batch`` / ``users`` restrict a
   published node further. ``batch`` matches the user's activation-code batch,
   ``users`` matches an explicit allow-list.

Administrators bypass gates 2-4 (they manage content) but NOT gate 1: an admin
with an expired licence is still an admin, and the admin console is a separate
audience with its own rules. Content scope therefore keys off ``is_admin``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import Select, and_, false, or_, select
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.interfaces import LoaderOption
from sqlalchemy.sql.elements import ColumnElement

from app.models.enums import PublishStatus, SpaceVisibility, UserRole, VisibleScope
from app.models.node import Node
from app.models.space import Space
from app.services.auth import AuthContext, license_status_of

__all__ = [
    "ContentScope",
    "apply_node_scope",
    "node_detail_options",
    "node_list_options",
    "node_visible_to_user",
    "scope_from_context",
    "visible_node_ids_for",
]

#: Licences that may read content (A6). "none" means the account has no
#: licence row at all, which happens for admins seeded without one.
_CONTENT_OK_STATUSES: Final[frozenset[str]] = frozenset({"active", "none"})

#: A boolean SQL clause, typed so ``or_``/``where`` accept it under mypy
#: strict. SQLAlchemy builds these from comparisons; annotating them as
#: ``object`` loses the type and is rejected.
Clause = ColumnElement[bool]


@dataclass(slots=True, frozen=True)
class ContentScope:
    """The resolved read permission for one request.

    Immutable on purpose: it is built once from the principal and then handed
    to every query in the request, so no query can quietly mutate it.

    Attributes:
        is_admin: bypasses publication and visible-scope gates.
        can_read_content: whether gate 1 passed. When False, callers must
            reject with 403 rather than run a query that returns nothing --
            "empty result" and "not entitled" are different user messages (G1).
        license_status: the wire status for the expiry notice (A6).
        license_expire_at: ISO expiry, for the same notice.
        user_id: the principal, needed by the ``users`` visible scope.
        space_ids: ``None`` means all spaces; otherwise a whitelist.
        batch: the activation-code batch, needed by the ``batch`` scope.
        pinned_space_id: a single space every query MUST stay inside, or None for
            "no pin". Deliberately NOT expressed through ``space_ids`` -- see the
            field comment below for why folding it into the whitelist silently
            fails for administrators.
    """

    is_admin: bool = False
    can_read_content: bool = True
    license_status: str = "none"
    license_expire_at: str | None = None
    user_id: uuid.UUID | None = None
    space_ids: tuple[uuid.UUID, ...] | None = None
    batch: str | None = None
    #: H1 / C4: the one space this request is confined to.
    #:
    #: This is a separate field rather than a narrowing of ``space_ids`` because
    #: ``space_ids`` does not constrain administrators. ``_visibility_clauses``
    #: returns an empty list for ``is_admin``, which is correct and intended -- an
    #: admin manages every book, so their console queries must not be filtered by a
    #: licence whitelist they may not even have. But I8 also lets an admin READ as
    #: an ordinary user, and C4 requires RAG retrieval to always carry
    #: ``space_id``. Implementing the narrowing as a whitelist intersection
    #: therefore produced a control that worked for readers and silently did
    #: nothing for admins: an admin asking a question inside book A got retrieval
    #: from book B too -- the exact cross-book contamination H3 exists to prevent,
    #: arriving through a different door. Found by mutation-testing the admin path.
    #:
    #: So the pin is its own term, applied BEFORE the admin bypass, and the bypass
    #: is narrowed to "everything except the pin".
    pinned_space_id: uuid.UUID | None = None

    @property
    def unrestricted(self) -> bool:
        """Whether this scope sees everything in every space.

        Returns:
            bool: True for an administrator with no whitelist and no pin. A pinned
            scope is never unrestricted, whatever the role -- that is the point of
            the pin.
        """
        return self.is_admin and self.space_ids is None and self.pinned_space_id is None


def scope_from_context(ctx: AuthContext) -> ContentScope:
    """Derive the read scope from a resolved principal.

    Args:
        ctx: the authenticated principal, whose ``entitlement`` relationship
            must already be loaded (the auth dependencies eager-load it).

    Returns:
        ContentScope: the gates to apply to content queries.
    """
    user = ctx.user
    status, expire = license_status_of(user)
    is_admin = user.role == UserRole.ADMIN

    licence = user.entitlement
    # Gate 1: licence. Admins are not licence-gated for content management,
    # but a *reader* needs an effectively active licence (A6).
    can_read = is_admin or status in _CONTENT_OK_STATUSES

    space_ids: tuple[uuid.UUID, ...] | None = None
    batch: str | None = None
    if licence is not None:
        raw = licence.space_ids
        if isinstance(raw, list) and raw:
            parsed: list[uuid.UUID] = []
            for item in raw:
                try:
                    parsed.append(uuid.UUID(str(item)))
                except (ValueError, TypeError):
                    # A malformed entry must not widen access: skip it. The
                    # narrower interpretation is always the safe one.
                    continue
            space_ids = tuple(parsed) or None
        code = licence.code
        if code is not None:
            batch = code.batch

    return ContentScope(
        is_admin=is_admin,
        can_read_content=can_read,
        license_status=status,
        license_expire_at=expire,
        user_id=user.id,
        space_ids=space_ids,
        batch=batch,
    )


def node_list_options() -> tuple[LoaderOption, ...]:
    """Loader options for the tree/listing queries.

    Only ``frontmatter`` is eager-loaded. ``content`` is deliberately NOT
    loaded here: bodies are megabytes, and pulling them into a folder listing
    would defeat the whole point of the 1:1 side table (see node.py). Listing
    stays a narrow query.

    Eager-loading is also a correctness requirement, not just a performance
    one: touching an unloaded relationship under asyncio raises
    ``MissingGreenlet`` -- the exact failure batch 5 hit four times.

    Returns:
        tuple: SQLAlchemy loader options for ``select(Node).options(...)``.
    """
    return (selectinload(Node.frontmatter),)


def node_detail_options() -> tuple[LoaderOption, ...]:
    """Loader options for the single-document read.

    Adds ``content`` (the body) to the listing loaders, since a detail view
    renders the markdown and its properties panel.

    Returns:
        tuple: SQLAlchemy loader options for ``select(Node).options(...)``.
    """
    return (selectinload(Node.frontmatter), selectinload(Node.content))


def _visibility_clauses(scope: ContentScope) -> list[Clause]:
    """Build the visibility predicates for a scope.

    Args:
        scope: the resolved scope.

    Returns:
        list[Clause]: SQLAlchemy conditions to AND together. Empty for an
        administrator with no pin, who bypasses gates 2-4.
    """
    clauses: list[Clause] = []

    # The space pin is applied FIRST and unconditionally -- including for admins.
    # It is not one of the gates an admin bypasses, and treating it as one is the
    # bug this ordering prevents: an admin reading inside book A would otherwise
    # retrieve from book B as well (C4 / I8). See ContentScope.pinned_space_id.
    if scope.pinned_space_id is not None:
        clauses.append(Node.space_id == scope.pinned_space_id)

    # I13: soft-deleted documents are invisible to EVERY reader-side query,
    # including an administrator's. Applied before the admin bypass for the same
    # reason as the pin above: "deleted" is not a publication gate an operator
    # opts out of, it is a statement that the content is no longer part of the
    # book. Leaving it after the bypass would mean the console's own search,
    # graph and AI retrieval keep recalling documents the operator just deleted
    # -- and I13 explicitly lists those three as places it must NOT appear.
    #
    # The admin FILE TREE does not go through this function: it queries nodes
    # directly so it can grey out deleted rows and offer "restore" (I13).
    clauses.append(Node.deleted_at.is_(None))

    if scope.is_admin:
        return clauses

    # Gate 0: a ``private`` space is invisible to readers, full stop.
    #
    # This gate was missing. ``Space.visibility`` was only honoured when LISTING
    # books (``content.py`` drops private rows in Python), so the book vanished
    # from the shelf while its documents stayed readable: a reader holding a
    # site-wide code (``space_ids is None``, which skips the whitelist below)
    # could still fetch a private node's full body through /nodes/{id}, and
    # /search would hand them the id in the first place. Hiding the menu is not
    # a control -- exactly the failure this module's docstring warns about.
    #
    # Written as a subquery rather than a join because ``apply_node_scope`` is
    # also applied to id-only subqueries (backlink source sets); adding a join
    # would change their shape and their row counts.
    #
    # v1.3: a self-built library is ``private`` AND owned by the reader who
    # uploaded it. "Invisible to readers, full stop" would hide it from its own
    # owner too, so the gate now admits exactly one reader per private book: the
    # one whose id is ``Space.owner_id``. Every other reader is still excluded by
    # the same subquery, and the whitelist/publish gates below still apply, so
    # this widens nothing for anyone else.
    clauses.append(
        Node.space_id.in_(
            select(Space.id).where(
                (Space.visibility != SpaceVisibility.PRIVATE)
                | (Space.owner_id == scope.user_id)
            )
        )
    )

    clauses.append(Node.published_status == PublishStatus.PUBLISHED)

    # Gate 2: space whitelist.
    #
    # v1.3: widened by "or this is my own private book", mirroring
    # ``list_visible_spaces``. Without it the shelf would show a self-built book
    # whose every document 404s — the whitelist names the operator's books, and a
    # user's own upload is not in it. The owner test is ANDed with ``private`` so
    # it cannot widen access to any shared book.
    own_private = Node.space_id.in_(
        select(Space.id).where(
            (Space.owner_id == scope.user_id)
            & (Space.visibility == SpaceVisibility.PRIVATE)
        )
    )
    if scope.space_ids is not None:
        if not scope.space_ids:
            # An empty whitelist means "nothing of the operator's", not
            # "nothing at all" — the reader may still own a self-built book.
            clauses.append(own_private)
        else:
            clauses.append(Node.space_id.in_(list(scope.space_ids)) | own_private)

    # Gate 4: visible_scope. ``all`` needs no extra condition; ``batch``
    # requires the user's batch to match; ``users`` requires the user id in
    # the allow-list JSON array (finished in Python, see node_visible_to_user).
    uid = scope.user_id
    batch = scope.batch
    scope_cases: list[Clause] = [Node.visible_scope == VisibleScope.ALL]
    if batch:
        scope_cases.append(
            and_(Node.visible_scope == VisibleScope.BATCH, Node.visible_batch == batch)
        )
    else:
        scope_cases.append(and_(Node.visible_scope == VisibleScope.BATCH, false()))
    if uid is not None:
        # The SQL side narrows to rows that HAVE an allow-list; the actual
        # membership test runs in Python because JSON array containment is
        # dialect-specific and these lists are small by design.
        scope_cases.append(
            and_(Node.visible_scope == VisibleScope.USERS, Node.visible_user_ids.is_not(None))
        )
    else:
        scope_cases.append(and_(Node.visible_scope == VisibleScope.USERS, false()))
    clauses.append(or_(*scope_cases))
    return clauses


def apply_node_scope(stmt: Select[Any], scope: ContentScope) -> Select[Any]:
    """Inject the visibility conditions into a Node select.

    The signature accepts any ``Select`` (not just ``select(Node)``) because
    the conditions only reference ``Node`` columns in the ``WHERE``; callers
    legitimately scope id-only subqueries such as the backlink source set.

    Args:
        stmt: a select over ``Node`` (possibly already filtered/joined).
        scope: the resolved scope.

    Returns:
        Select: the same statement with scope conditions ANDed in.

    Raises:
        LicenseExpired: when the licence gate failed. Raising here rather than
        returning an empty statement is deliberate -- an expired user must see
        the expiry notice (A6), not a silently empty library.
    """
    from app.core.errors import LicenseExpired

    if not scope.can_read_content:
        # Use the dedicated subclass so the client gets code 40301
        # (LICENSE_EXPIRED) and can render the expiry notice (A6), rather
        # than a generic 403 it cannot distinguish from a permissions bug.
        raise LicenseExpired()

    for clause in _visibility_clauses(scope):
        stmt = stmt.where(clause)
    return stmt


def node_visible_to_user(node: Node, scope: ContentScope) -> bool:
    """Python-side check for the ``users`` visible scope.

    ``apply_node_scope`` narrows in SQL but cannot express "this UUID is
    inside that JSON array" portably, so the final membership test happens
    here. It is cheap: only rows with an allow-list reach it.

    Args:
        node: a candidate node.
        scope: the resolved scope.

    Returns:
        bool: True when the principal may read this specific node.
    """
    if scope.is_admin:
        return True
    if node.visible_scope != VisibleScope.USERS:
        # ``all`` and ``batch`` were fully decided in SQL.
        return True
    allow = node.visible_user_ids
    if not isinstance(allow, list):
        return False
    uid = scope.user_id
    if uid is None:
        return False
    return str(uid) in {str(x) for x in allow}


def visible_node_ids_for(nodes: list[Node], scope: ContentScope) -> list[uuid.UUID]:
    """Filter an already-scoped list through the JSON allow-list rule.

    Args:
        nodes: nodes returned by a scoped query.
        scope: the resolved scope.

    Returns:
        list[uuid.UUID]: ids of the nodes this principal may actually read.
    """
    return [n.id for n in nodes if node_visible_to_user(n, scope)]
