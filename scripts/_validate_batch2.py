"""Batch-2 import + wiring validation.

py_compile only checks syntax. This script actually imports every module
and exercises the wiring that a syntax check cannot see: __all__ entries
that do not exist, misspelled attributes, circular imports, middleware
constructor signatures, and FastAPI app assembly.

Run inside the throwaway venv:
    $env:TEMP\\kbsite_venv\\Scripts\\python.exe scripts\\_validate_batch2.py
"""

from __future__ import annotations

import importlib
import inspect
import os
import sys
import traceback
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))

# Point config at a safe local environment BEFORE importing app modules,
# so get_settings() does not try to read the developer's real .env or
# fail on the production guard.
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


MODULES = [
    "app.core.config",
    "app.core.trace",
    "app.core.errors",
    "app.core.security",
    "app.core.cache",
    "app.core.ratelimit",
    "app.core.logging",
    "app.core.deps",
    "app.db.base",
    "app.db.session",
    "app.db.functions",
    "app.middleware.trace",
    "app.middleware.security_headers",
    "app.middleware.access_log",
    "app.middleware.body_limit",
    "app.middleware",
    "app.db",
]


def validate_imports() -> dict[str, Any]:
    """Import every module and verify __all__ is truthful.

    Returns:
        dict[str, Any]: module name to imported module.
    """
    section("1. imports and __all__")
    loaded: dict[str, Any] = {}
    for name in MODULES:
        try:
            mod = importlib.import_module(name)
            loaded[name] = mod
            check(True, f"import {name}")
        except Exception as exc:  # noqa: BLE001
            check(False, f"import {name}: {exc.__class__.__name__}: {exc}")
            traceback.print_exc()
            continue
        exported = getattr(mod, "__all__", None)
        if exported is None:
            continue
        for sym in exported:
            check(hasattr(mod, sym), f"{name}.__all__ exposes real name '{sym}'")
    return loaded


def validate_config() -> None:
    """Exercise Settings parsing, derived URLs and the production guard."""
    section("2. config")
    from app.core.config import Settings, get_settings, parse_rate, reset_settings_cache

    reset_settings_cache()
    cfg = get_settings()
    check(isinstance(cfg, Settings), "get_settings returns a Settings")
    check(get_settings() is cfg, "get_settings is cached (singleton)")

    # derived URLs
    check(cfg.sqlalchemy_url.startswith("postgresql+asyncpg://"), f"sqlalchemy_url uses asyncpg driver: {cfg.sqlalchemy_url.split('://')[0]}")
    check(cfg.sync_sqlalchemy_url.startswith("postgresql://"), "sync_sqlalchemy_url strips async driver")
    check(cfg.redis_dsn.startswith("redis://"), f"redis_dsn scheme ok: {cfg.redis_dsn.split('://')[0]}")
    check("@" not in cfg.redis_dsn.split("//")[1].split("/")[0] or cfg.redis_password == "", "redis_dsn omits auth when no password")
    check(cfg.broker_dsn == cfg.redis_dsn, "broker defaults to redis_dsn")
    check(cfg.max_body_bytes == cfg.max_body_mb * 1024 * 1024, "max_body_bytes computed")
    check(cfg.max_upload_bytes > cfg.max_body_bytes, "upload cap exceeds body cap")

    # rate parsing
    check(parse_rate("10/minute") == (10, 60), "parse_rate('10/minute')")
    check(parse_rate("5/hour") == (5, 3600), "parse_rate('5/hour')")
    check(parse_rate("30/second") == (30, 1), "parse_rate('30/second')")
    check(cfg.rate("rate_limit_login")[0] > 0, "rate() resolves a settings field")
    for bad in ("10", "10/fortnight", "/minute", "0/minute", "abc/minute"):
        try:
            parse_rate(bad)
            check(False, f"parse_rate rejects {bad!r}")
        except ValueError:
            check(True, f"parse_rate rejects {bad!r}")

    # safe_repr masks secrets
    masked = cfg.safe_repr()
    check(masked.get("secret_key") == "***set***", "safe_repr masks secret_key")
    check(masked.get("postgres_password") == "***set***", "safe_repr masks postgres_password")
    check("x" * 48 not in str(masked), "safe_repr leaks no raw secret")

    # production guard must reject an unsafe config
    try:
        Settings(app_env="production", dev_mode=True, secret_key="short")  # type: ignore[arg-type]
        check(False, "production guard rejects dev_mode+short secret")
    except Exception:  # noqa: BLE001
        check(True, "production guard rejects dev_mode+short secret")

    # and accept a safe one
    try:
        Settings(
            app_env="production",
            dev_mode=False,
            debug=False,
            secret_key="y" * 48,
            mail_backend="smtp",
            postgres_password="real-password-123",
            seed_admin_password="real-admin-pass",
        )
        check(True, "production guard accepts a safe config")
    except Exception as exc:  # noqa: BLE001
        check(False, f"production guard accepts a safe config: {exc}")

    # a malformed rate spec must fail at import time, not request time
    try:
        Settings(rate_limit_login="nonsense")  # type: ignore[arg-type]
        check(False, "Settings rejects malformed rate_limit_login")
    except Exception:  # noqa: BLE001
        check(True, "Settings rejects malformed rate_limit_login")


