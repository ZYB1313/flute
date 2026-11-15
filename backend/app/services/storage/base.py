"""Storage backend abstraction (E2 / attachment handling).

All file I/O goes through :class:`StorageBackend` so the rest of the
codebase never imports ``os.path`` or ``boto3`` directly.  Two
implementations ship:

* :class:`~app.services.storage.local.LocalStorage` — writes to a local
  volume, the default for self-hosted deployments.
* :class:`~app.services.storage.minio.MinioStorage` — interface stub for
  S3-compatible object stores, raises ``NotImplementedError`` on every
  call until someone implements it.

The abstraction is deliberately narrow: six operations (put, get, delete,
exists, presign, local_path) cover everything the import pipeline and the
asset download endpoint need.  Adding multipart upload or listing would be
premature.

CORRECTION TO AN EARLIER ASSUMPTION
-----------------------------------
This module used to state that "the current product does not serve files from
storage directly; it uses signed URLs that point at the local nginx volume."
That is not what the deployment does. ``deploy/nginx/templates/app.conf.template``
returns **403** for the attachments location by design (F1: attachments must not
be reachable as static files), and the signed URLs built in
``app/api/v1/assets.py`` point at ``/api/v1/assets/download`` -- i.e. at THIS
application. So the download endpoint is the only path an attachment can reach a
reader by, and how much memory it holds matters directly. That is why
``local_path`` exists: see below.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import BinaryIO

__all__ = ["StorageBackend"]


class StorageBackend(ABC):
    """Abstract interface for binary object storage."""

    @abstractmethod
    async def put(
        self,
        key: str,
        data: BinaryIO,
        *,
        content_type: str = "application/octet-stream",
    ) -> str:
        """Store an object.

        Args:
            key: storage path, e.g. ``space_id/node_id/filename``.
            data: readable binary stream.
            content_type: MIME type for metadata.

        Returns:
            str: the canonical storage key (may differ from input if the
            backend normalises paths).
        """

    @abstractmethod
    async def get(self, key: str) -> bytes:
        """Retrieve an object's bytes.

        Args:
            key: storage path.

        Returns:
            bytes: the object content.

        Raises:
            FileNotFoundError: when the key does not exist.
        """

    @abstractmethod
    async def delete(self, key: str) -> None:
        """Remove an object.

        Args:
            key: storage path.  No error if the key is already absent.
        """

    @abstractmethod
    async def exists(self, key: str) -> bool:
        """Check whether an object exists.

        Args:
            key: storage path.

        Returns:
            bool: True when the key is present.
        """

    @abstractmethod
    async def presign(self, key: str, *, ttl_seconds: int = 300) -> str:
        """Generate a pre-signed URL for direct download.

        Args:
            key: storage path.
            ttl_seconds: URL validity window.

        Returns:
            str: a URL the client can GET without further authentication.
        """

    @abstractmethod
    async def local_path(self, key: str) -> str | None:
        """Return a filesystem path the caller may stream from, if there is one.

        WHY THIS EXISTS
        ---------------
        ``get`` returns the whole object as ``bytes``. For an attachment -- whose
        ceiling is ``max_upload_mb``, 200 by default -- that is a 200MB resident
        spike in the API process for EACH concurrent download. On a 2GB host two
        simultaneous downloads can have the container killed outright, and the
        failure looks like a random 502 rather than anything pointing at the file
        size.

        Handing back a path instead lets the caller serve it with
        ``FileResponse``, which streams from disk in chunks. A generator response
        would also avoid the spike, but it cannot declare ``Content-Length``, so
        the browser would show an indeterminate progress bar on every attachment;
        a path can.

        Args:
            key: storage path.

        Returns:
            str | None: an absolute path readable by this process, or None when
            the backend is not filesystem-backed or the key does not exist. A
            backend with no local filesystem returns None rather than raising,
            because "not applicable" is a normal answer here, not an error --
            the caller then falls back to ``get``, which is correct for a backend
            that streams over the network anyway.

        Raises:
            ValueError: when the key escapes the storage root, exactly as ``get``
            does. The traversal check is NOT optional just because the caller only
            wants a path: returning one outside the root would let a crafted key
            read arbitrary files off the host.
        """
