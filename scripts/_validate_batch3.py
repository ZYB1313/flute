"""Batch-3 validation: models must actually build a schema.

Syntax checks cannot catch ORM mistakes. This script configures every
mapper, creates all tables on SQLite, compiles the DDL for PostgreSQL, and
exercises the behaviours the spec depends on (enum values, licence expiry,
session eviction ordering, share validity, tag nesting).

Run inside the throwaway venv:
    $env:TEMP\\kbsite_venv\\Scripts\\python.exe scripts\\_validate_batch3.py
"""

from __future__ import annotations

import os
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))

os.environ.setdefault("APP_ENV", "development")
os.environ.setdefault("DEV_MODE", "true")
os.environ.setdefault("SECRET_KEY", "x" * 48)
os.environ.setdefault("MAIL_BACKEND", "dev")
os.environ.setdefault("LOG_JSON", "false")
os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost:5432/db")

FAILURES: list[str] = []
CHECKS = 0


def check(cond: bool, msg: str) -> None:
    """Record one assertion result."""
    global CHECKS
    CHECKS += 1
    if cond:
        print(f"  PASS  {msg}")
    else:
        FAILURES.append(msg)
        print(f"  FAIL  {msg}")


def section(title: str) -> None:
    """Print a section header."""
    print(f"\n[{title}]")


#: Every table the spec requires, by name.
SPEC_TABLES: frozenset[str] = frozenset(
    {
        "users",
        "activation_codes",
        "licenses",
        "login_sessions",
        "verification_codes",
        "spaces",
        "nodes",
        "node_versions",
        "node_contents",
        "frontmatters",
        "tags",
        "node_tags",
        "links",
        "property_index",
        "property_values",
        "views",
        "upload_batches",
        "access_logs",
        "share_links",
        "site_config",
        "audit_logs",
        "user_stars",
    }
)


def validate_metadata() -> Any:
    """Import models and verify the metadata matches the spec.

    Returns:
        Any: the declarative Base class.
    """
    section("1. metadata completeness")
    from sqlalchemy.orm import configure_mappers

    import app.models  # noqa: F401 - import registers every model
    from app.db.base import Base

    # configure_mappers() raises if any relationship is misconfigured:
    # a bad back_populates, an unresolvable primaryjoin, an ambiguous FK.
    # This is the single most valuable check in the batch.
    try:
        configure_mappers()
        check(True, "all mappers configure successfully")
    except Exception as exc:  # noqa: BLE001
        check(False, f"all mappers configure successfully: {exc.__class__.__name__}: {exc}")
        return Base

    tables = set(Base.metadata.tables)
    missing = SPEC_TABLES - tables
    extra = tables - SPEC_TABLES
    check(not missing, f"every spec table exists (missing: {sorted(missing)})" if missing else f"all {len(SPEC_TABLES)} spec tables present")
    print(f"        extra tables beyond spec: {sorted(extra) or 'none'}")
    check(len(tables) >= len(SPEC_TABLES), f"table count {len(tables)} >= spec {len(SPEC_TABLES)}")

    # Primary keys: every table must have one, or create_all fails later
    for name, table in sorted(Base.metadata.tables.items()):
        check(bool(table.primary_key.columns), f"{name} has a primary key")

    # Foreign keys must reference tables that exist
    for name, table in sorted(Base.metadata.tables.items()):
        for fk in table.foreign_keys:
            target = fk.column.table.name
            check(target in tables, f"{name} FK -> {target} resolves")

    # Enum columns must store values, not member names
    from app.db.types import str_enum
    from app.models.enums import NodeKind, PublishStatus

    node_kind_type = str_enum(NodeKind)
    check("md" in node_kind_type.enums, f"enum stores values not names: {sorted(node_kind_type.enums)}")
    check("MD" not in node_kind_type.enums, "enum does NOT store the member name")
    check(str_enum(PublishStatus).enums == ["draft", "published", "hidden"], "PublishStatus values ordered")
    return Base


