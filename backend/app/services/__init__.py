"""Service layer: transport-agnostic business logic.

Services own the *decisions* (can this code be redeemed? is this session
still live?) and the database work behind them. Routers stay thin: they
validate input with Pydantic, call a service, and wrap the result in the
``ok`` envelope. Keeping the two apart is what lets
``scripts/_validate_batch*.py`` exercise auth rules without a web server.
"""

from __future__ import annotations

__all__: list[str] = []
