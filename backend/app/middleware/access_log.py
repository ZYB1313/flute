"""Request timing, structured access logs and burst alerting (G6 / F7).

Access records are pushed onto a bounded in-process queue instead of
being written inline, so a slow database can never add latency to a
user-facing response. The consumer that drains the queue into the
``access_logs`` table is registered by :mod:`app.services.audit_service`
in batch 12 (the table itself arrives in batch 3).

The queue is deliberately bounded and drops oldest-first when full:
losing telemetry under load is acceptable, growing without limit and
taking the process down with it is not. When no consumer is registered
yet, records are counted and discarded, which keeps batch 2 runnable on
its own.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, Final, NamedTuple

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.core.ratelimit import client_ip, record_alert_if_bursting
from app.core.trace import get_actor, get_trace_id

__all__ = [
    "ACCESS_QUEUE_MAXSIZE",
    "AccessLogMiddleware",
    "AccessRecord",
    "drain_queue",
    "queue_stats",
    "register_consumer",
    "unregister_consumer",
]

logger = logging.getLogger("kbsite.access")

ACCESS_QUEUE_MAXSIZE: Final[int] = 5000

# Paths that would only add noise: orchestrator probes fire every 30s and
# every hit is logged by the container health check anyway.
_SKIP_PATHS: Final[frozenset[str]] = frozenset({"/health", "/ready", "/nginx-health"})

_queue: asyncio.Queue[AccessRecord] | None = None
_consumers: list[Callable[[list[AccessRecord]], Awaitable[None]]] = []
_dropped: int = 0
_enqueued: int = 0


class AccessRecord(NamedTuple):
    """One access-log row waiting to be persisted.

    Attributes:
        user_id: acting user id, or None when anonymous.
        node_id: document id for content reads, else None.
        ip: client address.
        action: logical action, e.g. ``"read_node"`` or ``"http:GET"``.
        path: request path.
        method: HTTP method.
        status: response status code.
        duration_ms: wall-clock time spent in the handler.
        ts: unix timestamp with milliseconds.
        trace_id: request trace id.
        user_agent: truncated UA header.
    """

    user_id: str | None
    node_id: str | None
    ip: str
    action: str
    path: str
    method: str
    status: int
    duration_ms: float
    ts: float
    trace_id: str
    user_agent: str


def _get_queue() -> asyncio.Queue[AccessRecord]:
    """Return the process-wide queue, creating it inside a running loop.

    Returns:
        asyncio.Queue[AccessRecord]: the shared queue.
    """
    global _queue
    if _queue is None:
        _queue = asyncio.Queue(maxsize=ACCESS_QUEUE_MAXSIZE)
    return _queue


def register_consumer(consumer: Callable[[list[AccessRecord]], Awaitable[None]]) -> None:
    """Register a batch consumer, e.g. the audit service's DB writer.

    Consumers receive a list of records and are responsible for their own
    error handling; an exception from a consumer is logged and does not
    break the middleware.

    Args:
        consumer: async callable accepting a batch of records.
    """
    if consumer not in _consumers:
        _consumers.append(consumer)


def unregister_consumer(consumer: Callable[[list[AccessRecord]], Awaitable[None]]) -> None:
    """Remove a previously registered consumer.

    Args:
        consumer: the callable to remove.
    """
    if consumer in _consumers:
        _consumers.remove(consumer)


def queue_stats() -> dict[str, int]:
    """Report queue depth and drop counters for the health endpoint.

    Returns:
        dict[str, int]: ``{queued, enqueued, dropped, consumers}``.
    """
    queued = _queue.qsize() if _queue is not None else 0
    return {
        "queued": queued,
        "enqueued": _enqueued,
        "dropped": _dropped,
        "consumers": len(_consumers),
    }


async def drain_queue(batch_size: int = 200) -> int:
    """Flush queued records to the registered consumers.

    Called periodically by the Celery maintenance beat and on shutdown so
    records are not lost when the process exits.

    Args:
        batch_size: maximum records per consumer call.

    Returns:
        int: number of records delivered.
    """
    if _queue is None or not _consumers:
        return 0
    delivered = 0
    while delivered < batch_size * 10 and not _queue.empty():
        batch: list[AccessRecord] = []
        while len(batch) < batch_size:
            try:
                batch.append(_queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        if not batch:
            break
        for consumer in list(_consumers):
            try:
                await consumer(batch)
            except Exception:
                logger.exception("access log consumer failed, %d records lost", len(batch))
        delivered += len(batch)
    return delivered


def _enqueue(record: AccessRecord) -> None:
    """Push a record, dropping the oldest when the queue is full.

    Args:
        record: the access record.
    """
    global _dropped, _enqueued
    queue = _get_queue()
    if not _consumers:
        # Nothing to deliver to yet (batch 12). Counting instead of
        # queueing avoids filling the buffer with records nobody drains.
        _dropped += 1
        return
    try:
        queue.put_nowait(record)
        _enqueued += 1
    except asyncio.QueueFull:
        try:
            queue.get_nowait()  # discard oldest
            _dropped += 1
        except asyncio.QueueEmpty:  # pragma: no cover - race with drain
            pass
        try:
            queue.put_nowait(record)
            _enqueued += 1
        except asyncio.QueueFull:  # pragma: no cover - race with drain
            _dropped += 1


def _action_for(request: Request, status: int) -> str:
    """Derive a logical action name from the request.

    Content reads are recorded as ``read_node`` so the admin dashboard can
    count document views without pattern-matching paths later.

    Args:
        request: incoming request.
        status: response status.

    Returns:
        str: action label.
    """
    path = request.url.path
    method = request.method.upper()
    if status < 400 and "/nodes/" in path and method == "GET":
        return "read_node"
    if path.endswith("/search") and method == "POST":
        return "search"
    if "/auth/" in path:
        return f"auth:{path.rsplit('/', 1)[-1]}"
    if "/admin/" in path:
        return f"admin:{method}"
    if "/assets" in path or "/download" in path:
        return "asset_download"
    return f"http:{method}"


def _extract_node_id(request: Request) -> str | None:
    """Pull a node id out of the path parameters when present.

    Args:
        request: incoming request.

    Returns:
        str | None: node id, or None for non-document routes.
    """
    try:
        value = request.path_params.get("node_id") or request.path_params.get("id")
    except RuntimeError:
        return None
    return str(value) if value else None


class AccessLogMiddleware(BaseHTTPMiddleware):
    """Time each request, log it, and feed the access-log queue."""

    def __init__(self, app: object, *, alert_enabled: bool = True) -> None:
        """Store configuration.

        Args:
            app: ASGI application.
            alert_enabled: when False, skip the per-request Redis burst
                check. Disabling it removes one round trip per request at
                the cost of losing the F5 chatty-IP alerting.
        """
        super().__init__(app)  # type: ignore[arg-type]
        self._alert_enabled = alert_enabled

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        """Process one request.

        Args:
            request: incoming request.
            call_next: downstream handler.

        Returns:
            Response: the downstream response, unmodified apart from the
            ``X-Process-Time`` header.
        """
        started = time.perf_counter()
        try:
            response = await call_next(request)
            status = response.status_code
        except Exception:
            # The exception propagates to the registered handlers; we still
            # want the timing recorded, so log with status 500.
            self._record(request, 500, time.perf_counter() - started)
            raise

        self._record(request, status, time.perf_counter() - started)
        response.headers["X-Process-Time"] = f"{(time.perf_counter() - started) * 1000:.2f}ms"
        await self._observe(request)
        return response

    async def _observe(self, request: Request) -> None:
        """Run the cheap per-request observation hooks.

        Kept separate from ``_record`` so the timing path stays free of
        awaits, and so a failure here can never mask a real response.

        Args:
            request: incoming request.
        """
        if request.url.path in _SKIP_PATHS:
            return
        if not self._alert_enabled:
            return
        try:
            await record_alert_if_bursting(request)
        except Exception:
            logger.warning("burst alert check failed", exc_info=True)

    def _record(self, request: Request, status: int, elapsed: float) -> None:
        """Emit the structured log line and enqueue the access record.

        Args:
            request: incoming request.
            status: response status.
            elapsed: seconds spent in the handler.
        """
        path = request.url.path
        duration_ms = round(elapsed * 1000, 2)
        actor = get_actor()
        user_id = None if actor == "-" else actor

        if path not in _SKIP_PATHS:
            extra: dict[str, Any] = {
                "method": request.method,
                "path": path,
                "status": status,
                "duration_ms": duration_ms,
                "ip": client_ip(request),
                "user_id": user_id,
            }
            level = logging.WARNING if status >= 400 else logging.INFO
            logger.log(level, "request", extra=extra)

        # Slow-request watchdog: anything over a second is worth a
        # dedicated line because it is what users actually complain about.
        if duration_ms > 1000 and path not in _SKIP_PATHS:
            logger.warning(
                "slow_request path=%s duration_ms=%s status=%s",
                path,
                duration_ms,
                status,
            )

        if path in _SKIP_PATHS:
            return

        _enqueue(
            AccessRecord(
                user_id=user_id,
                node_id=_extract_node_id(request),
                ip=client_ip(request),
                action=_action_for(request, status),
                path=path,
                method=request.method.upper(),
                status=status,
                duration_ms=duration_ms,
                ts=time.time(),
                trace_id=get_trace_id(),
                user_agent=request.headers.get("user-agent", "-")[:200],
            )
        )


Handler = Callable[[Request], Awaitable[Response]]
