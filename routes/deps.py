"""FastAPI dependencies for route handlers."""

from __future__ import annotations

from fastapi import Request

from host.app_state import MimosaState, get_mimosa_state


def mimosa(request: Request) -> MimosaState:
    """Return MimosaState from the app, falling back to the process singleton."""
    app_state = getattr(request.app.state, "mimosa", None)
    if app_state is not None:
        return app_state
    return get_mimosa_state()
