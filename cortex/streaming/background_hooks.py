"""Host integration hooks for background command completion."""

from __future__ import annotations

from cortex.tools.base import ExecutionContext


def install_background_complete_hook(context: ExecutionContext) -> None:
    """Register cascade wake-up when a background shell command finishes (idempotent)."""
    if context.metadata.get("background_complete_hook") is not None:
        return

    async def background_complete_hook(
        *,
        cmd_id: str,
        exit_code: int | None,
        cascade_id: str,
        agent_id: str,
    ) -> None:
        from cortex.core.scheduler import trigger_headless_agent_run
        from host.app_state import get_mimosa_state

        prompt = (
            f"[Background Task {cmd_id} Completed]\n"
            f"Exit Code: {exit_code}\n"
            f"Use command_status to view the full output."
        )
        await trigger_headless_agent_run(
            cascade_id=cascade_id,
            agent_id=agent_id,
            prompt=prompt,
            system_prompt_append="You are awakened by a background task completion.",
            resolve_state=get_mimosa_state,
        )

    context.metadata["background_complete_hook"] = background_complete_hook
