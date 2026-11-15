"""Tests for the signed URL service (batch 8).

Covers signature generation, expiry validation, tamper detection, and
nonce consumption.  The nonce tests require Redis; when Redis is
unavailable the service degrades gracefully (allows the request).
"""

from __future__ import annotations

import time

import pytest

from app.core.errors import Forbidden
from app.core.security import sign_url_payload, verify_url_signature
from app.services.signed_url_service import (
    consume_nonce,
    issue_signed_url,
    validate_signed_url,
)

# ---------------------------------------------------------------------------
# Low-level security functions (pure, no Redis)
# ---------------------------------------------------------------------------

def test_sign_and_verify_round_trip() -> None:
    params = sign_url_payload("file.md", user_id="u1", ttl_seconds=300)
    ok, reason = verify_url_signature(
        "file.md",
        expires=int(params["e"]),
        user_id=params["u"],
        nonce=params["n"],
        signature=params["s"],
    )
    assert ok
    assert reason == ""


def test_verify_rejects_expired() -> None:
    params = sign_url_payload("file.md", user_id="u1", ttl_seconds=1)
    # Force expiry by setting expires to the past.
    ok, reason = verify_url_signature(
        "file.md",
        expires=int(time.time()) - 100,
        user_id=params["u"],
        nonce=params["n"],
        signature=params["s"],
    )
    assert not ok
    assert reason == "expired"


def test_verify_rejects_tampered_signature() -> None:
    params = sign_url_payload("file.md", user_id="u1", ttl_seconds=300)
    ok, reason = verify_url_signature(
        "file.md",
        expires=int(params["e"]),
        user_id=params["u"],
        nonce=params["n"],
        signature="tampered_signature_value",
    )
    assert not ok
    assert reason == "tampered"


def test_verify_rejects_wrong_resource_key() -> None:
    params = sign_url_payload("file.md", user_id="u1", ttl_seconds=300)
    ok, reason = verify_url_signature(
        "other_file.md",
        expires=int(params["e"]),
        user_id=params["u"],
        nonce=params["n"],
        signature=params["s"],
    )
    assert not ok
    assert reason == "tampered"


def test_verify_rejects_wrong_user() -> None:
    params = sign_url_payload("file.md", user_id="u1", ttl_seconds=300)
    ok, reason = verify_url_signature(
        "file.md",
        expires=int(params["e"]),
        user_id="u2",
        nonce=params["n"],
        signature=params["s"],
    )
    assert not ok
    assert reason == "tampered"


# ---------------------------------------------------------------------------
# Service-level tests (require Redis for the strict single-use assertions)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_issue_returns_all_params() -> None:
    params = await issue_signed_url("test.pdf", user_id="user-123")
    assert "e" in params
    assert "u" in params
    assert "n" in params
    assert "s" in params
    assert params["u"] == "user-123"


async def _redis_up() -> bool:
    """Whether the shared cache can reach Redis.

    Returns:
        bool: True when a PING succeeds, so a caller can pick the strict
        (single-use enforced) assertions over the degraded-open ones.
    """
    from app.core.cache import get_cache

    return await get_cache().ping()


@pytest.mark.asyncio
async def test_issued_nonce_consumes_once() -> None:
    """An issued nonce is spent on first use and rejected on replay.

    The nonce must be recorded by ``issue_signed_url`` BEFORE it can be
    consumed -- that ordering is the whole point of making issue async (see the
    service docstring). When Redis is up the first consume deletes the stored
    key (True) and the replay finds nothing (False). When Redis is down the
    check degrades open, so both are True; the test asserts whichever regime it
    is actually running under rather than assuming Redis is reachable.
    """
    redis_up = await _redis_up()
    params = await issue_signed_url("once.pdf", user_id="u1", ttl_seconds=60)
    nonce = params["n"]

    first = await consume_nonce(nonce)
    second = await consume_nonce(nonce)

    assert first is True
    if redis_up:
        assert second is False
    else:
        assert second is True


@pytest.mark.asyncio
async def test_unissued_nonce_is_rejected_when_redis_up() -> None:
    """A nonce that was never issued cannot be consumed.

    Guards against the inverse failure of the fire-and-forget bug: if consume
    returned True for an unknown nonce while Redis is up, a forged-but-signed
    URL (or a truncated one) could pass the single-use gate. Degraded-open when
    Redis is down, so the assertion only holds in the reachable regime.
    """
    redis_up = await _redis_up()
    result = await consume_nonce("never-issued-" + str(time.time()))
    if redis_up:
        assert result is False
    else:
        assert result is True


@pytest.mark.asyncio
async def test_validate_accepts_fresh_and_rejects_replay() -> None:
    """End-to-end: validate_signed_url passes once, then rejects the replay."""
    redis_up = await _redis_up()
    params = await issue_signed_url("validate.pdf", user_id="u2", ttl_seconds=60)

    await validate_signed_url(
        "validate.pdf",
        expires=int(params["e"]),
        user_id=params["u"],
        nonce=params["n"],
        signature=params["s"],
    )

    if redis_up:
        with pytest.raises(Forbidden):
            await validate_signed_url(
                "validate.pdf",
                expires=int(params["e"]),
                user_id=params["u"],
                nonce=params["n"],
                signature=params["s"],
            )


@pytest.mark.asyncio
async def test_validate_rejects_tampered_signature() -> None:
    """A tampered signature is rejected before the nonce is ever consulted."""
    params = await issue_signed_url("tamper.pdf", user_id="u3", ttl_seconds=60)
    with pytest.raises(Forbidden):
        await validate_signed_url(
            "tamper.pdf",
            expires=int(params["e"]),
            user_id=params["u"],
            nonce=params["n"],
            signature="forged",
        )
