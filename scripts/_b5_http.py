"""HTTP end-to-end checks for batch 5.

Drives the real FastAPI app over an in-process ASGI transport (no socket,
no uvicorn) against the scratch PostgreSQL, so it exercises the actual
routing, Pydantic validation, middleware, rate-limit dependencies and the
``ok``/error envelopes exactly as a browser would -- just without HTTP
plumbing.

The app reads its configuration from the environment through the cached
settings singleton, so this module points that singleton at the scratch
database before building the app, and resets it afterwards.
"""

from __future__ import annotations

import os

from httpx import ASGITransport, AsyncClient

from _b5_support import check, section, uniq_email


def _point_env_at(dsn: str, secret: str) -> None:
    """Aim the settings singleton at the scratch database (dev mail)."""
    os.environ["DATABASE_URL"] = dsn
    os.environ["APP_ENV"] = "development"
    os.environ["DEV_MODE"] = "true"
    os.environ["MAIL_BACKEND"] = "dev"
    os.environ["SECRET_KEY"] = secret
    os.environ["REGISTRATION_ENABLED"] = "true"
    # 127.0.0.1, not localhost: localhost resolves to IPv6 ::1 first here, but
    # compose Redis maps IPv4 only, so a localhost host times out and the
    # cache/ratelimit path degrades (fails open) instead of executing. See the
    # matching note in _b5_support.make_settings.
    os.environ["REDIS_HOST"] = "127.0.0.1"
    os.environ["REDIS_PORT"] = "6379"
    # Generous endpoint rate limits for this functional test. Redis is now
    # really connected (above), so the limiter actually runs; with the default
    # 5/minute send-code cap, calling these endpoints ~5 times from one IP sits
    # right on the boundary and a second run inside 60s would 429. Rate-limit
    # behaviour itself is validated separately (the atomic Lua limiter in
    # batch 2, the hourly mail cap in S19), so this suite raises the ceilings
    # to stay deterministic rather than re-testing throttling here.
    os.environ["RATE_LIMIT_SEND_CODE"] = "10000/minute"
    os.environ["RATE_LIMIT_LOGIN"] = "10000/minute"
    os.environ["MAIL_RATE_LIMIT_PER_HOUR"] = "10000"


async def run(dsn: str, secret: str) -> None:
    """Run every HTTP-layer check against the live app.

    Args:
        dsn: asyncpg DSN of the scratch database (already migrated).
        secret: SECRET_KEY the app should sign tokens with.
    """
    _point_env_at(dsn, secret)

    # Reset the cached singletons so the app picks up the scratch DSN and
    # test secret rather than anything a previous import cached.
    from app.core.config import reset_settings_cache
    from app.db.session import dispose_engine, get_engine

    reset_settings_cache()
    await dispose_engine()
    get_engine(for_tests=True)  # NullPool so the scratch DB can be dropped

    from app.main import create_app

    app = create_app()
    transport = ASGITransport(app=app)
    prefix = "/api/v1"

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        section("H1. send-code returns an envelope with a dev code")
        email = uniq_email("http.example.com")
        r = await client.post(
            f"{prefix}/auth/send-code",
            json={"email": email, "purpose": "register"},
        )
        check(r.status_code == 200, f"send-code HTTP 200 (got {r.status_code})")
        body = r.json()
        check(body.get("code") == 0, "send-code envelope code == 0")
        dev_code = (body.get("data") or {}).get("dev_code")
        check(bool(dev_code) and len(dev_code) == 6, "dev_code present and 6 digits")

        section("H2. register consumes the code + activation, returns tokens")
        # Seed an activation code straight into the scratch DB via the app's
        # own session factory, so the HTTP flow redeems a real row.
        from app.db.session import get_session_factory
        from _b5_support import seed_activation_code

        factory = get_session_factory()
        async with factory() as s:
            raw_code = await seed_activation_code(s, raw="")
            await s.commit()

        r = await client.post(
            f"{prefix}/auth/register",
            json={"email": email, "code": dev_code, "activation_code": raw_code},
        )
        check(r.status_code == 200, f"register HTTP 200 (got {r.status_code})")
        rbody = r.json()
        check(rbody.get("code") == 0, "register envelope code == 0")
        data = rbody.get("data") or {}
        access = data.get("access_token")
        refresh = data.get("refresh_token")
        check(bool(access), "register returned an access_token")
        check(bool(refresh), "register returned a refresh_token")
        check((data.get("user") or {}).get("email") == email, "user projection echoes email")
        check((data.get("user") or {}).get("license_status") == "active", "license active")

        section("H3. /auth/me with the token returns the user; without it, 401")
        r = await client.get(f"{prefix}/auth/me", headers={"Authorization": f"Bearer {access}"})
        check(r.status_code == 200, f"me HTTP 200 with token (got {r.status_code})")
        check((r.json().get("data") or {}).get("email") == email, "me returns the email")

        r = await client.get(f"{prefix}/auth/me")
        check(r.status_code == 401, f"me HTTP 401 without token (got {r.status_code})")
        ebody = r.json()
        check(isinstance(ebody.get("code"), int), "401 body carries a numeric code")
        check(bool(ebody.get("trace_id")), "401 body carries a trace_id")

        section("H4. a used code cannot register a second account (single-use)")
        email2 = uniq_email("http.example.com")
        r = await client.post(f"{prefix}/auth/send-code", json={"email": email2, "purpose": "register"})
        code2 = (r.json().get("data") or {}).get("dev_code")
        r = await client.post(
            f"{prefix}/auth/register",
            json={"email": email2, "code": code2, "activation_code": raw_code},
        )
        # The activation code had seats=1 and is already redeemed, so this
        # must fail -- proving A2 "one code, one email" at the HTTP layer.
        check(r.json().get("code") != 0, "reused activation code is rejected")

        section("H5. passwordless login round trip")
        r = await client.post(f"{prefix}/auth/send-code", json={"email": email, "purpose": "login"})
        login_code = (r.json().get("data") or {}).get("dev_code")
        r = await client.post(f"{prefix}/auth/login", json={"email": email, "code": login_code})
        check(r.status_code == 200, f"login HTTP 200 (got {r.status_code})")
        check(bool((r.json().get("data") or {}).get("access_token")), "login returned a token")

        section("H6. bad verification code yields an error envelope, not a 500")
        r = await client.post(f"{prefix}/auth/send-code", json={"email": email, "purpose": "login"})
        r = await client.post(f"{prefix}/auth/login", json={"email": email, "code": "000000"})
        check(r.json().get("code") != 0, "wrong code rejected with a business error")
        check("trace_id" in r.json(), "wrong-code error carries trace_id")

        section("H7. validation rejects a malformed email (Pydantic, 4xx)")
        r = await client.post(f"{prefix}/auth/send-code", json={"email": "not-an-email", "purpose": "login"})
        check(r.status_code in (400, 422), f"malformed email rejected (got {r.status_code})")

        section("H8. logout revokes; the old access token then fails /me")
        r = await client.post(
            f"{prefix}/auth/logout",
            json={},
            headers={"Authorization": f"Bearer {access}"},
        )
        check(r.status_code == 200, f"logout HTTP 200 (got {r.status_code})")
        r = await client.get(f"{prefix}/auth/me", headers={"Authorization": f"Bearer {access}"})
        check(r.status_code == 401, f"revoked session rejected on /me (got {r.status_code})")

        section("H9. unknown route is a 404, not a crash")
        r = await client.get(f"{prefix}/auth/does-not-exist")
        check(r.status_code == 404, f"unknown auth route 404 (got {r.status_code})")

    # Leave the process in a clean state for any later checks.
    await dispose_engine()
