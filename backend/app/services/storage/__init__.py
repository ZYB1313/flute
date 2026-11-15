"""Storage backend factory.

Import this package to get the configured :class:`StorageBackend` instance.
The factory reads ``STORAGE_BACKEND`` from settings and returns the
matching implementation.
"""

from __future__ import annotations

from app.core.config import get_settings
from app.services.storage.base import StorageBackend
from app.services.storage.local import LocalStorage
from app.services.storage.minio import MinioStorage

__all__ = ["StorageBackend", "get_storage"]


def get_storage() -> StorageBackend:
    """Return the configured storage backend.

    Returns:
        StorageBackend: local or minio, per ``STORAGE_BACKEND`` setting.

    Raises:
        ValueError: when the configured backend name is unknown.
    """
    settings = get_settings()
    if settings.storage_backend == "local":
        return LocalStorage(root=settings.storage_local_root)
    if settings.storage_backend == "minio":
        # When someone implements MinioStorage they will add the connection
        # parameters to Settings and wire them here.
        return MinioStorage(
            endpoint="",
            bucket="",
            access_key="",
            secret_key="",
        )
    raise ValueError(f"unknown storage backend {settings.storage_backend!r}")