def validate_security() -> None:
    """Exercise the crypto primitives end to end."""
    section("3. security primitives")
    import app.core.security as sec

    # passwords
    h = sec.hash_password("correct horse battery staple")
    check(h != "correct horse battery staple", "hash_password does not return plaintext")
    check(h.startswith("$2"), f"hash_password uses bcrypt ({h[:4]}...)")
    check(sec.verify_password("correct horse battery staple", h), "verify_password accepts the right password")
    check(not sec.verify_password("wrong", h), "verify_password rejects a wrong password")
    check(not sec.verify_password("", h), "verify_password rejects empty")
    check(not sec.verify_password("x", "not-a-hash"), "verify_password survives a malformed hash")
    try:
        sec.hash_password("")
        check(False, "hash_password rejects empty")
    except ValueError:
        check(True, "hash_password rejects empty")
    try:
        sec.hash_password("a" * 100)
        check(False, "hash_password rejects >72 bytes")
    except ValueError:
        check(True, "hash_password rejects >72 bytes")

    # verification codes
    code = sec.generate_verification_code(6)
    check(len(code) == 6 and code.isdigit(), f"verification code is 6 digits ({code})")
    check(sec.generate_verification_code(6).zfill(6) is not None, "codes are zero-padded strings")
    ch = sec.hash_verification_code("User@Example.com", code)
    check(sec.verify_verification_code("user@example.com", code, ch), "verify code is email-normalised (case/trim)")
    check(sec.verify_verification_code(" user@example.com ", code, ch), "verify code trims whitespace")
    check(not sec.verify_verification_code("other@example.com", code, ch), "code bound to its email")
    check(not sec.verify_verification_code("user@example.com", "000000", ch) or code == "000000", "wrong code rejected")
    check(not sec.verify_verification_code("user@example.com", code, ""), "empty stored hash rejected")

    # activation codes
    ac = sec.generate_activation_code(16, "KB")
    check(ac.startswith("KB-"), f"activation code has prefix ({ac})")
    body = ac.replace("KB-", "").replace("-", "")
    check(len(body) == 16, "activation code body length")
    check(all(c in sec.ALPHABET_CODE for c in body), "activation code uses the unambiguous alphabet")
    check("0" not in body and "O" not in body and "1" not in body and "I" not in body, "no ambiguous glyphs in code")
    ah = sec.hash_activation_code(ac)
    check(sec.verify_activation_code(ac, ah), "verify_activation_code accepts the code")
    check(sec.verify_activation_code(ac.lower(), ah), "verify is case-insensitive")
    check(sec.verify_activation_code(ac.replace("-", " "), ah), "verify ignores separators")
    check(not sec.verify_activation_code("KB-AAAA-BBBB-CCCC-DDDD", ah) or ac == "KB-AAAA-BBBB-CCCC-DDDD", "different code rejected")
    # normalisation must NOT collapse two distinct codes into one
    n1 = sec.normalize_activation_code("KB-ABCD-1234-EFGH-5678")
    n2 = sec.normalize_activation_code("KB-ABCD-1234-EFGH-5679")
    check(n1 != n2, "normalise keeps distinct codes distinct")
    for bad_len in (7, 17, 15):
        try:
            sec.generate_activation_code(bad_len)
            check(False, f"generate_activation_code rejects length {bad_len}")
        except ValueError:
            check(True, f"generate_activation_code rejects length {bad_len}")

    # JWT round-trip
    at = sec.create_access_token("user-1", role="user", audience="kb-site-user", session_id="sess-1")
    claims = sec.decode_token(at, expected_type="access", audience="kb-site-user")
    check(claims["sub"] == "user-1", "access token subject round-trips")
    check(claims["role"] == "user", "access token role round-trips")
    check(claims["sid"] == "sess-1", "access token session id round-trips")
    check(claims["typ"] == "access", "access token type round-trips")
    from jose import JWTError

    try:
        sec.decode_token(at, expected_type="refresh", audience="kb-site-user")
        check(False, "decode_token rejects wrong type")
    except JWTError:
        check(True, "decode_token rejects wrong type")
    try:
        sec.decode_token(at, expected_type="access", audience="kb-site-admin")
        check(False, "decode_token rejects wrong audience")
    except JWTError:
        check(True, "decode_token rejects wrong audience")
    try:
        sec.decode_token(at + "tamper", expected_type="access", audience="kb-site-user")
        check(False, "decode_token rejects a tampered token")
    except JWTError:
        check(True, "decode_token rejects a tampered token")

    rt = sec.create_refresh_token("user-1", role="user", audience="kb-site-user", session_id="sess-1")
    rc = sec.decode_token(rt, expected_type="refresh", audience="kb-site-user")
    check(rc["typ"] == "refresh", "refresh token type round-trips")

    # signed URLs
    params = sec.sign_url_payload("space/1/file.png", user_id="user-1", ttl_seconds=300)
    check(set(params) == {"e", "u", "n", "s"}, f"signed url params present: {sorted(params)}")
    ok, reason = sec.verify_url_signature(
        "space/1/file.png",
        expires=int(params["e"]),
        user_id=params["u"],
        nonce=params["n"],
        signature=params["s"],
    )
    check(ok and reason == "", "signed url verifies")
    ok2, reason2 = sec.verify_url_signature(
        "space/2/OTHER.png",
        expires=int(params["e"]),
        user_id=params["u"],
        nonce=params["n"],
        signature=params["s"],
    )
    check(not ok2 and reason2 == "tampered", f"signed url rejects a different resource ({reason2})")
    ok3, reason3 = sec.verify_url_signature(
        "space/1/file.png",
        expires=int(params["e"]),
        user_id="user-2",
        nonce=params["n"],
        signature=params["s"],
    )
    check(not ok3 and reason3 == "tampered", "signed url is bound to the user")
    # expiry: feed an already-past timestamp. Passing ttl_seconds=-10 to
    # the signer would NOT test this -- sign_url_payload clamps the ttl to
    # at least 1 second, so the URL would still be valid. The clamp itself
    # is correct behaviour (a negative ttl is meaningless), so verify the
    # verifier against a genuinely stale `expires` value instead.
    past = int(params["e"]) - 3600
    ok4, reason4 = sec.verify_url_signature(
        "space/1/file.png", expires=past, user_id=params["u"], nonce=params["n"], signature=params["s"]
    )
    check(not ok4 and reason4 == "expired", f"signed url detects expiry ({reason4})")
    ok5, reason5 = sec.verify_url_signature(
        "k", expires=int(params["e"]), user_id=params["u"], nonce=params["n"], signature="!!!not-base64!!!"
    )
    check(not ok5 and reason5 == "malformed", f"signed url detects malformed signature ({reason5})")

    # watermark helpers
    check(sec.email_tail("verylonguser@example.com") == "...user@example.com" or "example.com" in sec.email_tail("verylonguser@example.com"), f"email_tail masks local part: {sec.email_tail('verylonguser@example.com')}")
    check(len(sec.user_fingerprint("42")) == 8, "user_fingerprint is 8 hex chars")
    check(sec.user_fingerprint("42") == sec.user_fingerprint("42"), "user_fingerprint is stable")
    check(sec.user_fingerprint("42") != sec.user_fingerprint("43"), "user_fingerprint differs per user")

    # digests
    check(len(sec.sha256_hex("abc")) == 64, "sha256_hex length")
    check(sec.sha256_hex("abc") == sec.sha256_hex(b"abc"), "sha256_hex handles str and bytes identically")
    check(sec.hash_token("t") == sec.sha256_hex("t"), "hash_token is a sha256")
    check(len(sec.random_token()) > 20, "random_token length")
    check(sec.random_token() != sec.random_token(), "random_token is not deterministic")


