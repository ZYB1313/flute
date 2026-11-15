"""MinIO / S3-compatible storage backend (stub).

This module exists so the storage abstraction has a second implementation
to validate against, and so switching to object storage later is a matter
of filling in the method bodies rather than designing a new interface.

Every method raises :exc:`NotImplementedError` until someone implements
it.  The import pipeline and asset endpoints will fail loudly rather than
silently falling back to local storage, which would mask a misconfigured
deployment.
"""

from __future__ import annotations

from typing import BinaryIO

from app.services.storage.base import StorageBackend

__all__ = ["MinioStorage"]


class MinioStorage(StorageBackend):
    """S3-compatible object storage stub.

    Args:
        endpoint: MinIO / S3 endpoint URL.
        bucket: target bucket name.
        access_key: S3 access key.
        secret_key: S3 secret key.
    """

    def __init__(
        self,
        *,
        endpoint: str,
        bucket: str,
        access_key: str,
        secret_key: str,
    ) -> None:
        """Store connection parameters for future implementation.

        Args:
            endpoint: MinIO / S3 endpoint URL.
            bucket: target bucket name.
            access_key: S3 access key.
            secret_key: S3 secret key.
        """
        self._endpoint = endpoint
        self._bucket = bucket
        self._access_key = access_key
        self._secret_key = secret_key

    async def put(
        self,
        key: str,
        data: BinaryIO,
        *,
        content_type: str = "application/octet-stream",
    ) -> str:
        """Not implemented.

        Raises:
            NotImplementedError: always.
        """
        raise NotImplementedError("MinioStorage.put is not yet implemented")

    async def get(self, key: str) -> bytes:
        """Not implemented.

        Raises:
            NotImplementedError: always.
        """
        raise NotImplementedError("MinioStorage.get is not yet implemented")

    async def delete(self, key: str) -> None:
        """Not implemented.

        Raises:
            NotImplementedError: always.
        """
        raise NotImplementedError("MinioStorage.delete is not yet implemented")

    async def exists(self, key: str) -> bool:
        """Not implemented.

        Raises:
            NotImplementedError: always.
        """
        raise NotImplementedError("MinioStorage.exists is not yet implemented")

    async def presign(self, key: str, *, ttl_seconds: int = 300) -> str:
        """Not implemented.

        Raises:
            NotImplementedError: always.
        """
        raise NotImplementedError("MinioStorage.presign is not yet implemented")

    async def local_path(self, key: str) -> str | None:
        """Return None: an object store has no local filesystem path.

        Deliberately NOT ``NotImplementedError`` like every other method here.
        Those are unimplemented work; this one has a correct answer already. The
        contract is "return a path to stream from, or None if you have none", and
        an S3-compatible store genuinely has none -- its objects are reached over
        the network, where ``get``'s streaming is the backend's own business.

        Returning None sends the caller to that fallback. Raising instead would
        turn a normal "not filesystem-backed" answer into a 500 on every download,
        for a backend that is not even wired up yet.

        Args:
            key: storage path (unused).

        Returns:
            str | None: always None.
        """
        return None
