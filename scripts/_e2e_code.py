"""Local-only E2E helper: mint a real, verifiable email code without SMTP.

Inserts a VerificationCode row using the SAME hash function the login/register
path uses, so the normal API accepts it. Does not touch production logic or send
mail. Intended for the owner's local full-chain verification only.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.security import hash_verification_code  # noqa: E402
from app.models.session import VerificationCode  # noqa: E402

EMAIL = sys.argv[1] if len(sys.argv) > 1 else "e2e1820768@example.com"
CODE = "246810"


async def main() -> None:
    engine = create_async_engine(get_settings().sqlalchemy_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        prior = select(VerificationCode).where(
            VerificationCode.email == EMAIL,
            VerificationCode.purpose == "register",
            VerificationCode.consumed.is_(False),
        )
        for row in (await session.execute(prior)).scalars().all():
            row.consumed = True
        now = datetime.now(UTC)
        session.add(
            VerificationCode(
                email=EMAIL,
                code_hash=hash_verification_code(EMAIL, CODE),
                purpose="register",
                expire_at=now + timedelta(minutes=10),
                created_at=now,
            )
        )
        await session.commit()
    await engine.dispose()
    print(f"CODE_FOR {EMAIL} = {CODE}")


if __name__ == "__main__":
    asyncio.run(main())
