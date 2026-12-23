"""kb-site application entry point.

Assembles the FastAPI application: configuration validation, middleware
chain, unified exception handling, lifespan-managed resources and the
system endpoints. Business routers are attached by
:mod:`app.api.v1.router` from batch 5 onwards.
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse

from app.api.v1.router import api_router
from app.core.cache import get_cache, reset_cache
from app.core.config import Settings, get_settings
from app.core.errors import register_exception_handlers
from app.core.logging import setup_logging
from app.core.ratelimit import reset_rate_limiter
from app.db.session import check_database, dispose_engine
from app.middleware.access_log import AccessLogMiddleware, drain_queue, queue_stats
from app.middleware.admin_role_guard import AdminRoleGuardMiddleware
from app.middleware.body_limit import BodyLimitMiddleware
from app.middleware.security_headers import SecurityHeadersMiddleware
from app.middleware.trace import TraceMiddleware
from app.services.ai_gateway.stream import close_pooled_client

__all__ = ["app", "create_app"]

logger = logging.getLogger("kbsite.main")

_BOOT_TIME: float = time.time()
_STARTUP_ERROR: str | None = None


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Manage process-scoped resources.

    Startup validates the configuration and fails loudly on a bad one --
    a server that boots with DEV_MODE=true in production, or with the
    placeholder SECRET_KEY, is worse than one that refuses to start.
    Shutdown flushes queued access records and releases connections.

    Args:
        application: the FastAPI app being started.

    Yields:
        AsyncIterator[None]: control back to the server for the app's life.
    """
    global _STARTUP_ERROR
    _STARTUP_ERROR = None

    settings: Settings = application.state.settings
    try:
        # Touching the settings object triggers the production guard in
        # its model validator; wrap it so the failure message is explicit
        # rather than surfacing as an opaque pydantic traceback.
        _ = settings.safe_repr()
    except Exception as exc:
        _STARTUP_ERROR = str(exc)
        logger.critical("configuration rejected at startup: %s", exc)
        raise

    logger.info(
        "starting %s v%s env=%s dev_mode=%s mail=%s search=%s storage=%s",
        settings.app_name,
        settings.app_version,
        settings.app_env,
        settings.dev_mode,
        settings.mail_backend,
        settings.search_backend,
        settings.storage_backend,
    )
    if settings.dev_mode:
        logger.warning(
            "DEV_MODE is ON: verification codes are written to the log "
            "instead of being emailed. Never enable this in production."
        )

    db_ok, db_detail = await check_database(settings)
    if db_ok:
        logger.info("database reachable")
    else:
        # Not fatal: migrations may still have to run, and the container
        # entrypoint retries. /health reports the real state.
        logger.error("database NOT reachable at startup: %s", db_detail)

    cache = get_cache(settings)
    redis_ok = await cache.ping()
    logger.info("redis %s", "reachable" if redis_ok else "NOT reachable (cache degrades to miss)")

    try:
        yield
    finally:
        flushed = await drain_queue(batch_size=1000)
        logger.info("shutdown: flushed %d queued access records", flushed)
        await close_pooled_client()
        await cache.close()
        reset_cache()
        reset_rate_limiter()
        await dispose_engine()
        logger.info("shutdown complete")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the FastAPI application.

    Args:
        settings: configuration override; defaults to the process singleton.

    Returns:
        FastAPI: fully configured application instance.
    """
    cfg = settings or get_settings()
    setup_logging(cfg.log_level, as_json=cfg.log_json)

    application = FastAPI(
        title=cfg.app_name,
        version=cfg.app_version,
        description="Hosted Markdown knowledge base API",
        lifespan=lifespan,
        docs_url="/api/docs" if not cfg.is_production else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if not cfg.is_production else None,
    )
    application.state.settings = cfg

    register_exception_handlers(application)
    _register_middleware(application, cfg)
    _register_system_routes(application, cfg)

    # v1 business routers. `api_router` starts with auth (batch 5); later
    # batches append nodes/search/admin to the same aggregate in
    # app/api/v1/router.py, so create_app needs no further edits.
    application.include_router(api_router, prefix=cfg.api_prefix)
    logger.info("v1 router mounted at %s", cfg.api_prefix)

    return application


def _register_middleware(application: FastAPI, cfg: Settings) -> None:
    """Attach the middleware chain.

    Starlette's ``add_middleware`` inserts at the front of its list, and
    the list is then applied innermost-first, so the LAST call here ends
    up OUTERMOST. The resulting order, outermost to innermost, is:

        TraceMiddleware      -> trace_id exists for every other layer
        CORSMiddleware       -> also decorates refusals raised below it
        AccessLogMiddleware  -> also records requests rejected below it
        SecurityHeadersMiddleware -> headers land on every response
        AdminRoleGuardMiddleware -> role gate before any admin handler runs
        BodyLimitMiddleware  -> rejects oversized bodies before handlers

    Two placements are load-bearing and both come from the guard's position:

    * **Inside CORS.** A 403 raised below CORSMiddleware still passes back up
      through it, so the browser can read the error body at all. Answering 403
      without access-control headers would surface as an opaque CORS failure, and
      the operator would see "network error" instead of "no permission".
    * **Inside AccessLog.** I7's gate is a security control, and an unlogged
      rejection is an invisible one. Being inner to the access logger means every
      refusal is recorded with its trace id.

    The guard is deliberately NOT the outermost layer: it needs the trace id from
    TraceMiddleware for its error body, and it wants SecurityHeaders to decorate
    that body so a refusal looks like every other response from this API.

    Args:
        application: app to configure.
        cfg: settings.
    """
    application.add_middleware(
        BodyLimitMiddleware,
        settings=cfg,
    )
    application.add_middleware(
        AdminRoleGuardMiddleware,
        settings=cfg,
    )
    application.add_middleware(
        SecurityHeadersMiddleware,
        settings=cfg,
    )
    application.add_middleware(
        AccessLogMiddleware,
        alert_enabled=cfg.alert_ip_threshold > 0,
    )
    if cfg.cors_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            # Exposed so the frontend can read the trace id off a failed
            # request and show it in the error toast.
            allow_headers=["Authorization", "Content-Type", "X-Request-Id", "X-Device-Fingerprint"],
            expose_headers=["X-Request-Id", "X-Process-Time", "ETag", "Retry-After"],
            max_age=600,
        )
    application.add_middleware(TraceMiddleware)


def _register_system_routes(application: FastAPI, cfg: Settings) -> None:
    """Register liveness, readiness, robots and the root banner.

    Args:
        application: app to configure.
        cfg: settings.
    """

    @application.get("/health", tags=["system"], summary="Liveness probe")
    async def health() -> JSONResponse:
        """Report process liveness and dependency reachability.

        Always answers 200 while the process can serve requests. Use
        ``/ready`` for orchestration gates, which fails when a dependency
        is down.

        Returns:
            JSONResponse: status, version, uptime, dependency checks and
            the access-log queue depth.
        """
        db_ok, db_detail = await check_database(cfg)
        redis_ok = await get_cache(cfg).ping()
        payload: dict[str, Any] = {
            "status": "ok" if (db_ok and redis_ok) else "degraded",
            "service": cfg.app_name,
            "version": cfg.app_version,
            "environment": cfg.app_env,
            "dev_mode": cfg.dev_mode,
            "uptime_seconds": round(time.time() - _BOOT_TIME, 2),
            "checks": {
                "database": "ok" if db_ok else f"fail:{db_detail}",
                "redis": "ok" if redis_ok else "fail:unreachable",
            },
            "access_queue": queue_stats(),
            "startup_error": _STARTUP_ERROR,
        }
        return JSONResponse(status_code=200, content=payload)

    @application.get("/ready", tags=["system"], summary="Readiness probe")
    async def ready() -> JSONResponse:
        """Fail when a hard dependency is unavailable.

        Docker and load balancers should point their readiness gate here,
        not at ``/health``, so a container with a dead database stops
        receiving traffic instead of serving guaranteed failures.

        Returns:
            JSONResponse: 200 when ready, 503 otherwise.
        """
        db_ok, db_detail = await check_database(cfg)
        redis_ok = await get_cache(cfg).ping()
        ok = db_ok and (redis_ok or cfg.rate_limit_fail_open)
        return JSONResponse(
            status_code=200 if ok else 503,
            content={
                "ready": ok,
                "checks": {
                    "database": "ok" if db_ok else f"fail:{db_detail}",
                    "redis": "ok" if redis_ok else "fail:unreachable",
                },
            },
        )

    @application.get(
        f"{cfg.api_prefix}/site/robots.txt",
        include_in_schema=False,
        response_class=PlainTextResponse,
    )
    async def robots_txt() -> PlainTextResponse:
        """Serve robots.txt from app config so noindex is a runtime switch.

        nginx proxies ``/robots.txt`` here. Until ICP filing is complete,
        ``ROBOTS_NOINDEX=true`` keeps crawlers out entirely.

        Returns:
            PlainTextResponse: the robots directives.
        """
        if cfg.robots_noindex:
            body = "User-agent: *\nDisallow: /\n"
        else:
            body = (
                "User-agent: *\n"
                "Allow: /$\n"
                "Allow: /s/\n"
                "Disallow: /admin\n"
                "Disallow: /api/\n"
                "Disallow: /account\n"
            )
        return PlainTextResponse(body, media_type="text/plain; charset=utf-8")

    @application.get("/", include_in_schema=False)
    async def root(request: Request) -> JSONResponse:
        """Return a small banner so a bare browser hit is not a 404.

        Args:
            request: incoming request, used only to read the trace id.

        Returns:
            JSONResponse: service banner and useful links.
        """
        trace_id = getattr(request.state, "trace_id", "-")
        return JSONResponse(
            status_code=200,
            content={
                "service": cfg.app_name,
                "version": cfg.app_version,
                "environment": cfg.app_env,
                "message": "batch 2 core -- business routes arrive in batch 5",
                "health": "/health",
                "ready": "/ready",
                "docs": "/api/docs" if not cfg.is_production else None,
                "trace_id": trace_id,
            },
        )


app = create_app()
