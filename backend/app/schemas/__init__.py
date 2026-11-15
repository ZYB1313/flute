"""Pydantic schemas: request validation and response contracts.

Batch 3 ships the shared envelopes. Per-domain schemas (auth, nodes,
filters, admin) arrive with their routes in batches 5-12.
"""

from __future__ import annotations

from app.schemas.common import ErrorBody, HealthBody, Ok, Page, PageMeta, ok, page_of

__all__ = [
    "ErrorBody",
    "HealthBody",
    "Ok",
    "Page",
    "PageMeta",
    "ok",
    "page_of",
]
