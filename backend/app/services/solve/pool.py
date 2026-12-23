"""V2.0.4 dedicated model pool for the AI solve companion.

The admin console manages ``solve_model_pool`` as a plain form (no JSON):
each entry carries its own endpoint URL, label, model name, deep-thinking
switch and concurrency ceiling. Task assignment picks the LEAST BUSY entry
(in-flight / weight, skipping cooldowns) — the same paradigm the self-build
pool proved in v1.2.4/v1.2.5, copied locally so neither module touches the
other.

Two routing shapes per entry:

* ``base_url`` set  -> direct non-streaming OpenAI-compatible call (the
  gateway only streams; a one-shot JSON judgement wants one whole body).
* ``base_url`` empty -> the unified gateway SOLVE route with the entry's
  model as the preferred model and its thinking switch forwarded.

Keys are Fernet-encrypted at rest by config_service (per entry); an entry
without its own key shares the main ``ai_api_key``. Busy state is keyed by
the entry LABEL so two entries of the same model cool down independently.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Final

import httpx
from cryptography.fernet import InvalidToken
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import get_cache
from app.core.config import get_settings
from app.core.security import decrypt_secret, derive_fernet_key
from app.services.ai_guard import harden

__all__ = [
    "acquire_slot",
    "call_entry_http",
    "clear_cooldown",
    "pick_solve_entry",
    "pool_status",
    "release_slot",
    "solve_pool_entries",
]

logger = logging.getLogger("kbsite.solve.pool")

#: Per-entry busy state (label -> inflight / cooldown_until). Process-local:
#: the Redis slot gate is the cross-worker ceiling; this drives selection.
_POOL_STATE: dict[str, dict[str, Any]] = {}

#: Cooldown after a 429 / empty reply (same as the self-build pool).
_POOL_COOLDOWN_SECONDS: Final[float] = 30.0

#: Redis slot key prefix; the entry label is appended per entry.
_SLOT_KEY_PARTS: Final[tuple[str, ...]] = ("solve", "model_slots")

#: Slot counter TTL: a hard-killed worker's leaked INCR self-heals within it.
_SLOT_TTL: Final[int] = 900

_SLOT_POLL_SECONDS: Final[float] = 0.5

#: Solve calls are interactive: wait at most this long for a free slot, then
#: proceed ungated (fail-open — a wedged counter must never block a student).
_SLOT_WAIT_TIMEOUT: Final[float] = 10.0

#: Per-entry concurrency ceiling clamp (admin form input is untrusted).
_MAX_CONCURRENCY_CEILING: Final[int] = 8

#: Output ceiling for one pooled call (a judgement / fill is not a book).
_MAX_OUTPUT_TOKENS: Final[int] = 4096


async def solve_pool_entries(session: AsyncSession) -> list[dict[str, Any]]:
    """Normalise ``solve_model_pool`` into usable entries (bad rows dropped).

    Entry shape (all optional except ``model``)::

        {"model": "...", "weight": 1, "label": "...", "base_url": "...",
         "api_key": "<fernet>", "enable_thinking": false, "max_concurrency": 1}

    A typo in one row must not take the whole pool down — invalid entries
    are skipped, never fatal (same discipline as build_config).

    Args:
        session: database session.

    Returns:
        list[dict[str, Any]]: normalised entries; empty when unconfigured.
    """
    from app.services.config_service import get_config

    raw = await get_config(session, "solve_model_pool", default=[])
    if not isinstance(raw, list):
        return []
    fernet_key = derive_fernet_key(get_settings().secret_key)
    entries: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        model = str(item.get("model") or "").strip()
        if not model:
            continue
        try:
            weight = max(1, int(item.get("weight", 1)))
        except (TypeError, ValueError):
            weight = 1
        try:
            concurrency = max(1, min(_MAX_CONCURRENCY_CEILING, int(item.get("max_concurrency", 1))))
        except (TypeError, ValueError):
            concurrency = 1
        entry: dict[str, Any] = {
            "model": model,
            "weight": weight,
            "max_concurrency": concurrency,
            "enable_thinking": bool(item.get("enable_thinking", False)),
        }
        label = str(item.get("label") or "").strip()
        entry["label"] = label or model
        base_url = str(item.get("base_url") or "").strip()
        if base_url:
            entry["base_url"] = base_url
        raw_key = str(item.get("api_key") or "").strip()
        if raw_key:
            try:
                entry["api_key"] = decrypt_secret(raw_key, fernet_key)
            except InvalidToken:
                # Legacy / hand-written plaintext entries stay usable as-is.
                entry["api_key"] = raw_key
        entries.append(entry)
    return entries


def _entry_state(label: str) -> dict[str, Any]:
    """Return (creating if needed) the busy-state record for one entry."""
    return _POOL_STATE.setdefault(label, {"inflight": 0, "cooldown_until": 0.0})


def pick_solve_entry(
    entries: list[dict[str, Any]], *, exclude: set[str] | None = None
) -> dict[str, Any] | None:
    """Pick the least busy entry (in-flight / weight), skipping cooldowns.

    Args:
        entries: normalised pool entries.
        exclude: entry labels already tried by the current call (v2.0.6
            failover); skipped even when not cooling down yet.

    Returns:
        dict | None: the chosen entry, or None when every entry is cooling
        down (the caller then falls back to the default gateway route).
    """
    now = time.monotonic()
    candidates: list[tuple[float, int, dict[str, Any]]] = []
    for index, entry in enumerate(entries):
        label = str(entry.get("label") or entry["model"])
        if exclude and label in exclude:
            continue
        state = _POOL_STATE.get(label) or {}
        if float(state.get("cooldown_until") or 0.0) > now:
            continue
        weight = max(1, int(entry.get("weight", 1)))
        inflight = int(state.get("inflight") or 0)
        candidates.append((inflight / weight, index, entry))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[0][2]


def mark_cooldown(label: str) -> None:
    """Cool one entry down after a 429 / empty reply (best effort)."""
    _entry_state(label)["cooldown_until"] = time.monotonic() + _POOL_COOLDOWN_SECONDS


def clear_cooldown(label: str) -> None:
    """Lift one entry's cooldown after a probe proves it healthy (v2.0.6).

    In-flight counters are untouched: a probe says nothing about running calls.
    """
    state = _POOL_STATE.get(label)
    if state is not None:
        state["cooldown_until"] = 0.0


def bump_inflight(label: str, delta: int) -> None:
    """Adjust one entry's in-flight counter (never below zero)."""
    state = _entry_state(label)
    state["inflight"] = max(0, int(state.get("inflight") or 0) + delta)