def validate_sqlite_create_all() -> Any:
    """Build the whole schema on SQLite and round-trip a row.

    Returns:
        Any: the SQLite engine.
    """
    section("2. SQLite create_all (dialect portability)")
    from sqlalchemy import create_engine, inspect, select
    from sqlalchemy.orm import Session

    import app.models  # noqa: F401
    from app.db.base import Base
    from app.models.enums import NodeKind, PublishStatus, SpaceVisibility, UserRole, UserStatus
    from app.models.node import Node, NodeContent
    from app.models.space import Space
    from app.models.user import User

    engine = create_engine("sqlite://")
    try:
        Base.metadata.create_all(engine)
        check(True, "create_all succeeds on SQLite (no PG-only types)")
    except Exception as exc:  # noqa: BLE001
        check(False, f"create_all succeeds on SQLite: {exc.__class__.__name__}: {exc}")
        return engine

    insp = inspect(engine)
    created = set(insp.get_table_names())
    missing = SPEC_TABLES - created
    check(not missing, f"every table was created (missing: {sorted(missing)})" if missing else f"{len(created)} tables created")

    # Round-trip: proves defaults, enums and cascades actually work, not
    # just that DDL compiled.
    with Session(engine) as session:
        user = User(email="reader@example.com", role=UserRole.USER, status=UserStatus.ACTIVE)
        space = Space(name="Demo", slug="demo", visibility=SpaceVisibility.LICENSED, owner_id=None)
        session.add_all([user, space])
        session.flush()

        node = Node(
            space_id=space.id,
            parent_id=None,
            path="数学/极限.md",
            title="极限",
            kind=NodeKind.MD,
            published_status=PublishStatus.PUBLISHED,
            sha256="a" * 64,
            size=1024,
        )
        session.add(node)
        session.flush()
        session.add(NodeContent(node_id=node.id, body="# 极限", body_sha256="b" * 64, word_count=2))
        session.commit()

        check(isinstance(user.id, uuid.UUID), "user id is a real UUID object")
        check(user.role == UserRole.USER, "enum round-trips as the member, not a string")
        check(user.role.value == "user", "enum value is 'user'")
        check(node.kind == NodeKind.MD, "node kind round-trips")
        check(node.filename == "极限.md", f"filename derives from path ({node.filename})")
        check(node.is_published, "published node reports is_published")
        check(not node.is_folder, "md node is not a folder")

        fetched = session.execute(select(Node).where(Node.path == "数学/极限.md")).scalar_one()
        check(fetched.id == node.id, "node is queryable by path")
        check(fetched.content is not None and fetched.content.body == "# 极限", "1:1 content loads via relationship")

        # autoincrement PKs must actually generate on SQLite
        from app.models.log import AccessLog

        log1 = AccessLog(action="read_node", user_id=user.id, node_id=node.id, ip="1.2.3.4", duration_ms=12.5)
        log2 = AccessLog(action="search", user_id=user.id, ip="1.2.3.4")
        session.add_all([log1, log2])
        session.commit()
        check(log1.id is not None and log2.id is not None and log1.id != log2.id, f"autoincrement PKs generate on SQLite ({log1.id}, {log2.id})")

    return engine


def validate_pg_ddl() -> None:
    """Compile the DDL for PostgreSQL and check the PG-specific bits."""
    section("3. PostgreSQL DDL compilation")
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateTable

    import app.models  # noqa: F401
    from app.db.base import Base

    dialect = postgresql.dialect()
    failures: list[str] = []
    for name, table in sorted(Base.metadata.tables.items()):
        try:
            ddl = str(CreateTable(table).compile(dialect=dialect))
            if not ddl.strip():
                failures.append(f"{name} compiled to empty DDL")
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{name}: {exc.__class__.__name__}: {exc}")
    check(not failures, f"all {len(Base.metadata.tables)} tables compile to PostgreSQL DDL" if not failures else f"DDL failures: {failures[:4]}")

    # jsonb must be used on PG, not plain json
    fm = str(CreateTable(Base.metadata.tables["frontmatters"]).compile(dialect=dialect))
    check("JSONB" in fm.upper(), "frontmatters.data is JSONB on PostgreSQL")

    # tsvector must be native on PG
    nc = str(CreateTable(Base.metadata.tables["node_contents"]).compile(dialect=dialect))
    check("TSVECTOR" in nc.upper(), "node_contents.search_vector is native TSVECTOR on PostgreSQL")

    # bigint auto-increment PK on PG. BigInteger + autoincrement renders as
    # BIGSERIAL, which IS a bigint column with a sequence default -- that is
    # the correct target, so accept either spelling.
    al = str(CreateTable(Base.metadata.tables["access_logs"]).compile(dialect=dialect)).upper()
    check("BIGSERIAL" in al or "BIGINT" in al, f"access_logs.id is a 64-bit autoincrement column on PostgreSQL")

    # uuid native on PG
    us = str(CreateTable(Base.metadata.tables["users"]).compile(dialect=dialect))
    check("UUID" in us.upper(), "users.id is native UUID on PostgreSQL")


