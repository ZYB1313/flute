"""Batch-1 static validation.

Docker is not installed on this machine, so the compose stack cannot be
brought up. This script performs every check that does NOT require a
running engine: YAML parseability, required keys, brace balance in the
nginx configs, .env template sanity, shell line endings, and Python
syntax.

Run:  python scripts/_validate_batch1.py
Temporary file: deleted by the caller after use.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
FAILURES: list[str] = []
CHECKS: int = 0


def ok(msg: str) -> None:
    """Record a passing check."""
    global CHECKS
    CHECKS += 1
    print(f"  PASS  {msg}")


def fail(msg: str) -> None:
    """Record a failing check."""
    global CHECKS
    CHECKS += 1
    FAILURES.append(msg)
    print(f"  FAIL  {msg}")


def check(cond: bool, msg: str) -> None:
    """Assert a condition, recording pass or fail."""
    ok(msg) if cond else fail(msg)


# ---------------------------------------------------------------- yaml
def yaml_available() -> Any:
    """Return the yaml module or None if PyYAML is not installed."""
    try:
        import yaml  # type: ignore[import-not-found]

        return yaml
    except ImportError:
        return None


def validate_compose(yaml: Any) -> None:
    """Validate both compose files parse and contain required services."""
    print("\n[1] docker compose files")
    for rel, required in (
        ("deploy/docker-compose.core.yml", {"postgres", "redis", "app"}),
        ("deploy/docker-compose.yml", {"postgres", "redis", "app", "worker", "beat", "nginx", "frontend"}),
    ):
        path = ROOT / rel
        if not path.exists():
            fail(f"{rel} missing")
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            fail(f"{rel} YAML parse error: {exc}")
            continue
        ok(f"{rel} parses as YAML")
        services = set((data or {}).get("services", {}).keys())
        missing = required - services
        check(not missing, f"{rel} has services {sorted(required)}" if not missing else f"{rel} missing services: {sorted(missing)}")

        # Every service must declare a healthcheck or be a build-only stub.
        for name, spec in (data or {}).get("services", {}).items():
            if not isinstance(spec, dict):
                fail(f"{rel}: service {name} is not a mapping")
                continue
            # YAML anchors: `<<: *backend-common` merges healthcheck only
            # if the anchor has one. pyyaml resolves the merge for us.
            has_hc = "healthcheck" in spec
            if name in {"app", "postgres", "redis", "nginx"}:
                check(has_hc, f"{rel}: {name} declares a healthcheck")

    # core file must NOT reference nginx/frontend (they need later batches)
    core = yaml.safe_load((ROOT / "deploy/docker-compose.core.yml").read_text(encoding="utf-8"))
    core_services = set(core.get("services", {}).keys())
    check(
        not ({"nginx", "frontend"} & core_services),
        "core compose stays backend-only (no nginx/frontend)",
    )

    # prod file must not publish postgres/redis to the host
    prod = yaml.safe_load((ROOT / "deploy/docker-compose.yml").read_text(encoding="utf-8"))
    for svc in ("postgres", "redis"):
        spec = prod["services"].get(svc, {})
        check(
            "ports" not in spec,
            f"prod compose does not publish {svc} to the host",
        )

    # nginx must mount the snippets dir (template includes it)
    nginx_vols = prod["services"]["nginx"].get("volumes", [])
    joined = " ".join(nginx_vols)
    check(
        "./nginx/snippets:/etc/nginx/snippets" in joined and not any(
            v.strip().startswith("#") for v in nginx_vols if "snippets" in v
        ),
        "nginx mounts ./nginx/snippets UNCOMMENTED",
    )
    check(
        "./nginx/templates:/etc/nginx/templates" in joined,
        "nginx mounts ./nginx/templates",
    )
    # The conf.d DIRECTORY must not be mounted (envsubst renders templates
    # into the container's own conf.d). The SINGLE FILE default.conf IS
    # mounted on purpose: it masks the stock nginx welcome-page server block
    # that would otherwise conflict on server_name (see the compose comment
    # and deploy/nginx/conf.d/README.md). Distinguish the two by checking for
    # a directory-style destination, not a bare prefix.
    mounts_conf_d_dir = any(
        "/etc/nginx/conf.d:" in v or v.rstrip().endswith("/etc/nginx/conf.d")
        for v in nginx_vols
    )
    check(
        not mounts_conf_d_dir,
        "nginx does NOT mount the conf.d directory (template mechanism is used instead)",
    )
    check(
        "./nginx/conf.d/default.conf:/etc/nginx/conf.d/default.conf" in joined,
        "nginx masks the stock default site via single-file default.conf mount",
    )


# --------------------------------------------------------------- nginx
def validate_nginx() -> None:
    """Check nginx configs: brace balance, no unsupported directives."""
    print("\n[2] nginx configuration")
    main = (ROOT / "deploy/nginx/nginx.conf").read_text(encoding="utf-8")
    tmpl = (ROOT / "deploy/nginx/templates/app.conf.template").read_text(encoding="utf-8")
    snip = (ROOT / "deploy/nginx/snippets/security-headers.conf").read_text(encoding="utf-8")

    # Strip comments and strings before counting braces.
    def strip_comments(text: str) -> str:
        out: list[str] = []
        for line in text.splitlines():
            # nginx comments run to end of line; '#' inside a quoted
            # string is legal but we have none in these files.
            idx = line.find("#")
            out.append(line if idx < 0 else line[:idx])
        return "\n".join(out)

    for name, text in (("nginx.conf", main), ("app.conf.template", tmpl)):
        body = strip_comments(text)
        opens, closes = body.count("{"), body.count("}")
        check(opens == closes, f"{name}: braces balanced ({opens} open / {closes} close)")

        # Scan statements the way nginx does. A statement ends at ';'.
        # A block header ends at '{'. Nothing may be pending at '}' or
        # EOF -- that is what an unterminated directive actually looks
        # like. This correctly accepts multi-line directives such as
        # gzip_types / log_format / ssl_ciphers, which a naive
        # line-by-line check flags as broken.
        BLOCK_HEADS = (
            "http", "server", "location", "upstream", "events", "map",
            "if", "types", "limit_except", "geo", "split_clients",
        )
        pending: list[str] = []
        problems: list[str] = []
        depth = 0
        line = 1
        i = 0
        while i < len(body):
            ch = body[i]

            # `${VAR}` is an envsubst placeholder, NOT a block opener.
            # Without this guard, `server_name ${NGINX_SERVER_NAME};` in
            # the template looks like a stray block and every brace
            # afterwards is miscounted.
            if ch == "$" and i + 1 < len(body) and body[i + 1] == "{":
                end = body.find("}", i + 2)
                if end == -1:
                    problems.append(f"L{line}: unterminated '${{' placeholder")
                    break
                pending.append(body[i:end + 1])
                line += body.count("\n", i, end + 1)
                i = end + 1
                continue

            if ch == "\n":
                line += 1
                i += 1
                continue
            if ch == ";":
                pending = []
                i += 1
                continue
            if ch == "{":
                head = " ".join("".join(pending).split())
                first = head.split(" ")[0] if head else ""
                if not head:
                    problems.append(f"L{line}: '{{' with no block header")
                elif first not in BLOCK_HEADS:
                    problems.append(f"L{line}: unexpected block header '{head[:40]}'")
                pending = []
                depth += 1
                i += 1
                continue
            if ch == "}":
                leftover = " ".join("".join(pending).split())
                if leftover:
                    problems.append(f"L{line}: unterminated directive before '}}': '{leftover[:50]}'")
                pending = []
                depth -= 1
                if depth < 0:
                    problems.append(f"L{line}: '}}' without a matching '{{'")
                    depth = 0
                i += 1
                continue

            pending.append(ch)
            i += 1

        leftover = " ".join("".join(pending).split())
        if leftover:
            problems.append(f"EOF: unterminated directive '{leftover[:50]}'")
        if depth != 0:
            problems.append(f"EOF: unbalanced block depth {depth}")
        check(
            not problems,
            f"{name}: every directive terminated and blocks balanced"
            if not problems
            else f"{name}: {problems[:6]}",
        )

    # brotli is not in the stock image
    check("brotli" not in strip_comments(main), "nginx.conf does not use brotli (absent from stock image)")

    # rate limit zones referenced by the template must be declared
    declared = set(re.findall(r"limit_req_zone\s+\S+\s+zone=([A-Za-z_0-9]+)", strip_comments(main)))
    used = set(re.findall(r"limit_req\s+zone=([A-Za-z_0-9]+)", strip_comments(tmpl)))
    check(
        used <= declared,
        f"all limit_req zones used are declared (declared={sorted(declared)}, used={sorted(used)})",
    )
    conn_declared = set(re.findall(r"limit_conn_zone\s+\S+\s+zone=([A-Za-z_0-9]+)", strip_comments(main)))
    conn_used = set(re.findall(r"limit_conn\s+([A-Za-z_0-9]+)", strip_comments(tmpl)))
    check(conn_used <= conn_declared, f"all limit_conn zones used are declared (used={sorted(conn_used)})")

    # upstreams referenced must be declared
    ups_declared = set(re.findall(r"upstream\s+([A-Za-z_0-9]+)\s*\{", strip_comments(main)))
    ups_used = set(re.findall(r"proxy_pass\s+http://([A-Za-z_0-9]+)", strip_comments(tmpl)))
    check(ups_used <= ups_declared, f"all proxy_pass upstreams declared (used={sorted(ups_used)})")

    # security headers must be present in the snippet and NOT rely on
    # server-level inheritance
    for header in ("X-Content-Type-Options", "X-Frame-Options", "Referrer-Policy"):
        check(header in snip, f"snippet sets {header}")

    # every location that declares add_header must include the snippet
    loc_blocks = re.split(r"\n(?=\s*location\b)", strip_comments(tmpl))
    offenders: list[str] = []
    for block in loc_blocks[1:]:
        head = block.strip().splitlines()[0] if block.strip() else ""
        if "add_header" in block and "include /etc/nginx/snippets/security-headers.conf" not in block:
            offenders.append(head[:60])
    check(
        not offenders,
        "every location with add_header also includes security-headers.conf"
        if not offenders
        else f"locations dropping security headers: {offenders}",
    )

    # F1: no alias/root pointing at attachment storage
    check(
        not re.search(r"(alias|root)\s+[^;]*(storage|attachments|/data/)", strip_comments(tmpl)),
        "no nginx alias/root exposes the attachment volume",
    )
    # envsubst placeholders used must be limited to our own vars. Scan the
    # comment-stripped template (same treatment as the alias/root check above):
    # a `${VARS}` inside a comment is illustrative text, not something envsubst
    # renders, and counting it is a false alarm.
    placeholders = set(re.findall(r"\$\{([A-Z_0-9]+)\}", strip_comments(tmpl)))
    check(
        placeholders <= {"NGINX_SERVER_NAME"},
        f"template placeholders limited to NGINX_SERVER_NAME (found {sorted(placeholders)})",
    )


# ----------------------------------------------------------------- env
def validate_env() -> None:
    """Check .env.example: parseable, no real secrets, required keys."""
    print("\n[3] .env.example")
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    pairs: dict[str, str] = {}
    for lineno, raw in enumerate(text.splitlines(), 1):
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if "=" not in s:
            fail(f".env.example L{lineno} is not KEY=VALUE: {s[:50]}")
            continue
        k, _, v = s.partition("=")
        k, v = k.strip(), v.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
            fail(f".env.example L{lineno} invalid key name: {k}")
            continue
        if k in pairs:
            fail(f".env.example duplicate key: {k}")
        pairs[k] = v
    ok(f".env.example parses ({len(pairs)} keys)")

    required = [
        "APP_ENV", "DEV_MODE", "SECRET_KEY", "CORS_ORIGINS",
        "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB",
        "REDIS_HOST", "MAIL_BACKEND", "JWT_ALGORITHM",
        "ACCESS_TOKEN_TTL_MINUTES", "REFRESH_TOKEN_TTL_DAYS", "MAX_ACTIVE_SESSIONS",
        "VERIFY_CODE_LENGTH", "VERIFY_CODE_TTL_SECONDS", "VERIFY_CODE_MAX_ATTEMPTS",
        "VERIFY_CODE_RESEND_INTERVAL_SECONDS",
        "STORAGE_BACKEND", "SIGNED_URL_TTL_SECONDS", "SEARCH_BACKEND",
        "WATERMARK_ENABLED", "SITE_NAME", "REGISTRATION_ENABLED", "ROBOTS_NOINDEX",
        "BACKUP_DIR", "BACKUP_RETENTION_DAYS", "SEED_ADMIN_EMAIL", "SEED_ADMIN_PASSWORD",
    ]
    missing = [k for k in required if k not in pairs]
    check(not missing, f"all required keys present" if not missing else f"missing keys: {missing}")

    # A1 spec compliance
    check(pairs.get("VERIFY_CODE_LENGTH") == "6", "verification code is 6 digits")
    check(pairs.get("VERIFY_CODE_TTL_SECONDS") == "300", "verification code TTL is 5 minutes")
    check(pairs.get("VERIFY_CODE_MAX_ATTEMPTS") == "3", "verification code max attempts is 3")
    check(pairs.get("VERIFY_CODE_RESEND_INTERVAL_SECONDS") == "60", "resend interval is 60s")
    check(pairs.get("ACCESS_TOKEN_TTL_MINUTES") == "15", "access token TTL is 15min")
    check(pairs.get("REFRESH_TOKEN_TTL_DAYS") == "7", "refresh token TTL is 7d")
    check(pairs.get("MAX_ACTIVE_SESSIONS") == "3", "max 3 concurrent sessions")
    check(pairs.get("SIGNED_URL_TTL_SECONDS") == "300", "signed URL TTL is 5min")
    check(pairs.get("DEV_MODE") == "true", "DEV_MODE defaults to true for local runs")
    check(pairs.get("MAIL_BACKEND") == "dev", "MAIL_BACKEND defaults to dev (no SMTP needed locally)")
    check(pairs.get("ROBOTS_NOINDEX") == "true", "ROBOTS_NOINDEX defaults to true (pre-ICP)")

    # no accidental real secrets
    suspicious = {k: v for k, v in pairs.items() if re.search(r"(BEGIN [A-Z ]*PRIVATE KEY)", v)}
    check(not suspicious, "no private key material committed")
    check(
        pairs.get("SECRET_KEY", "").startswith("change-me"),
        "SECRET_KEY is an obvious placeholder, not a real value",
    )

    # gitignore must exclude .env
    gi = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    check(".env" in [x.strip() for x in gi], ".gitignore excludes .env")

    # gitattributes must force LF for shell scripts
    ga = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    check("*.sh" in ga and "eol=lf" in ga, ".gitattributes forces LF for .sh")
    check("*.ps1" in ga and "eol=crlf" in ga, ".gitattributes keeps CRLF for .ps1")


# ---------------------------------------------------------------- shell
def validate_shell() -> None:
    """Shell scripts must be LF-terminated or bash breaks in the container."""
    print("\n[4] shell scripts")
    for rel in ("backend/entrypoint.sh", "scripts/backup.sh", "scripts/restore.sh"):
        path = ROOT / rel
        if not path.exists():
            fail(f"{rel} missing")
            continue
        raw = path.read_bytes()
        crlf = raw.count(b"\r\n")
        check(crlf == 0, f"{rel} has no CRLF ({crlf} found)")
        check(raw.startswith(b"#!/usr/bin/env bash") or raw.startswith(b"#!/bin/sh"), f"{rel} has a shebang")
        text = raw.decode("utf-8")
        # set -euo pipefail is the safety net for destructive scripts
        if rel in ("scripts/backup.sh", "scripts/restore.sh"):
            check("set -euo pipefail" in text, f"{rel} uses set -euo pipefail")
        # restore must demand explicit confirmation
        if rel == "scripts/restore.sh":
            check("RESTORE" in text, "restore.sh requires typing RESTORE")
            # The confirmation string must be compared literally, and the
            # mismatch path must exit without touching anything.
            check(
                re.search(r'\[\s*"\$\{?CONFIRM\}?"\s*!=\s*"RESTORE"\s*\]', text) is not None,
                "restore.sh compares the typed phrase literally",
            )
            # A doc line saying "there is no --force flag" is fine; actually
            # PARSING one is not. Only real flag handling counts:
            #   a `case` arm matching the flag,
            #   a getopts spec containing y or f,
            #   an explicit `if [ "$1" = "--force" ]` style test.
            # Shell's `[ -f FILE ]` file-test operator must NOT be matched,
            # which is why the bare `-f\b` pattern from an earlier revision
            # of this check was wrong.
            bypass_patterns = {
                "case arm": r"^\s*--(?:force|yes|-assume-yes)\)",
                "getopts y/f": r"getopts\s+[^\n]*['\"][^'\"]*[yf]",
                "explicit flag test": r"\[\[?\s*[^\]\n]*=\s*[\"']--(?:force|yes)[\"']",
                "env bypass": r"^(?:FORCE|ASSUME_YES|SKIP_CONFIRM)\s*=",
            }
            bypass_hits = [
                label
                for label, pattern in bypass_patterns.items()
                if re.search(pattern, text, re.MULTILINE)
            ]
            check(
                not bypass_hits,
                "restore.sh does not parse a --force/--yes bypass"
                if not bypass_hits
                else f"restore.sh accepts a non-interactive bypass: {bypass_hits}",
            )
            # Positive control: the interactive gate really is there, so the
            # absence of a bypass is meaningful rather than vacuous.
            check(
                re.search(r"\bread\s+-r\s+CONFIRM\b", text) is not None,
                "restore.sh actually reads confirmation from stdin (control)",
            )
            check("backup.sh" in text, "restore.sh takes a safety backup first")
            check("ON_ERROR_STOP=1" in text, "restore.sh aborts psql on first error")
            check("--single-transaction" in text, "restore.sh loads inside one transaction")
            check("gzip -t" in text, "restore.sh verifies the dump before loading")
            check("--if-exists" not in text or "clean" in text.lower(), "restore.sh relies on --clean dumps")
        # backup must not delete outside its own naming pattern
        if rel == "scripts/backup.sh":
            check("kbsite-db-*.sql.gz" in text, "backup.sh only prunes its own filenames")
            check("-maxdepth 1" in text, "backup.sh prune is limited to one directory level")
            check("rm -rf" not in text, "backup.sh contains no rm -rf")
            check("gzip -t" in text, "backup.sh verifies gzip integrity")
            check(".part" in text, "backup.sh writes to a .part temp file first")


def validate_ps1() -> None:
    """PowerShell runner: parse-check and confirm no destructive surprise."""
    print("\n[5] PowerShell runner")
    path = ROOT / "scripts/dev.ps1"
    if not path.exists():
        fail("scripts/dev.ps1 missing")
        return
    text = path.read_text(encoding="utf-8")
    ok("scripts/dev.ps1 exists")
    check("[CmdletBinding()]" in text, "dev.ps1 uses CmdletBinding")
    check("ValidateSet" in text, "dev.ps1 validates the command argument")
    check("Read-Host" in text and "'yes'" in text, "dev.ps1 clean requires typing yes")
    check("$ErrorActionPreference = 'Stop'" in text, "dev.ps1 stops on error")
    # batch gating must exist so later-batch targets fail clearly
    check("Assert-Delivered" in text, "dev.ps1 gates undelivered targets")


# -------------------------------------------------------------- python
def validate_python() -> None:
    """Parse the backend entry point and check the health contract."""
    print("\n[6] backend Python")
    for rel in ("backend/app/main.py", "backend/app/__init__.py"):
        path = ROOT / rel
        if not path.exists():
            fail(f"{rel} missing")
            continue
        src = path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(src, filename=str(path))
            ok(f"{rel} parses")
        except SyntaxError as exc:
            fail(f"{rel} SyntaxError: {exc}")
            continue
        # red line: every function annotated + public docstring
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                ret_ok = node.returns is not None
                args = node.args.args + node.args.kwonlyargs
                ann_ok = all(a.annotation is not None for a in args if a.arg != "self")
                doc_ok = ast.get_docstring(node) is not None
                if node.name.startswith("_"):
                    check(ret_ok and ann_ok, f"{rel}:{node.name} is fully annotated")
                else:
                    check(ret_ok and ann_ok and doc_ok, f"{rel}:{node.name} annotated + documented")

    main_src = (ROOT / "backend/app/main.py").read_text(encoding="utf-8")
    check('"/health"' in main_src, "main.py exposes /health")
    check("create_app" in main_src, "main.py uses an app factory")
    check("from __future__ import annotations" in main_src, "main.py uses PEP 563 annotations")

    req = (ROOT / "backend/requirements.txt").read_text(encoding="utf-8")
    for pkg in ("fastapi", "uvicorn", "SQLAlchemy", "asyncpg", "alembic", "redis",
                "celery", "pydantic", "pydantic-settings", "python-jose", "bcrypt",
                "email-validator", "aiofiles", "httpx", "PyYAML", "jsonschema",
                "Pillow", "GitPython", "pytest", "ruff", "mypy"):
        check(re.search(rf"(?im)^\s*{re.escape(pkg)}[\[><=~!]", req) is not None, f"requirements.txt pins {pkg}")
    # email-validator backs Pydantic EmailStr; batch 5 proved the app fails to
    # even import without it, so it belongs on the must-pin list.
    #
    # aiosmtplib was deliberately dropped in batch 5: SMTP delivery uses the
    # stdlib `smtplib` run in a worker thread (see app/services/email.py), so a
    # third-party async SMTP package would be an unused dependency. Guard
    # against it creeping back in.
    check(
        re.search(r"(?im)^\s*aiosmtplib[\[><=~!]", req) is None,
        "requirements.txt does NOT pin aiosmtplib (stdlib smtplib is used)",
    )
    # every pin must be bounded (no naked package names)
    naked = [
        line.strip() for line in req.splitlines()
        if line.strip() and not line.strip().startswith("#")
        and not re.search(r"[<>=~!]", line)
    ]
    check(not naked, f"every dependency is version-bounded" if not naked else f"unbounded deps: {naked}")


# ---------------------------------------------------------------- tree
def validate_tree() -> None:
    """Confirm the promised batch-1 file set actually exists."""
    print("\n[7] delivered file set")
    expected = [
        ".env.example", ".gitignore", ".gitattributes", ".dockerignore",
        "Makefile", "README.md",
        "backend/Dockerfile", "backend/.dockerignore", "backend/requirements.txt",
        "backend/pyproject.toml", "backend/entrypoint.sh", "backend/app/main.py",
        "backend/app/__init__.py",
        "deploy/docker-compose.core.yml", "deploy/docker-compose.yml",
        "deploy/docker-compose.override.example.yml",
        "deploy/nginx/nginx.conf", "deploy/nginx/templates/app.conf.template",
        "deploy/nginx/snippets/security-headers.conf", "deploy/nginx/conf.d/README.md",
        "deploy/postgres/init-extensions.sql", "deploy/certbot/README.md",
        "scripts/backup.sh", "scripts/restore.sh", "scripts/cron.example",
        "scripts/dev.ps1",
        "docs/00-文件清单与交付计划.md",
    ]
    missing = [f for f in expected if not (ROOT / f).exists()]
    check(not missing, f"all {len(expected)} batch-1 files present" if not missing else f"missing: {missing}")

    # the stale conf.d/app.conf must be gone (replaced by the template)
    check(
        not (ROOT / "deploy/nginx/conf.d/app.conf").exists(),
        "stale deploy/nginx/conf.d/app.conf is removed",
    )

    # Dockerfile must not run as root and must have a healthcheck
    df = (ROOT / "backend/Dockerfile").read_text(encoding="utf-8")
    check("USER appuser" in df, "Dockerfile drops to a non-root user")
    check("HEALTHCHECK" in df, "Dockerfile declares a HEALTHCHECK")
    check("AS builder" in df and "AS runtime" in df, "Dockerfile is multi-stage")
    check("--no-install-recommends" in df, "Dockerfile avoids recommended packages")
    check("rm -rf /var/lib/apt/lists/*" in df, "Dockerfile cleans apt lists")

    ent = (ROOT / "backend/entrypoint.sh").read_text(encoding="utf-8")
    check("alembic.ini not present yet" in ent, "entrypoint tolerates missing alembic (batch 4 not delivered)")
    check("wait_for_postgres" in ent, "entrypoint waits for postgres before migrating")
    check("exec uvicorn" in ent, "entrypoint execs uvicorn (PID 1 signal handling)")

    mk = (ROOT / "Makefile").read_text(encoding="utf-8")
    for target in ("help", "env", "up", "down", "migrate-core", "backup", "clean", "health", "dev.ps1"):
        check(target in mk, f"Makefile references {target}")
    # Makefile rule: RECIPE lines must be TAB-indented or make dies with
    # "missing separator". Directive continuation lines (a `\` at the end
    # of a column-0 line) may legitimately be space-indented -- .PHONY
    # lists are written that way. So only flag space indentation while we
    # are inside a rule body.
    in_recipe = False
    in_continuation = False
    cont_is_recipe = False
    bad_recipe: list[int] = []
    for lineno, raw in enumerate(mk.splitlines(), 1):
        if in_continuation:
            # Continuation of the previous logical line: indentation style
            # is inherited, so nothing to complain about here.
            in_continuation = raw.rstrip().endswith("\\")
            continue

        stripped = raw.strip()
        if not stripped:
            # A blank line ends a recipe body.
            in_recipe = False
            continue
        if stripped.startswith("#"):
            continue

        if raw.startswith("\t"):
            # A real recipe line. Correct.
            in_recipe = True
            in_continuation = raw.rstrip().endswith("\\")
            cont_is_recipe = True
            continue

        if raw.startswith(" "):
            # Space-indented and NOT a continuation. Inside a rule body
            # this is the classic "missing separator" bug.
            if in_recipe:
                bad_recipe.append(lineno)
            in_continuation = raw.rstrip().endswith("\\")
            cont_is_recipe = False
            continue

        # Column 0: a target rule, a variable assignment or a directive.
        # Any of them closes the previous recipe body.
        in_recipe = False
        in_continuation = raw.rstrip().endswith("\\")
        cont_is_recipe = False

    check(
        not bad_recipe,
        "Makefile recipe lines are TAB-indented"
        if not bad_recipe
        else f"space-indented lines inside rule bodies: {bad_recipe[:8]}",
    )
    # And confirm the file does contain real recipes at all, otherwise the
    # check above would pass vacuously on an empty file.
    check(
        any(line.startswith("\t") for line in mk.splitlines()),
        "Makefile contains TAB-indented recipes (check is not vacuous)",
    )

    rd = (ROOT / "README.md").read_text(encoding="utf-8")
    for section in ("环境要求", "5 分钟跑起来", "默认账号", "API 简要说明", "常见报错", "备份与恢复", "升级步骤", "安全说明与能力边界"):
        check(section in rd, f"README contains 「{section}」")
    # red line: must not overpromise screenshot protection
    check("做不到「防截图」" in rd or "不能" in rd, "README states screenshot blocking is impossible")
    check("查不出" not in rd, "README does not claim untraceable leaks")

    sql = (ROOT / "deploy/postgres/init-extensions.sql").read_text(encoding="utf-8")
    check("CREATE EXTENSION IF NOT EXISTS pg_trgm" in sql, "init-extensions.sql enables pg_trgm")
    check("CREATE EXTENSION IF NOT EXISTS unaccent" in sql, "init-extensions.sql enables unaccent")
    check("IF NOT EXISTS" in sql, "init-extensions.sql is idempotent")


def main() -> int:
    """Run every validation group and report.

    Returns:
        int: 0 when all checks pass, 1 otherwise.
    """
    yaml = yaml_available()
    if yaml is None:
        print("PyYAML is not installed -- attempting install into user site ...")
        import subprocess

        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "PyYAML"], check=False)
        yaml = yaml_available()
    if yaml is None:
        fail("PyYAML unavailable; compose files cannot be validated")
    else:
        validate_compose(yaml)

    validate_nginx()
    validate_env()
    validate_shell()
    validate_ps1()
    validate_python()
    validate_tree()

    print("\n" + "=" * 62)
    print(f"checks run : {CHECKS}")
    print(f"failures   : {len(FAILURES)}")
    if FAILURES:
        print("\nFailed checks:")
        for f in FAILURES:
            print(f"  - {f}")
    print("=" * 62)
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