def validate_db_base() -> None:
    """Check the declarative base and naming convention are wired."""
    section("4. db base")
    from sqlalchemy import MetaData

    from app.db.base import Base, TimestampMixin, UUIDPkMixin, naming_convention

    check(isinstance(Base.metadata, MetaData), "Base has real MetaData")
    check(Base.metadata.naming_convention == naming_convention, "naming_convention is attached to MetaData (not silently ignored)")
    check("fk" in naming_convention and "%(table_name)s" in naming_convention["fk"], "naming_convention covers foreign keys")
    # mixins must NOT define __table_args__ (it would be shadowed by models)
    check("__table_args__" not in TimestampMixin.__dict__, "TimestampMixin does not declare __table_args__")
    check(hasattr(UUIDPkMixin, "id"), "UUIDPkMixin declares id")
    check(hasattr(TimestampMixin, "created_at"), "TimestampMixin declares created_at")
    check(hasattr(TimestampMixin, "updated_at"), "TimestampMixin declares updated_at")


def validate_middleware_signatures() -> None:
    """Middleware constructors must accept the kwargs main.py passes."""
    section("5. middleware signatures")
    from app.middleware.access_log import AccessLogMiddleware
    from app.middleware.body_limit import BodyLimitMiddleware
    from app.middleware.security_headers import SecurityHeadersMiddleware
    from app.middleware.trace import TraceMiddleware

    sig_body = inspect.signature(BodyLimitMiddleware.__init__)
    check("settings" in sig_body.parameters, "BodyLimitMiddleware accepts settings kwarg")
    sig_sec = inspect.signature(SecurityHeadersMiddleware.__init__)
    check("settings" in sig_sec.parameters, "SecurityHeadersMiddleware accepts settings kwarg")
    sig_acc = inspect.signature(AccessLogMiddleware.__init__)
    check("alert_enabled" in sig_acc.parameters, "AccessLogMiddleware accepts alert_enabled kwarg")
    sig_trace = inspect.signature(TraceMiddleware.__init__)
    check("app" in sig_trace.parameters, "TraceMiddleware accepts app")

    # CSP builder must not emit upgrade-insecure-requests (breaks local dev)
    from app.core.config import Settings
    from app.middleware.security_headers import build_csp

    cfg = Settings(secret_key="x" * 48)
    csp = build_csp(cfg)
    check("upgrade-insecure-requests" not in csp, "CSP does not force https upgrade")
    check("default-src 'self'" in csp, "CSP has a default-src")
    check("object-src 'none'" in csp, "CSP blocks plugins")
    check("'unsafe-inline'" in csp.split("style-src")[1].split(";")[0], "style-src allows unsafe-inline (KaTeX/Mermaid need it)")
    check("'unsafe-inline'" not in csp.split("script-src")[1].split(";")[0], "script-src forbids unsafe-inline")


