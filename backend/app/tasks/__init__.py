"""Celery task package for asynchronous background work.

This package contains all Celery task definitions for the kb-site backend.
Tasks are organised by domain:

* ``celery_app`` -- Celery instance configuration and the sync/async bridge.
* ``mail_tasks`` -- verification code email delivery with retry.
* ``import_tasks`` -- zip import and git sync batch processing.
* ``maintenance_tasks`` -- periodic cleanup (broken links, expired codes,
  version pruning, log archival).
* ``index_tasks`` -- search index rebuild and property index recalculation.
* ``beat`` -- Celery Beat schedule definitions.

The critical design constraint is that **Celery workers are synchronous** while
the entire database layer is async SQLAlchemy. Each task module documents how
it bridges this gap; see :mod:`app.tasks.celery_app` for the canonical pattern.
"""

from __future__ import annotations

__all__: list[str] = []
