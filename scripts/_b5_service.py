"""Service-layer checks for batch 5 (auth logic against live PostgreSQL).

These call :mod:`app.services.auth` directly with an explicitly injected
Settings and FakeCache, so they test the *decisions* without HTTP, without
the settings singleton and without Redis. This is the layer the code-quality
red line cares about: "any judgement of whether content can be seen must be
verifiable in a backend test." Every rule below is such a judgement.

A single async session is opened per test function and rolled back, so the
scratch database ends as it began.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from _b5_support import (
    FakeCache,
    check,
    make_settings,
    section,
    seed_activation_code,
    seed_admin,
    uniq_email,
)


async def _aexpect(coro_factory: Any) -> tuple[str, int | None]:
    """Await a coroutine expected to raise; return (class_name, code).

    Args:
        coro_factory: a zero-arg callable returning the coroutine to await.

    Returns:
        tuple[str, int | None]: the exception class name and, when the
        exception is an AppError, its numeric business code.
    """
    from app.core.errors import AppError

    try:
        await coro_factory()
    except AppError as exc:
        return (type(exc).__name__, exc.code)
    except Exception as exc:  # noqa: BLE001 - test asserts on the type
        return (type(exc).__name__, None)
    return ("NO_ERROR", None)


async def run(factory: Any, settings: Any) -> None:
    """Run every service-layer check.

    Args:
        factory: an ``async_sessionmaker`` bound to the migrated scratch DB.
        settings: the Settings to inject into every service call.
    """
    from app.core.security import (
        create_access_token,
        create_refresh_token,
        decode_token,
        generate_verification_code,
        hash_verification_code,
    )
    from app.models.enums import LicenseStatus, TokenAudience, UserRole, UserStatus
    from app.models.session import VerificationCode
    from app.models.user import User
    from app.services import auth as svc

    cache = FakeCache()

    section("S1. send_verification_code returns a dev code and stores a digest")
    async with factory() as s:
        email = uniq_email("svc.example.com")
        dev_code, resend = await svc.send_verification_code(
            s, email=email, purpose="register", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        check(dev_code is not None and len(dev_code) == 6, "dev mode returns a 6-digit code")
        check(resend == settings.verify_code_resend_interval_seconds, "resend_after echoes config")
        row = (
            await s.execute(
                VerificationCode.__table__.select().where(
                    VerificationCode.email == email.lower()
                ).order_by(VerificationCode.created_at.desc()).limit(1)
            )
        ).first()
        check(row is not None, "a VerificationCode row was persisted")
        check(row.code_hash != dev_code, "the stored value is a digest, not the plaintext code")
        check(
            hash_verification_code(email.lower(), dev_code) == row.code_hash,
            "digest matches hash(email|code) -- replay is email-bound",
        )
        await s.rollback()

    section("S2. verify_code_row consumes on success and enforces single-use")
    async with factory() as s:
        email = uniq_email("svc.example.com")
        code, _ = await svc.send_verification_code(
            s, email=email, purpose="login", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        row = await svc.verify_code_row(s, email=email, purpose="login", code=code, settings=settings)
        check(row.consumed is True, "a correct code is marked consumed")
        # Replaying the same code now fails.
        name, errcode = await _aexpect(
            lambda: svc.verify_code_row(s, email=email, purpose="login", code=code, settings=settings)
        )
        check(name == "Unauthorized", f"replaying a consumed code raises Unauthorized (got {name})")
        await s.rollback()

    section("S3. wrong code increments attempts; budget exhaustion blocks")
    async with factory() as s:
        email = uniq_email("svc.example.com")
        await svc.send_verification_code(
            s, email=email, purpose="login", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        max_attempts = settings.verify_code_max_attempts
        for i in range(max_attempts):
            name, _ = await _aexpect(
                lambda: svc.verify_code_row(
                    s, email=email, purpose="login", code="000000", settings=settings
                )
            )
            check(name == "Unauthorized", f"wrong attempt {i+1} raises Unauthorized")
        # After the budget is spent the code is dead even if correct.
        name, errcode = await _aexpect(
            lambda: svc.verify_code_row(
                s, email=email, purpose="login", code="000000", settings=settings
            )
        )
        from app.core.errors import ErrorCode

        check(errcode == ErrorCode.CODE_EXHAUSTED, "attempt budget exhausted -> CODE_EXHAUSTED")
        await s.rollback()

    section("S4. a code for one purpose cannot complete another")
    async with factory() as s:
        email = uniq_email("svc.example.com")
        code, _ = await svc.send_verification_code(
            s, email=email, purpose="login", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        name, _ = await _aexpect(
            lambda: svc.verify_code_row(s, email=email, purpose="register", code=code, settings=settings)
        )
        check(name == "NotFound", "a login code is not found for the register purpose")
        await s.rollback()

    section("S5. registration: happy path creates user + licence, consumes code")
    async with factory() as s:
        email = uniq_email("svc.example.com")
        raw_code = await seed_activation_code(s, raw="")
        code, _ = await svc.send_verification_code(
            s, email=email, purpose="register", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        pair = await svc.register_user(
            s, email=email, code=code, activation_code=raw_code,
            request_ip="127.0.0.1", settings=settings,
        )
        check(bool(pair.access_token) and bool(pair.refresh_token), "registration returns a token pair")
        check(pair.user.license_status == LicenseStatus.ACTIVE.value, "new account has an active licence")
        user = await svc.get_user_by_email(s, email)
        check(user is not None and user.role == UserRole.USER, "account created with role=user")
        check(user.entitlement is not None, "a licence row was created")
        # The activation code is now spent.
        from app.models.activation import ActivationCode
        from app.core.security import hash_activation_code

        arow = (
            await s.execute(
                ActivationCode.__table__.select().where(
                    ActivationCode.code_hash == hash_activation_code(raw_code)
                )
            )
        ).first()
        check(arow.seats_used == 1, "activation code seats_used incremented to 1")
        await s.rollback()

    section("S6. one email binds one code: second registration is rejected")
    async with factory() as s:
        email = uniq_email("svc.example.com")
        raw1 = await seed_activation_code(s, raw="")
        code, _ = await svc.send_verification_code(
            s, email=email, purpose="register", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        await svc.register_user(
            s, email=email, code=code, activation_code=raw1,
            request_ip="127.0.0.1", settings=settings,
        )
        # Same email again -> already registered.
        name, _ = await _aexpect(
            lambda: svc.register_user(
                s, email=email, code="123456", activation_code=raw1,
                request_ip="127.0.0.1", settings=settings,
            )
        )
        check(name == "Conflict", "re-registering an existing email raises Conflict")
        await s.rollback()

    section("S7. a used single-seat activation code cannot be redeemed again")
    async with factory() as s:
        raw = await seed_activation_code(s, raw="", seats=1)
        email1 = uniq_email("svc.example.com")
        c1, _ = await svc.send_verification_code(
            s, email=email1, purpose="register", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        await svc.register_user(
            s, email=email1, code=c1, activation_code=raw,
            request_ip="127.0.0.1", settings=settings,
        )
        email2 = uniq_email("svc.example.com")
        c2, _ = await svc.send_verification_code(
            s, email=email2, purpose="register", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        from app.core.errors import ErrorCode

        name, errcode = await _aexpect(
            lambda: svc.register_user(
                s, email=email2, code=c2, activation_code=raw,
                request_ip="127.0.0.1", settings=settings,
            )
        )
        check(errcode == ErrorCode.ACTIVATION_CODE_USED, "second redemption -> ACTIVATION_CODE_USED")
        await s.rollback()

    section("S8. revoked / expired activation codes are refused")
    async with factory() as s:
        # Revoked
        raw_rev = await seed_activation_code(s, raw="")
        from app.models.activation import ActivationCode
        from app.core.security import hash_activation_code

        arow = (
            await s.execute(
                ActivationCode.__table__.select().where(
                    ActivationCode.code_hash == hash_activation_code(raw_rev)
                )
            )
        ).first()
        from sqlalchemy import update

        await s.execute(
            update(ActivationCode)
            .where(ActivationCode.id == arow.id)
            .values(revoked_at=datetime.now(UTC))
        )
        email = uniq_email("svc.example.com")
        c, _ = await svc.send_verification_code(
            s, email=email, purpose="register", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        from app.core.errors import ErrorCode

        _name, errcode = await _aexpect(
            lambda: svc.register_user(
                s, email=email, code=c, activation_code=raw_rev,
                request_ip="127.0.0.1", settings=settings,
            )
        )
        check(errcode == ErrorCode.ACTIVATION_CODE_REVOKED, "revoked code -> ACTIVATION_CODE_REVOKED")

        # Expired (seeded already-expired)
        raw_exp = await seed_activation_code(s, raw="", expire_in_days=-1)
        email2 = uniq_email("svc.example.com")
        c2, _ = await svc.send_verification_code(
            s, email=email2, purpose="register", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        _name, errcode2 = await _aexpect(
            lambda: svc.register_user(
                s, email=email2, code=c2, activation_code=raw_exp,
                request_ip="127.0.0.1", settings=settings,
            )
        )
        check(errcode2 == ErrorCode.ACTIVATION_CODE_EXPIRED, "expired code -> ACTIVATION_CODE_EXPIRED")
        await s.rollback()

    section("S9. login: known email + code succeeds; unknown email is refused")
    async with factory() as s:
        email = uniq_email("svc.example.com")
        raw = await seed_activation_code(s, raw="")
        c, _ = await svc.send_verification_code(
            s, email=email, purpose="register", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        await svc.register_user(
            s, email=email, code=c, activation_code=raw,
            request_ip="127.0.0.1", settings=settings,
        )
        lc, _ = await svc.send_verification_code(
            s, email=email, purpose="login", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        pair = await svc.login_with_code(
            s, email=email, code=lc, request_ip="127.0.0.1", settings=settings,
        )
        check(bool(pair.access_token), "login returns an access token")
        user = await svc.get_user_by_email(s, email)
        check(user.login_count >= 1, "login_count incremented")
        check(user.last_login_ip == "127.0.0.1", "last_login_ip recorded")

        ghost = uniq_email("svc.example.com")
        name, errcode = await _aexpect(
            lambda: svc.login_with_code(
                s, email=ghost, code="123456", request_ip="127.0.0.1", settings=settings
            )
        )
        from app.core.errors import ErrorCode

        check(errcode == ErrorCode.EMAIL_NOT_REGISTERED, "unknown email -> EMAIL_NOT_REGISTERED")
        await s.rollback()

    section("S10. audience isolation: a user token is rejected by the admin resolver")
    async with factory() as s:
        email = uniq_email("svc.example.com")
        raw = await seed_activation_code(s, raw="")
        c, _ = await svc.send_verification_code(
            s, email=email, purpose="register", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        pair = await svc.register_user(
            s, email=email, code=c, activation_code=raw,
            request_ip="127.0.0.1", settings=settings,
        )
        # The user access token must NOT resolve under the admin audience.
        name, errcode = await _aexpect(
            lambda: svc.resolve_session_by_access(
                s, access_token=pair.access_token,
                audience=TokenAudience.ADMIN.value, settings=settings,
            )
        )
        from app.core.errors import ErrorCode

        check(name == "Unauthorized", "user token rejected by admin resolver")
        check(errcode == ErrorCode.TOKEN_INVALID, "rejection reason is TOKEN_INVALID (audience mismatch)")
        # ... but it DOES resolve under the user audience.
        ctx = await svc.resolve_session_by_access(
            s, access_token=pair.access_token,
            audience=TokenAudience.USER.value, settings=settings,
        )
        check(ctx.user.email == email.lower(), "user token resolves under the user audience")
        check(ctx.is_admin is False, "resolved context is not an admin")
        await s.rollback()

    section("S11. admin login issues an admin-audience token; a user cannot")
    async with factory() as s:
        admin_email = f"admin_{uniq_email('svc.example.com').split('@')[0]}@svc.example.com"
        await seed_admin(s, email=admin_email, password="Sup3rSecret!")
        pair = await svc.admin_login(
            s, email=admin_email, password="Sup3rSecret!",
            request_ip="127.0.0.1", settings=settings,
        )
        ctx = await svc.resolve_session_by_access(
            s, access_token=pair.access_token,
            audience=TokenAudience.ADMIN.value, settings=settings,
        )
        check(ctx.is_admin is True, "admin login resolves as admin")
        # Wrong password is refused.
        name, _ = await _aexpect(
            lambda: svc.admin_login(
                s, email=admin_email, password="wrong",
                request_ip="127.0.0.1", settings=settings,
            )
        )
        check(name == "Unauthorized", "wrong admin password raises Unauthorized")
        await s.rollback()

    section("S12. refresh rotates the session and revokes the presented one")
    async with factory() as s:
        email = uniq_email("svc.example.com")
        raw = await seed_activation_code(s, raw="")
        c, _ = await svc.send_verification_code(
            s, email=email, purpose="register", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        pair = await svc.register_user(
            s, email=email, code=c, activation_code=raw,
            request_ip="127.0.0.1", settings=settings,
        )
        new_pair = await svc.refresh_session(
            s, refresh_token=pair.refresh_token, request_ip="127.0.0.1", settings=settings,
        )
        check(new_pair.access_token != pair.access_token, "refresh issued a new access token")
        # The OLD refresh token must no longer work (rotation revoked it).
        name, _ = await _aexpect(
            lambda: svc.refresh_session(
                s, refresh_token=pair.refresh_token, request_ip="127.0.0.1", settings=settings,
            )
        )
        check(name == "Unauthorized", "replaying the old refresh token after rotation is refused")
        await s.rollback()

    section("S13. device cap: the oldest session is evicted beyond the limit")
    async with factory() as s:
        email = uniq_email("svc.example.com")
        raw = await seed_activation_code(s, raw="", seats=5)
        c, _ = await svc.send_verification_code(
            s, email=email, purpose="register", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        await svc.register_user(
            s, email=email, code=c, activation_code=raw,
            request_ip="127.0.0.1", settings=settings,
        )
        user = await svc.get_user_by_email(s, email)
        cap = settings.max_active_sessions  # 3
        tokens = []
        for _ in range(cap + 1):  # one more than the cap
            lc, _ = await svc.send_verification_code(
                s, email=email, purpose="login", request_ip="127.0.0.1",
                cache=cache, settings=settings,
            )
            p = await svc.login_with_code(
                s, email=email, code=lc, request_ip="127.0.0.1", settings=settings,
            )
            tokens.append(p.access_token)
        # The FIRST login's session should have been evicted; the newest survive.
        from app.core.errors import ErrorCode

        _name, errcode_first = await _aexpect(
            lambda: svc.resolve_session_by_access(
                s, access_token=tokens[0],
                audience=TokenAudience.USER.value, settings=settings,
            )
        )
        check(errcode_first == ErrorCode.SESSION_REVOKED, "oldest session evicted (SESSION_REVOKED)")
        ctx_last = await svc.resolve_session_by_access(
            s, access_token=tokens[-1],
            audience=TokenAudience.USER.value, settings=settings,
        )
        check(ctx_last.user.email == email.lower(), "newest session still resolves")
        await s.rollback()

    section("S14. logout revokes; the access token then fails to resolve")
    async with factory() as s:
        email = uniq_email("svc.example.com")
        raw = await seed_activation_code(s, raw="")
        c, _ = await svc.send_verification_code(
            s, email=email, purpose="register", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        pair = await svc.register_user(
            s, email=email, code=c, activation_code=raw,
            request_ip="127.0.0.1", settings=settings,
        )
        revoked = await svc.logout_session(
            s, refresh_token=pair.refresh_token, access_token=None,
            request_ip="127.0.0.1", settings=settings,
        )
        check(revoked is True, "logout reports the session revoked")
        from app.core.errors import ErrorCode

        _name, errcode = await _aexpect(
            lambda: svc.resolve_session_by_access(
                s, access_token=pair.access_token,
                audience=TokenAudience.USER.value, settings=settings,
            )
        )
        check(errcode == ErrorCode.SESSION_REVOKED, "access token dies immediately after logout")
        await s.rollback()

    section("S15. an expired access token is refused")
    async with factory() as s:
        email = uniq_email("svc.example.com")
        raw = await seed_activation_code(s, raw="")
        c, _ = await svc.send_verification_code(
            s, email=email, purpose="register", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        pair = await svc.register_user(
            s, email=email, code=c, activation_code=raw,
            request_ip="127.0.0.1", settings=settings,
        )
        user = await svc.get_user_by_email(s, email)
        # Mint a token that already expired (ttl far in the past).
        expired_settings = make_settings(
            access_token_ttl_minutes=-1,  # negative -> already expired
            secret_key=settings.secret_key,
        )
        from app.models.session import LoginSession
        from sqlalchemy import select

        srow = (
            await s.execute(
                select(LoginSession).where(LoginSession.user_id == user.id).limit(1)
            )
        ).scalar_one()
        bad = create_access_token(
            str(user.id), role=user.role.value,
            audience=TokenAudience.USER.value, session_id=str(srow.id),
            settings=expired_settings,
        )
        name, _ = await _aexpect(
            lambda: svc.resolve_session_by_access(
                s, access_token=bad, audience=TokenAudience.USER.value, settings=settings,
            )
        )
        check(name == "Unauthorized", "an expired access token is refused")
        await s.rollback()

    section("S16. a tampered token signature is refused")
    async with factory() as s:
        email = uniq_email("svc.example.com")
        raw = await seed_activation_code(s, raw="")
        c, _ = await svc.send_verification_code(
            s, email=email, purpose="register", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        pair = await svc.register_user(
            s, email=email, code=c, activation_code=raw,
            request_ip="127.0.0.1", settings=settings,
        )
        # Flip the last character of the signature segment.
        head, _, sig = pair.access_token.rpartition(".")
        tampered = f"{head}.{sig[:-1]}{'A' if sig[-1] != 'A' else 'B'}"
        name, _ = await _aexpect(
            lambda: svc.resolve_session_by_access(
                s, access_token=tampered,
                audience=TokenAudience.USER.value, settings=settings,
            )
        )
        check(name == "Unauthorized", "a tampered signature is refused")
        await s.rollback()

    section("S17. A6: an expired licence still logs in but reports expired")
    async with factory() as s:
        email = uniq_email("svc.example.com")
        # Seed a code whose expiry is in the past -> licence inherits it.
        raw = await seed_activation_code(s, raw="", expire_in_days=-1)
        # redeem_activation_code guards expiry, so build the licence directly
        # to model "was valid, now lapsed" rather than "never redeemable".
        from app.models.activation import License
        from app.models.user import User as UserModel

        c, _ = await svc.send_verification_code(
            s, email=email, purpose="register", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        await svc.verify_code_row(s, email=email, purpose="register", code=c, settings=settings)
        user = UserModel(email=email.lower(), role=UserRole.USER, status=UserStatus.ACTIVE)
        s.add(user)
        await s.flush()
        lic = License(
            user_id=user.id, code_id=None,
            start_at=datetime.now(UTC) - timedelta(days=10),
            expire_at=datetime.now(UTC) - timedelta(days=1),
            status=LicenseStatus.ACTIVE,
        )
        s.add(lic)
        await s.flush()
        await s.refresh(user, ["entitlement"])
        status, expire = svc.license_status_of(user)
        check(status == LicenseStatus.EXPIRED.value, "an out-of-window licence reports expired")
        check(lic.grants_content is False, "an expired licence grants no content (A6 gate)")
        await s.rollback()

    section("S18. registration-disabled and domain-blocked are refused")
    async with factory() as s:
        closed = make_settings(registration_enabled=False, secret_key=settings.secret_key)
        email = uniq_email("svc.example.com")
        name, errcode = await _aexpect(
            lambda: svc.send_verification_code(
                s, email=email, purpose="register", request_ip="127.0.0.1",
                cache=cache, settings=closed,
            )
        )
        from app.core.errors import ErrorCode

        check(errcode == ErrorCode.REGISTRATION_DISABLED, "registration disabled -> REGISTRATION_DISABLED")

        allow_only = make_settings(
            email_domains_allow=["corp.test"], secret_key=settings.secret_key
        )
        name2, errcode2 = await _aexpect(
            lambda: svc.send_verification_code(
                s, email="outsider@evil.test", purpose="register",
                request_ip="127.0.0.1", cache=cache, settings=allow_only,
            )
        )
        check(errcode2 == ErrorCode.EMAIL_DOMAIN_BLOCKED, "non-allowed domain -> EMAIL_DOMAIN_BLOCKED")
        await s.rollback()

    section("S19. hourly mail cap blocks excess sends")
    async with factory() as s:
        tight = make_settings(mail_rate_limit_per_hour=2, secret_key=settings.secret_key)
        email = uniq_email("svc.example.com")
        ok_sends = 0
        blocked = False
        for _ in range(4):
            name, errcode = await _aexpect(
                lambda: svc.send_verification_code(
                    s, email=email, purpose="login", request_ip="127.0.0.1",
                    cache=cache, settings=tight,
                )
            )
            if name == "NO_ERROR":
                ok_sends += 1
            elif errcode is not None:
                blocked = True
                break
        from app.core.errors import ErrorCode

        check(ok_sends <= 2, f"only up-to-cap sends succeed (ok_sends={ok_sends})")
        check(blocked, "exceeding the hourly cap raises")
        await s.rollback()

    section("S20. user_to_out never leaks a secret")
    async with factory() as s:
        email = uniq_email("svc.example.com")
        raw = await seed_activation_code(s, raw="")
        c, _ = await svc.send_verification_code(
            s, email=email, purpose="register", request_ip="127.0.0.1",
            cache=cache, settings=settings,
        )
        await svc.register_user(
            s, email=email, code=c, activation_code=raw,
            request_ip="127.0.0.1", settings=settings,
        )
        user = await svc.get_user_by_email(s, email)
        out = svc.user_to_out(user).model_dump()
        fields = set(out.keys())
        check(
            not (fields & {"password_hash", "access_token", "refresh_token"}),
            "user projection carries no secret fields",
        )
        check(fields == {"id", "email", "role", "license_status", "license_expire_at"},
              f"projection is exactly the public set (got {sorted(fields)})")
        await s.rollback()