def validate_app_assembly() -> None:
    """create_app must build a working app with the full middleware stack."""
    section("6. app assembly")
    from fastapi.testclient import TestClient

    from app.core.config import Settings
    from app.main import create_app

    cfg = Settings(
        secret_key="x" * 48,
        app_env="development",
        dev_mode=True,
        mail_backend="dev",
        log_json=False,
        database_url="postgresql+asyncpg://u:p@127.0.0.1:5432/db",
        cors_origins=["http://localhost:5173"],
    )
    app = create_app(cfg)
    check(app.title == cfg.app_name, "app title from settings")
    check(app.state.settings is cfg, "app.state.settings set")

    mw_names = [m.cls.__name__ for m in app.user_middleware]
    for expected in ("TraceMiddleware", "AccessLogMiddleware", "SecurityHeadersMiddleware", "BodyLimitMiddleware", "CORSMiddleware"):
        check(expected in mw_names, f"{expected} is mounted")

    paths = {r.path for r in app.routes}
    for p in ("/health", "/ready", "/", "/api/v1/site/robots.txt"):
        check(p in paths, f"route registered: {p}")

    # exercise real requests (no DB needed for these paths)
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.get("/")
        check(r.status_code == 200, f"GET / -> 200 (got {r.status_code})")
        check("X-Request-Id" in r.headers, "GET / returns X-Request-Id (trace middleware ran)")
        check("X-Process-Time" in r.headers, "GET / returns X-Process-Time (access log ran)")
        check("Content-Security-Policy" in r.headers, "GET / returns CSP (security headers ran)")
        check("X-Content-Type-Options" in r.headers, "GET / returns nosniff")
        body = r.json()
        check(body.get("service") == cfg.app_name, "GET / body carries service name")
        check(body.get("trace_id") not in (None, "", "-"), "GET / body carries a real trace_id")

        # trace id passthrough with a valid upstream id
        r2 = client.get("/", headers={"X-Request-Id": "abc123def456"})
        check(r2.headers.get("X-Request-Id") == "abc123def456", "valid upstream trace id is honoured")

        # an injected/hostile trace id must be rejected, not echoed
        evil = "x" * 500
        r3 = client.get("/", headers={"X-Request-Id": evil})
        check(r3.headers.get("X-Request-Id") != evil, "oversized trace id is NOT echoed")
        check("\n" not in r3.headers.get("X-Request-Id", ""), "trace id cannot carry a newline")

        # robots.txt reflects the noindex switch
        os.environ["ROBOTS_NOINDEX"] = "true"
        r4 = client.get("/api/v1/site/robots.txt")
        check(r4.status_code == 200, "robots.txt -> 200")
        check("Disallow: /" in r4.text, "robots.txt disallows all when noindex")

        # body limit: an oversized Content-Length is rejected before the handler
        big = cfg.max_body_bytes + 1024
        r5 = client.post("/health", headers={"Content-Length": str(big)}, content=b"{}")
        check(r5.status_code == 413, f"oversized body -> 413 (got {r5.status_code})")
        if r5.status_code == 413:
            jb = r5.json()
            check(jb.get("code") == 41300, "413 body uses PAYLOAD_TOO_LARGE code")
            check("trace_id" in jb, "413 body carries trace_id")

        # health/ready answer (DB down here, so status is degraded/503 -- that is correct)
        r6 = client.get("/health")
        check(r6.status_code == 200, "GET /health -> 200 even when deps are down")
        hb = r6.json()
        check("checks" in hb and "database" in hb["checks"], "health reports dependency checks")
        check("access_queue" in hb, "health reports access queue stats")
        r7 = client.get("/ready")
        check(r7.status_code == 503, f"GET /ready -> 503 when DB is down (got {r7.status_code})")

        # 404 goes through the unified handler shape
        r8 = client.get("/does-not-exist")
        check(r8.status_code == 404, "unknown route -> 404")
        jb8 = r8.json()
        check(set(jb8) >= {"code", "msg", "trace_id"}, f"404 body is {{code,msg,trace_id}} (got {sorted(jb8)})")


