"""Import the two demo vaults, one per space, and self-check the graph (G1-G4).

WHAT THIS DOES
--------------
Walks ``vaultexample/`` and imports every book it finds as its OWN ``Space``,
reusing the production import pipeline rather than re-implementing one:

* a ``.zip`` goes through :func:`app.services.import_service.import_zip`, the
  exact path an admin upload takes (same bomb guards, same sha256 diffing, same
  ``UploadBatch`` record);
* a directory goes through :func:`import_from_directory` directly.

Both then run the full parse pipeline -- frontmatter, tags, wikilinks, property
values -- and ``search_vector`` fills itself, because it is a STORED generated
column over ``kb_bigram_tokenize(body)`` (migration 0002). Nothing here assigns
it, and nothing here needs to rebuild it: inserting the body is enough.

THE TWO GATES
-------------
**G2 idempotency.** A second run re-reads the same bytes, ``import_from_directory``
matches each ``(path, sha256)`` against the existing ``Node`` rows and skips every
one, and this script prints ``已导入，无变更``. Skipping is per FILE, not per book,
which is strictly better than a whole-archive hash: edit one chapter and only that
chapter is re-parsed.

**G2 connectivity.** After importing, the script prints 《两册书图谱连通性自检》 and
exits non-zero when either cross-book count is above zero:

* edges whose endpoints land in different spaces -- H3 refuses to create these,
  so any hit means the guard is broken;
* ``node_contents.cross_space_links`` entries -- the titles H3 refused, which is
  where a cross-book wikilink shows up in practice.

Both checks carry a POSITIVE CONTROL. "Zero" from a broken query and "zero" from
a clean corpus look identical, so each check also reports the same-space count
that must be non-zero for the zero to mean anything.

G3 ENVIRONMENT GATE
-------------------
``APP_ENV`` outside ``{development, dev, test, testing}`` exits 2 with ``[refused]``
before any database connection is opened. ``--force`` alone is NOT enough in
production: the run also demands the confirmation phrase on a TTY, so a cron job
or a container entrypoint cannot import books by accident (G4: production books
come from the admin console only).

Run from the repository root::

    python scripts/seed_demo_vault.py
    python scripts/seed_demo_vault.py --vault vaultexample --verbose
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import sys
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import aliased  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.models.enums import SpaceVisibility  # noqa: E402
from app.models.link import Link  # noqa: E402
from app.models.node import Node, NodeContent  # noqa: E402
from app.models.space import Space  # noqa: E402
from app.models.tag import NodeTag  # noqa: E402
from app.services.import_service import (  # noqa: E402
    ImportReport,
    import_from_directory,
    import_zip,
)

#: Where the two demo books live. G4 keeps this out of the production image's
#: import path; nothing in ``deploy/`` or any entrypoint references this script.
VAULT_ROOT: Final[Path] = ROOT / "vaultexample"

#: G3 allow-list. An allow-list fails closed: an unset or misspelled ``APP_ENV``
#: is refused rather than treated as development.
#:
#: Only ``development`` is a value ``Settings.app_env`` accepts -- it is
#: ``Literal["development", "staging", "production"]``. The three shorter aliases
#: are accepted HERE because G3 says the script must work in "dev/test" and
#: because ``seed_test_users.py`` already advertises the same list; :func:`_resolve_app_env`
#: maps them onto ``development`` before the settings are loaded. Without that
#: mapping the gate would wave the run through and ``get_settings()`` would then
#: raise a pydantic ValidationError, which reads as a crash rather than as a
#: refusal. (``seed_test_users.py`` still has that latent flaw; see the handoff.)
ALLOWED_ENVS: Final[frozenset[str]] = frozenset(
    {"development", "dev", "test", "testing"}
)

#: Alias -> the one non-production value ``Settings.app_env`` accepts. ``staging``
#: is deliberately absent: like production it is refused outright, so a staging
#: box cannot pick up demo books by inheriting a dev-ish name.
ENV_ALIASES: Final[dict[str, str]] = {
    "dev": "development",
    "test": "development",
    "testing": "development",
}

#: Space slugs are derived, not hand-maintained. Both book names are pure Chinese
#: and ``Space.slug`` is documented as a URL-safe route identifier, so the slug is
#: a stable hash of the name. Stability is what makes the script idempotent: the
#: same book resolves to the same space on every run, instead of creating a second
#: one and silently splitting the corpus across two libraries.
SLUG_PREFIX: Final[str] = "demo-vault-"

#: Phrase the operator must type for a production run. Deliberately long enough
#: that nobody types it by reflex.
CONFIRM_PHRASE: Final[str] = "YES-IMPORT-DEMO-VAULT"

#: Extensions the importer treats as content. Mirrors
#: ``import_service._CONTENT_EXTENSIONS``; anything else is reported as skipped.
CONTENT_EXTENSIONS: Final[frozenset[str]] = frozenset({".md", ".base"})

#: The exact string G2 requires on a no-op second run. Printed verbatim so a
#: caller can assert on it.
NO_CHANGE_PHRASE: Final[str] = "已导入，无变更"

#: Probe words for the search-vector check, one per book's subject matter. Any
#: hit proves ``kb_bigram_tokenize`` ran; a CJK corpus cannot be checked with an
#: English word.
SEARCH_PROBES: Final[tuple[str, ...]] = ("极限", "导数", "积分")


@dataclass(slots=True)
class BookStats:
    """Import outcome and post-import counts for one book.

    Attributes:
        name: book name, taken from the zip stem or directory name.
        slug: the space slug it was imported into.
        space_id: the space's id.
        source_kind: ``zip`` or ``dir``.
        added: newly created documents.
        updated: documents whose sha256 changed.
        skipped: unchanged documents (plus any non-content file).
        failed: ``(path, reason)`` pairs.
        nodes: total document rows in the space afterwards.
        wikilinks: total ``links`` rows whose ``dst_id`` resolved.
        wikilinks_dangling: ``links`` rows left unresolved (``dst_id IS NULL``).
        tags: distinct tag names used in the space.
        tag_rows: ``node_tags`` associations.
        indexed: documents whose ``search_vector`` is non-null.
        search_hits: documents matched by the probe queries.
        unchanged: True when this run created and updated nothing.
    """

    name: str
    slug: str
    space_id: uuid.UUID
    source_kind: str
    added: int = 0
    updated: int = 0
    skipped: int = 0
    failed: list[dict[str, str]] = field(default_factory=list)
    nodes: int = 0
    wikilinks: int = 0
    wikilinks_dangling: int = 0
    tags: int = 0
    tag_rows: int = 0
    indexed: int = 0
    search_hits: int = 0
    unchanged: bool = False

    @property
    def changed(self) -> bool:
        """Whether this run wrote any document content.

        Returns:
            bool: True when something was added or updated.
        """
        return bool(self.added or self.updated)


@dataclass(slots=True)
class ConnectivityReport:
    """Result of the G2 cross-book self-check.

    Attributes:
        cross_edges: links whose endpoints sit in different spaces.
        same_space_edges: the positive control for ``cross_edges``.
        refused_titles: ``cross_space_links`` entries across both books.
        nodes_without_refusals: the positive control for ``refused_titles``.
        dangling: unresolved links, reported for context (not a gate failure).
    """

    cross_edges: int = 0
    same_space_edges: int = 0
    refused_titles: int = 0
    nodes_without_refusals: int = 0
    dangling: int = 0

    @property
    def passed(self) -> bool:
        """Whether G2 is satisfied.

        Zero alone is not enough: if the positive control is also zero the query
        is measuring nothing, which is a broken check rather than a clean corpus.

        Returns:
            bool: True when both cross-book counts are zero AND the control is
            non-zero.
        """
        return (
            self.cross_edges == 0
            and self.refused_titles == 0
            and self.same_space_edges > 0
        )


# ---------------------------------------------------------------------------
# G3 environment gate
# ---------------------------------------------------------------------------


#: Refusal used whenever the confirmation cannot be read from a human. Shared by
#: both paths in :func:`environment_gate` so the wording cannot drift between them.
_NO_TTY_REFUSAL: Final[str] = (
    "已加 --force，但读不到人在终端输入的确认，已取消，未写入任何数据。\n"
    "  生产环境导入示例书必须有人在终端二次确认；无人值守的入口（cron、\n"
    "  容器 entrypoint、重定向了标准输入的调用）一律不得导入，生产书籍由\n"
    "  管理员后台上传（G4）。"
)


def environment_gate(
    app_env: str | None = None, *, force: bool = False
) -> str | None:
    """Decide whether this run may import anything (G3).

    Reads ``APP_ENV`` directly rather than the parsed settings object, for the
    same reason ``seed_test_users.py`` does: under ``APP_ENV=production`` with
    development credentials ``get_settings()`` raises "production config
    rejected" first, and the operator would see a configuration error instead of
    the clear statement that this script refuses to run. It also means the gate
    cannot be defeated by a broken config and never needs a valid ``SECRET_KEY``.

    ``--force`` is necessary but NOT sufficient outside dev/test: the confirmation
    phrase must also be typed on a terminal. There is deliberately NO flag that
    supplies the confirmation, because in an allowed environment this function
    returns before ever asking -- so the only run where such a flag could take
    effect is an unattended production one, which is exactly what G4 forbids. A
    flag whose sole reachable effect is to defeat the gate is a back door.

    Args:
        app_env: environment name; defaults to the ``APP_ENV`` variable.
        force: whether ``--force`` was passed.

    Returns:
        str | None: a refusal message, or None when the run may proceed.
    """
    resolved = (
        app_env if app_env is not None else os.environ.get("APP_ENV", "")
    ).strip().lower()
    if resolved in ALLOWED_ENVS:
        return None
    if not force:
        return (
            f"seed_demo_vault 拒绝在 APP_ENV={resolved or '(未设置)'} 下执行。\n"
            "  两册示例书只允许在 development / test 环境导入；生产环境的书籍\n"
            "  一律由管理员后台上传（G4）。若确实要在本环境导入，请加 --force，\n"
            f"  并在交互提示中输入 {CONFIRM_PHRASE} 二次确认。"
        )
    if not sys.stdin.isatty():
        return _NO_TTY_REFUSAL
    print(
        f"⚠️  即将在 APP_ENV={resolved or '(未设置)'} 下导入两册示例书。\n"
        "    这会写入 spaces / nodes / node_contents / tags / links 等表。\n"
        f"    确认请输入 {CONFIRM_PHRASE} ：",
        end="",
        flush=True,
    )
    try:
        answer = input().strip()
    except EOFError:
        # Reached when stdin LOOKS like a terminal but yields no input. On
        # Windows ``isatty()`` returns True for the NUL device, so a run started
        # with stdin redirected to /dev/null arrives here instead of at the check
        # above. Same refusal either way, and the message has to carry the G4
        # reason: an operator reading only this line must learn that unattended
        # entry points may not import demo books, not merely that input ran out.
        return _NO_TTY_REFUSAL
    if answer != CONFIRM_PHRASE:
        return "确认短语不匹配，已取消，未写入任何数据。"
    return None


def normalize_app_env() -> str:
    """Rewrite an accepted ``APP_ENV`` alias to the value Settings will take.

    ``Settings.app_env`` is ``Literal["development", "staging", "production"]``,
    so the ``dev`` / ``test`` / ``testing`` names G3 allows would pass the gate
    and then blow up inside ``get_settings()`` with a pydantic ValidationError --
    a crash, not a refusal. Mapping them here is what makes "allowed" mean
    "actually runs". Called after the gate, never before it, so the gate still
    sees the name the operator set.

    Returns:
        str: the canonical value now in the environment.
    """
    current = os.environ.get("APP_ENV", "").strip().lower()
    canonical = ENV_ALIASES.get(current, current)
    if canonical and canonical != current:
        os.environ["APP_ENV"] = canonical
    return canonical


# ---------------------------------------------------------------------------
# Book discovery and space naming
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class BookSource:
    """One discovered book and where its bytes are.

    Attributes:
        name: display name (zip stem or directory name).
        kind: ``zip`` or ``dir``.
        path: the zip file or the directory root.
    """

    name: str
    kind: str
    path: Path


def discover_books(vault_root: Path) -> list[BookSource]:
    """Find every book under *vault_root*, in a stable order.

    Accepts both shapes G1 requires. Zips and directories may be mixed, and a
    book whose name collides across the two forms is imported once (the zip
    wins), because two spaces for one book is the split-corpus failure this
    script exists to avoid.

    Args:
        vault_root: the ``vaultexample`` directory.

    Returns:
        list[BookSource]: sorted by name.

    Raises:
        SystemExit: the root is missing, or holds no books at all.
    """
    if not vault_root.is_dir():
        raise SystemExit(f"[error] vault 根目录不存在：{vault_root}")

    found: dict[str, BookSource] = {}
    for entry in sorted(vault_root.iterdir()):
        if entry.name.startswith("."):
            continue
        if entry.is_dir():
            if not any(
                p.suffix.lower() in CONTENT_EXTENSIONS for p in entry.rglob("*")
            ):
                continue
            found.setdefault(entry.name, BookSource(entry.name, "dir", entry))
        elif entry.suffix.lower() == ".zip":
            found[entry.stem] = BookSource(entry.stem, "zip", entry)

    if not found:
        raise SystemExit(
            f"[error] {vault_root} 下没有找到任何知识库（既无含 .md 的子目录也无 .zip）。"
        )
    return sorted(found.values(), key=lambda b: b.name)


def slug_for(name: str) -> str:
    """Derive a stable, URL-safe slug from a book name.

    Both book names are pure Chinese and ``Space.slug`` is a route identifier, so
    the name cannot be used verbatim. A hash of the name is used instead of a
    hand-maintained mapping table: it needs no upkeep when a third book is added,
    and -- the part that matters -- the same name always yields the same slug,
    which is what lets a second run find the existing space instead of creating a
    duplicate.

    Args:
        name: the book name.

    Returns:
        str: ``demo-vault-`` followed by 12 hex characters.
    """
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:12]
    return f"{SLUG_PREFIX}{digest}"


async def ensure_space(
    session: AsyncSession, *, name: str, slug: str
) -> tuple[Space, bool]:
    """Return the space for *slug*, creating it when absent.

    Looked up by slug and not by name: the slug is the derived, collision-free
    key, while a display name may legitimately be renamed by an operator later.
    Keying on the name would then create a second space for the same book.

    Args:
        session: database session.
        name: display name for a newly created space.
        slug: the stable identifier.

    Returns:
        tuple[Space, bool]: the space and whether this call created it.
    """
    existing = (
        await session.execute(select(Space).where(Space.slug == slug))
    ).scalar_one_or_none()
    if existing is not None:
        return existing, False

    space = Space(
        id=uuid.uuid4(),
        name=name,
        slug=slug,
        description=f"开发期示例书（scripts/seed_demo_vault.py 导入）：{name}",
        visibility=SpaceVisibility.LICENSED,
        protection_level=False,
        # owner_id stays NULL on purpose: this script must not depend on
        # create_admin.py having run, and Space.owner_id is nullable with
        # ON DELETE SET NULL. A seeded book with no owner is still readable by
        # any licence that lists the space.
        owner_id=None,
        sort_order=0,
    )
    session.add(space)
    await session.flush()
    return space, True


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------


def _directory_import_root(book: BookSource) -> tuple[str, list[str]]:
    """Build the ``(root_dir, entries)`` pair for a directory book.

    The paths MUST match what the zip path stores, because ``import_from_directory``
    keys idempotency on ``(space_id, Node.path)``. The two forms otherwise diverge:
    ``import_zip`` extracts into a temp dir and passes entries that still carry the
    archive's top-level folder (``微积分上/00-Dashboard/x.md``), while a directory
    book rooted at the book folder would yield ``00-Dashboard/x.md``. Measured on
    the real corpus: 47 entries, zero overlap. Import the same book once as a zip
    and once as a directory and you get 47 duplicate nodes -- and worse, the second
    import never sees the first, so ``Node.path`` uniqueness hides the split until
    the graph and tag counts silently double.

    Anchoring at the book's PARENT and prefixing every entry with the book name
    makes the directory form produce exactly the zip form's paths. Both books'
    archives carry a single top-level folder equal to their stem, so the prefix is
    the book name in either case.

    Non-content files are included so ``import_from_directory`` records them as
    skipped, matching the zip path: ``extract_zip_safe`` returns every entry it
    wrote and the importer classifies them. Filtering here instead would make the
    two forms report different skip counts for the same corpus.

    Args:
        book: a ``dir``-kind source.

    Returns:
        tuple[str, list[str]]: the extraction-equivalent root and the sorted,
        book-name-prefixed relative paths.
    """
    root = book.path.parent
    prefix = book.path.name
    entries = sorted(
        f"{prefix}/{p.relative_to(book.path).as_posix()}"
        for p in book.path.rglob("*")
        if p.is_file()
    )
    return str(root), entries


async def import_book(
    session: AsyncSession, *, book: BookSource, space: Space
) -> ImportReport:
    """Import one book into *space* through the production pipeline.

    Args:
        session: database session.
        book: the discovered source.
        space: the target space.

    Returns:
        ImportReport: per-file outcomes.

    Raises:
        SystemExit: a zip could not be read at all.
    """
    if book.kind == "zip":
        # The full production path: bomb guards, path-traversal checks, sha256
        # diffing and the UploadBatch record an admin would see in the console.
        try:
            with open(book.path, "rb") as stream:
                _batch, report = await import_zip(
                    session,
                    space_id=space.id,
                    zip_stream=stream,
                    label=f"seed_demo_vault: {book.path.name}",
                )
        except OSError as exc:
            raise SystemExit(f"[error] 无法读取 {book.path}：{exc}") from exc
        return report

    # Directory form. No UploadBatch row is written: ``UploadSource`` has only
    # zip/git/single, and recording a directory import as ``zip`` would tell the
    # console a lie. Adding a ``dir`` member needs a migration plus a parity-test
    # update, which is out of scope for a dev seed script.
    root_dir, entries = _directory_import_root(book)
    return await import_from_directory(
        session,
        space_id=space.id,
        root_dir=root_dir,
        entries=entries,
    )


# ---------------------------------------------------------------------------
# Post-import measurement
# ---------------------------------------------------------------------------


async def measure_book(session: AsyncSession, *, space_id: uuid.UUID) -> dict[str, int]:
    """Count what actually landed in the database for one space.

    Counted from the database rather than summed from the import report, because
    the report describes what THIS run did while the operator needs to know what
    the space now holds -- on a second run the report says "nothing changed" and
    only the database can say how many documents are there.

    Args:
        session: database session.
        space_id: the space to measure.

    Returns:
        dict[str, int]: the counters listed on :class:`BookStats`.
    """
    nodes = await session.scalar(
        select(func.count()).select_from(Node).where(Node.space_id == space_id)
    )

    resolved = await session.scalar(
        select(func.count())
        .select_from(Link)
        .join(Node, Node.id == Link.src_id)
        .where(Node.space_id == space_id, Link.dst_id.isnot(None))
    )
    dangling = await session.scalar(
        select(func.count())
        .select_from(Link)
        .join(Node, Node.id == Link.src_id)
        .where(Node.space_id == space_id, Link.dst_id.is_(None))
    )

    tag_rows = await session.scalar(
        select(func.count())
        .select_from(NodeTag)
        .join(Node, Node.id == NodeTag.node_id)
        .where(Node.space_id == space_id)
    )
    tags = await session.scalar(
        select(func.count(func.distinct(NodeTag.tag_name)))
        .select_from(NodeTag)
        .join(Node, Node.id == NodeTag.node_id)
        .where(Node.space_id == space_id)
    )

    indexed = await session.scalar(
        select(func.count())
        .select_from(NodeContent)
        .join(Node, Node.id == NodeContent.node_id)
        .where(Node.space_id == space_id, NodeContent.search_vector.isnot(None))
    )

    # Real full-text probes, not just a non-null column check: a tsvector can be
    # non-null and still be empty, and only an actual match proves the bigram
    # tokenizer ran over CJK text.
    search_hits = 0
    for word in SEARCH_PROBES:
        tsquery = func.websearch_to_tsquery("simple", func.kb_bigram_tokenize(word))
        hits = await session.scalar(
            select(func.count())
            .select_from(Node)
            .join(NodeContent, NodeContent.node_id == Node.id)
            .where(
                Node.space_id == space_id,
                NodeContent.search_vector.op("@@")(tsquery),
            )
        )
        search_hits = max(search_hits, int(hits or 0))

    return {
        "nodes": int(nodes or 0),
        "wikilinks": int(resolved or 0),
        "wikilinks_dangling": int(dangling or 0),
        "tags": int(tags or 0),
        "tag_rows": int(tag_rows or 0),
        "indexed": int(indexed or 0),
        "search_hits": search_hits,
    }


async def check_connectivity(
    session: AsyncSession, *, space_ids: list[uuid.UUID]
) -> ConnectivityReport:
    """Run the G2 cross-book self-check.

    Two independent counts, because they fail for different reasons:

    * **cross-space edges.** ``_replace_links`` only ever resolves a target inside
      the source's own space, so H3 makes such an edge unrepresentable. A non-zero
      count means the guard itself is broken, not that a book is badly written.
    * **refused titles.** ``cross_space_links`` is where H3 puts a link whose
      target exists in ANOTHER book. This is the count that goes non-zero when two
      books genuinely share a title, and it is the one the probe report predicted
      as zero.

    Each comes with a positive control measuring the same join in the passing
    direction. Without it, a typo in the join condition returns zero for both and
    the gate reports a clean corpus that was never actually measured.

    Args:
        session: database session.
        space_ids: the spaces that make up "the two books".

    Returns:
        ConnectivityReport: counts and the pass verdict.
    """
    report = ConnectivityReport()
    if not space_ids:
        return report

    dst_node = aliased(Node)

    cross = await session.scalar(
        select(func.count())
        .select_from(Link)
        .join(Node, Node.id == Link.src_id)
        .join(dst_node, dst_node.id == Link.dst_id)
        .where(
            Node.space_id.in_(space_ids),
            Node.space_id != dst_node.space_id,
        )
    )
    same = await session.scalar(
        select(func.count())
        .select_from(Link)
        .join(Node, Node.id == Link.src_id)
        .join(dst_node, dst_node.id == Link.dst_id)
        .where(
            Node.space_id.in_(space_ids),
            Node.space_id == dst_node.space_id,
        )
    )
    report.cross_edges = int(cross or 0)
    report.same_space_edges = int(same or 0)

    refused = await session.scalar(
        select(func.coalesce(func.sum(func.jsonb_array_length(NodeContent.cross_space_links)), 0))
        .select_from(NodeContent)
        .join(Node, Node.id == NodeContent.node_id)
        .where(Node.space_id.in_(space_ids))
    )
    clean = await session.scalar(
        select(func.count())
        .select_from(NodeContent)
        .join(Node, Node.id == NodeContent.node_id)
        .where(
            Node.space_id.in_(space_ids),
            func.jsonb_array_length(NodeContent.cross_space_links) == 0,
        )
    )
    report.refused_titles = int(refused or 0)
    report.nodes_without_refusals = int(clean or 0)

    report.dangling = await session.scalar(
        select(func.count())
        .select_from(Link)
        .join(Node, Node.id == Link.src_id)
        .where(Node.space_id.in_(space_ids), Link.dst_id.is_(None))
    ) or 0
    return report


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


#: Display width of the book-name column. Every name here is Chinese, so the
#: column is sized in TERMINAL COLUMNS via :func:`_pad`, not characters.
_NAME_W: Final[int] = 30


def _table_row(name: str, cells: tuple[int, ...], tail: str = "") -> str:
    """Render one stats row with an aligned name column.

    Args:
        name: book name, padded to :data:`_NAME_W`.
        cells: right-aligned numeric columns.
        tail: optional trailing text.

    Returns:
        str: the formatted row.
    """
    body = " ".join(f"{c:>6}" for c in cells)
    return f"{_pad(name, _NAME_W)} {body}{tail}"


def print_stats(stats: list[BookStats], *, verbose: bool) -> None:
    """Print the G1 import statistics table.

    Args:
        stats: per-book outcomes.
        verbose: also list every failed path.
    """
    print("\n=== 导入统计（G1）===")
    head = _table_row("书（space）", (0, 0, 0, 0))
    header = f"{_pad('书（space）', _NAME_W)} {'新增':>6} {'更新':>6} {'跳过':>6} {'失败':>6}"
    rule = "-" * len(head)
    print(header)
    print(rule)
    for s in stats:
        print(_table_row(s.name, (s.added, s.updated, s.skipped, len(s.failed))))
    print(rule)
    print(
        _table_row(
            "合计",
            (
                sum(s.added for s in stats),
                sum(s.updated for s in stats),
                sum(s.skipped for s in stats),
                sum(len(s.failed) for s in stats),
            ),
        )
    )

    print("\n=== 落库结果（从数据库实测，非报告累加）===")
    print(
        f"{_pad('书（space）', _NAME_W)} {'文档':>6} {'建链':>6} {'悬空':>6} "
        f"{'标签':>6} {'已索引':>6} {'检索命中':>6}"
    )
    for s in stats:
        print(
            _table_row(
                s.name,
                (
                    s.nodes,
                    s.wikilinks,
                    s.wikilinks_dangling,
                    s.tags,
                    s.indexed,
                    s.search_hits,
                )
            )
        )
    total_links = sum(s.wikilinks + s.wikilinks_dangling for s in stats)
    print(f"\nwikilink 合计（含悬空）：{total_links}")
    print(f"标签合计（各册去重相加）：{sum(s.tags for s in stats)}，"
          f"node_tags 关联 {sum(s.tag_rows for s in stats)} 条")

    for s in stats:
        print(f"  space: {s.name}  slug={s.slug}  id={s.space_id}")

    if verbose:
        for s in stats:
            for item in s.failed:
                print(f"  [failed] {s.name}: {item.get('path')} — {item.get('reason')}")
    elif any(s.failed for s in stats):
        print("  （有失败条目，加 --verbose 查看清单）")


def _pad(text: str, width: int) -> str:
    """Pad *text* to a fixed DISPLAY width.

    ``str.ljust`` counts characters, but a CJK character occupies two terminal
    columns, so a hand-spaced Chinese table comes out ragged -- every book name
    here is Chinese. Width is computed with ``east_asian_width`` (W and F count
    double) so the columns actually line up where the operator reads them.

    Args:
        text: the string to pad.
        width: target display width in columns.

    Returns:
        str: *text* followed by enough spaces to reach *width*. Never truncated:
        a cut-off book name is worse than a shifted column, since the name is the
        row's identity.
    """
    used = sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)
    return text + " " * max(0, width - used)


def _row(label: str, value: int, want: str) -> str:
    """Render one labelled metric line.

    Args:
        label: what was measured.
        value: the measured count.
        want: the acceptance condition, e.g. ``= 0``.

    Returns:
        str: the formatted line.
    """
    return f"{_pad(label, 44)}: {value:>6}   要求 {want}"


def print_connectivity(report: ConnectivityReport) -> bool:
    """Print 《两册书图谱连通性自检》 and return the verdict (G2).

    Args:
        report: the measured counts.

    Returns:
        bool: True when the gate passed.
    """
    print("\n=== 《两册书图谱连通性自检》（G2 门禁）===")
    print(_row("跨书 links 边数（src 与 dst 不同 space）", report.cross_edges, "= 0"))
    print(_row("  正对照 同书 links 边数", report.same_space_edges, "> 0"))
    print(_row("跨书被拒标题数（cross_space_links 合计）", report.refused_titles, "= 0"))
    print(_row("  正对照 无被拒标题的文档数", report.nodes_without_refusals, "> 0"))
    print(_pad("悬空链接数（dst_id IS NULL，仅告知不判失败）", 44)
          + f": {report.dangling:>6}")

    if report.cross_edges != 0:
        print("\nFAIL  跨书 wikilink 数非 0，按 G2 直接判失败（书籍内容串味）。")
        return False
    if report.refused_titles != 0:
        print("\nFAIL  存在被 H3 拒绝的跨书标题，按 G2 判失败。")
        return False
    if report.same_space_edges == 0:
        print("\nFAIL  正对照为 0：同书内一条边都没有，"
              "说明上面的 0 不可信（查询或建链坏了）。")
        return False
    if report.nodes_without_refusals == 0:
        print("\nFAIL  正对照为 0：没有任何文档参与统计，跨书数为 0 无意义。")
        return False
    print("\nPASS  跨书 wikilink 数为 0，且两个正对照均非 0（该 0 可信）。")
    return True


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


async def run_import(
    session: AsyncSession, *, books: list[BookSource], verbose: bool
) -> tuple[list[BookStats], ConnectivityReport]:
    """Import every book, then measure and self-check.

    Args:
        session: database session; the caller owns the commit boundary.
        books: discovered sources.
        verbose: print per-file detail.

    Returns:
        tuple: per-book stats and the connectivity report.
    """
    stats: list[BookStats] = []
    space_ids: list[uuid.UUID] = []

    for book in books:
        slug = slug_for(book.name)
        space, created = await ensure_space(session, name=book.name, slug=slug)
        space_ids.append(space.id)

        report = await import_book(session, book=book, space=space)
        await session.flush()

        counts = await measure_book(session, space_id=space.id)
        entry = BookStats(
            name=book.name,
            slug=slug,
            space_id=space.id,
            source_kind=book.kind,
            added=len(report.added),
            updated=len(report.updated),
            skipped=len(report.skipped),
            failed=list(report.failed),
            unchanged=not (report.added or report.updated or report.failed),
            **counts,
        )
        stats.append(entry)

        if verbose:
            for path in report.added[:20]:
                print(f"  [added] {book.name}: {path}")

        if entry.unchanged:
            # Deliberately NOT the G2 phrase. ``NO_CHANGE_PHRASE`` is the overall
            # verdict G2 requires and the acceptance script asserts on it, so
            # reusing it per book made "one book changed, one did not" print the
            # all-clear -- and a gate string that can appear while a gate is
            # failing is not a gate string. Per-book wording states the counts
            # instead.
            print(
                f"[{book.name}] 本册无变更，跳过 {entry.skipped}"
                f"（文档 {entry.nodes} 篇、建链 {entry.wikilinks} 条保持不变）"
            )
        else:
            print(
                f"[{book.name}] 新增 {entry.added}、更新 {entry.updated}、"
                f"跳过 {entry.skipped}、失败 {len(entry.failed)}"
                + ("" if created else "（space 已存在，增量合并）")
            )

    connectivity = await check_connectivity(session, space_ids=space_ids)
    return stats, connectivity


def _parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse command-line arguments.

    Args:
        argv: arguments after the program name.

    Returns:
        argparse.Namespace: vault root and the run flags.
    """
    parser = argparse.ArgumentParser(
        description="Import vaultexample/ books as separate spaces (G1-G4).",
    )
    parser.add_argument(
        "--vault",
        default=str(VAULT_ROOT),
        help="vault root holding one zip or one directory per book",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="allow a run outside dev/test (still requires the typed confirmation)",
    )
    # Deliberately no --assume-yes / --yes: see environment_gate. In an allowed
    # environment the gate returns before asking, so such a flag could only ever
    # take effect on an unattended production run -- precisely the path G4
    # forbids. Tests exercise the refusal by running without a TTY, which needs
    # no flag.
    parser.add_argument(
        "--verbose", "-v", action="store_true", help="list added and failed paths"
    )
    return parser.parse_args(argv)