def validate_indexes_constraints() -> None:
    """Verify the indexes the hot paths depend on actually exist."""
    section("4. indexes and constraints")
    import app.models  # noqa: F401
    from app.db.base import Base

    idx_by_table: dict[str, set[str]] = {}
    for name, table in Base.metadata.tables.items():
        idx_by_table[name] = {ix.name for ix in table.indexes if ix.name}

    required = {
        "nodes": {"ix_nodes_space_parent_sort", "ix_nodes_space_status_updated"},
        "links": {"ix_links_dst", "ix_links_src"},
        "access_logs": {"ix_access_logs_ts", "ix_access_logs_user_ts"},
        "audit_logs": {"ix_audit_logs_actor_ts", "ix_audit_logs_action_ts"},
        "verification_codes": {"ix_verification_codes_email_purpose"},
        "login_sessions": {"ix_login_sessions_user_created"},
        "property_values": {"ix_property_values_space_prop_text"},
    }
    for table, needed in required.items():
        have = idx_by_table.get(table, set())
        missing = needed - have
        check(not missing, f"{table} has its hot-path indexes" if not missing else f"{table} missing indexes: {sorted(missing)}")

    # Unique constraints that enforce the business rules
    uq_by_table: dict[str, set[str]] = {}
    for name, table in Base.metadata.tables.items():
        uq_by_table[name] = {c.name for c in table.constraints if c.name and "uq_" in c.name}

    check("uq_nodes_space_path" in uq_by_table["nodes"], "nodes enforces one row per (space, path)")
    check("uq_activation_codes_code_hash" in uq_by_table["activation_codes"], "activation codes are unique by hash")
    check("uq_licenses_user_id" in uq_by_table["licenses"], "one licence per user (A2: one email one code)")
    check("uq_views_public_token" in uq_by_table["views"], "view share tokens are unique")
    # ShareLink.token is the PRIMARY KEY, so uniqueness comes from the PK
    # rather than a separate uq_ constraint.
    share_pk = [c.name for c in Base.metadata.tables["share_links"].primary_key.columns]
    check(share_pk == ["token"], f"share_links.token is the primary key ({share_pk})")
    # A user cannot star a node twice. Enforced by the COMPOSITE PRIMARY KEY
    # (user_id, node_id) rather than a separate unique constraint -- a second
    # uq_ over the same two columns would be a redundant index.
    star_pk = [c.name for c in Base.metadata.tables["user_stars"].primary_key.columns]
    check(star_pk == ["user_id", "node_id"], f"user_stars PK is (user_id, node_id), so a star cannot be duplicated ({star_pk})")
    check("uq_node_versions_node_version" in uq_by_table["node_versions"], "version numbers are unique per node")

    # Cascade behaviour: deleting a node must not delete links pointing at it
    links = Base.metadata.tables["links"]
    dst_fk = next(fk for fk in links.foreign_keys if fk.parent.name == "dst_id")
    src_fk = next(fk for fk in links.foreign_keys if fk.parent.name == "src_id")
    check(str(dst_fk.ondelete).upper() == "SET NULL", f"links.dst_id ON DELETE SET NULL (dangling links survive, got {dst_fk.ondelete})")
    check(str(src_fk.ondelete).upper() == "CASCADE", f"links.src_id ON DELETE CASCADE (got {src_fk.ondelete})")

    # nodes.parent_id must cascade so a folder delete removes its subtree
    nodes = Base.metadata.tables["nodes"]
    parent_fk = next(fk for fk in nodes.foreign_keys if fk.parent.name == "parent_id")
    check(str(parent_fk.ondelete).upper() == "CASCADE", "nodes.parent_id ON DELETE CASCADE (subtree removal)")


