"""Search index and property index rebuild tasks.

These tasks handle bulk index operations that are too expensive for inline
request processing:

* **Search index rebuild** -- regenerates the ``search_vector`` column for
  all nodes in a space (or globally). The column is normally maintained by a
  database trigger (migration 0002), but after a bulk import or a schema
  change the trigger may not have fired for every row. This task forces a
  full re-index.
* **Property index recalculation** -- rescans frontmatter and ``.base`` fields
  to rebuild the ``PropertyIndex`` / ``PropertyValue`` tables. Used after an
  import that added new property dimensions.

Both tasks are designed to be safe to run while the site is serving traffic:
they update rows in place and the search/filter queries tolerate briefly
stale data during the rebuild.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Final, cast

from sqlalchemy import CursorResult, select, update

from app.tasks.celery_app import app, get_task_session_factory, run_async

__all__ = ["rebuild_property_index", "rebuild_search_index"]

logger = logging.getLogger("kbsite.tasks.index")

#: Rows touched per transaction when rebuilding the search index.
#:
#: The rebuild works by assigning ``body = body``, which is semantically a no-op
#: but forces PostgreSQL to recompute the STORED ``search_vector`` generated
#: column -- so every touched row is rewritten in full, WAL included. Doing the
#: whole table in ONE transaction therefore makes the WAL spike scale with the
#: size of the corpus, against a database container capped at 384MB on a 2GB
#: host (see deploy/postgres/low-memory.conf).
#:
#: Batching bounds that spike to a constant and, equally important, releases the
#: row locks between batches so a long rebuild cannot block ordinary reads and
#: writes for its whole duration. 200 is deliberately modest: a batch holds 200
#: document bodies in the database's write path at once, and the task is
#: idempotent, so a smaller batch costs only extra round-trips.
_REINDEX_BATCH: Final[int] = 200


async def _rebuild_search_index_async(space_id: str | None = None) -> dict[str, Any]:
    """Force-regenerate search_vector for all matching nodes.

    The ``search_vector`` column is a STORED generated column maintained by
    the ``kb_search_vector`` function (migration 0002). Touching the ``body``
    column triggers a recomputation. This task does exactly that: it sets
    ``body = body`` which is a no-op semantically but fires the trigger.

    The rewrite is done in BATCHES of :data:`_REINDEX_BATCH` rows, each in its
    own transaction, rather than as one whole-table ``UPDATE``. Because
    ``body = body`` makes PostgreSQL rewrite every touched row in full, a
    single-statement rebuild produces a WAL spike that scales with the size of
    the corpus and holds row locks for the whole duration -- both of which are
    a problem on a 2GB host whose database is capped at 384MB. Batching bounds
    the spike to a constant and lets ordinary reads and writes proceed between
    batches. Keyset pagination on the ``node_id`` primary key is stable here
    precisely because the rebuild does not change that key.

    Args:
        space_id: optional space UUID to limit the rebuild. ``None`` means
            all spaces.

    Returns:
        dict[str, Any]: ``{"reindexed_count": int}``.
    """
    from app.models.node import Node, NodeContent

    factory = get_task_session_factory()
    reindexed = 0
    async with factory() as session:
        cursor: uuid.UUID | None = None
        while True:
            # Next batch of primary keys strictly after the cursor, ordered so
            # the keyset advances monotonically and never revisits a row.
            id_stmt = select(NodeContent.node_id).order_by(NodeContent.node_id)
            if space_id is not None:
                id_stmt = id_stmt.join(Node, Node.id == NodeContent.node_id).where(
                    Node.space_id == space_id
                )
            if cursor is not None:
                id_stmt = id_stmt.where(NodeContent.node_id > cursor)
            id_stmt = id_stmt.limit(_REINDEX_BATCH)

            batch = list((await session.execute(id_stmt)).scalars().all())
            if not batch:
                break

            # Touch body to trigger search_vector regeneration for this batch
            # only. rowcount equals the rows matched -- PostgreSQL rewrites the
            # row even though the assigned value is unchanged, which is exactly
            # what fires the generated-column recompute.
            upd = (
                update(NodeContent)
                .where(NodeContent.node_id.in_(batch))
                .values(body=NodeContent.body)
            )
            result = await session.execute(upd)
            await session.commit()
            reindexed += cast("CursorResult[Any]", result).rowcount
            cursor = batch[-1]

    if reindexed == 0:
        logger.info("search index rebuild: no nodes to process")
    else:
        logger.info("search index rebuild: %d nodes reindexed", reindexed)
    return {"reindexed_count": reindexed}


@app.task(name="app.tasks.index_tasks.rebuild_search_index")
def rebuild_search_index(space_id: str | None = None) -> dict[str, Any]:
    """Rebuild the PostgreSQL full-text search index.

    Args:
        space_id: optional space UUID to scope the rebuild.

    Returns:
        dict[str, Any]: rebuild results.
    """
    return run_async(_rebuild_search_index_async(space_id))


async def _rebuild_property_index_async(space_id: str | None = None) -> dict[str, Any]:
    """Recalculate property indexes from frontmatter data.

    This is a placeholder implementation that logs intent. The full
    implementation depends on :mod:`app.services.property_service` which is
    being developed by another parallel task. When wired, this task should
    call the property service's bulk recalculation function.

    Args:
        space_id: optional space UUID to scope the recalculation.

    Returns:
        dict[str, Any]: ``{"status": str}``.
    """
    factory = get_task_session_factory()
    async with factory() as session:
        try:
            # Deferred: property_service may not exist yet.
            from app.services.property_service import recalculate_properties

            result = await recalculate_properties(
                session, space_id=space_id,
            )
            logger.info("property index rebuilt: %s", result)
            return {"status": "completed", "result": result}
        except ImportError:
            logger.warning(
                "property_service not available; skipping property index rebuild"
            )
            return {"status": "skipped", "reason": "property_service not yet implemented"}


@app.task(name="app.tasks.index_tasks.rebuild_property_index")
def rebuild_property_index(space_id: str | None = None) -> dict[str, Any]:
    """Recalculate property indexes from frontmatter/.base data.

    Args:
        space_id: optional space UUID to scope the recalculation.

    Returns:
        dict[str, Any]: rebuild results.
    """
    return run_async(_rebuild_property_index_async(space_id))
