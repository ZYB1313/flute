"""Redis sliding-window rate limiting (F5).

The counter is incremented inside a Lua script so the read, the increment
and the expiry assignment happen atomically. Doing them as three separate
commands would let concurrent requests all read the same pre-increment
value and every one of them pass the check.

Failure policy is configurable via ``RATE_LIMIT_FAIL_OPEN``:
  * True (default) -- if Redis is down, requests are allowed and the
    incident is logged at ERROR. A knowledge base should stay readable
    during a cache outage.
  * False -- requests are rejected with 503. Choose this when the rate
    limit is the primary defence against a brute-force attempt and you
    would rather be down than unprotected.

Note that nginx applies its own coarser limits in front of this, so a
Redis outage does not leave the API completely unthrottled.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, Final

from fastapi import Request
from redis.exceptions import RedisError

from app.core.cache import Cache, get_cache
from app.core.config import Settings, get_settings
from app.core.errors import TooManyRequests

__all__ = [
    "RateLimiter",
    "check_not_blocked",
    "check_rate",
    "clear_failures",
    "client_ip",
    "get_rate_limiter",
    "record_failure",
    "reset_rate_limiter",
]

logger = logging.getLogger("kbsite.ratelimit")

# KEYS[1] = counter key
# ARGV[1] = window seconds
# ARGV[2] = limit
# Returns {allowed(0/1), current_count, ttl_seconds}
_LUA_SLIDING_WINDOW: Final[str] = """
local key = KEYS[1]
local window = tonumber(ARGV[1])
local limit = tonumber(ARGV[2])
local current = redis.call('INCR', key)
if current == 1 then
  redis.call('EXPIRE', key, window)
end
if current > limit then
  local ttl = redis.call('TTL', key)
  if ttl < 0 then
    redis.call('EXPIRE', key, window)
    ttl = window
  end
  return {0, current, ttl}
end
return {1, current, window}
"""

# Consecutive-failure lockout, distinct from the sliding window above.
#
# The sliding window bounds REQUEST RATE, which does not stop a slow brute-force
# guesser who stays under the per-minute limit. This counts CONSECUTIVE failures
# and blocks the caller once they exceed a threshold, until the block TTL lapses.
# A success clears the counter (see clear_failures), so "consecutive" is real.
#
# KEYS[1] = failure counter key, KEYS[2] = block key
# ARGV[1] = max_failures, ARGV[2] = failure window seconds, ARGV[3] = block seconds
# Returns {now_blocked(0/1), failure_count}
#
# Atomic for the same reason as the window script: separate INCR / SET / EXPIRE
# commands would let concurrent failures race past the threshold.
_LUA_FAILURE_LOCKOUT: Final[str] = """
local fail_key = KEYS[1]
local block_key = KEYS[2]
local max_failures = tonumber(ARGV[1])
local fail_window = tonumber(ARGV[2])
local block_seconds = tonumber(ARGV[3])
local count = redis.call('INCR', fail_key)
if count == 1 then
  redis.call('EXPIRE', fail_key, fail_window)
end
if count >= max_failures then
  redis.call('SET', block_key, count, 'EX', block_seconds)
  redis.call('DEL', fail_key)
  return {1, count}
