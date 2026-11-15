"""AI gateway internals (A1-A13).

Split out of :mod:`app.services.ai_service` on purpose. That module is the
single-channel SiteConfig seam and stays untouched; this package is the
multi-channel gateway the master prompt describes, with its own capacity maths,
circuit breaker, sliding-window admission and SSE relay.
"""
