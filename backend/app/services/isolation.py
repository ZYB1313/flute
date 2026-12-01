"""Space and user isolation controls (H1 / H2 / H3 / C3).

Everything that keeps one reader's data out of another reader's view, and one
book's data out of another book's view, lives here. Three distinct controls,
which the master prompt names separately and which fail differently:

* :class:`UserScopedRepository` (H2 / C3) -- the query base class. It attaches
  ``WHERE user_id = <principal>`` to every read and every write it performs, so a
  handler physically cannot forget the filter. Reading a row the principal does
  not own raises 403 rather than returning an empty list: H2 is explicit that
  "empty result" must not be allowed to masquerade as "not entitled".
* :func:`narrow_scope_to_space` plus the ``scoped_*`` helpers (H1 / C4) -- the
  space filter. They reuse the existing content services and only narrow their
  :class:`ContentScope` to one space, so a search or graph call cannot reach into
  a second book.
* the H3 refusal itself lives in ``parse_pipeline._replace_links``; this module
  records the outcome on ``NodeContent.cross_space_links``.

Why reuse the existing services rather than write space-filtered copies:
``services.content`` already resolves licence, publication state and the
``users`` allow-list through ``apply_node_scope``. A second search path would have
to reimplement all four gates and would drift from the first -- the classic way a
permission check gets lost. Narrowing the scope object keeps one implementation of
visibility and adds the space term on top of it.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.content import GraphOut, SearchOut, TagOut
from app.services.content import build_graph, list_tags, search_nodes
from app.services.scope import ContentScope

__all__ = [
    "UserScopedRepository",
    "narrow_scope_to_space",
    "scoped_graph",
    "scoped_search",
    "scoped_tags",
]


def narrow_scope_to_space(scope: ContentScope, space_id: uuid.UUID) -> ContentScope:
    """Return ``scope`` confined to a single space.

    Two independent mechanisms, both needed:

    * **``pinned_space_id``** -- an equality term applied before the admin bypass
      in ``_visibility_clauses``. This is what makes the narrowing bind EVERY
      principal.
    * **the licence whitelist** -- narrowed only when it exists and excludes the
      requested space, in which case it becomes empty and ``apply_node_scope``
      turns that into ``false()``: nothing visible.

    The pin alone would not be enough. ``space_ids`` does not constrain
    administrators (``_visibility_clauses`` returns early for ``is_admin``, which
    is correct -- an admin manages every book), so expressing the narrowing ONLY
    through the whitelist produced a control that worked for readers and did
    nothing at all for an admin. An admin reading inside book A, which I8
    explicitly allows, got retrieval from book B too, making C4's "RAG retrieval
    always carries space_id" false for exactly the role most likely to trip it.
    Found by mutation-testing the admin path; pinned in
    ``test_space_narrowing_also_constrains_an_administrator``.

    Conversely the whitelist step alone is what keeps narrowing from WIDENING: a
    reader whose licence excludes ``space_id`` must still be refused, and the pin
    by itself would happily confine them to a book they are not licensed for.

    Args:
        scope: the resolved principal scope.
        space_id: the book to confine the request to.

    Returns:
        ContentScope: a frozen copy whose queries cannot leave ``space_id``, and
        which return nothing at all when the licence never covered it.
    """
    # A whitelist that excludes the requested space collapses to empty == nothing.
    # A whitelist that includes it, or no whitelist at all, is left as-is: the pin
    # already confines the query, and intersecting further would add nothing.
    narrowed_ids = scope.space_ids
    if scope.space_ids is not None and space_id not in scope.space_ids:
        narrowed_ids = ()
    return replace(scope, pinned_space_id=space_id, space_ids=narrowed_ids)


async def scoped_search(
    session: AsyncSession,
    scope: ContentScope,
    query: str,
    *,
    space_id: uuid.UUID,
    page: int = 1,
    size: int = 20,
    match_any: bool = False,
    tsquery_expr: str | None = None,
) -> SearchOut:
    """Full-text search confined to one space (H1 / C4 / H5 case 1).

    Args:
        session: database session.
        scope: the principal's resolved scope.
        query: raw query string.
        space_id: the only book results may come from.
        page: 1-based page.
        size: page size.
        match_any: OR the bigrams (RAG only). Space confinement is unaffected --
            loosening the *text* match must never loosen the *scope*.
        tsquery_expr: 透传给 search_nodes 的词内 OR 表达式（v1.6 二次检索）。

    Returns:
        SearchOut: hits, all of which belong to ``space_id``.

    Raises:
        LicenseExpired: when the licence gate failed (propagated from the reused
            service, A6).
    """
    return await search_nodes(
        session,
        narrow_scope_to_space(scope, space_id),
        query,
        page=page,
        size=size,
        match_any=match_any,
        tsquery_expr=tsquery_expr,
    )


async def scoped_graph(
    session: AsyncSession,
    scope: ContentScope,
    *,
    space_id: uuid.UUID,
    limit: int = 300,
) -> GraphOut:
    """Link graph confined to one space (H1 / H5 case 5).

    Args:
        session: database session.
        scope: the principal's resolved scope.
        space_id: the only book whose nodes and edges may appear.
        limit: maximum vertex count.

    Returns:
        GraphOut: vertices and edges, none from another book.

    Raises:
        LicenseExpired: when the licence gate failed (A6).
    """
    return await build_graph(session, narrow_scope_to_space(scope, space_id), limit=limit)


async def scoped_tags(
    session: AsyncSession,
    scope: ContentScope,
    *,
    space_id: uuid.UUID,
) -> list[TagOut]:
    """Tag cloud counted over one space only (H1 / H5 case 5).

    Args:
        session: database session.
        scope: the principal's resolved scope.
        space_id: the only book whose nodes are counted.

    Returns:
        list[TagOut]: tags used by that book's visible nodes.

    Raises:
        LicenseExpired: when the licence gate failed (A6).
    """
    return await list_tags(session, narrow_scope_to_space(scope, space_id))


class UserScopedRepository:
    """Query base class that forces ``user_id = <principal>`` on every access.

    H2 / C3: user-owned rows are read and written through this, never through a
    bare ``select(Model)``. The ``user_id`` is fixed at construction from the
    authenticated principal and cannot be overridden per call, which is what
    closes the "handler forgot the filter" hole -- there is no filter to forget,
    because there is no code path that runs without it.

    The model is passed as a class, not a table-name string. A string would be a
    SQL-identifier injection surface and would lose the column typing; a class
    gives both safely and lets callers use ``Highlight`` / ``LearningEntry``
    directly.

    Attributes:
        model: the ORM class this repository guards.
        user_id: the owner every query is pinned to.
    """

    __slots__ = ("_session", "model", "user_id")

    def __init__(self, session: AsyncSession, model: type[Any], *, user_id: uuid.UUID) -> None:
        """Store the session, model and owning principal.

        Args:
            session: database session.
            model: ORM class with a ``user_id`` column.
            user_id: the principal whose rows this repository may touch.
        """
        self._session = session
        self.model = model
        self.user_id = user_id

    def _scoped(self, stmt: Select[Any]) -> Select[Any]:
        """Attach the mandatory owner filter (and soft-delete filter).

        v1.9 D3：带 ``deleted_at`` 列的用户态模型（highlights /
        learning_entries）在此统一排除逻辑删除行——到期超保留窗口被
        清理的数据对所有读者查询不可见，保留窗口内激活清空标记后自动
        恢复。过滤挂在仓储这一层，调用方无从忘记。

        Args:
            stmt: a select over ``self.model``.

        Returns:
            Select: the same statement with ``user_id`` pinned.
        """
        stmt = stmt.where(self.model.user_id == self.user_id)
        deleted_col = getattr(self.model, "deleted_at", None)
        if deleted_col is not None:
            stmt = stmt.where(deleted_col.is_(None))
        return stmt

    async def insert(self, **values: Any) -> uuid.UUID:
        """Create one row owned by this principal.

        ``user_id`` is injected from the repository, NOT accepted from ``values``
        -- a caller passing its own would be the exact bug this class exists to
        prevent. Enum-typed columns accept their string value because the column
        types are built with ``validate_strings=True``, so an illegal value fails
        at bind time rather than being stored silently.

        Args:
            **values: column values for the new row, excluding ``user_id``.

        Returns:
            uuid.UUID: the new row's id.

        Raises:
            ValueError: ``values`` tried to set ``user_id`` directly.
        """
        if "user_id" in values:
            raise ValueError("user_id is fixed by the repository and cannot be supplied")
        row = self.model(user_id=self.user_id, **values)
        self._session.add(row)
        await self._session.flush()
        return uuid.UUID(str(row.id))

    async def list(self, *, space_id: uuid.UUID | None = None, **filters: Any) -> list[Any]:
        """Read this principal's rows, optionally within one space.

        Args:
            space_id: when given, restrict to one book (the C3 double key).
            **filters: additional equality filters on model columns.

        Returns:
            list[Any]: matching rows owned by this principal. Empty means "this
            user has none here", which is legitimate -- it is only a 403-worthy
            case when the caller asked for a SPECIFIC row they do not own, which
            is what :func:`app.api.isolation.require_owned_resource` handles.
        """
        stmt = self._scoped(select(self.model))
        if space_id is not None:
            stmt = stmt.where(self.model.space_id == space_id)
        for column, value in filters.items():
            stmt = stmt.where(getattr(self.model, column) == value)
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def get(self, row_id: uuid.UUID) -> Any | None:
        """Fetch one row IF this principal owns it, else ``None``.

        Args:
            row_id: the row to read.

        Returns:
            Any | None: the row, or None when it does not exist OR belongs to
            another user. The two are deliberately indistinguishable here; the
            HTTP layer decides whether "not yours" should be 403 (it should, for
            a direct-id traversal) -- see ``require_owned_resource``.
        """
        stmt = self._scoped(select(self.model).where(self.model.id == row_id))
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def count(self, *, space_id: uuid.UUID | None = None) -> int:
        """Count this principal's rows, optionally within one space.

        Args:
            space_id: when given, restrict the count to one book.

        Returns:
            int: matching row count.
        """
        from sqlalchemy import func

        stmt = self._scoped(select(func.count()).select_from(self.model))
        if space_id is not None:
            stmt = stmt.where(self.model.space_id == space_id)
        return int((await self._session.execute(stmt)).scalar_one())

    def scope_select(self, stmt: Select[Any]) -> Select[Any]:
        """Expose the owner filter for callers composing their own query.

        Provided for the streaming export path (I4), which builds a custom select
        but must not bypass the owner filter. It returns a NEW statement; the
        repository holds no mutable query state.

        Args:
            stmt: a select over ``self.model``.

        Returns:
            Select: the statement with ``user_id`` pinned.
        """
        return self._scoped(stmt)