async def acquire_slot(label: str, limit: int) -> bool:
    """Reserve one cross-worker slot for this entry in Redis.

    Returns True only when a slot was actually taken (caller must release).
    Redis missing/unreachable or a wait past the short interactive ceiling
    returns False and the call proceeds ungated — fail-open, because solve
    is a student-facing request, not a batch queue.

    Args:
        label: the entry label (isolates counters per entry).
        limit: the entry's concurrency ceiling.

    Returns:
        bool: whether a slot is held.
    """
    try:
        cache = get_cache()
        client = cache.client
    except Exception:  # pragma: no cover - settings/cache construction failure
        return False
    if client is None:
        return False
    key = cache.key(*_SLOT_KEY_PARTS, label)
    deadline = time.monotonic() + _SLOT_WAIT_TIMEOUT
    while True:
        try:
            count = int(await asyncio.wait_for(client.incr(key), timeout=5.0))
            if count <= limit:
                # Refresh the TTL ONLY when a slot is actually held, so a
                # leaked counter expires instead of being kept alive by
                # waiters (the v2.0.1 self-build stall lesson).
                await asyncio.wait_for(client.expire(key, _SLOT_TTL), timeout=5.0)
                return True
            await asyncio.wait_for(client.decr(key), timeout=5.0)
        except Exception:
            logger.warning("solve pool: slot gate unavailable, proceeding", exc_info=True)
            return False
        if time.monotonic() >= deadline:
            logger.warning("solve pool: slot wait timed out, proceeding ungated")
            return False
        await asyncio.sleep(_SLOT_POLL_SECONDS)


