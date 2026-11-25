"""Tests for the zip import service (batch 8).

Covers directory-traversal protection, incremental change detection, and
import report accuracy.  Uses real zip files built in-memory.
"""

from __future__ import annotations

import io
import uuid
import zipfile

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest
from app.models.space import Space
from app.services.import_service import extract_zip_safe, import_zip

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_zip(files: dict[str, str]) -> io.BytesIO:
    """Build an in-memory zip from a path→content mapping.

    The entry timestamp is PINNED: ``writestr(name, ...)`` with a plain string
    stamps the current wall-clock time (2-second DOS resolution), so two zips
    built from identical content seconds apart differ byte-for-byte. That made
    the I11 whole-archive idempotency test flaky — it passed only when both
    builds landed in the same 2-second window. A fixed date_time makes "the same
    archive" genuinely byte-identical, which is what the digest check assumes.
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, content)
    buf.seek(0)
    return buf


async def _create_space(session: AsyncSession) -> uuid.UUID:
    """Create a test space and return its id."""
    space = Space(
        id=uuid.uuid4(),
        name="测试空间",
        slug="test-space",
    )
    session.add(space)
    await session.flush()
    return space.id


# ---------------------------------------------------------------------------
# Directory traversal
# ---------------------------------------------------------------------------

def test_extract_rejects_absolute_path(tmp_path: str) -> None:
    """Absolute paths in zip entries must be rejected."""
    buf = _make_zip({"/etc/passwd": "root:x:0:0"})
    with pytest.raises(BadRequest, match="绝对路径"):
        extract_zip_safe(buf, str(tmp_path))


def test_extract_rejects_dotdot(tmp_path: str) -> None:
    """.. components in zip entries must be rejected."""
    buf = _make_zip({"../../etc/passwd": "root:x:0:0"})
    with pytest.raises(BadRequest, match="目录穿越"):
        extract_zip_safe(buf, str(tmp_path))


def test_extract_accepts_normal_paths(tmp_path: str) -> None:
    """Normal relative paths should extract successfully."""
    buf = _make_zip({"docs/hello.md": "# Hello"})
    entries = extract_zip_safe(buf, str(tmp_path))
    assert "docs/hello.md" in entries


# ---------------------------------------------------------------------------
# Import integration (requires database)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_import_creates_new_nodes(session: AsyncSession) -> None:
    """Importing a zip with new files creates Node + NodeContent rows."""
    space_id = await _create_space(session)
    buf = _make_zip({
        "doc1.md": "---\ntitle: Doc1\n---\n# Doc1\nContent",
        "doc2.base": "kind: card\ntitle: Card1",
    })
    batch, report = await import_zip(session, space_id=space_id, zip_stream=buf, label="test.zip")
    assert len(report.added) == 2
    assert len(report.failed) == 0
    assert batch.status.value in {"success", "partial"}


@pytest.mark.asyncio
async def test_import_skips_unchanged_files(session: AsyncSession) -> None:
    """Unchanged content is never re-imported -- at BOTH idempotency layers.

    There are two layers now, and this test covers both rather than dropping one:

    * **I11 whole-archive**: the identical zip is recognised by its digest and
      answered without any extraction, so the report is empty and the PRIOR
      batch is returned.
    * **per-file sha256**: a DIFFERENT archive that happens to contain the same
      file still skips that file. This is the layer the original test exercised,
      and it is what makes "resume a failed batch" work -- the retry re-uploads
      the same archive under a new batch, and the already-imported files must
      still be skipped.

    Testing only the first would leave the resume path unverified; testing only
    the second would miss I11's "秒回无变更" requirement.
    """
    space_id = await _create_space(session)
    content = "# Hello\nWorld"
    buf = _make_zip({"hello.md": content})

    # First import.
    batch1, report1 = await import_zip(
        session, space_id=space_id, zip_stream=buf, label="first.zip"
    )
    assert len(report1.added) == 1

    # Layer 1 (I11): byte-identical archive -> no work at all, same batch back.
    buf2 = _make_zip({"hello.md": content})
    batch2, report2 = await import_zip(
        session, space_id=space_id, zip_stream=buf2, label="second.zip"
    )
    assert batch2.id == batch1.id, "整包幂等应返回原批次，而不是新建一个"
    assert not report2.added and not report2.updated and not report2.skipped

    # Layer 2 (per-file): a DIFFERENT archive carrying the same unchanged file
    # plus a new one. The unchanged file must still be skipped.
    buf3 = _make_zip({"hello.md": content, "extra.md": "# Extra"})
    _, report3 = await import_zip(
        session, space_id=space_id, zip_stream=buf3, label="third.zip"
    )
    assert len(report3.skipped) == 1, "逐文件幂等失效：未变更的文件被重新导入"
    assert len(report3.added) == 1
    assert len(report3.updated) == 0


@pytest.mark.asyncio
async def test_import_updates_changed_files(session: AsyncSession) -> None:
    """Changing file content should update the existing node."""
    space_id = await _create_space(session)
    buf1 = _make_zip({"doc.md": "# Original"})
    await import_zip(session, space_id=space_id, zip_stream=buf1, label="v1.zip")

    buf2 = _make_zip({"doc.md": "# Updated\nNew content"})
    _, report = await import_zip(session, space_id=space_id, zip_stream=buf2, label="v2.zip")
    assert len(report.updated) == 1
    assert len(report.added) == 0


@pytest.mark.asyncio
async def test_import_rejects_traversal_in_zip(session: AsyncSession) -> None:
    """A zip with traversal paths should fail the entire batch."""
    space_id = await _create_space(session)
    buf = _make_zip({"../../../etc/passwd": "evil"})
    batch, report = await import_zip(session, space_id=space_id, zip_stream=buf, label="evil.zip")
    assert batch.status.value == "failed"
    assert len(report.failed) > 0


@pytest.mark.asyncio
async def test_import_non_content_files_skipped(session: AsyncSession) -> None:
    """1.2: pictures are imported as assets; other non-content files skip."""
    space_id = await _create_space(session)
    buf = _make_zip({
        "readme.md": "# Readme",
        "image.png": b"\x89PNG".decode("latin-1"),
        "notes.txt": "plain text",
    })
    _, report = await import_zip(session, space_id=space_id, zip_stream=buf, label="mixed.zip")
    assert len(report.added) == 2  # readme.md + image.png (asset)
    assert len(report.skipped) == 1  # notes.txt


# ---------------------------------------------------------------------------
# Resource-exhaustion limits
# ---------------------------------------------------------------------------
#
# These limits are the reason a hostile upload cannot exhaust a small host. Each
# test shrinks the relevant constant with monkeypatch instead of building an
# archive at the real ceiling: a 200 MB or 5 000-entry fixture would make the
# suite slow for no added signal, and what actually needs proving is the
# AGGREGATION logic -- that a per-file check which every entry passes can still
# add up past a total.


def _make_deflated_zip(files: dict[str, bytes]) -> io.BytesIO:
    """Build an in-memory DEFLATED zip, for compression-ratio cases.

    ``_make_zip`` stores entries uncompressed, which always yields a ratio of 1
    and can therefore never trip the bomb check. Ratio tests need real
    compression, so they use this instead.
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    buf.seek(0)
    return buf