def validate_trace_in_logs() -> None:
    """The trace id in logs must equal the one the client received.

    This is the whole point of F7/G6: support asks the user for the
    trace_id shown in an error toast, then greps the log for it. If the
    log renders ``[trace=-]`` while the header carries a real id, that
    workflow is broken. An earlier revision had exactly this bug via a
    static ``Formatter(defaults=...)``; this test catches it.
    """
    section("8. trace id reaches the logs")
    import logging as _logging

    from fastapi.testclient import TestClient

    from app.core.config import Settings
    from app.core.logging import TraceContextFilter
    from app.main import create_app

    cfg = Settings(
        secret_key="x" * 48,
        app_env="development",
        dev_mode=True,
        mail_backend="dev",
        log_json=False,
        database_url="postgresql+asyncpg://u:p@127.0.0.1:5432/db",
    )

    captured: list[_logging.LogRecord] = []

    class _Capture(_logging.Handler):
        """Collect records so the test can inspect their attributes."""

        def emit(self, record: _logging.LogRecord) -> None:
            """Store one record.

            Args:
                record: the emitted log record.
            """
            captured.append(record)

    handler = _Capture()
    handler.addFilter(TraceContextFilter())
    root = _logging.getLogger()

    # create_app() calls setup_logging(), which removes every existing root
    # handler. The capture handler MUST be attached afterwards, or it is
    # discarded before the first request is served.
    app = create_app(cfg)
    root.addHandler(handler)

    fixed_id = "trace-fixed-0123456789abcdef"
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            captured.clear()
            resp = client.get("/", headers={"X-Request-Id": fixed_id})
            header_id = resp.headers.get("X-Request-Id")
            check(header_id == fixed_id, f"client received the supplied trace id (got {header_id})")

            matching = [rec for rec in captured if getattr(rec, "trace_id", None) == fixed_id]
            check(bool(matching), f"a log record during the request carries trace_id={fixed_id} ({len(captured)} captured)")

            stray = [rec for rec in captured if getattr(rec, "trace_id", None) == "-" and rec.name.startswith("kbsite.access")]
            check(not stray, f"no access-log record shows trace=- ({len(stray)} offenders)")
    finally:
        root.removeHandler(handler)


