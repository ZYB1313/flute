"""Zip import service: extract, validate, and incrementally import (E2).

The import pipeline has three phases:

1. **Extract** — unzip into a temporary directory, rejecting any entry
   whose path is absolute or contains ``..`` (directory traversal).
2. **Diff** — walk the extracted tree and compare each file's
   ``(relative_path, sha256)`` against the existing ``Node`` rows in the
   target space.  Files that have not changed are skipped.
3. **Import** — for each new or changed file, create or update the
   ``Node`` + ``NodeContent`` rows and call the parse pipeline to write
   tags, links, frontmatter and property values.

The result is an :class:`ImportReport` that lists every file as added,
updated, skipped or failed (with reason).  This report is stored in
``UploadBatch.report_json`` so the admin can review what happened.

Security note on directory traversal:

Zip files can contain entries like ``../../etc/passwd`` or absolute paths
like ``/etc/passwd``.  Python's :mod:`zipfile` does NOT prevent extraction
to arbitrary paths by default.  This module validates every entry name
before extraction and rejects anything that would escape the target
directory.  This is the only defence; there is no second chance once the
bytes are on disk.
"""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, ErrorCode
from app.models.enums import NodeKind, PublishStatus, UploadSource, UploadStatus, VisibleScope
from app.models.node import Node, NodeContent
from app.models.upload import UploadBatch
from app.services.parse_pipeline import persist_parse_result

__all__ = [
    "ImportReport",
    "extract_zip_safe",
    "import_from_directory",
    "import_zip",
]

logger = logging.getLogger("kbsite.import")

#: Maximum individual file size during import (50 MB).
_MAX_FILE_SIZE: Final[int] = 50 * 1024 * 1024

#: Recognised content extensions.
_CONTENT_EXTENSIONS: Final[frozenset[str]] = frozenset({".md", ".base"})

#: Image extensions imported as ASSET nodes (1.2: notes show their pictures).
#:
#: SVG is deliberately absent: it is an active document format (scripts, foreign
#: objects) and rendering it inline would reopen the XSS surface DOMPurify closes
#: for prose. Raster formats only.
_ASSET_MIME: Final[dict[str, str]] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".avif": "image/avif",
}

#: Hard ceiling on entries in ONE archive.
#:
#: Checked before anything is extracted. It is a memory limit as much as a sanity
#: limit: :mod:`zipfile` builds a ``ZipInfo`` for every entry when the archive is
#: opened, so an archive carrying a very large number of entries costs real heap
#: before a single byte reaches disk. On a 2 GB host that turns a bad upload into
#: an OOM rather than a rejected request.
#:
#: 5 000 is far above any plausible markdown export and far below what hurts.
_MAX_ENTRIES: Final[int] = 5_000

#: Hard ceiling on TOTAL uncompressed bytes across the whole archive.
#:
#: The per-file cap alone does not bound this: 10 000 entries of 50 MB each pass
#: every individual check and aggregate to 500 GB. Aligned with ``max_upload_mb``
#: (200 MB) so a legitimately uploaded archive can always be fully extracted.
#:
#: Summing the DECLARED sizes is sound, not optimistic. ``zipfile`` verifies
#: CRC-32 after decompressing, so an entry whose real length differs from its
#: header raises ``BadZipFile`` instead of writing the difference -- verified by
#: patching a central-directory size downward and confirming the read fails. A
#: lying header therefore cannot smuggle extra bytes past this total.
#:
#: THIS TOTAL IS THE BOMB DEFENCE. A per-entry compression-ratio ceiling was tried
#: and removed: the total above already refuses a bomb before it is decompressed,
#: so a ratio check adds no protection -- it only rejects legitimate content.
#: Highly compressible files are normal here (``.base`` datasets, repeated table
#: rows, changelogs all exceed 100x), so a ratio ceiling trades a real
#: false-rejection problem for no security gain. Do not re-add one without a case
#: the total does not already cover.
_MAX_TOTAL_UNCOMPRESSED: Final[int] = 200 * 1024 * 1024