def test_extract_rejects_too_many_entries(
    tmp_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An archive with a huge entry count is refused before anything is read.

    :mod:`zipfile` builds one ``ZipInfo`` per entry on open, so entry count is a
    heap cost paid before extraction -- bounding it is what keeps a malformed
    upload from being an OOM on a small host.
    """
    from app.services import import_service

    monkeypatch.setattr(import_service, "_MAX_ENTRIES", 3)
    buf = _make_zip({f"n{i}.md": f"# {i}" for i in range(4)})

    with pytest.raises(BadRequest, match="条目数超出上限"):
        import_service.extract_zip_safe(buf, str(tmp_path))


def test_extract_allows_entries_at_the_limit(
    tmp_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The entry limit is inclusive, so a legitimate archive is not refused.

    Pairs with the test above to pin the comparison operator: if someone changes
    ``>`` to ``>=``, exactly one of the two fails.
    """
    from app.services import import_service

    monkeypatch.setattr(import_service, "_MAX_ENTRIES", 4)
    buf = _make_zip({f"n{i}.md": f"# {i}" for i in range(4)})

    entries = import_service.extract_zip_safe(buf, str(tmp_path))
    assert len(entries) == 4


def test_extract_rejects_oversized_single_file(
    tmp_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A single file over the cap now REFUSES the archive.

    This is a behaviour change worth pinning: the entry used to be silently
    skipped, with a comment claiming it was "reported as failed later" -- which no
    code ever did. A silent skip means the operator sees a successful import while
    a file they uploaded simply vanished.
    """
    from app.services import import_service

    monkeypatch.setattr(import_service, "_MAX_FILE_SIZE", 16)
    buf = _make_zip({"big.md": "x" * 64})

    with pytest.raises(BadRequest, match="文件过大"):
        import_service.extract_zip_safe(buf, str(tmp_path))


def test_extract_rejects_excessive_total_uncompressed(
    tmp_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Entries that each pass the per-file cap still cannot exceed the total.

    This is the limit the other two cannot provide: 10 000 entries of 50 MB each
    satisfy every individual check and aggregate to 500 GB. Without a total, the
    per-file cap is decorative against a split payload.
    """
    from app.services import import_service

    # Four 8-byte files = 32 bytes total, over a 24-byte ceiling. Each file is
    # individually well under the 16-byte per-file cap set here, so ONLY the total
    # check can catch this archive.
    monkeypatch.setattr(import_service, "_MAX_FILE_SIZE", 16)
    monkeypatch.setattr(import_service, "_MAX_TOTAL_UNCOMPRESSED", 24)
    buf = _make_zip({f"f{i}.md": "x" * 8 for i in range(4)})

    with pytest.raises(BadRequest, match="总量超出上限"):
        import_service.extract_zip_safe(buf, str(tmp_path))


def test_extract_rejects_compression_bomb(
    tmp_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bomb is refused by the TOTAL cap, before any byte is decompressed.

    The fixture is genuinely bomb-shaped: a million repeated bytes deflate to
    roughly 1 KB, so the archive is tiny on the wire and enormous once expanded.
    The ceiling is lowered to sit just under the declared size, which is what makes
    the assertion meaningful -- it proves the archive is refused on HEADER values
    alone. Asserting the extraction directory stayed empty is the part that really
    matters: a check that runs after decompression would pass this test while
    having already written a gigabyte to disk.
    """
    from app.services import import_service

    payload = b"A" * 1_000_000
    buf = _make_deflated_zip({"bomb.md": payload})

    # Confirm the fixture really is bomb-shaped, so the test cannot pass by
    # accident on a payload that happens to compress poorly.
    with zipfile.ZipFile(buf) as zf:
        info = zf.infolist()[0]
        assert info.compress_size < 5_000, "fixture is not compressible enough to be a bomb"
        assert info.file_size == len(payload)
    buf.seek(0)

    monkeypatch.setattr(import_service, "_MAX_TOTAL_UNCOMPRESSED", len(payload) - 1)

    with pytest.raises(BadRequest, match="总量超出上限"):
        import_service.extract_zip_safe(buf, str(tmp_path))

    # Refused pre-decompression: nothing reached the filesystem.
    assert list(tmp_path.iterdir()) == []


def test_extract_accepts_highly_compressible_legitimate_content(tmp_path: str) -> None:
    """Legitimate content that compresses well must NOT be refused.

    This is the regression guard for a check that was added and then removed. A
    per-entry compression-ratio ceiling sounds like a good bomb defence, but it
    rejects real exports: ``.base`` datasets, repeated table rows and changelogs
    all compress past 100x. The prose below compresses at almost exactly 100x, so
    under that ceiling this upload was refused -- and the archive was perfectly
    ordinary. The total-size cap is what stops bombs, and it does not care how
    compressible the content is.
    """
    from app.services import import_service

    realistic = ("# 极限与连续\n\n本节介绍极限的定义与性质。\n" * 200).encode()
    buf = _make_deflated_zip({"notes.md": realistic})

    with zipfile.ZipFile(buf) as zf:
        info = zf.infolist()[0]
        ratio = info.file_size // info.compress_size
        assert ratio >= 90, f"fixture must be highly compressible, got {ratio}x"
    buf.seek(0)

    entries = import_service.extract_zip_safe(buf, str(tmp_path))
    assert entries == ["notes.md"]
    # And the bytes really landed, intact.
    assert (tmp_path / "notes.md").read_bytes() == realistic


@pytest.mark.parametrize("name", ["run.sh", "tool.py", "shell.exe", "page.php", "x.dll"])
def test_extract_rejects_dangerous_extensions(tmp_path: str, name: str) -> None:
    """An executable or script refuses the WHOLE archive, not just that entry.

    Skipping it silently would be worse than refusing: the operator sees a
    successful import and never learns a hostile file was in the upload. A note
    export never legitimately contains these.
    """
    from app.services import import_service

    buf = _make_zip({"notes.md": "# ok", name: "payload"})

    with pytest.raises(BadRequest, match="危险文件类型"):
        import_service.extract_zip_safe(buf, str(tmp_path))


def test_extract_allows_ordinary_attachments(tmp_path: str) -> None:
    """Images and documents are not dangerous and must still be extracted.

    Guards against over-blocking: an Obsidian export legitimately carries PNG and
    PDF attachments, and refusing those would break normal imports.
    """
    from app.services import import_service

    buf = _make_zip(
        {
            "notes.md": "# ok",
            "img/diagram.png": "binary-ish",
            "doc/handout.pdf": "binary-ish",
        }
    )
    entries = import_service.extract_zip_safe(buf, str(tmp_path))
    assert len(entries) == 3


@pytest.mark.asyncio
async def test_import_of_a_malformed_zip_fails_cleanly(session: AsyncSession) -> None:
    """A corrupt or non-zip upload yields a failed batch, never an unhandled 500.

    ``BadZipFile`` comes from attacker-controlled input (a truncated upload), so it
    must be handled like a validation failure. Letting it escape would surface an
    internal error shape and leave the admin UI with no readable report.
    """
    space_id = await _create_space(session)
    buf = io.BytesIO(b"this is not a zip file at all")

    batch, report = await import_zip(
        session, space_id=space_id, zip_stream=buf, label="corrupt.zip"
    )

    assert batch.status.value == "failed"
    assert len(report.failed) == 1
    assert report.failed[0]["path"] == "<zip>"
    assert not report.added and not report.updated


@pytest.mark.asyncio
async def test_import_marks_batch_failed_for_a_rejected_archive(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refused archive produces a FAILED batch carrying the ``<zip>`` sentinel.

    That sentinel is the contract the upload route keys on to write an
    ``UPLOAD_REJECTED`` audit row, so it distinguishes a whole-archive security
    refusal from ordinary per-file import failures. Changing it silently would
    drop those audit rows.
    """
    from app.services import import_service

    space_id = await _create_space(session)
    monkeypatch.setattr(import_service, "_MAX_ENTRIES", 1)
    buf = _make_zip({"a.md": "# a", "b.md": "# b"})

    batch, report = await import_zip(
        session, space_id=space_id, zip_stream=buf, label="too-many.zip"
    )

    assert batch.status.value == "failed"
    assert len(report.failed) == 1
    assert report.failed[0]["path"] == "<zip>"
    assert "条目数超出上限" in report.failed[0]["reason"]
    # Nothing was imported.
    assert not report.added and not report.updated