async def release_slot(label: str) -> None:
    """Give back one slot taken by :func:`acquire_slot` (best effort)."""
    try:
        cache = get_cache()
        client = cache.client
        if client is not None:
            await asyncio.wait_for(client.decr(cache.key(*_SLOT_KEY_PARTS, label)), timeout=5.0)
    except Exception:
        logger.warning("solve pool: slot release failed", exc_info=True)


async def call_entry_http(
    entry: dict[str, Any],
    *,
    messages: list[dict[str, str]],
    timeout: float,
    fallback_key: str,
) -> tuple[str, bool]:
    """One direct non-streaming call to an entry's own endpoint.

    Args:
        entry: normalised entry (``base_url`` present).
        messages: assembled prompt.
        timeout: wall-clock ceiling for the WHOLE call (seconds).
        fallback_key: main-channel key when the entry has none of its own.

    Returns:
        tuple[str, bool]: ``(整段回复, 是否失败)``。429/空回复/超时/网络错误
        一律 ``( "", True)``，由调用方冷却该条目并回退。
    """
    base_url = str(entry.get("base_url") or "").rstrip("/")
    api_key = str(entry.get("api_key") or fallback_key)
    body = {
        "model": entry["model"],
        "messages": harden(messages),  # 直连不经网关，平台底线要自己加
        "max_tokens": _MAX_OUTPUT_TOKENS,
        "stream": False,
        "enable_thinking": bool(entry.get("enable_thinking", False)),
    }
    try:
        async with httpx.AsyncClient() as client:
            # wait_for bounds the WHOLE call: httpx's per-socket timeout never
            # trips on an upstream dribbling bytes slowly (self-build lesson).
            resp = await asyncio.wait_for(
                client.post(
                    f"{base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json=body,
                    timeout=timeout,
                ),
                timeout=timeout,
            )
    except (TimeoutError, httpx.HTTPError):
        logger.warning("solve pool: direct call failed label=%s", entry.get("label"), exc_info=True)
        return "", True
    if resp.status_code == 429:
        return "", True
    if resp.status_code >= 300:
        logger.warning(
            "solve pool: upstream %s label=%s", resp.status_code, entry.get("label")
        )
        return "", True
    try:
        payload = resp.json()
    except ValueError:
        return "", True
    if "error" in payload:
        return "", True
    choices = payload.get("choices") or []
    text = str((choices[0].get("message") or {}).get("content") or "") if choices else ""
    if not text.strip():
        return "", True
    return text, False


async def pool_status(session: AsyncSession) -> dict[str, Any]:
    """Admin busy-status projection of the pool (never echoes url / key).

    Args:
        session: database session.

    Returns:
        dict[str, Any]: ``{configured, entries:[{label, model, weight,
        inflight, cooldown_remaining, max_concurrency, enable_thinking,
        has_own_endpoint, has_own_key}]}``。
    """
    entries = await solve_pool_entries(session)
    now = time.monotonic()
    rows: list[dict[str, Any]] = []
    for entry in entries:
        label = str(entry.get("label") or entry["model"])
        state = _POOL_STATE.get(label) or {}
        remaining = max(0.0, float(state.get("cooldown_until") or 0.0) - now)
        rows.append(
            {
                "label": label,
                "model": entry["model"],
                "weight": int(entry.get("weight", 1)),
                "inflight": int(state.get("inflight") or 0),
                "cooldown_remaining": round(remaining, 1),
                "max_concurrency": int(entry.get("max_concurrency", 1)),
                "enable_thinking": bool(entry.get("enable_thinking", False)),
                "has_own_endpoint": bool(entry.get("base_url")),
                "has_own_key": bool(entry.get("api_key")),
            }
        )
    return {"configured": bool(entries), "entries": rows}