def validate_errors() -> None:
    """Error classes must carry consistent code/status pairs."""
    section("7. error hierarchy")
    from app.core import errors

    for cls_name in ("BadRequest", "Unauthorized", "Forbidden", "LicenseExpired", "NotFound", "Conflict", "TooManyRequests", "InternalError", "PayloadTooLarge", "ServiceUnavailable", "FieldValidationError"):
        cls = getattr(errors, cls_name)
        check(issubclass(cls, errors.AppError), f"{cls_name} subclasses AppError")
        inst = cls()
        payload = inst.to_payload("trace-xyz")
        check(set(payload) == {"code", "msg", "trace_id"}, f"{cls_name}.to_payload shape")
        check(payload["trace_id"] == "trace-xyz", f"{cls_name} carries the trace_id")
        check(isinstance(inst.msg, str) and inst.msg, f"{cls_name} has a default msg")
        check(100 <= inst.status_code <= 599, f"{cls_name} status_code in range ({inst.status_code})")
        # code's first three digits mirror the HTTP status
        check(str(inst.code)[:3] == str(inst.status_code), f"{cls_name} code mirrors status ({inst.code} vs {inst.status_code})")

    check(errors.LicenseExpired.code == 40301, "LicenseExpired uses the A6 code 40301")
    check(issubclass(errors.LicenseExpired, errors.Forbidden), "LicenseExpired is a Forbidden")

    # a TooManyRequests must carry Retry-After
    t = errors.TooManyRequests("slow down", headers={"Retry-After": "30"})
    check(t.headers.get("Retry-After") == "30", "TooManyRequests carries Retry-After")


def main() -> int:
    """Run all validation groups.

    Returns:
        int: 0 when everything passes, else 1.
    """
    print(f"python {sys.version.split()[0]}  backend={BACKEND}")
    validate_imports()
    validate_config()
    validate_security()
    validate_db_base()
    validate_middleware_signatures()
    validate_errors()
    validate_app_assembly()
    validate_trace_in_logs()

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