async def _run(args: argparse.Namespace) -> int:
    """Open a session, import, report and gate.

    Args:
        args: parsed arguments.

    Returns:
        int: process exit code. 0 on success, 1 when the G2 gate failed or a book
        could not be imported.
    """
    books = discover_books(Path(args.vault))
    print(f"发现 {len(books)} 册书：" + "、".join(b.name for b in books))

    settings = get_settings()
    engine = create_async_engine(settings.sqlalchemy_url, poolclass=NullPool)
    factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
    )
    exit_code = 0
    try:
        async with factory() as session:
            stats, connectivity = await run_import(
                session, books=books, verbose=args.verbose
            )
            # Commit only after the gate has been measured on the same session:
            # a failed gate still leaves the import in place (the books are not
            # harmful, the cross-book links are), so the operator can inspect them
            # rather than re-import from scratch. The non-zero exit is the signal.
            await session.commit()
    finally:
        await engine.dispose()

    print_stats(stats, verbose=args.verbose)
    if not print_connectivity(connectivity):
        exit_code = 1

    if all(s.unchanged for s in stats) and exit_code == 0:
        print(f"\n{NO_CHANGE_PHRASE}")
    return exit_code


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: arguments after the program name; defaults to ``sys.argv[1:]``.

    Returns:
        int: 2 when the environment gate refused, 1 when the run failed the G2
        gate, else 0. Distinct codes so a caller can tell "refused to run" from
        "ran and found cross-book links".
    """
    args = _parse_args(sys.argv[1:] if argv is None else argv)

    refused = environment_gate(force=args.force)
    if refused is not None:
        print(f"[refused] {refused}", file=sys.stderr)
        return 2

    # AFTER the gate, so the gate still judges the name the operator actually
    # set; before ``get_settings()``, so an allowed alias cannot reach pydantic
    # and turn a permitted run into a ValidationError.
    normalize_app_env()

    try:
        return asyncio.run(_run(args))
    except SystemExit as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