#: Extensions that mean the archive is not a note export.
#:
#: A legitimate Obsidian/markdown export contains notes plus images and document
#: attachments. It never contains an executable or a server-side script, so finding
#: one is treated as a hostile archive and refuses the WHOLE upload rather than
#: quietly dropping the entry -- silently skipping is how a malicious file ends up
#: on disk unnoticed, and an operator who meant well gets no signal either.
_DANGEROUS_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".bat",
        ".cmd",
        ".com",
        ".msi",
        ".scr",
        ".sh",
        ".bash",
        ".zsh",
        ".fish",
        ".ps1",
        ".psm1",
        ".vbs",
        ".vbe",
        ".js",
        ".jse",
        ".wsf",
        ".wsh",
        ".jar",
        ".php",
        ".php3",
        ".php4",
        ".php5",
        ".phtml",
        ".py",
        ".pyc",
        ".pyo",
        ".rb",
        ".pl",
        ".cgi",
        ".asp",
        ".aspx",
        ".jsp",
        ".jspx",
        ".hta",
        ".apk",
        ".bin",
    }
)


@dataclass(slots=True)
class ImportReport:
    """Summary of an import run.

    Attributes:
        added: paths of newly created nodes.
        updated: paths of nodes whose content changed.
        skipped: paths that were unchanged (same sha256).
        failed: ``(path, reason)`` pairs for files that could not be imported.
    """

    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialise the report for JSON storage.

        Returns:
            dict[str, Any]: plain dict suitable for ``report_json``.
        """
        return {
            "added": self.added,
            "updated": self.updated,
            "skipped": self.skipped,
            "failed": self.failed,
        }

    @property
    def total(self) -> int:
        """Total number of files processed.

        Returns:
            int: sum of all categories.
        """
        return len(self.added) + len(self.updated) + len(self.skipped) + len(self.failed)


# ---------------------------------------------------------------------------
# Zip extraction
# ---------------------------------------------------------------------------


def _check_path_safety(name: str, target_dir: str) -> None:
    """Reject an entry that would write outside the extraction directory.

    Args:
        name: the entry name from the archive.
        target_dir: the directory being extracted into.

    Raises:
        BadRequest: the name is absolute, contains ``..``, or escapes the target.
    """
    if os.path.isabs(name):
        raise BadRequest(f"zip 包含绝对路径：{name}", code=ErrorCode.BAD_REQUEST)
    if ".." in Path(name).parts:
        raise BadRequest(f"zip 包含目录穿越：{name}", code=ErrorCode.BAD_REQUEST)
    # Resolve and verify containment. Symlinks inside the archive could otherwise
    # point a "safe" relative name at an unsafe target.
    resolved = Path(target_dir, name).resolve()
    try:
        resolved.relative_to(Path(target_dir).resolve())
    except ValueError:
        raise BadRequest(f"zip 路径逃逸目标目录：{name}", code=ErrorCode.BAD_REQUEST) from None


def extract_zip_safe(zip_stream: BinaryIO, target_dir: str) -> list[str]:
    """Extract a zip archive, refusing anything that could exhaust the host.

    Every limit below is evaluated BEFORE writing the entry, so a hostile archive
    is rejected without ever occupying disk or memory. That ordering matters on a
    small host: checking after extraction means the damage is already done.

    Three independent limits, because each alone is bypassable:

    * **Entry count** bounds the ``ZipInfo`` objects :mod:`zipfile` materialises
      when opening the archive -- heap cost paid before any extraction.
    * **Per-file size** bounds one entry.
    * **Total uncompressed size** is the one the others cannot cover: 10 000
      entries of 50 MB each pass every individual check and aggregate to 500 GB.
      This is also what stops a compression bomb -- a tiny archive that expands to
      gigabytes declares a huge total, so it is refused before decompression. See
      the note on :data:`_MAX_TOTAL_UNCOMPRESSED` for why a per-entry ratio
      ceiling was tried and dropped.

    Dangerous extensions refuse the WHOLE archive rather than skipping the entry.
    Skipping silently is worse than refusing: the operator sees "import succeeded"
    while a file they did not intend to ship is dropped without a word.

    Args:
        zip_stream: readable binary stream of the zip file.
        target_dir: directory to extract into (must already exist).

    Returns:
        list[str]: relative paths of extracted files.

    Raises:
        BadRequest: when the archive is oversized, has too many entries, or
            contains a dangerous entry.
        zipfile.BadZipFile: when the archive is not a readable zip.
    """
    entries: list[str] = []
    with zipfile.ZipFile(zip_stream) as zf:
        infos = zf.infolist()

        # Limit 1: entry count, before touching any entry.
        if len(infos) > _MAX_ENTRIES:
            raise BadRequest(
                f"zip 条目数超出上限（{len(infos)} > {_MAX_ENTRIES}）",
                code=ErrorCode.BAD_REQUEST,
                detail={"entries": len(infos), "max": _MAX_ENTRIES},
            )

        files = [i for i in infos if not i.is_dir()]

        # Limits 2-3, both from the header, so a bomb never gets decompressed.
        total = 0
        for info in files:
            if info.file_size > _MAX_FILE_SIZE:
                raise BadRequest(
                    f"zip 内文件过大：{info.filename}（{info.file_size} > {_MAX_FILE_SIZE} 字节）",
                    code=ErrorCode.BAD_REQUEST,
                    detail={"path": info.filename, "size": info.file_size},
                )
            total += info.file_size
            if total > _MAX_TOTAL_UNCOMPRESSED:
                raise BadRequest(
                    f"zip 解压后总量超出上限（> {_MAX_TOTAL_UNCOMPRESSED} 字节）",
                    code=ErrorCode.BAD_REQUEST,
                    detail={"max_total": _MAX_TOTAL_UNCOMPRESSED},
                )
            ext = os.path.splitext(info.filename)[1].lower()
            if ext in _DANGEROUS_EXTENSIONS:
                raise BadRequest(
                    f"zip 包含危险文件类型：{info.filename}",
                    code=ErrorCode.BAD_REQUEST,
                    detail={"path": info.filename, "extension": ext},
                )

        # Resource limits passed, so extraction can begin. Path safety is checked
        # per entry immediately before writing it: an escaping name raises
        # ``BadRequest`` and the caller's ``TemporaryDirectory`` discards whatever
        # was already written, so a traversal attempt cannot leave a file behind.
        for info in files:
            _check_path_safety(info.filename, target_dir)
            zf.extract(info, target_dir)
            entries.append(info.filename)

    return entries


# ---------------------------------------------------------------------------
# Import orchestration
# ---------------------------------------------------------------------------


async def import_zip(
    session: AsyncSession,
    *,
    space_id: uuid.UUID,
    zip_stream: BinaryIO,
    label: str | None = None,
    created_by: uuid.UUID | None = None,
    batch_id: uuid.UUID | None = None,
    publish: bool = True,
) -> tuple[UploadBatch, ImportReport]:
    """Full zip import: extract, diff, import, report.

    Args:
        session: database session.
        space_id: target space.
        zip_stream: readable zip binary stream.
        label: human-readable batch label (e.g. filename).
        created_by: admin who started the import.
        batch_id: when given, reuse this existing ``UploadBatch`` row instead
            of creating a new one.  The Celery worker creates the batch up
            front (so the HTTP caller gets a 202 with an id immediately) and
            then hands that id here; reusing it is what stops the dispatched
            batch being orphaned in ``RUNNING`` while a second, real batch
            takes its place.  ``None`` — the synchronous HTTP path — creates
            the row here, exactly as before.
        publish: create new nodes as ``PUBLISHED`` (default) or ``DRAFT``.
            Readers only see published nodes, so an upload meant to be visible
            to the whole site must publish.

    Returns:
        tuple[UploadBatch, ImportReport]: the batch record and its report.
        When the same archive was already imported into this space, the report
        is empty and ``batch.archive_sha256`` matches a prior SUCCESS batch --
        the caller reports "已导入，无变更" without any extraction having run.
    """
    # I11: whole-archive idempotency, checked BEFORE any extraction.
    #
    # The pre-existing per-file diff still walks every entry, re-parses and
    # re-indexes, which is seconds of work for a book that has not changed.
    # Hashing the uploaded bytes lets us answer in one indexed query.
    #
    # The stream is read once and rewound: ``zip_stream`` is a SpooledTemporaryFile
    # from the upload, so seek(0) is cheap and the extraction below sees the
    # original bytes. A non-seekable stream falls back to the normal path rather
    # than failing the upload.
    archive_digest: str | None = None
    position: int | None = None
    try:
        position = zip_stream.tell()
        digest = hashlib.sha256()
        for chunk in iter(lambda: zip_stream.read(1024 * 1024), b""):
            digest.update(chunk)
        zip_stream.seek(position)
        archive_digest = digest.hexdigest()
    except (OSError, AttributeError, ValueError):
        archive_digest = None

    if archive_digest is not None and batch_id is None:
        prior = (
            await session.execute(
                select(UploadBatch)
                .where(UploadBatch.space_id == space_id)
                .where(UploadBatch.archive_sha256 == archive_digest)
                .where(UploadBatch.status == UploadStatus.SUCCESS)
                .order_by(UploadBatch.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if prior is not None:
            # Return the PRIOR batch, not a new one. Creating a fresh row per
            # no-op upload would fill the batch history with identical entries
            # and make "when was this book last actually imported" unanswerable.
            # Still refresh the cached counters: books imported before 1.1 carry
            # a stale node_count of 0, and re-uploading the same archive is the
            # operator's natural way to heal that without a manual recount.
            from app.services.node_lifecycle import recount_space

            await recount_space(session, space_id=space_id)
            return prior, ImportReport()

    if batch_id is not None:
        batch = (
            await session.execute(select(UploadBatch).where(UploadBatch.id == batch_id))
        ).scalar_one_or_none()
        if batch is None:
            # The dispatcher handed us an id that never landed (or was rolled
            # back). Recreating it under the same id keeps the worker's
            # status updates meaningful rather than failing the whole import.
            batch = UploadBatch(
                id=batch_id,
                space_id=space_id,
                source=UploadSource.ZIP,
                status=UploadStatus.RUNNING,
                label=label,
                created_by=created_by,
                archive_sha256=archive_digest,
            )
            session.add(batch)
        else:
            batch.status = UploadStatus.RUNNING
            if archive_digest:
                batch.archive_sha256 = archive_digest
        await session.flush()
    else:
        # Create the batch record.
        batch = UploadBatch(
            id=uuid.uuid4(),
            space_id=space_id,
            source=UploadSource.ZIP,
            status=UploadStatus.RUNNING,
            label=label,
            created_by=created_by,
            archive_sha256=archive_digest,
        )
        session.add(batch)
        await session.flush()

    report = ImportReport()

    with tempfile.TemporaryDirectory(prefix="kbsite_import_") as tmpdir:
        try:
            entries = extract_zip_safe(zip_stream, tmpdir)
        except (BadRequest, zipfile.BadZipFile, NotImplementedError) as exc:
            # ``BadZipFile`` / ``NotImplementedError`` are attacker-controlled too:
            # a truncated upload is not a valid archive, and an entry compressed
            # with an unsupported method raises the latter. Both must land here
            # rather than escaping as a 500 -- a 500 on bad input both leaks an
            # internal traceback shape and leaves the admin UI without a readable
            # report. The batch is marked FAILED with the reason, same as a
            # security rejection.
            batch.status = UploadStatus.FAILED
            report.failed.append({"path": "<zip>", "reason": str(exc)})
            batch.report_json = report.to_dict()
            await session.flush()
            return batch, report

        report = await import_from_directory(
            session,
            space_id=space_id,
            root_dir=tmpdir,
            entries=entries,
            publish=publish,
        )

    # Determine final status.
    if report.failed and not (report.added or report.updated):
        batch.status = UploadStatus.FAILED
    elif report.failed:
        batch.status = UploadStatus.PARTIAL
    else:
        batch.status = UploadStatus.SUCCESS

    batch.report_json = report.to_dict()
    await session.flush()
    return batch, report


async def import_from_directory(
    session: AsyncSession,
    *,
    space_id: uuid.UUID,
    root_dir: str,
    entries: list[str],
    publish: bool = True,
) -> ImportReport:
    """Import files from an extracted directory tree.

    Args:
        session: database session.
        space_id: target space.
        root_dir: absolute path to the extraction root.
        entries: relative paths within *root_dir*.
        publish: when True (the default) new nodes are created as
            ``PUBLISHED``; when False they are created as ``DRAFT``.

    Returns:
        ImportReport: per-file outcomes.

    Note on ``publish`` and *updated* files: this flag governs only NEW nodes.
    An existing node keeps whatever publication state it already has, because
    re-uploading a zip is a content update, not a re-publish decision — a
    document an operator deliberately hid or unpublished must not be pushed
    back into view by an unrelated bulk upload. Readers only ever see
    ``PUBLISHED`` nodes (:func:`app.services.scope`), so publishing on import
    is what makes an upload actually reach them.
    """
    report = ImportReport()

    # 1.1: one folder in the archive == one level of the book's table of
    # contents. Each content file's directory chain is materialised as FOLDER
    # nodes (see _ensure_folder_chain) and the file is attached to its deepest
    # folder. The cache is keyed by the normalised directory prefix and shared
    # across files, so a folder is created once no matter how many documents
    # live under it. Folders are structure, not entries: they never appear in
    # the report's added/updated/skipped lists.
    folder_cache: dict[str, Node] = {}

    for rel_path in entries:
        abs_path = os.path.join(root_dir, rel_path)
        ext = os.path.splitext(rel_path)[1].lower()

        if ext in _ASSET_MIME:
            # 1.2: pictures are content too — import them as ASSET nodes so the
            # reader can render them in place. They get the same folder chain,
            # sha256 idempotency and report treatment as documents.
            await _import_asset(
                session,
                space_id=space_id,
                rel_path=rel_path,
                abs_path=abs_path,
                mime=_ASSET_MIME[ext],
                publish=publish,
                folder_cache=folder_cache,
                report=report,
            )
            continue

        if ext not in _CONTENT_EXTENSIONS:
            # Non-content, non-image files are skipped for now.
            report.skipped.append(rel_path)
            continue

        try:
            with open(abs_path, "rb") as f:
                raw_bytes = f.read()
        except OSError as exc:
            report.failed.append({"path": rel_path, "reason": f"读取失败：{exc}"})
            continue

        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        raw_text = raw_bytes.decode("utf-8", errors="replace")
        # Capture the size, then drop the byte buffer. Everything downstream
        # works from ``raw_text`` / ``sha256`` / ``size_bytes``; keeping the
        # original bytes alive would pin up to _MAX_FILE_SIZE (50MB) in the
        # worker heap for the whole parse-and-persist of this one file, which on
        # a 288MB-capped worker (deploy/docker-compose.low-memory.yml) is the
        # difference between a bounded import and one that competes with the
        # parse pipeline for the same scarce heap.
        size_bytes = len(raw_bytes)
        del raw_bytes

        # Normalise separators. The directory prefix is KEPT verbatim: it is the
        # key the per-file diff matches on, and rewriting it would re-import
        # every file of an already-imported book under a second path.
        norm_path = rel_path.replace("\\", "/")

        # 1.1: materialise the folder chain and resolve this file's parent.
        parent = await _ensure_folder_chain(
            session,
            space_id=space_id,
            norm_path=norm_path,
            publish=publish,
            cache=folder_cache,
        )

        # Check if a node with this path already exists.
        existing = (
            await session.execute(
                select(Node).where(Node.space_id == space_id, Node.path == norm_path)
            )
        ).scalar_one_or_none()

        kind = NodeKind.BASE if ext == ".base" else NodeKind.MD

        if existing is not None:
            # Backfill the hierarchy for books imported before folders existed:
            # an unchanged file still gets its parent pointer repaired, so
            # re-uploading the same archive heals the flat tree.
            if parent is not None and existing.parent_id != parent.id:
                existing.parent_id = parent.id
            if existing.sha256 == sha256:
                report.skipped.append(norm_path)
                continue
            # Content changed → update.
            existing.sha256 = sha256
            existing.size = size_bytes
            title = _title_from_path(norm_path)
            existing.title = title

            # Update or create content.
            content_stmt = select(NodeContent).where(NodeContent.node_id == existing.id)
            content = (await session.execute(content_stmt)).scalar_one_or_none()
            if content is None:
                content = NodeContent(node_id=existing.id, body=raw_text, body_sha256=sha256)
                session.add(content)
            else:
                content.body = raw_text
                content.body_sha256 = sha256

            await session.flush()
            await persist_parse_result(session, node=existing, raw_text=raw_text)
            # I2 末句 / I14：文档被替换并重新解析成功后，把能找回原位的画线
            # 恢复 active。
            #
            # 为什么挂在这里而不是 parse_pipeline 里：C2 的源码级护栏
            # （test_stage_p1_1_tables.py）禁止解析/图谱模块引用用户态表，
            # 那条护栏是对的——解析管道属于全站内容链路，不该认识任何用户的
            # 私有数据。导入服务是「文档被替换」这个**业务事件**的发生地，
            # 由它来通知画线面，方向是内容面 → 用户面的单向通知，不反向耦合。
            await _relocate_highlights(session, node_id=existing.id)
            report.updated.append(norm_path)
        else:
            # New node.
            title = _title_from_path(norm_path)
            node = Node(
                id=uuid.uuid4(),
                space_id=space_id,
                parent_id=parent.id if parent is not None else None,
                path=norm_path,
                title=title,
                kind=kind,
                sha256=sha256,
                size=size_bytes,
                published_status=PublishStatus.PUBLISHED if publish else PublishStatus.DRAFT,
                visible_scope=VisibleScope.ALL,
            )
            session.add(node)
            await session.flush()

            content = NodeContent(node_id=node.id, body=raw_text, body_sha256=sha256)
            session.add(content)
            await session.flush()

            await persist_parse_result(session, node=node, raw_text=raw_text)
            report.added.append(norm_path)

    # Refresh the cached counters (backlinks, tag usage, Space.node_count) so
    # the console and the home badge agree with what was just imported. Deferred
    # import: node_lifecycle pulls in models the zip-safety path does not need.
    from app.services.node_lifecycle import recount_space

    await recount_space(session, space_id=space_id)
    # v4.7.0：导入完成后，看看已删旧库留下的学生数据能不能挂到这本库上。
    # 在保存点里做，出错只记日志、不影响导入结果。
    from app.services.space_rebind import safe_rebind_for_space

    await safe_rebind_for_space(session, space_id)
    return report


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _import_asset(
    session: AsyncSession,
    *,
    space_id: uuid.UUID,
    rel_path: str,
    abs_path: str,
    mime: str,
    publish: bool,
    folder_cache: dict[str, Node],
    report: ImportReport,
) -> None:
    """Import one picture as an ASSET node + storage object (1.2).

    Same contract as documents: the normalised path is the idempotency key, the
    folder chain is materialised, and the outcome lands in the report. What is
    different: no ``NodeContent`` row (assets have no parseable body), no parse
    pipeline, and the bytes go to the storage volume under
    ``{space_id}/{norm_path}`` — the key the reader endpoint resolves back.

    The file is streamed from disk into storage rather than read whole: a 50MB
    picture must not sit in the worker heap twice on a 288MB-capped container.

    Args:
        session: database session.
        space_id: target space.
        rel_path: the archive-relative path.
        abs_path: extracted file on disk.
        mime: content type from the extension table.
        publish: publication state for NEW nodes.
        folder_cache: shared prefix → folder cache.
        report: the run's report, appended in place.
    """
    norm_path = rel_path.replace("\\", "/")
    try:
        size_bytes = os.path.getsize(abs_path)
        digest = hashlib.sha256()
        with open(abs_path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(chunk)
        sha256 = digest.hexdigest()
    except OSError as exc:
        report.failed.append({"path": rel_path, "reason": f"读取失败：{exc}"})
        return

    parent = await _ensure_folder_chain(
        session,
        space_id=space_id,
        norm_path=norm_path,
        publish=publish,
        cache=folder_cache,
    )

    existing = (
        await session.execute(
            select(Node).where(Node.space_id == space_id, Node.path == norm_path)
        )
    ).scalar_one_or_none()

    storage_key = f"{space_id}/{norm_path}"

    async def _store_bytes() -> None:
        from app.services.storage import get_storage

        storage = get_storage()
        with open(abs_path, "rb") as f:
            await storage.put(storage_key, f, content_type=mime)

    if existing is not None:
        if parent is not None and existing.parent_id != parent.id:
            existing.parent_id = parent.id
        if existing.sha256 == sha256 and existing.kind == NodeKind.ASSET:
            # Unchanged bytes: still make sure the object is on the volume (a
            # prior run may have landed the row but died before the write).
            from app.services.storage import get_storage

            if not await get_storage().exists(storage_key):
                try:
                    await _store_bytes()
                except OSError as exc:
                    report.failed.append({"path": norm_path, "reason": f"写入失败：{exc}"})
                    return
            report.skipped.append(norm_path)
            return
        existing.sha256 = sha256
        existing.size = size_bytes
        existing.mime = mime
        existing.kind = NodeKind.ASSET
        existing.title = _title_from_path(norm_path)
        try:
            await _store_bytes()
        except OSError as exc:
            report.failed.append({"path": norm_path, "reason": f"写入失败：{exc}"})
            return
        await session.flush()
        report.updated.append(norm_path)
        return

    node = Node(
        id=uuid.uuid4(),
        space_id=space_id,
        parent_id=parent.id if parent is not None else None,
        path=norm_path,
        title=_title_from_path(norm_path),
        kind=NodeKind.ASSET,
        mime=mime,
        sha256=sha256,
        size=size_bytes,
        published_status=PublishStatus.PUBLISHED if publish else PublishStatus.DRAFT,
        visible_scope=VisibleScope.ALL,
    )
    session.add(node)
    try:
        await _store_bytes()
    except OSError as exc:
        report.failed.append({"path": norm_path, "reason": f"写入失败：{exc}"})
        return
    await session.flush()
    report.added.append(norm_path)


async def _ensure_folder_chain(
    session: AsyncSession,
    *,
    space_id: uuid.UUID,
    norm_path: str,
    publish: bool,
    cache: dict[str, Node],
) -> Node | None:
    """Materialise the directory prefix of ``norm_path`` as FOLDER nodes (1.1).

    One folder in the archive is one level of the book's table of contents:
    ``02-极限与连续/数列极限.md`` yields a folder ``02-极限与连续`` and the
    document is attached under it. Nested prefixes create one folder per segment,
    each parented to the previous.

    Folders are structure, not entries: they carry no content row, never enter
    the import report, and are excluded from the home-page entry count.

    Args:
        session: database session.
        space_id: target space.
        norm_path: the file's normalised relative path.
        publish: publication state for NEW folders, mirroring the files.
        cache: prefix → folder node, shared across the whole import run.

    Returns:
        Node | None: the deepest folder (the file's parent), or None for a file
        at the space root. When a prefix collides with an existing NON-folder
        node at the same path, the chain stops there and the file stays at its
        current level rather than failing the import over a naming coincidence.
    """
    prefix = norm_path.rsplit("/", 1)[0] if "/" in norm_path else ""
    if not prefix:
        return None

    parent: Node | None = None
    walked: list[str] = []
    for segment in prefix.split("/"):
        walked.append(segment)
        key = "/".join(walked)
        cached = cache.get(key)
        if cached is not None:
            parent = cached
            continue
        existing = (
            await session.execute(
                select(Node).where(Node.space_id == space_id, Node.path == key)
            )
        ).scalar_one_or_none()
        if existing is not None:
            if existing.kind != NodeKind.FOLDER:
                # A document already owns this exact path. Do not duplicate or
                # overwrite it; deeper segments cannot be parented to a file, so
                # the chain stops and the caller keeps the last real folder.
                return parent
            if existing.parent_id != (parent.id if parent is not None else None):
                existing.parent_id = parent.id if parent is not None else None
            cache[key] = existing
            parent = existing
            continue
        folder = Node(
            id=uuid.uuid4(),
            space_id=space_id,
            parent_id=parent.id if parent is not None else None,
            path=key,
            title=segment,
            kind=NodeKind.FOLDER,
            published_status=PublishStatus.PUBLISHED if publish else PublishStatus.DRAFT,
            visible_scope=VisibleScope.ALL,
        )
        session.add(folder)
        await session.flush()
        cache[key] = folder
        parent = folder
    return parent


async def _relocate_highlights(session: AsyncSession, *, node_id: uuid.UUID) -> None:
    """通知画线面「这篇文档换了正文」，失败不阻断导入（I2 / I14）.

    只升不降（见 ``highlight_service.relocate_node_highlights``）：服务端没有
    KaTeX，纯文本投影与前端渲染在公式上口径不同，据此降级会造成大片假标灰。
    权威判定在前端，它手里有真正渲染后的 DOM。

    异常被吞掉并记日志：画线是个性化数据，导入是全站内容链路。让一条画线的
    恢复失败把整本书的导入拖垮，代价与收益完全不成比例；读者下次打开文档时
    前端仍会重新判定并上报，所以吞掉这里不会造成永久性的状态错误。

    Args:
        session: 数据库会话。
        node_id: 刚被替换并重新解析完的文档。
    """
    try:
        from app.services.highlight_service import relocate_node_highlights

        await relocate_node_highlights(session, node_id=node_id)
    except Exception:
        logger.warning("画线锚点重定位失败 node=%s", node_id, exc_info=True)


def _title_from_path(path: str) -> str:
    """Derive a display title from a file path.

    Strips the extension and uses the last path segment.

    Args:
        path: relative file path.

    Returns:
        str: human-friendly title.
    """
    name = path.rsplit("/", 1)[-1]
    stem = os.path.splitext(name)[0]
    return stem or name
