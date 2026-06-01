"""Explicit dependencies for StreamingAgentRunner (decoupled from server.py)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


@dataclass
class RunnerDeps:
    """Runtime services the streaming runner needs from the host application."""

    global_rules: str = ""
    default_api_key: str = ""
    default_api_base: str = ""
    cortex_dir: Path = field(default_factory=lambda: Path(".cortex"))
    mcp_manager: Any = None
    notification_manager: Any = None
    provider_cfg_map: dict[str, Any] = field(default_factory=dict)
    resolve_model_selection: Callable[[str | None], dict[str, Any]] = field(
        default=lambda model: {
            "api_key": "",
            "api_base": "",
            "raw_model": model or "",
        }
    )
    get_agent_profile: Callable[[str], dict[str, Any] | None] = field(
        default=lambda _agent_id: None,
    )
    get_session_manager: Callable[..., Any] | None = None

    def session_manager(self, **kwargs: Any) -> Any:
        if self.get_session_manager is not None:
            return self.get_session_manager(**kwargs)
        from cortex.state.session import get_session_manager

        return get_session_manager(**kwargs)