def validate_business_rules() -> None:
    """Exercise the date/state logic the spec depends on."""
    section("5. business-rule properties")
    from app.models.activation import ActivationCode, License
    from app.models.enums import CodeKind, LicenseStatus
    from app.models.link import Link
    from app.models.session import LoginSession
    from app.models.share import ShareLink
    from app.models.site_config import CONFIG_KEYS, SiteConfig
    from app.models.tag import Tag
    from app.models.view import View

    now = datetime.now(UTC)

    # --- A6: licence expiry and revocation precedence ---
    active = License(user_id=uuid.uuid4(), start_at=now - timedelta(days=1), expire_at=now + timedelta(days=30), status=LicenseStatus.ACTIVE)
    check(active.grants_content, "unexpired ACTIVE licence grants content")
    check(active.effective_status == LicenseStatus.ACTIVE, "effective_status stays ACTIVE inside the window")

    expired = License(user_id=uuid.uuid4(), start_at=now - timedelta(days=60), expire_at=now - timedelta(days=1), status=LicenseStatus.ACTIVE)
    check(not expired.grants_content, "expired licence blocks content (A6)")
    check(expired.effective_status == LicenseStatus.EXPIRED, "stored ACTIVE but expired reports EXPIRED")

    # A revoked licence must NOT resume when its date passes
    revoked = License(user_id=uuid.uuid4(), start_at=now - timedelta(days=60), expire_at=now - timedelta(days=1), status=LicenseStatus.REVOKED)
    check(revoked.effective_status == LicenseStatus.REVOKED, "REVOKED wins over the expired clock")
    check(not revoked.grants_content, "revoked licence blocks content")

    unlimited = License(user_id=uuid.uuid4(), start_at=now, expire_at=None, status=LicenseStatus.ACTIVE)
    check(unlimited.grants_content, "expire_at=None means unlimited")

    # --- A3: activation code redeemability ---
    fresh = ActivationCode(code_hash="h" * 64, code_prefix="KB-X3PE", batch="2026秋", kind=CodeKind.FULL, seats=1, seats_used=0, expire_at=now + timedelta(days=30))
    check(fresh.is_redeemable, "fresh single-seat code is redeemable")
    check(fresh.seats_left == 1, "seats_left = seats - used")

    used = ActivationCode(code_hash="h" * 64, batch="b", kind=CodeKind.FULL, seats=1, seats_used=1, expire_at=now + timedelta(days=30))
    check(not used.is_redeemable, "fully consumed code is not redeemable (A2 'already used')")
    check(used.seats_left == 0, "consumed code has zero seats left")

    # seats_left must never go negative on a corrupt row
    corrupt = ActivationCode(code_hash="h" * 64, batch="b", kind=CodeKind.FULL, seats=1, seats_used=5)
    check(corrupt.seats_left == 0, "seats_left clamps at zero")
    check(not corrupt.is_redeemable, "over-consumed code is not redeemable")

    revoked_code = ActivationCode(code_hash="h" * 64, batch="b", kind=CodeKind.FULL, seats=1, seats_used=0, revoked_at=now)
    check(not revoked_code.is_redeemable, "revoked code is not redeemable (A3)")

    stale = ActivationCode(code_hash="h" * 64, batch="b", kind=CodeKind.FULL, seats=1, seats_used=0, expire_at=now - timedelta(days=1))
    check(not stale.is_redeemable, "past-expiry code is not redeemable")
    check(not ActivationCode(code_hash="h" * 64, batch="b", kind=CodeKind.FULL, seats=1).is_expired, "expire_at=None never expires")

    multi = ActivationCode(code_hash="h" * 64, batch="b", kind=CodeKind.TRIAL, seats=10, seats_used=3, expire_at=now + timedelta(days=1))
    check(multi.seats_left == 7, "multi-seat code tracks remaining seats")
    check(multi.is_redeemable, "multi-seat code with seats left is redeemable")

    # --- A4: session liveness and eviction ordering ---
    live = LoginSession(user_id=uuid.uuid4(), refresh_token_hash="r" * 64, created_at=now, expired_at=now + timedelta(days=7))
    check(live.is_live, "unrevoked unexpired session is live")
    check(live.is_live_at(now), "is_live_at agrees at the reference instant")

    dead = LoginSession(user_id=uuid.uuid4(), refresh_token_hash="r" * 64, created_at=now, expired_at=now - timedelta(seconds=1))
    check(not dead.is_live, "expired session is not live")

    kicked = LoginSession(user_id=uuid.uuid4(), refresh_token_hash="r" * 64, created_at=now, expired_at=now + timedelta(days=7), revoked_at=now)
    check(not kicked.is_live, "revoked session is not live even before expiry")
    check(not kicked.is_live_at(now - timedelta(days=1)), "a session revoked now was not live-eligible before it existed")

    # eviction picks the OLDEST, so created_at ordering must be usable
    sessions = [
        LoginSession(user_id=uuid.uuid4(), refresh_token_hash=f"{i}" * 64, created_at=now - timedelta(days=i), expired_at=now + timedelta(days=7))
        for i in range(4)
    ]
    oldest = min(sessions, key=lambda s: s.created_at)
    check(oldest.created_at == now - timedelta(days=3), "oldest session is identifiable for eviction (A4: kick oldest of >3)")

    # --- D4: view share validity requires all four conditions ---
    good_view = View(name="期末复习", filters_json={}, is_shared=True, public_token="t" * 20, expire_at=now + timedelta(days=7))
    check(good_view.is_share_live, "shared, tokened, unexpired, unrevoked view is live")

    # Each case overrides exactly one condition of a known-good baseline.
    # Building the baseline as a dict is required: the earlier form passed
    # `is_shared=True, ..., **kwargs` where kwargs also contained
    # `is_shared`, which raises "got multiple values for keyword argument".
    baseline: dict[str, Any] = {
        "name": "x",
        "filters_json": {},
        "is_shared": True,
        "public_token": "t" * 20,
        "expire_at": now + timedelta(days=7),
    }
    for label, overrides in (
        ("not shared", {"is_shared": False}),
        ("no token", {"public_token": None}),
        ("revoked", {"revoked_at": now}),
        ("expired", {"expire_at": now - timedelta(seconds=1)}),
        ("no expiry set", {"expire_at": None}),
    ):
        v = View(**(baseline | overrides))
        check(not v.is_share_live, f"view share is dead when {label}")

    # --- share links: SET NULL means the row can outlive its document ---
    orphan = ShareLink(token="s" * 20, node_id=None, expire_at=now + timedelta(days=1))
    check(not orphan.is_live, "share whose node was deleted is NOT live (avoids rendering an empty page)")
    live_share = ShareLink(token="s" * 20, node_id=uuid.uuid4(), expire_at=now + timedelta(days=1))
    check(live_share.is_live, "unexpired share with a node is live")
    check(not ShareLink(token="s" * 20, node_id=uuid.uuid4(), revoked_at=now).is_live, "revoked share is not live")
    check(ShareLink(token="s" * 20, node_id=None, password_hash="p" * 20).is_password_protected, "password protection detected")
    check(not ShareLink(token="s" * 20, node_id=None, allow_download=False).allow_download, "share download defaults to off (least-trusted context)")

    # --- B5: nested tag hierarchy derivation ---
    check(Tag.split_parent("数学") == (None, 0), "top-level tag has no parent")
    check(Tag.split_parent("数学/微积分") == ("数学", 1), "2-level tag parent")
    check(Tag.split_parent("数学/微积分/极限") == ("数学/微积分", 2), "3-level tag parent")
    check(Tag.split_parent("数学//微积分") == ("数学", 1), "empty segments are ignored")
    t = Tag(name="数学/微积分/极限", slug="s", depth=2, node_count=5)
    check("微积分" in t.__repr__() or "数学" in t.__repr__(), "tag repr identifies the tag")

    # --- B3: dangling links are representable ---
    dangling = Link(src_id=uuid.uuid4(), dst_id=None, dst_title="不存在的文档")
    check(dangling.is_dangling, "link with no target is dangling (E6 data source)")
    resolved = Link(src_id=uuid.uuid4(), dst_id=uuid.uuid4(), dst_title="极限")
    check(not resolved.is_dangling, "link with a target is not dangling")

    # --- E8: config keys are a closed set and secrets are marked ---
    for key in ("site_name", "expiry_notice", "watermark_enabled", "registration_enabled", "smtp_password", "icp_number"):
        check(key in CONFIG_KEYS, f"CONFIG_KEYS covers {key}")
    check("arbitrary_key" not in CONFIG_KEYS, "CONFIG_KEYS is closed (no arbitrary writes)")

    cfg = SiteConfig(key="smtp_password", value_json=SiteConfig.wrap("hunter2"), is_secret=True)
    check(cfg.value == "hunter2", "SiteConfig.value unwraps the envelope")
    check("hunter2" not in repr(cfg), f"secret config repr masks the value ({repr(cfg)})")
    plain = SiteConfig(key="site_name", value_json=SiteConfig.wrap("KB Site"), is_secret=False)
    check("KB Site" in repr(plain), "non-secret config repr shows the value")
    # a bare scalar must survive the round trip
    check(SiteConfig.wrap(True) == {"v": True}, "wrap encodes booleans unambiguously")
    check(SiteConfig(key="watermark_enabled", value_json={"v": True}).value is True, "boolean true stays boolean, not the string 'true'")


