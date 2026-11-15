"""Batch-4 validation: run the migrations against a live PostgreSQL.

Batch 3 proved the models build a schema in memory. This proves the
*migrations* work against a real database, which is what actually ships:

  1. upgrade base -> head succeeds on an empty database
  2. every expected object exists (tables, indexes, CHECK constraints,
     functions, the STORED generated column)
  3. downgrade head -> base leaves the database exactly as it started
  4. the round trip can be repeated (no residue)
  5. the Chinese search behaviour the migrations exist to provide is real
  6. enum CHECK constraints reject illegal values
  7. NOT NULL columns have database-side defaults, so non-ORM writers work

Requires a running PostgreSQL. Pass --dsn to point at something other than
the compose default; a dedicated scratch database is created and dropped.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
VERSIONS = BACKEND / "alembic" / "versions"

DEFAULT_DSN = "postgresql+asyncpg://kbsite:kbsite_dev_password@localhost:5432/kbsite"

PASS = 0
FAIL = 0
FAILURES: list[str] = []


def check(cond: bool, label: str) -> None:
    """Record one assertion outcome."""
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        FAILURES.append(label)
        print(f"  FAIL  {label}")


def section(title: str) -> None:
    """Print a section banner."""
    print(f"\n[{title}]")


def run_alembic(dsn: str, args: list[str]) -> tuple[int, str]:
    """Run an alembic subcommand and capture its combined output."""
    env = dict(os.environ)
    env["DATABASE_URL"] = dsn
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-m", "alembic", *args],
        cwd=str(BACKEND),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def split_dsn(dsn: str) -> tuple[str, str, str, str, str, str]:
    """Break an asyncpg DSN into (scheme, user, password, host, port, db)."""
    rest = dsn.split("://", 1)[1]
    creds, location = rest.split("@", 1)
    user, password = creds.split(":", 1)
    hostport, db = location.split("/", 1)
    if ":" in hostport:
        host, port = hostport.split(":", 1)
    else:
        host, port = hostport, "5432"
    return "postgresql+asyncpg", user, password, host, port, db.split("?")[0]


def psql(dsn: str, sql: str, db_override: str | None = None) -> tuple[int, str]:
    """Run SQL through docker exec psql inside the postgres container."""
    scheme, user, password, host, port, db = split_dsn(dsn)
    target_db = db_override or db
    container = os.environ.get("KBSITE_PG_CONTAINER", "kbsite-postgres")
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [
            "docker", "exec", "-e", f"PGPASSWORD={password}",
            container,
            "psql", "-U", user, "-d", target_db,
            "-t", "-A", "-v", "ON_ERROR_STOP=1",
            "-c", sql,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def query(dsn: str, sql: str, db: str) -> str:
    """Run a scalar query and return stripped stdout."""
    code, out = psql(dsn, sql, db_override=db)
    if code != 0:
        raise RuntimeError(f"psql failed ({code}): {out.strip()}")
    return out.strip()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument(
        "--keep-db",
        action="store_true",
        help="do not drop the scratch database afterwards",
    )
    args = parser.parse_args()
    dsn = args.dsn

    scheme, user, password, host, port, base_db = split_dsn(dsn)
    scratch = f"kbsite_b4_{uuid.uuid4().hex[:10]}"
    scratch_dsn = f"{scheme}://{user}:{password}@{host}:{port}/{scratch}"

    print("=" * 72)
    print("kb-site batch 4 validation (migrations on live PostgreSQL)")
    print("=" * 72)

    section("0. migration files present")
    files = sorted(p.name for p in VERSIONS.glob("*.py") if not p.name.startswith("__"))
    print(f"  found: {files}")
    check(len(files) == 2, "exactly two migration revisions exist")
    check(
        any(n.startswith("0001_initial_schema") for n in files),
        "0001_initial_schema exists",
    )
    check(
        any(n.startswith("0002_search_functions") for n in files),
        "0002_search_functions exists",
    )

    section("0b. migrations carry no PostgreSQL-only jsonb cast")
    cast_hits = []
    for p in VERSIONS.glob("*.py"):
        text = p.read_text(encoding="utf-8")
        if "::jsonb" in text:
            cast_hits.append(p.name)
    check(not cast_hits, f"no '::jsonb' in migrations (offenders: {cast_hits})")

    section("1. create scratch database")
    code, out = psql(dsn, f'CREATE DATABASE "{scratch}"', db_override=base_db)
    check(code == 0, f"created {scratch}" if code == 0 else f"create failed: {out.strip()}")
    if code != 0:
        print("\n".join(f"  - {f}" for f in FAILURES))
        return 1
    # Extensions live in the new database, not the cluster, so install them.
    for ext in ("pg_trgm", "unaccent"):
        code, out = psql(dsn, f"CREATE EXTENSION IF NOT EXISTS {ext}", db_override=scratch)
        check(code == 0, f"extension {ext} installed in scratch db")

    try:
        section("2. upgrade base -> head on the empty database")
        code, out = run_alembic(scratch_dsn, ["upgrade", "head"])
        check(code == 0, f"alembic upgrade head exit={code}")
        if code != 0:
            print("  --- output ---")
            for line in out.splitlines()[-25:]:
                print(f"    {line}")

        code, out = run_alembic(scratch_dsn, ["current"])
        check("0002_search_functions" in out, "alembic current reports 0002 head")

        section("3. schema objects exist")
        tables = int(query(scratch_dsn, "SELECT count(*) FROM pg_tables WHERE schemaname='public'", scratch))
        check(tables == 23, f"23 tables present (found {tables})")

        indexes = int(query(scratch_dsn, "SELECT count(*) FROM pg_indexes WHERE schemaname='public'", scratch))
        check(indexes >= 90, f"index count >= 90 (found {indexes})")

        checks = int(query(
            scratch_dsn,
            "SELECT count(*) FROM pg_constraint c JOIN pg_namespace n ON n.oid=c.connamespace "
            "WHERE c.contype='c' AND n.nspname='public'",
            scratch,
        ))
        check(checks == 14, f"14 enum CHECK constraints (found {checks})")

        fns = query(
            scratch_dsn,
            "SELECT string_agg(proname || '/' || pronargs, ',' ORDER BY proname, pronargs) "
            "FROM pg_proc WHERE proname LIKE 'kb\\_%'",
            scratch,
        )
        check("kb_is_cjk/1" in fns, f"kb_is_cjk exists ({fns})")
        check("kb_bigram_tokenize/1" in fns, "kb_bigram_tokenize exists")
        check("kb_search_vector/1" in fns, "kb_search_vector(text) overload exists")
        check("kb_search_vector/2" in fns, "kb_search_vector(text,text) overload exists")

        gen = query(
            scratch_dsn,
            "SELECT attgenerated FROM pg_attribute "
            "WHERE attrelid='node_contents'::regclass AND attname='search_vector'",
            scratch,
        )
        check(gen == "s", f"search_vector is a STORED generated column (flag '{gen}')")

        gins = query(
            scratch_dsn,
            "SELECT count(*) FROM pg_indexes WHERE schemaname='public' AND indexdef LIKE '%gin%'",
            scratch,
        )
        check(int(gins) >= 5, f"GIN indexes created (found {gins})")

        section("4. Chinese bigram tokenization")
        cases = {
            "高等数学": "高 高等 等 等数 数 数学 学",
            "数学": "数 数学 学",
            "Hello World": "Hello World",
            "Math数学": "Math 数 数学 学",
            "数学Math": "数 数学 学 Math",
            "abc数": "abc 数",
        }
        for src, want in cases.items():
            got = query(scratch_dsn, f"SELECT kb_bigram_tokenize('{src}')", scratch)
            check(got == want, f"tokenize('{src}') == '{want}' (got '{got}')")

        section("5. CJK range gap closed (Yi syllables U+A000)")
        yi = query(scratch_dsn, "SELECT kb_is_cjk(chr(41000))", scratch)
        check(yi == "t", f"chr(41000) detected as CJK (got {yi})")
        gap_len = int(query(
            scratch_dsn,
            "SELECT length(kb_bigram_tokenize("
            "(SELECT string_agg(chr(c),'') FROM generate_series(41000, 44000) c)))",
            scratch,
        ))
        check(gap_len > 5000, f"3001-char gap run tokenizes to bigrams (len {gap_len})")

        section("6. full-text search behaviour")
        probes = [
            ("高等数学", "数学", True, "2-char CJK query matches inside a longer word"),
            ("高等数学", "学", True, "1-char CJK query matches"),
            ("高等数学", "物理", False, "unrelated CJK query does not match"),
        ]
        for body, term, want, label in probes:
            got = query(
                scratch_dsn,
                f"SELECT to_tsvector('simple', kb_bigram_tokenize('{body}')) "
                f"@@ websearch_to_tsquery('simple', kb_bigram_tokenize('{term}'))",
                scratch,
            )
            check(got == ("t" if want else "f"), f"{label} -> {got}")

        got = query(
            scratch_dsn,
            "SELECT to_tsvector('simple', kb_bigram_tokenize('Math数学')) "
            "@@ websearch_to_tsquery('simple','math')",
            scratch,
        )
        check(got == "t", f"Latin term inside mixed text matches -> {got}")

        got = query(
            scratch_dsn,
            "SELECT to_tsvector('simple', kb_bigram_tokenize('Hello World')) "
            "@@ websearch_to_tsquery('simple','hello')",
            scratch,
        )
        check(got == "t", f"plain English search still works -> {got}")

        section("7. end-to-end: generated column makes a row searchable")
        # Deliberately NOT wrapped in BEGIN/ROLLBACK: psql `-c` runs all
        # statements in one implicit transaction and prints only the LAST
        # statement's result, so a trailing ROLLBACK swallows the SELECT.
        # The probe rows are deleted explicitly instead, and the scratch
        # database is dropped at the end regardless.
        insert_sql = """
        INSERT INTO spaces (id,name,slug,visibility)
          VALUES (gen_random_uuid(),'S','s','public');
        INSERT INTO nodes (id,space_id,path,title,kind,published_status,visible_scope)
          VALUES (gen_random_uuid(),(SELECT id FROM spaces WHERE slug='s'),
                  'm.md','高等数学讲义','md','published','all');
        INSERT INTO node_contents (node_id,body,body_sha256)
          VALUES ((SELECT id FROM nodes WHERE path='m.md'),
                  '本讲义涵盖极限、导数与积分的基本定理。','x');
        """
        code, out = psql(scratch_dsn, insert_sql, db_override=scratch)
        check(code == 0, f"probe rows inserted (exit={code})")

        probe = (
            "SELECT (search_vector IS NOT NULL)::text || '|' || "
            "(search_vector @@ websearch_to_tsquery('simple', kb_bigram_tokenize('导数')))::text || '|' || "
            "(search_vector @@ websearch_to_tsquery('simple', kb_bigram_tokenize('物理')))::text || '|' || "
            "word_count::text || '|' || truncated::text "
            "FROM node_contents LIMIT 1"
        )
        got = query(scratch_dsn, probe, scratch)
        parts = got.split("|")
        check(len(parts) == 5, f"generated-column probe returned one row (got {got!r})")
        if len(parts) == 5:
            # PostgreSQL renders `boolean::text` as 'true'/'false', NOT 't'/'f'.
            # The short form only appears when a boolean is selected without an
            # explicit cast. Concatenating with `||` requires the cast, so the
            # long form is what arrives here. Verified by printing `got` before
            # writing these assertions.
            check(parts[0] == "true", "search_vector auto-populated by the database")
            check(parts[1] == "true", "body searchable for a term it contains")
            check(parts[2] == "false", "body not matched by an unrelated term")
            check(parts[3] == "0", "word_count default supplied by the database")
            check(parts[4] == "false", "truncated default supplied by the database")

        # The title index lives on nodes; confirm it is actually usable.
        title_hit = query(
            scratch_dsn,
            "SELECT count(*)::text FROM nodes WHERE title % '高等数学'",
            scratch,
        )
        check(title_hit == "1", f"title trigram index matches (found {title_hit})")

        cleanup = (
            "DELETE FROM node_contents; DELETE FROM nodes; DELETE FROM spaces;"
        )
        code, _ = psql(scratch_dsn, cleanup, db_override=scratch)
        check(code == 0, "probe rows deleted")
        left = query(scratch_dsn, "SELECT count(*) FROM nodes", scratch)
        check(left == "0", f"no probe rows remain (found {left})")

        section("8. enum CHECK constraints reject illegal values")
        bad = """
        INSERT INTO users (id,email,role,status)
        VALUES (gen_random_uuid(),'p@x.invalid','SUPERUSER','active');
        """
        code, out = psql(scratch_dsn, bad, db_override=scratch)
        check(code != 0, "illegal role rejected by the database")
        check("ck_users_userrole_enum" in out, f"rejection names the CHECK constraint: {out.strip()[:120]}")

        good = """
        INSERT INTO users (id,email,role,status)
        VALUES (gen_random_uuid(),'p@x.invalid','admin','active') RETURNING role;
        """
        code, out = psql(scratch_dsn, good, db_override=scratch)
        check(code == 0 and "admin" in out, f"legal role accepted: {out.strip()[:80]}")
        psql(scratch_dsn, "DELETE FROM users WHERE email='p@x.invalid'", db_override=scratch)

        section("9. database-side defaults let non-ORM writers work")
        code, out = psql(
            scratch_dsn,
            "INSERT INTO spaces (id,name,slug,visibility) "
            "VALUES (gen_random_uuid(),'D','d','public') "
            "RETURNING node_count, sort_order, is_archived, protection_level",
            db_override=scratch,
        )
        check(code == 0, f"bare SQL insert without counters succeeded: {out.strip()[:100]}")
        check("0|0|f|f" in out, f"defaults filled by the database (got {out.strip()[:60]})")
        psql(scratch_dsn, "DELETE FROM spaces WHERE slug='d'", db_override=scratch)

        section("10. downgrade head -> base removes everything")
        code, out = run_alembic(scratch_dsn, ["downgrade", "base"])
        check(code == 0, f"alembic downgrade base exit={code}")
        if code != 0:
            for line in out.splitlines()[-20:]:
                print(f"    {line}")

        # `alembic_version` is intentionally RETAINED by `downgrade base` --
        # it is how Alembic knows the database is now at base. Counting it as
        # residue would be wrong, so business tables are counted separately.
        left_business = int(query(
            scratch_dsn,
            "SELECT count(*) FROM pg_tables WHERE schemaname='public' "
            "AND tablename <> 'alembic_version'",
            scratch,
        ))
        check(left_business == 0, f"no business tables remain (found {left_business})")

        kept = query(
            scratch_dsn,
            "SELECT count(*) FROM pg_tables WHERE schemaname='public' "
            "AND tablename = 'alembic_version'",
            scratch,
        )
        check(kept == "1", "alembic_version retained by design")

        left_fns = int(query(scratch_dsn, "SELECT count(*) FROM pg_proc WHERE proname LIKE 'kb\\_%'", scratch))
        check(left_fns == 0, f"no kb_ functions remain (found {left_fns})")

        left_gen = query(
            scratch_dsn,
            "SELECT count(*) FROM pg_class WHERE relname='node_contents'",
            scratch,
        )
        check(left_gen == "0", "node_contents table dropped")

        section("11. round trip repeats cleanly")
        code, out = run_alembic(scratch_dsn, ["upgrade", "head"])
        check(code == 0, f"second upgrade head exit={code}")
        tables2 = int(query(scratch_dsn, "SELECT count(*) FROM pg_tables WHERE schemaname='public'", scratch))
        check(tables2 == 23, f"23 tables again after round trip (found {tables2})")
        code, out = run_alembic(scratch_dsn, ["downgrade", "base"])
        check(code == 0, f"second downgrade base exit={code}")

    finally:
        if not args.keep_db:
            section("12. cleanup")
            code, out = psql(dsn, f'DROP DATABASE IF EXISTS "{scratch}"', db_override=base_db)
            check(code == 0, f"dropped {scratch}" if code == 0 else f"drop failed: {out.strip()}")
        else:
            print(f"  kept scratch database: {scratch}")

    print("\n" + "=" * 72)
    print(f"checks run : {PASS + FAIL}")
    print(f"failures   : {FAIL}")
    if FAILURES:
        print("Failed:")
        for f in FAILURES:
            print(f"  - {f}")
    print("=" * 72)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
