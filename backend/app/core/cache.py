"""Redis-backed cache: hot documents, rendered markdown, ETags.

All keys are namespaced and every TTL is explicit -- nothing is cached
indefinitely, so stale content cannot outlive a publish action.

Failure policy: if Redis is unreachable the helpers degrade to cache
misses and never raise. A knowledge base must stay readable when the
cache layer is down; correctness lives in PostgreSQL.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any, Final, cast

import redis.asyncio as aioredis
from redis.exceptions import RedisError

from app.core.config import Settings, get_settings

__all__ = ["Cache", "etag_for", "get_cache", "reset_cache"]

logger = logging.getLogger("kbsite.cache")

KEY_PREFIX: Final[str] = "kbsite"

# TTLs in seconds. Kept short on purpose: the cache absorbs hot reads,
# it is not the source of truth.
TTL_RENDERED: Final[int] = 3600  # rendered HTML, keyed by body_sha
TTL_HOT_DOC: Final[int] = 600  # document payload for popular nodes
TTL_TREE: Final[int] = 300  # file tree page
TTL_SITE_CONFIG: Final[int] = 60  # short: admin edits must show fast
TTL_TAG_CLOUD: Final[int] = 900
TTL_GRAPH: Final[int] = 900
TTL_SEARCH: Final[int] = 120
TTL_NONCE: Final[int] = 300  # single-use signed URL nonce


def etag_for(*parts: str) -> str:
    """Build a weak ETag from content identifiers (G9).

    SHA-1 is used because this is a cache validator, not a security
    digest: it only has to change when the content changes. It is never
    compared against attacker-supplied material for an authorization
    decision, so collision resistance is not required here.

    Args:
        *parts: strings that together identify the content version,
            typically the body sha and the visibility scope.

    Returns:
        str: quoted weak validator, e.g. ``W/"a1b2c3"``.
    """
    digest = hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]
    return f'W/"{digest}"'


class Cache:
    """Thin async Redis wrapper with graceful degradation."""

    def __init__(self, dsn: str, *, enabled: bool = True) -> None:
        """Create the cache client without connecting eagerly.

        Args:
            dsn: redis:// connection string.
            enabled: when False every operation is a no-op (used in tests
                and when REDIS is deliberately disabled).
        """
        self._dsn = dsn
        self._enabled = enabled
        self._client: aioredis.Redis | None = None

    # ---------- connection lifecycle ----------
    @property
    def client(self) -> aioredis.Redis | None:
        """Lazily-created Redis client, or None when disabled.

        Returns:
            aioredis.Redis | None: the shared client instance.
        """
        if not self._enabled:
            return None
        if self._client is None:
            # redis.asyncio ships no type stubs for from_url; the returned
            # object is a Redis instance. The ignore is scoped to the exact
            # error mypy reports, so a real signature change still surfaces.
            self._client = aioredis.from_url(  # type: ignore[no-untyped-call]
                self._dsn,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=2,
                socket_timeout=2,
                health_check_interval=30,
            )
        return self._client

    async def close(self) -> None:
        """Close the underlying connection pool."""
        if self._client is not None:
            try:
                await self._client.aclose()
            except RedisError as exc:  # pragma: no cover - shutdown path
                logger.warning("redis close failed: %s", exc)
            finally:
                self._client = None

    async def ping(self) -> bool:
        """Check Redis reachability for the health endpoint.

        Returns:
            bool: True when PING succeeds.
        """
        client = self.client
        if client is None:
            return False
        try:
            return bool(await client.ping())
        except RedisError as exc:
            logger.warning("redis ping failed: %s", exc)
            return False

    # ---------- key helpers ----------
    @staticmethod
    def key(*parts: str) -> str:
        """Join key parts under the global namespace.

        Args:
            *parts: key segments.

        Returns:
            str: namespaced key.
        """
        return ":".join((KEY_PREFIX, *parts))

    # ---------- primitives ----------
    async def get_json(self, key: str) -> Any | None:
        """Fetch and decode a JSON value.

        Args:
            key: fully-qualified cache key.

        Returns:
            Any | None: decoded value, or None on miss or failure.
        """
        raw = await self.get(key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except (ValueError, TypeError):
            logger.warning("corrupt cache entry dropped: %s", key)
            await self.delete(key)
            return None

    async def get(self, key: str) -> str | None:
        """Fetch a raw string value.

        Args:
            key: cache key.

        Returns:
            str | None: value, or None on miss or Redis failure.
        """
        client = self.client
        if client is None:
            return None
        try:
            # decode_responses=True makes this str | None at runtime; the
            # redis stubs type it as Any, so narrow it explicitly.
            return cast("str | None", await client.get(key))
        except RedisError as exc:
            logger.warning("cache get failed key=%s err=%s", key, exc)
            return None

    async def set_json(self, key: str, value: Any, ttl: int) -> bool:
        """Encode and store a JSON value with an explicit TTL.

        Args:
            key: cache key.
            value: JSON-serialisable payload.
            ttl: seconds until expiry; must be positive.

        Returns:
            bool: True when the write succeeded.
        """
        try:
            payload = json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            logger.warning("value not JSON-serialisable, skipped key=%s", key)
            return False
        return await self.set(key, payload, ttl)

    async def set(self, key: str, value: str, ttl: int) -> bool:
        """Store a string value with an explicit TTL.

        Args:
            key: cache key.
            value: string payload.
            ttl: seconds until expiry; values <= 0 are rejected so a
                key can never be written as persistent by accident.

        Returns:
            bool: True when the write succeeded.
        """
        client = self.client
        if client is None:
            return False
        if ttl <= 0:
            logger.warning("refusing to cache key=%s with non-positive ttl", key)
            return False
        try:
            await client.set(key, value, ex=ttl)
            return True
        except RedisError as exc:
            logger.warning("cache set failed key=%s err=%s", key, exc)
            return False

    async def delete(self, *keys: str) -> int:
        """Delete one or more keys.

        Args:
            *keys: cache keys.

        Returns:
            int: number of keys removed, 0 on failure.
        """
        client = self.client
        if client is None or not keys:
            return 0
        try:
            return int(await client.delete(*keys))
        except RedisError as exc:
            logger.warning("cache delete failed err=%s", exc)
            return 0

    async def delete_pattern(self, pattern: str) -> int:
        """Delete every key matching a glob pattern.

        Uses SCAN rather than KEYS so a large keyspace cannot block the
        Redis event loop.

        Args:
            pattern: glob such as ``kbsite:node:*``.

        Returns:
            int: number of keys deleted.
        """
        client = self.client
        if client is None:
            return 0
        removed = 0
        try:
            async for key in client.scan_iter(match=pattern, count=500):
                await client.delete(key)
                removed += 1
        except RedisError as exc:
            logger.warning("cache scan failed pattern=%s err=%s", pattern, exc)
        return removed

    async def incr(self, key: str, ttl: int) -> int:
        """Increment a counter, setting its TTL on first creation.

        Used for per-window counters that are not security-critical.
        Rate limiting uses the atomic Lua path in
        :mod:`app.core.ratelimit` instead, because this pair of commands
        is not atomic and could leave a counter without an expiry.

        Args:
            key: counter key.
            ttl: seconds until expiry.

        Returns:
            int: new counter value, or -1 on failure.
        """
        client = self.client
        if client is None:
            return -1
        try:
            value = int(await client.incr(key))
            if value == 1:
                await client.expire(key, ttl)
            return value
        except RedisError as exc:
            logger.warning("cache incr failed key=%s err=%s", key, exc)
            return -1

    # ---------- single-use nonce (F1) ----------
    async def consume_nonce(self, nonce: str, ttl: int = TTL_NONCE) -> bool:
        """Atomically claim a single-use nonce.

        ``SET NX EX`` guarantees only the first caller wins, which is what
        makes a signed attachment URL replay-proof for its whole TTL.

        Args:
            nonce: nonce from the signed URL.
            ttl: how long the nonce stays claimed.

        Returns:
            bool: True for the first caller, False on replay or failure.
            On Redis failure this returns False, i.e. fail-closed: better
            to reject a legitimate download than to allow a replay.
        """
        client = self.client
        if client is None:
            return False
        try:
            return bool(await client.set(self.key("nonce", nonce), "1", nx=True, ex=ttl))
        except RedisError as exc:
            logger.error("nonce claim failed, rejecting request: %s", exc)
            return False

    # ---------- rendered markdown (G9) ----------
    def rendered_key(self, body_sha: str) -> str:
        """Cache key for rendered HTML, derived from content hash only.

        Args:
            body_sha: SHA-256 of the markdown source.

        Returns:
            str: cache key.
        """
        return self.key("render", body_sha)

    async def get_rendered(self, body_sha: str) -> str | None:
        """Fetch cached rendered HTML for a content hash.

        Args:
            body_sha: SHA-256 of the markdown source.

        Returns:
            str | None: HTML, or None on miss.
        """
        return await self.get(self.rendered_key(body_sha))

    async def set_rendered(self, body_sha: str, html: str) -> bool:
        """Cache rendered HTML keyed by content hash.

        Keying on the hash (not the node id) means identical content
        shares one entry, and a content edit is a different key -- so no
        explicit invalidation is needed when a document changes.

        Args:
            body_sha: SHA-256 of the markdown source.
            html: rendered and sanitised HTML.

        Returns:
            bool: True when stored.
        """
        return await self.set(self.rendered_key(body_sha), html, TTL_RENDERED)


_cache: Cache | None = None


def get_cache(settings: Settings | None = None) -> Cache:
    """Return the process-wide cache instance.

    Args:
        settings: configuration override.

    Returns:
        Cache: shared cache object.
    """
    global _cache
    if _cache is None:
        cfg = settings or get_settings()
        _cache = Cache(cfg.redis_dsn, enabled=True)
    return _cache


def reset_cache() -> None:
    """Drop the cached instance (used by tests and after config reload)."""
    global _cache
    _cache = None