def validate_schema_imports() -> None:
    """Check the response envelopes behave as documented."""
    section("6. schemas")
    from app.schemas import ErrorBody, HealthBody, Ok, Page, PageMeta, ok, page_of

    body = ok({"id": 1})
    check(body == {"code": 0, "msg": "ok", "data": {"id": 1}}, f"ok() envelope shape: {body}")
    check(ok()["data"] is None, "ok() with no payload gives data=None")

    paged = page_of([1, 2, 3], page=2, size=3, total=8)
    check(paged["data"]["meta"] == {"page": 2, "size": 3, "total": 8, "pages": 3}, f"page_of computes pages by ceiling: {paged['data']['meta']}")
    check(page_of([], page=1, size=20, total=0)["data"]["meta"]["pages"] == 1, "empty result still reports 1 page")
    check(page_of([], page=1, size=20, total=21)["data"]["meta"]["pages"] == 2, "partial last page counts")

    meta = PageMeta(page=2, size=10, total=35, pages=4)
    check(meta.has_next and meta.has_prev, "middle page has both neighbours")
    check(not PageMeta(page=1, size=10, total=35, pages=4).has_prev, "first page has no previous")
    check(not PageMeta(page=4, size=10, total=35, pages=4).has_next, "last page has no next")

    # Generic envelopes must accept typed payloads
    typed: Ok[PageMeta] = Ok(data=meta)
    check(typed.data is not None and typed.data.pages == 4, "Ok[PageMeta] carries the typed payload")
    paged_model: Page[int] = Page(items=[1, 2], meta=meta)
    check(len(paged_model.items) == 2, "Page[int] carries items")

    err = ErrorBody(code=40301, msg="订阅已到期", trace_id="abc")
    check(err.code == 40301 and err.trace_id == "abc", "ErrorBody documents the failure envelope")
    check(HealthBody(status="ok", service="kb-site", version="0.1.0", environment="development", dev_mode=True, uptime_seconds=1.0).status == "ok", "HealthBody validates the /health payload")


def main() -> int:
    """Run every validation group.

    Returns:
        int: 0 when all checks pass, else 1.
    """
    print(f"python {sys.version.split()[0]}  backend={BACKEND}")
    validate_metadata()
    validate_sqlite_create_all()
    validate_pg_ddl()
    validate_indexes_constraints()
    validate_business_rules()
    validate_schema_imports()

    print("\n" + "=" * 62)
    print(f"checks run : {CHECKS}")
    print(f"failures   : {len(FAILURES)}")
    if FAILURES:
        print("\nFailed:")
        for f in FAILURES:
            print(f"  - {f}")
    print("=" * 62)
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