end
return {0, count}
"""


def client_ip(request: Request) -> str:
    """Extract the client IP, honouring the trusted proxy chain.

    ``X-Forwarded-For`` is attacker-controlled when there is no trusted
    proxy in front, so it is only consulted when ``TRUST_PROXY`` is set.

    v3.4.0：不再取最左一项。nginx 用 ``$proxy_add_x_forwarded_for`` **追加**地址，
    最左边正是客户端自己写的内容——伪造一个头就能绕过全部按 IP 的限流。
    ``X-Real-IP`` 由 nginx 用 ``$remote_addr`` 覆盖写入，伪造不了；没有它时取
    最右一项，也就是离我们最近的那层代理亲眼看到的地址。

    Args:
        request: incoming request.

    Returns:
        str: IP address, or ``"unknown"``.
    """
    settings = get_settings()
    if settings.trust_proxy:
        real_ip = request.headers.get("x-real-ip", "").strip()
        if real_ip:
            return real_ip
        forwarded = request.headers.get("x-forwarded-for", "")
        candidate = forwarded.rsplit(",", 1)[-1].strip()
        if candidate:
            return candidate
    return request.client.host if request.client else "unknown"


class RateLimiter:
    """Fixed-window counter backed by Redis."""

    def __init__(
        self,
        cache: Cache | None = None,
        settings: Settings | None = None,
    ) -> None:
        """Create a limiter.

        Args:
            cache: cache instance; defaults to the process singleton.
            settings: configuration; defaults to the process singleton.
        """
        self._cache = cache or get_cache(settings)
        self._settings = settings or get_settings()
        self._script: Any = None

    async def _ensure_script(self) -> Any:
        """Register the Lua script once per connection.

        Returns:
            Any: the registered script, or None when Redis is unavailable.
        """
        client = self._cache.client
        if client is None:
            return None
        if self._script is None:
            self._script = client.register_script(_LUA_SLIDING_WINDOW)
        return self._script

    async def hit(
        self,
        bucket: str,
        identifier: str,
        limit: int,
        window_seconds: int,
    ) -> tuple[bool, int, int]:
        """Record one request and report whether it is allowed.

        Args:
            bucket: logical endpoint name, e.g. ``"send_code"``.
            identifier: per-caller key, normally the client IP or user id.
            limit: maximum hits inside the window.
            window_seconds: window length.

        Returns:
            tuple[bool, int, int]: ``(allowed, current_count, retry_after)``.
            ``retry_after`` is 0 when allowed. A ``current_count`` of -1
            marks a degraded result, i.e. the limiter backend was
            unreachable and the outcome came from the fail-open/closed
            policy rather than from an actual count.
        """
        script = await self._ensure_script()
        if script is None:
            return self._degrade(bucket, "redis unavailable")

        key = self._cache.key("rl", bucket, identifier)
        try:
            allowed, current, ttl = await script(keys=[key], args=[window_seconds, limit])
        except RedisError as exc:
            return self._degrade(bucket, str(exc))

        allowed = bool(int(allowed))
        retry_after = 0 if allowed else max(1, int(ttl))
        if not allowed:
            logger.warning(
                "rate_limited bucket=%s id=%s count=%s limit=%s window=%ss",
                bucket,
                identifier,
                current,
                limit,
                window_seconds,
            )
        return allowed, int(current), retry_after

    def _degrade(self, bucket: str, reason: str) -> tuple[bool, int, int]:
        """Decide what to do when the limiter backend is unusable.

        Args:
            bucket: logical endpoint name.
            reason: failure description for the log.

        Returns:
            tuple[bool, int, int]: allow-and-log when failing open,
            deny otherwise.
        """
        logger.error("rate limiter degraded bucket=%s reason=%s", bucket, reason)
        if self._settings.rate_limit_fail_open:
            return True, -1, 0
        return False, -1, 60

    async def enforce(
        self,
        bucket: str,
        request: Request,
        *,
        limit: int,
        window_seconds: int,
        identifier: str | None = None,
    ) -> None:
        """Enforce a limit, raising on breach.

        Args:
            bucket: logical endpoint name.
            request: incoming request, used to derive the IP.
            limit: maximum hits inside the window.
            window_seconds: window length.
            identifier: overrides the IP, e.g. a user id for per-account
                limits that must not be bypassable by rotating IPs.

        Raises:
            TooManyRequests: when the limit is exceeded, carrying a
                ``Retry-After`` header.
            ServiceUnavailable: when the limiter backend is unreachable
                and the configuration says to fail closed. This is
                reported distinctly from a real limit breach so the user
                is not told they are being throttled when they are not.
        """
        actor = identifier or client_ip(request)
        allowed, current, retry_after = await self.hit(bucket, actor, limit, window_seconds)
        if allowed:
            return
        if current == -1:
            # Degraded path: Redis was unreachable and fail-open is off.
            from app.core.errors import ServiceUnavailable

            raise ServiceUnavailable("限流服务暂时不可用，请稍后重试")
        raise TooManyRequests(
            f"操作过于频繁，请 {retry_after} 秒后再试",
            headers={"Retry-After": str(max(1, retry_after))},
        )

    async def remaining(self, bucket: str, identifier: str, limit: int, window_seconds: int) -> int:
        """Peek at the remaining budget without consuming it.

        Args:
            bucket: logical endpoint name.
            identifier: per-caller key.
            limit: configured maximum.
            window_seconds: window length.

        Returns:
            int: remaining hits, or ``limit`` when unknown.
        """
        client = self._cache.client
        if client is None:
            return limit
        try:
            raw = await client.get(self._cache.key("rl", bucket, identifier))
        except RedisError:
            return limit
        used = int(raw) if raw else 0
        return max(0, limit - used)

    async def record_failure(
        self,
        bucket: str,
        identifier: str,
        *,
        max_failures: int,
        fail_window_seconds: int,
        block_seconds: int,
    ) -> tuple[bool, int]:
        """Record one consecutive failure and report whether it triggered a block.

        Distinct from :meth:`hit`: this counts failures, not requests, and
        escalates to a temporary block once ``max_failures`` is reached. A
        matching :meth:`clear_failures` on success is what makes the count
        "consecutive" rather than cumulative.

        Args:
            bucket: logical scope, e.g. ``"activation"``.
            identifier: per-caller key, normally the client IP or the email.
            max_failures: consecutive failures that trigger a block.
            fail_window_seconds: how long a failure stays counted before it ages
                out, so an attacker cannot be blocked forever by failures spread
                over days.
            block_seconds: how long the block lasts once triggered.

        Returns:
            tuple[bool, int]: ``(now_blocked, failure_count)``. On a Redis
            outage this fails OPEN (``False, 0``) and logs, consistent with the
            window limiter's default: a lockout is a hardening layer on top of
            the rate limit and the code digest, not the only defence, so an
            outage should not lock every legitimate user out.
        """
        client = self._cache.client
        if client is None:
            logger.error("failure lockout degraded bucket=%s reason=redis unavailable", bucket)
            return False, 0
        fail_key = self._cache.key("rlf", bucket, identifier)
        block_key = self._cache.key("rlb", bucket, identifier)
        try:
            script = client.register_script(_LUA_FAILURE_LOCKOUT)
            blocked, count = await script(
                keys=[fail_key, block_key],
                args=[max_failures, fail_window_seconds, block_seconds],
            )
        except RedisError as exc:
            logger.error("failure lockout degraded bucket=%s reason=%s", bucket, exc)
            return False, 0
        return bool(int(blocked)), int(count)

    async def is_blocked(self, bucket: str, identifier: str) -> tuple[bool, int]:
        """Report whether a caller is currently blocked, and for how much longer.

        Args:
            bucket: logical scope, matching :meth:`record_failure`.
            identifier: per-caller key.

        Returns:
            tuple[bool, int]: ``(blocked, retry_after_seconds)``. ``retry_after``
            is the remaining block TTL, or 0 when not blocked. Fails OPEN on a
            Redis outage for the same reason as :meth:`record_failure`.
        """
        client = self._cache.client
        if client is None:
            return False, 0
        block_key = self._cache.key("rlb", bucket, identifier)
        try:
            ttl = await client.ttl(block_key)
        except RedisError as exc:
            logger.error("block check degraded bucket=%s reason=%s", bucket, exc)
            return False, 0
        # A key with no TTL (-1) or that does not exist (-2) is not a block.
        if ttl is None or ttl < 0:
            return False, 0
        return True, int(ttl)

    async def clear_failures(self, bucket: str, identifier: str) -> None:
        """Reset the failure counter and any active block for a caller.

        Called on a successful redemption so the count is genuinely consecutive,
        and so a user who was briefly blocked and then succeeds is not
        immediately re-blocked by a stale key.

        Args:
            bucket: logical scope.
            identifier: per-caller key.
        """
        client = self._cache.client
        if client is None:
            return
        try:
            await client.delete(
                self._cache.key("rlf", bucket, identifier),
                self._cache.key("rlb", bucket, identifier),
            )
        except RedisError as exc:
            # Not fatal: a stale failure counter only makes the NEXT failure
            # more likely to block, and it ages out on its own TTL.
            logger.warning("clear_failures degraded bucket=%s reason=%s", bucket, exc)


# ---------------------------------------------------------------------
# convenience wrappers keyed off Settings
# ---------------------------------------------------------------------
_limiter: RateLimiter | None = None


def get_rate_limiter(settings: Settings | None = None) -> RateLimiter:
    """Return the process-wide limiter.

    Args:
        settings: configuration override.

    Returns:
        RateLimiter: shared instance.
    """
    global _limiter
    if _limiter is None:
        _limiter = RateLimiter(settings=settings)
    return _limiter


def reset_rate_limiter() -> None:
    """Drop the shared limiter (tests, config reload)."""
    global _limiter
    _limiter = None


async def check_rate(
    bucket: str,
    request: Request,
    setting_name: str,
    *,
    identifier: str | None = None,
) -> None:
    """Enforce the limit configured under a Settings field.

    Args:
        bucket: logical endpoint name.
        request: incoming request.
        setting_name: e.g. ``"rate_limit_send_code"``.
        identifier: optional explicit actor key.

    Raises:
        TooManyRequests: when the limit is exceeded.
    """
    settings = get_settings()
    limit, window = settings.rate(setting_name)
    await get_rate_limiter(settings).enforce(
        bucket,
        request,
        limit=limit,
        window_seconds=window,
        identifier=identifier,
    )


async def check_not_blocked(bucket: str, identifier: str) -> None:
    """Raise if a caller is currently locked out by consecutive failures.

    Called at the top of a sensitive handler (activation redemption) before any
    work is done, so a blocked caller is rejected without consuming a code
    lookup or a database round trip.

    Args:
        bucket: logical scope, e.g. ``"activation"``.
        identifier: per-caller key, normally the client IP.

    Raises:
        TooManyRequests: when the caller is blocked, carrying ``Retry-After``.
    """
    settings = get_settings()
    blocked, retry_after = await get_rate_limiter(settings).is_blocked(bucket, identifier)
    if blocked:
        raise TooManyRequests(
            f"失败次数过多，请 {retry_after} 秒后再试",
            headers={"Retry-After": str(max(1, retry_after))},
        )


async def record_failure(
    bucket: str,
    identifier: str,
    *,
    settings: Settings | None = None,
    max_failures: int | None = None,
    block_minutes: int | None = None,
) -> bool:
    """Record one consecutive failure for a caller, using the configured limits.

    Defaults to the activation-code thresholds for backward compatibility with
    the registration path. Callers guarding a different surface -- the admin
    console, which needs stricter limits -- pass their own ``max_failures`` and
    ``block_minutes``. The failure counter always ages out over the block window,
    so a caller who stops guessing is eventually forgiven without an explicit
    reset.

    Args:
        bucket: logical scope.
        identifier: per-caller key.
        settings: configuration override.
        max_failures: consecutive failures that trigger a block; None uses
            ``activation_max_failures``.
        block_minutes: how long the block lasts; None uses
            ``activation_block_minutes``.

    Returns:
        bool: True when this failure tripped the lockout, so the caller can audit
        the block at the moment it happens.
    """
    cfg = settings or get_settings()
    failures = max_failures if max_failures is not None else cfg.activation_max_failures
    minutes = block_minutes if block_minutes is not None else cfg.activation_block_minutes
    blocked, _count = await get_rate_limiter(cfg).record_failure(
        bucket,
        identifier,
        max_failures=failures,
        fail_window_seconds=minutes * 60,
        block_seconds=minutes * 60,
    )
    return blocked


async def clear_failures(bucket: str, identifier: str, *, settings: Settings | None = None) -> None:
    """Clear a caller's failure counter and block after a success.

    Args:
        bucket: logical scope.
        identifier: per-caller key.
        settings: configuration override.
    """
    cfg = settings or get_settings()
    await get_rate_limiter(cfg).clear_failures(bucket, identifier)


async def record_alert_if_bursting(request: Request, cache: Cache | None = None) -> bool:
    """Flag an IP that exceeds the burst threshold (F5 alerting).

    This is separate from the per-endpoint limits: it counts ALL requests
    from one IP inside a short window and records an alert entry that the
    admin audit view can surface. It never blocks, because a legitimate
    page load legitimately issues many parallel API calls.

    Args:
        request: incoming request.
        cache: cache instance override.

    Returns:
        bool: True when this request pushed the IP over the threshold.
    """
    settings = get_settings()
    store = cache or get_cache(settings)
    ip = client_ip(request)
    window = settings.alert_ip_window_seconds
    key = store.key("burst", ip)
    client = store.client
    if client is None:
        return False
    try:
        count = int(await client.incr(key))
        if count == 1:
            await client.expire(key, window)
    except RedisError as exc:
        logger.warning("burst counter failed: %s", exc)
        return False

    if count == settings.alert_ip_threshold:
        logger.error(
            "burst_alert ip=%s count=%s window=%ss path=%s ua=%s",
            ip,
            count,
            window,
            request.url.path,
            request.headers.get("user-agent", "-")[:120],
        )
        # Persist for the admin dashboard; TTL slightly longer than the
        # window so the alert is still visible when someone looks.
        await store.set_json(
            store.key("burst_alert", ip),
            {"ip": ip, "count": count, "window": window, "ts": int(time.time())},
            window * 2,
        )
        return True
    return False


Handler = Callable[[Request], Awaitable[Any]]
