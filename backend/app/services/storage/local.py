"""Local-filesystem storage backend.

Writes objects to a directory on the host volume (default ``/data/storage``,
configurable via ``STORAGE_LOCAL_ROOT``).  Path traversal is prevented by
resolving every key against the root and rejecting anything that escapes it.

This is the default backend for self-hosted deployments where nginx serves
the same volume.  Signed URLs point at the nginx path rather than going
through the application server, so downloads do not consume Python worker
time.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import BinaryIO

import aiofiles

from app.services.storage.base import StorageBackend

__all__ = ["LocalStorage"]


class LocalStorage(StorageBackend):
    """Store objects as files under a local directory.

    Args:
        root: absolute path to the storage root directory.
    """

    def __init__(self, root: str) -> None:
        """Initialise with the storage root.

        Args:
            root: absolute path to the storage directory.
        """
        self._root = Path(root).resolve()

    def _safe_path(self, key: str) -> Path:
        """Resolve *key* under the root, rejecting traversal attempts.

        Args:
            key: relative storage path.

        Returns:
            Path: the resolved absolute path.

        Raises:
            ValueError: when the resolved path escapes the root.
        """
        target = (self._root / key).resolve()
        # Ensure the resolved path is still under root.
        try:
            target.relative_to(self._root)
        except ValueError:
            raise ValueError(f"storage key {key!r} escapes the root directory") from None
        return target

    async def put(
        self,
        key: str,
        data: BinaryIO,
        *,
        content_type: str = "application/octet-stream",
    ) -> str:
        """Write *data* to a file under the storage root.

        Args:
            key: relative storage path.
            data: readable binary stream.
            content_type: ignored for local storage (nginx infers from extension).

        Returns:
            str: the normalised key.
        """
        path = self._safe_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        content = data.read()
        async with aiofiles.open(path, "wb") as f:
            await f.write(content)
        return key

    async def get(self, key: str) -> bytes:
        """Read a file's bytes.

        Args:
            key: relative storage path.

        Returns:
            bytes: file content.

        Raises:
            FileNotFoundError: when the file does not exist.
        """
        path = self._safe_path(key)
        if not path.is_file():
            raise FileNotFoundError(key)
        async with aiofiles.open(path, "rb") as f:
            # aiofiles is dynamically typed, so `read()` arrives as Any; bytes()
            # makes the declared return type true rather than merely asserted.
            return bytes(await f.read())

    async def delete(self, key: str) -> None:
        """Remove a file if it exists.

        Args:
            key: relative storage path.
        """
        path = self._safe_path(key)
        if path.is_file():
            os.remove(path)

    async def exists(self, key: str) -> bool:
        """Check whether a file exists.

        Args:
            key: relative storage path.

        Returns:
            bool: True when the file is present.
        """
        path = self._safe_path(key)
        return path.is_file()

    async def presign(self, key: str, *, ttl_seconds: int = 300) -> str:
        """Return a direct file path (no real signing for local storage).

        For local storage the signed URL mechanism lives in
        :mod:`signed_url_service`; this method returns the storage key
        so the caller can build the download URL.

        Args:
            key: relative storage path.
            ttl_seconds: ignored.

        Returns:
            str: the storage key.
        """
        # Verify the key is valid.
        self._safe_path(key)
        return key

    async def local_path(self, key: str) -> str | None:
        """Return the on-disk path for a stored file.

        Args:
            key: relative storage path.

        Returns:
            str | None: the resolved absolute path, or None when the file is not
            there. None rather than FileNotFoundError because "nothing to stream"
            is a normal answer the caller handles by falling back to :meth:`get`,
            which raises the conventional error at the point where an error is
            actually useful.

        Raises:
            ValueError: when the key escapes the storage root. The check is the
            same one :meth:`_safe_path` applies everywhere else, and it matters
            MORE here than for the read methods: this hands a path to something
            that will open it, so a traversal that slipped through would read an
            arbitrary file off the host rather than merely failing a lookup.
        """
        path = self._safe_path(key)
        if not path.is_file():
            return None
        return str(path)
