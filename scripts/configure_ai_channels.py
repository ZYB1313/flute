"""Configure the two GLM channels: base_url + encrypted API Key (A4 / A13 / C7).

WHY THIS SCRIPT EXISTS
----------------------
Migration 0010 registers the two free GLM channels with their REAL upstream
limits (1 and 30 concurrency) but deliberately leaves ``base_url`` and
``key_encrypted`` empty: writing a credential into a migration would commit it
to Git. The gateway's loader skips any channel with an empty Key or address
(``ai_gateway/wiring.py``), so until this script runs, AI is registered but not
actually connected -- every request degrades to the refusal template.

This script fills those two columns for the existing rows. It does NOT create
channels and does NOT touch the concurrency/rpm/tpm numbers: those are A4's
authoritative values and changing them here would silently break the bulkhead
arithmetic.

SECRETS NEVER TOUCH DISK
------------------------
Keys are read from environment variables only. There is no ``--key`` flag: a
command-line argument lands in shell history and in the process list, which is
exactly the leak C7 forbids. Nothing is written to any file, and the script
prints only a masked fingerprint (``2d9c****9w9I``) so the operator can confirm
which key was installed without the value appearing in a log.

NO RESTART NEEDED
-----------------
The gateway holds a session FACTORY, not channel data; every admission re-reads
and re-decrypts. So the new Key takes effect on the next request. This script
therefore does not restart anything.

USAGE (from the repository root, PowerShell)::

    $env:GLM_47_FLASH_KEY = "<key for GLM-4.7-Flash>"
    $env:GLM_4_FLASH_KEY  = "<key for GLM-4-Flash-250414>"
    python scripts/configure_ai_channels.py

Add ``--verify`` to send one minimal live request per channel afterwards. That
costs a few tokens and proves the credential actually works, rather than only
proving it was stored.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.security import decrypt_secret, derive_fernet_key, encrypt_secret  # noqa: E402
from app.models.ai_channel import ModelChannel  # noqa: E402

#: Zhipu's OpenAI-compatible root. The gateway appends ``/chat/completions``
#: itself (``stream._endpoint``), so this must NOT include that suffix.
DEFAULT_BASE_URL = "https://open.bigmodel.cn/api/paas/v4"

#: model name -> environment variable holding its Key.
CHANNEL_KEYS: dict[str, str] = {
    "glm-4.7-flash": "GLM_47_FLASH_KEY",
    "glm-4-flash-250414": "GLM_4_FLASH_KEY",
}


def mask(secret: str) -> str:
    """Render a credential as a short fingerprint.

    Args:
        secret: the plaintext value.

    Returns:
        str: first four and last four characters around a fixed mask. Never the
        middle, and never the real length.
    """
    if len(secret) <= 8:
        return "****"
    return f"{secret[:4]}****{secret[-4:]}"


async def configure(base_url: str, *, verify: bool) -> int:
    """Write base_url and the encrypted Key onto the two registered channels.

    Args:
        base_url: upstream root, without the ``/chat/completions`` suffix.
        verify: when True, send one minimal live request per configured channel.

    Returns:
        int: process exit code. Non-zero when a Key was missing or verification
        failed, so a CI job cannot mistake "nothing happened" for success.
    """
    settings = get_settings()
    fernet = derive_fernet_key(settings.secret_key)
    engine = create_async_engine(settings.sqlalchemy_url, poolclass=NullPool)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)

    configured: list[tuple[str, str]] = []
    missing: list[str] = []

    try:
        async with factory() as session:
            rows = (
                await session.execute(select(ModelChannel).order_by(ModelChannel.name))
            ).scalars().all()

            if not rows:
                print("FAIL 没有通道行；请先执行 alembic upgrade head")
                return 1

            for row in rows:
                env_name = CHANNEL_KEYS.get(row.model)
                if env_name is None:
                    print(f"SKIP {row.name}（{row.model}）不是本脚本负责的两条 GLM 通道")
                    continue

                key = (os.environ.get(env_name) or "").strip()
                if not key:
                    missing.append(f"{row.name} 需要环境变量 {env_name}")
                    continue

                row.base_url = base_url
                row.key_encrypted = encrypt_secret(key, fernet)
                # A rotation usually happens because the old key stopped working,
                # which may have left the breaker cooling down. Clear it so the
                # new credential is tried immediately.
                row.cooldown_until = None
                row.enabled = True
                configured.append((row.model, key))
                print(f"OK   {row.name} ← {mask(key)}（并发上限 {row.upstream_max_concurrency} 保持不变）")

            await session.commit()

        if missing:
            for line in missing:
                print(f"FAIL {line}")
            return 1

        if not configured:
            print("FAIL 没有任何通道被配置")
            return 1

        # Round-trip check: prove what landed in the column decrypts back to the
        # same value. A wrong SECRET_KEY would otherwise only surface later as a
        # silently skipped channel.
        async with factory() as session:
            for model, key in configured:
                row = (
                    await session.execute(
                        select(ModelChannel).where(ModelChannel.model == model)
                    )
                ).scalar_one()
                if decrypt_secret(row.key_encrypted, fernet) != key:
                    print(f"FAIL {model} 回读解密不一致，请检查 SECRET_KEY")
                    return 1
        print("OK   密文回读解密一致")

        if verify:
            return await verify_channels(configured, base_url)

        print("DONE 已配置；网关每次请求重新读库，无需重启")
        return 0
    finally:
        await engine.dispose()


async def verify_channels(configured: list[tuple[str, str]], base_url: str) -> int:
    """Send one minimal live request per channel to prove the credential works.

    Deliberately a tiny non-streaming request: this is a credential check, not a
    product path. The product always streams (A1); using stream=False here does
    not change any product behaviour and keeps the check to a handful of tokens.

    Args:
        configured: (model, plaintext key) pairs just written.
        base_url: upstream root.

    Returns:
        int: 0 when every channel answered, 1 otherwise.
    """
    import httpx

    failures = 0
    async with httpx.AsyncClient(timeout=30.0) as client:
        for model, key in configured:
            try:
                response = await client.post(
                    f"{base_url.rstrip('/')}/chat/completions",
                    headers={"Authorization": f"Bearer {key}"},
                    json={
                        "model": model,
                        "messages": [{"role": "user", "content": "回复两个字：收到"}],
                        "max_tokens": 8,
                        "stream": False,
                    },
                )
            except httpx.HTTPError as exc:
                # Only the exception TYPE: httpx messages can carry the URL and
                # headers, and C7 forbids letting base_url or the Key escape.
                print(f"FAIL {model} 网络异常（{exc.__class__.__name__}）")
                failures += 1
                continue

            if response.status_code != 200:
                # Status only, never the body: an upstream error body can echo
                # the request, including the Authorization header.
                print(f"FAIL {model} 上游返回 HTTP {response.status_code}")
                failures += 1
                continue

            data = response.json()
            text = (
                data.get("choices", [{}])[0].get("message", {}).get("content", "")
            )
            usage = data.get("usage", {})
            print(
                f"OK   {model} 实调成功：{text.strip()[:20]!r} "
                f"tokens={usage.get('total_tokens', '?')}"
            )

    if failures:
        return 1
    print("DONE 两条通道均已实测可用；网关每次请求重新读库，无需重启")
    return 0


def main() -> int:
    """Parse arguments and run.

    Returns:
        int: process exit code.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-url",
        default=DEFAULT_BASE_URL,
        help="上游根地址（不含 /chat/completions）",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="配置后各发一次最小实调，证明 Key 真的可用（会消耗少量 token）",
    )
    args = parser.parse_args()
    return asyncio.run(configure(args.base_url, verify=args.verify))


if __name__ == "__main__":
    raise SystemExit(main())