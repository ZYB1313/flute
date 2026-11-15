"""P1-2 acceptance: I7 role-based route guard for the admin console.

I7's three mandatory tests, verbatim from the master prompt:

1. a normal user's token requesting ANY admin endpoint returns 403;
2. activation-code redemption asserts the new account is ``role=user``;
3. ``seed`` re-run is idempotent and never creates a second same-named admin.

Plus the B6 gate that this stage's short prompt names explicitly:
``scripts/seed_test_users.py`` must exit with an error under production
environment variables.

Case 1 enumerates the LIVE route table rather than a hard-coded list. I7 says
"middleware-level guard, not judged only in a single handler", and a fixed list of
three routes cannot prove that -- it would stay green if a fourth admin route were
added tomorrow without the guard. Enumerating means every current and future
``/api/v1/admin/*`` route is covered automatically.

The 401/403 split matters and is asserted both ways:

* **no token → 401.** Authentication is missing; this is the existing contract
  that ``test_api_admin_and_public.py`` pins.
* **a valid NON-admin token → 403.** Authentication succeeded, authorization did
  not. I7 is explicit that this is 403, and it is the distinction a reader needs:
  "log in" versus "you may not".

Deliberately NOT asserted here: that an admin token is admitted. That is the
existing suite's job (``test_admin_route_admits_an_admin_token``), and duplicating
it would only create a second place to keep in sync.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.session import get_db
from app.main import create_app
from app.models.enums import UserRole, UserStatus
from app.models.user import User
from app.services.auth import create_session_pair, get_user_by_email

_PREFIX = get_settings().api_prefix
_ADMIN_PREFIX = f"{_PREFIX}/admin"

#: ``scripts/`` sits at the repository root, one level above this backend package.
#: pytest puts ``backend/tests`` on ``sys.path`` (there is no ``tests/__init__.py``),
#: not the repo root, so ``from scripts.seed_test_users import ...`` cannot resolve.
#: Loading the script BY PATH avoids sys.path games and has a useful side effect:
#: it proves the shipped file is importable on its own, not only when invoked as a
#: program.
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_SEED_SCRIPT = _REPO_ROOT / "scripts" / "seed_test_users.py"


def _load_seed_module() -> Any:
    """Import ``scripts/seed_test_users.py`` by file path.

    Returns:
        Any: the loaded module.

    Raises:
        AssertionError: the script does not exist -- B6 requires it.
    """
    import importlib.util
    import sys

    assert _SEED_SCRIPT.is_file(), f"B6 违反：缺少脚本 {_SEED_SCRIPT}"
    spec = importlib.util.spec_from_file_location("seed_test_users", _SEED_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Registered in sys.modules BEFORE exec_module. Without this the module's own
    # __module__ lookup fails and any @dataclass in it raises
    # "AttributeError: 'NoneType' object has no attribute '__dict__'" while
    # resolving string annotations -- an error about the test harness, not the
    # script, and a confusing one.
    sys.modules["seed_test_users"] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop("seed_test_users", None)
    return module


async def _token_for(session: AsyncSession, *, role: UserRole, email: str) -> str:
    """Mint a real access token for an account of the given role.

    The audience matches the role, exactly as production issues it: an admin gets
    the admin audience, a reader the user audience. The token is minted through
    ``create_session_pair`` rather than hand-forged, so a change in the JWT layer
    breaks these tests instead of slipping past them.

    Args:
        session: the test session.
        role: ``user`` or ``admin``.
        email: unique address.

    Returns:
        str: the access token.
    """
    audience = "kb-site-admin" if role == UserRole.ADMIN else "kb-site-user"
    session.add(User(email=email, role=role, status=UserStatus.ACTIVE))
    await session.flush()
    # Re-fetched so ``entitlement`` is eager-loaded; a freshly flushed user raises
    # MissingGreenlet when create_session_pair reads the licence projection.
    user = await get_user_by_email(session, email)
    assert user is not None
    pair = await create_session_pair(
        session, user=user, audience=audience, request_ip="127.0.0.1"
    )
    return pair.access_token


def _admin_routes(app: FastAPI) -> list[tuple[str, str]]:
    """Every live admin route as ``(method, path)`` with parameters filled in.

    Args:
        app: the assembled application.

    Returns:
        list[tuple[str, str]]: concrete requestable method/path pairs.
    """
    pairs: list[tuple[str, str]] = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        if not route.path.startswith(_ADMIN_PREFIX):
            continue
        # Path parameters must be concrete or the request 404s at routing and
        # never reaches the guard -- which would make the assertion vacuous.
        # Every placeholder is a UUID, since admin routes take ids (and a UUID
        # parses where an arbitrary string would not).
        path = route.path
        while "{" in path:
            start = path.index("{")
            end = path.index("}", start)
            path = path[:start] + "00000000-0000-0000-0000-000000000000" + path[end + 1 :]
        for method in route.methods:
            if method in ("HEAD", "OPTIONS"):
                continue
            pairs.append((method.lower(), path))
    return pairs


@pytest.fixture
async def app_client(session: AsyncSession) -> AsyncIterator[tuple[AsyncClient, FastAPI]]:
    """An ASGI client over the real app, with ``get_db`` bound to the test session.

    Yields:
        AsyncIterator[tuple[AsyncClient, FastAPI]]: client and the app it drives.
    """
    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db] = _override_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield (client, app)
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# I7 case 1 — a non-admin token is refused with 403 on EVERY admin route
# ---------------------------------------------------------------------------


async def test_admin_route_table_is_not_empty(app_client: tuple[AsyncClient, FastAPI]) -> None:
    """Positive control: the enumeration really does find admin routes.

    Without this, case 1 could pass by iterating an empty list -- the classic
    vacuous-green failure, and the reason every "nothing matches" assertion in
    this project is paired with a control.
    """
    _client, app = app_client
    routes = _admin_routes(app)
    assert len(routes) >= 10, f"后台路由枚举过少（{len(routes)}），守卫断言可能是空转"


async def test_reader_token_gets_403_on_every_admin_route(
    session: AsyncSession, app_client: tuple[AsyncClient, FastAPI]
) -> None:
    """A reader's token is 403 on every admin route, not just a few (I7 case 1).

    Enumerated from the live route table, so this covers routes added later
    without anyone remembering to extend a list. The assertion is exact -- 403,
    not "401 or 403" -- because I7 names 403 specifically and a 401 here would
    mean the guard is reporting "not logged in" for a caller who IS.
    """
    client, app = app_client
    token = await _token_for(session, role=UserRole.USER, email="i7-reader@example.com")
    headers = {"Authorization": f"Bearer {token}"}

    refused: list[str] = []
    for method, path in _admin_routes(app):
        response = await getattr(client, method)(path, headers=headers)
        if response.status_code != 403:
            refused.append(f"{method.upper()} {path} -> {response.status_code}")
    assert not refused, "I7 违反：以下后台路由未对普通用户返回 403:\n  " + "\n  ".join(refused)


async def test_anonymous_admin_request_is_401_not_403(
    app_client: tuple[AsyncClient, FastAPI],
) -> None:
    """No token at all stays 401, so the guard does not blur the two failures.

    This is the other half of the split: 403 means "authenticated, not allowed",
    401 means "not authenticated". A guard that answered 403 for a missing token
    would tell an unauthenticated caller they are merely lacking permission -- and
    would break the existing contract ``test_api_admin_and_public.py`` pins.
    """
    client, app = app_client
    routes = _admin_routes(app)
    bad: list[str] = []
    for method, path in routes:
        response = await getattr(client, method)(path)
        if response.status_code != 401:
            bad.append(f"{method.upper()} {path} -> {response.status_code}")
    assert not bad, "匿名请求后台应当是 401，以下不符:\n  " + "\n  ".join(bad)


async def test_a_forged_admin_role_claim_does_not_bypass_the_guard(
    app_client: tuple[AsyncClient, FastAPI],
) -> None:
    """A tampered token is refused, so the guard cannot be talked past (I7).

    Flipping the ``role`` claim to ``admin`` without re-signing must not work.
    This is the test that proves the guard verifies the SIGNATURE rather than
    trusting the claim -- a middleware that read ``role`` from an unverified token
    would pass every other assertion here and still be wide open.
    """
    from jose import JWTError, jwt

    from app.core.security import decode_token

    client, app = app_client
    forged = jwt.encode(
        {
            "sub": str(uuid.uuid4()),
            "role": "admin",
            "aud": "kb-site-admin",
            "sid": str(uuid.uuid4()),
            "typ": "access",
            "iss": get_settings().jwt_issuer,
            "exp": 9999999999,
            "iat": 1700000000,
        },
        "not-the-real-secret-key-at-all",
        algorithm=get_settings().jwt_algorithm,
    )
    with pytest.raises(JWTError):
        decode_token(forged, expected_type="access", audience="kb-site-admin")

    response = await client.get(
        f"{_ADMIN_PREFIX}/config", headers={"Authorization": f"Bearer {forged}"}
    )
    assert response.status_code == 401, response.text


# ---------------------------------------------------------------------------
# I7 case 2 — redemption can only ever produce role=user
# ---------------------------------------------------------------------------


async def test_redeemed_account_is_always_role_user(session: AsyncSession) -> None:
    """Redemption creates ``role=user``, whatever the caller asks for (I7 case 2).

    B4's floor: the redemption path must never mint an admin. Asserted two ways,
    because either alone would leave a hole --

    * the account produced by a real registration is ``role=user``;
    * the registration schema REFUSES a smuggled ``role`` field outright, so there
      is no parameter an attacker can send to try.
    """
    from pydantic import ValidationError

    from app.core.security import generate_pool_code, hash_activation_code
    from app.models.activation import ActivationCode
    from app.models.enums import ActivationCodeStatus, CodeKind
    from app.schemas.auth import RegisterIn
    from app.services.auth import redeem_activation_code

    plaintext = generate_pool_code(length=16)
    session.add(
        ActivationCode(
            code_hash=hash_activation_code(plaintext),
            code_prefix=plaintext[:8],
            batch="i7-batch",
            kind=CodeKind.FULL,
            seats=1,
            seats_used=0,
            status=ActivationCodeStatus.AVAILABLE,
        )
    )
    reader = User(email="i7-redeem@example.com", role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(reader)
    await session.flush()

    await redeem_activation_code(
        session, raw_code=plaintext, user=reader, request_ip="127.0.0.1"
    )
    await session.commit()

    stored = await session.scalar(select(User.role).where(User.id == reader.id))
    assert stored == UserRole.USER, f"I7 case 2 违反：兑换产生的账号 role={stored}"

    # The schema itself must reject a role field -- extra="forbid" is what makes
    # "no parameter may escalate" true rather than merely untested.
    with pytest.raises(ValidationError):
        RegisterIn(
            email="sneaky@example.com",
            code="123456",
            activation_code=plaintext,
            role="admin",  # type: ignore[call-arg]
        )


async def test_payment_binding_also_creates_only_role_user(session: AsyncSession) -> None:
    """The OTHER redemption path (payment binding) cannot mint an admin either.

    ``bind_code`` creates an account when the buyer has none, so it is a second
    door into the same rule. Testing only ``redeem_activation_code`` would leave
    this one unguarded -- and it is the path a paying stranger reaches.
    """
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal

    from app.core.security import generate_pool_code, hash_activation_code
    from app.models.activation import ActivationCode
    from app.models.enums import (
        ActivationCodeStatus,
        CodeKind,
        PaymentChannel,
        PaymentOrderStatus,
    )
    from app.models.payment import PaymentOrder
    from app.services.code_pool_service import bind_code

    plaintext = generate_pool_code(length=16)
    code = ActivationCode(
        code_hash=hash_activation_code(plaintext),
        code_prefix=plaintext[:8],
        batch="hupijiao:i7",
        kind=CodeKind.FULL,
        seats=1,
        seats_used=0,
        status=ActivationCodeStatus.AVAILABLE,
    )
    session.add(code)
    order = PaymentOrder(
        channel=PaymentChannel.HUPIJIAO,
        out_trade_no="I7-BIND-1",
        status=PaymentOrderStatus.PENDING,
        buyer_email="i7-buyer@example.com",
        amount=Decimal("29.90"),
        title="Flute 会员",
        expire_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    session.add(order)
    await session.flush()

    await bind_code(session, code_id=code.id, email="i7-buyer@example.com")
    await session.commit()

    role = await session.scalar(
        select(User.role).where(User.email == "i7-buyer@example.com")
    )
    assert role == UserRole.USER, f"I7 违反：支付绑定创建的账号 role={role}"


# ---------------------------------------------------------------------------
# I7 case 3 + B6 — seed_test_users.py: idempotent, no back door, no production
# ---------------------------------------------------------------------------


def test_seed_script_refuses_to_run_in_production() -> None:
    """``seed_test_users.py`` exits non-zero under production env (B6 gate).

    Runs the script as a subprocess with ``APP_ENV=production`` and asserts that
    it failed FOR THE RIGHT REASON, before touching anything -- a script that
    created the accounts and then complained would be worse than useless.

    "For the right reason" is three separate claims, and each one caught a real
    defect during mutation testing:

    * **exit code 2**, the gate's dedicated code, not merely "non-zero". Any
      crash is non-zero too.
    * **``[refused]``** in the output, the gate's own marker.
    * **no configuration traceback.** With the gate disabled, the script proceeds
      to ``get_settings()``, whose production validator rejects the development
      defaults and raises a pydantic ValidationError -- exit code 1, and the word
      "production" in the message. A test asserting only "non-zero and mentions
      production" passes on that path while the gate is completely gone, which is
      exactly the false green the mutation found. Asserting the refusal marker
      and the absence of a validation error closes it.
    """
    import os
    import subprocess
    import sys

    assert _SEED_SCRIPT.is_file(), f"缺少脚本 {_SEED_SCRIPT}"

    env = {
        **os.environ,
        "APP_ENV": "production",
        "DEV_MODE": "false",
        "MAIL_BACKEND": "smtp",
        "PYTHONIOENCODING": "utf-8",
    }
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, str(_SEED_SCRIPT)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=120,
        check=False,
    )
    combined = (proc.stdout or "") + (proc.stderr or "")

    # Claim 1: the gate's OWN exit code, not merely "some failure".
    assert proc.returncode == 2, (
        f"B6 门禁违反：生产环境应当以退出码 2 拒绝执行，实际 {proc.returncode}\n"
        f"{combined[-800:]}"
    )
    # Claim 2: the gate's own marker, and a message naming production.
    assert "[refused]" in combined, f"应当打印门禁拒绝标记，实际输出：{combined[-800:]}"
    assert "production" in combined.lower() or "生产" in combined, (
        "报错信息应当说明是生产环境拦截，便于运营判断"
    )
    # Claim 3: it must NOT have failed by way of the settings validator instead.
    # With the gate removed, get_settings() raises a pydantic ValidationError on
    # the development defaults -- non-zero and mentioning "production", which the
    # two assertions above would both accept. This is the mutation-tested guard
    # against that false green.
    assert "validation error" not in combined.lower(), (
        "脚本不是被门禁拦下的，而是崩在配置校验上——门禁失效"
    )
    assert "Traceback" not in combined, "门禁应当在任何异常之前拦截"


def test_seed_script_source_has_no_hardcoded_password_or_backdoor() -> None:
    """Static check: the script leaves no reusable credential behind (B6).

    B6 forbids "any loggable back door or hard-coded password". Asserted on the
    script's source rather than by behaviour alone, because a back door that only
    works on one particular input is exactly what a behavioural test would miss.

    The property asserted is stronger than "the password comes from a CSPRNG": the
    script must never assign a password AT ALL. Readers authenticate with an emailed
    verification code, so a seeded account needs no credential -- and an account
    with no password has nothing to leak and nothing to guess. A generated password
    printed once would still be a credential sitting in a terminal scrollback and
    in the container log; refusing to create one removes the question.

    Parsed as an AST rather than matched as text. Text matching produced a false
    positive here: the script *prints* the advisory string ``password_hash=NULL``
    to explain that no credential exists, and a substring check read that as the
    script setting one. An AST walk looks at real assignments and keyword arguments
    only, so prose cannot trip it -- and it also catches a credential set through a
    nested call or a dict, which text matching would miss entirely.
    """
    import ast

    source = _SEED_SCRIPT.read_text(encoding="utf-8")
    tree = ast.parse(source)

    #: Names that would constitute storing a credential on an account.
    credential_names = {"password_hash", "password", "password_plain", "secret"}

    offenders: list[str] = []
    for node in ast.walk(tree):
        # ``obj.password_hash = ...`` / ``obj.password = ...``
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Attribute) and target.attr in credential_names:
                    offenders.append(f"{type(node).__name__} -> {target.attr}")
        # ``Model(password_hash=...)`` / ``dict(password=...)``
        elif isinstance(node, ast.Call):
            for keyword in node.keywords:
                if keyword.arg in credential_names:
                    offenders.append(f"call keyword -> {keyword.arg}")
        # ``d["password_hash"] = ...``
        elif isinstance(node, ast.Subscript):
            key = node.slice
            if isinstance(key, ast.Constant) and key.value in credential_names:
                offenders.append(f"subscript -> {key.value}")

    assert not offenders, f"B6 违反：脚本写入了凭证字段 {offenders}"

    # Never imports the hashing helper, so there is no code path that could
    # produce a stored credential even indirectly.
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                assert alias.name != "hash_password", "B6 违反：脚本引入了密码哈希函数"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name not in {"bcrypt", "argon2", "passlib"}, (
                    f"B6 违反：脚本引入了密码哈希库 {alias.name}"
                )

    assert "test_" in source, "B6 要求测试账号使用固定前缀 test_"
    # The environment gate must be enforced in code, not only documented.
    assert "production" in source.lower(), "脚本必须显式判断生产环境"
    assert "ALLOWED_ENVS" in source, "环境门禁必须是代码中的白名单，不能只写在文档里"


async def test_seeded_accounts_carry_no_password_and_no_admin(
    session: AsyncSession,
) -> None:
    """Every seeded account is credential-less and non-admin (B6 back-door floor).

    The behavioural counterpart of the source check above, and the one that would
    still catch a back door introduced through a different file. Three properties:

    * ``password_hash`` is NULL -- there is no credential to leak or guess;
    * ``role`` is ``user`` -- the seed cannot mint an administrator, which is why
      I7 pins this case;
    * the placeholder code is unusable -- a guessable code that could be redeemed
      would itself be a back door, so it is created already consumed.
    """
    from app.models.activation import ActivationCode
    from app.models.enums import ActivationCodeStatus

    seed = _load_seed_module()
    result = await seed.seed_test_users(session, count=3)
    await session.commit()
    assert result.created == 3

    accounts = (
        await session.execute(select(User).where(User.email.in_(result.emails)))
    ).scalars().all()
    assert len(accounts) == 3
    for account in accounts:
        assert account.password_hash is None, f"B6 违反：{account.email} 持有密码凭证"
        assert account.role == UserRole.USER, f"I7 违反：{account.email} 是管理员"

    codes = (
        await session.execute(
            select(ActivationCode).where(
                ActivationCode.batch == seed.PLACEHOLDER_BATCH
            )
        )
    ).scalars().all()
    assert codes, "占位激活码应当存在（正对照）"
    for code in codes:
        assert code.status == ActivationCodeStatus.USED
        assert code.seats_left == 0, "B6 违反：占位码仍可被兑换"
        assert not code.is_redeemable, "B6 违反：占位码可兑换，构成后门"


async def test_seed_is_idempotent_and_creates_no_second_admin(session: AsyncSession) -> None:
    """Re-running the seed creates no duplicates and no second admin (I7 case 3).

    Drives the script's own seeding function twice against the test session and
    compares the resulting account set. Two properties are asserted:

    * the ``test_``-prefixed account count is unchanged by the second run;
    * no ``test_`` account is ever an admin -- the seed must not be a back door
      into the console, which is the whole reason I7 pins this case.

    The existing admin created by ``create_admin.py`` is also counted, so a seed
    that quietly promoted a test account would show up as a second admin here.
    """
    seed_test_users = _load_seed_module().seed_test_users

    admin = User(email="i7-root-admin@example.com", role=UserRole.ADMIN, status=UserStatus.ACTIVE)
    session.add(admin)
    await session.flush()

    first = await seed_test_users(session, count=3)
    await session.commit()
    second = await seed_test_users(session, count=3)
    await session.commit()

    assert first.created + first.existing == second.created + second.existing
    assert second.created == 0, "I7 case 3 违反：重复执行又创建了新账号"

    rows = (
        await session.execute(
            select(User.email, User.role).where(User.email.like("test\\_%", escape="\\"))
        )
    ).all()
    assert rows, "seed 应当至少创建一个 test_ 前缀账号（正对照）"
    for email, role in rows:
        assert role != UserRole.ADMIN, f"I7 违反：测试账号 {email} 是管理员，构成后台后门"

    admin_count = await session.scalar(
        select(func.count()).select_from(User).where(User.role == UserRole.ADMIN)
    )
    assert admin_count == 1, f"I7 case 3 违反：管理员数量应为 1，实际 {admin_count}"
