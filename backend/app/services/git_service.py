"""Git repository synchronisation service (E3).

Why a dedicated service
-----------------------
Git sync is conceptually simple (clone/pull → import) but operationally
tricky:

* **Token safety** -- the clone URL may need authentication, but the token
  must NEVER be persisted. ``UploadBatch.git_url`` stores the clean URL;
  the token is injected into an in-memory copy of the URL only for the
  duration of the clone/pull operation.
* **Temporary directories** -- each sync clones into a fresh temp directory
  that is cleaned up after import. The import service reads from this
  directory and writes to the database; the two are decoupled so a failed
  import does not leave a half-cloned repo on disk.
* **Incremental updates** -- if the temp directory already exists (from a
  previous sync of the same repo), we ``git pull`` instead of re-cloning.
  This is faster for large repos but requires careful error handling when
  the remote has been force-pushed.

Integration with import_service
-------------------------------
After cloning, this service delegates to the import service's zip/directory
import function. The import service is imported **lazily** (inside the
function body) because it is being developed by another parallel task. The
expected contract:

.. code-block:: python

    from app.services.import_service import import_directory

    # async def import_directory(session, space_id, dir_path, batch_id=None)
    #     -> dict[str, Any]

If the import service is not yet available, ``clone_and_import`` returns a
report indicating the skip reason rather than crashing.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

from sqlalchemy.ext.asyncio import AsyncSession

__all__ = ["clone_and_import", "clone_repo"]

logger = logging.getLogger("kbsite.git")


def _inject_token(url: str, token: str) -> str:
    """Embed a token into a Git HTTPS URL for authentication.

    The token is placed as the password component of the URL userinfo, which
    is what GitHub/GitLab/Bitbucket expect for PAT-based auth. The original
    URL is returned unchanged if it is not HTTPS or already has credentials.

    Args:
        url: the repository URL.
        token: the authentication token.

    Returns:
        str: URL with token injected, or the original URL if injection is
            not applicable.
    """
    parsed = urlparse(url)
    if parsed.scheme != "https" or not token:
        return url
    if parsed.username:
        # Already has credentials; don't override.
        return url
    # https://TOKEN@host/path
    netloc = f"{token}@{parsed.hostname}"
    if parsed.port:
        netloc += f":{parsed.port}"
    return urlunparse(parsed._replace(netloc=netloc))


def clone_repo(
    git_url: str,
    branch: str = "main",
    token: str | None = None,
    dest_dir: str | None = None,
) -> Path:
    """Clone or update a Git repository to a local directory.

    Synchronous function designed to run inside a Celery worker. Uses
    GitPython for the actual Git operations.

    Args:
        git_url: repository URL (without embedded token).
        branch: branch to check out.
        token: optional authentication token, injected into the URL in
            memory only. Never logged or persisted.
        dest_dir: target directory. If ``None``, a temporary directory is
            created. If the directory already contains a valid Git repo
            matching the URL, a ``git pull`` is performed instead.

    Returns:
        Path: the local directory containing the checked-out files.

    Raises:
        git.exc.GitCommandError: when the clone or pull fails.
        OSError: when directory creation fails.
    """
    import git

    authed_url = _inject_token(git_url, token or "")

    if dest_dir is None:
        dest = Path(tempfile.mkdtemp(prefix="kbsite_git_"))
    else:
        dest = Path(dest_dir)

    git_dir = dest / ".git"
    if git_dir.exists():
        # Existing repo: pull latest changes.
        logger.info("pulling %s branch=%s into %s", git_url, branch, dest)
        repo = git.Repo(str(dest))
        origin = repo.remotes.origin
        origin.fetch()
        # Checkout the target branch and reset to remote.
        repo.git.checkout(branch)
        repo.git.reset("--hard", f"origin/{branch}")
        logger.info("pull complete: %s", dest)
    else:
        # Fresh clone.
        logger.info("cloning %s branch=%s into %s", git_url, branch, dest)
        dest.mkdir(parents=True, exist_ok=True)
        git.Repo.clone_from(authed_url, str(dest), branch=branch, depth=1)
        logger.info("clone complete: %s", dest)

    return dest


async def clone_and_import(
    session: AsyncSession,
    *,
    batch_id: Any,
    space_id: Any,
    git_url: str,
    git_branch: str = "main",
    git_token: str | None = None,
) -> dict[str, Any]:
    """Clone a Git repository and import its contents into a library.

    Orchestrates the full sync cycle: clone → import → cleanup. The token
    is used only for the clone operation and is never written to the
    database or logs.

    Args:
        session: async database session (used for updating batch status;
            the actual import creates its own session context).
        batch_id: UUID of the UploadBatch tracking this sync.
        space_id: UUID of the target Space.
        git_url: repository URL without embedded credentials.
        git_branch: branch to sync.
        git_token: optional auth token for private repositories.

    Returns:
        dict[str, Any]: import report with keys ``added``, ``updated``,
            ``skipped``, ``failed``.

    Raises:
        Exception: propagated from clone or import failures. The caller
            (the Celery task) handles retry logic.
    """
    import asyncio

    dest: Path | None = None
    try:
        # Clone runs synchronously (GitPython is blocking). Run in a thread
        # so we don't block the event loop if called from an async context.
        dest = await asyncio.to_thread(
            clone_repo, git_url, git_branch, git_token
        )

        # Delegate to the import service. ``import_from_directory`` walks a
        # list of relative paths under a root, so we first enumerate the clone
        # (skipping the ``.git`` bookkeeping directory) and hand it the entries.
        try:
            from app.services.import_service import import_from_directory

            entries = [
                str(p.relative_to(dest)).replace("\\", "/")
                for p in dest.rglob("*")
                if p.is_file() and ".git" not in p.relative_to(dest).parts
            ]
            report = await import_from_directory(
                session,
                space_id=space_id,
                root_dir=str(dest),
                entries=entries,
            )
            return report.to_dict()
        except ImportError:
            logger.warning(
                "import_service not available; git clone succeeded at %s "
                "but import was skipped",
                dest,
            )
            return {
                "status": "skipped",
                "reason": "import_service not yet implemented",
                "clone_path": str(dest),
            }
    finally:
        # Clean up the temporary clone directory.
        if dest is not None and dest.exists():
            try:
                shutil.rmtree(dest)
                logger.debug("cleaned up temp clone: %s", dest)
            except OSError as exc:
                logger.warning("failed to clean up temp clone %s: %s", dest, exc)
