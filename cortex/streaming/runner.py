from __future__ import annotations
import asyncio
import contextlib
import logging
import time
import uuid
import json
import os
from typing import Any, Callable
from pathlib import Path

from cortex.core.engine import CascadeExecutor
from cortex.core.registration import register_configured_tools, register_mcp_tools
from cortex.memory.runtime import build_memory_manager
from cortex.tools.registry import ToolRegistry
from cortex.state.trajectory import CortexTrajectoryStep, CortexTrajectory
from cortex.config.constants import BuiltinTool, SSEEvent
from cortex.state.session import get_session_manager, CascadeRunState
from cortex.config.settings import CascadeConfig
from cortex.streaming.deps import RunnerDeps

logger = logging.getLogger(__name__)

def _sse_event(data: dict) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def _format_sse_event(cascade_id: str, etype: str, edata) -> str | None:
    """Format a single SSE event by type. Returns None for events that don't produce SSE output."""
    if etype == "keepalive":
        return ": keepalive\n\n"
    if etype == "cascade_id":
        return _sse_event({"cascade_id": edata, "choices": [{"delta": {}}]})
    elif etype == "content":
        return _sse_event({"cascade_id": cascade_id, "choices": [{"delta": {"content": edata}}]})
    elif etype == "replace_content":
        return _sse_event({"cascade_id": cascade_id, "choices": [{"delta": {"replace_content": edata}}]})
    elif etype == "thinking":
        return _sse_event({"cascade_id": cascade_id, "choices": [{"delta": {"thought": edata}}]})
    elif etype == "tool_call":
        return _sse_event({"cascade_id": cascade_id, "choices": [{"delta": {"tool_call": edata}}]})
    elif etype == "final":
        text = str(edata or "")
        if not text:
            return None
        return _sse_event({"cascade_id": cascade_id, "choices": [{"delta": {"replace_content": text}}]})
    elif etype == "error":
        return _sse_event({"cascade_id": cascade_id, "choices": [{"delta": {"content": f"\n\n❌ Error: {edata}"}}]})
    elif etype == "token_usage":
        return _sse_event({"cascade_id": cascade_id, "token_usage": edata})
    return None


def _normalize_chat_mode(raw: Any) -> str:
    """Map client `mode` to engine mode; unknown values fall back to code."""
    if raw is None:
        return "code"
    s = str(raw).strip().lower()
    valid = {"ask", "plan", "verify", "code", "bughunter"}
    return s if s in valid else "code"


class StreamingAgentRunner:
    """Runs a CascadeExecutor natively in the event loop and streams SSE events."""

    def __init__(
        self,
        model: str,
        cascade_id: str = "",
        system_prompt_append: str = "",
        event_listener: Callable[[str, Any], None] | None = None,
        storage_scope: dict[str, str] | None = None,
        allowed_tools: list[str] | None = None,
        skills: list[str] | None = None,
        agent_id: str = "",
        history_messages: list[dict] | None = None,
        is_background: bool = False,
        mode: str = "code",
        public_base_url: str = "",
        workdir: str = "",
        deps: RunnerDeps | None = None,
    ):
        self.model = model
        self._deps = deps or RunnerDeps()
        self.mode = _normalize_chat_mode(mode)
        self.cascade_id = cascade_id
        self.system_prompt_append = system_prompt_append.strip()
        self.public_base_url = public_base_url.strip()
        self.workdir = workdir.strip()
        self.event_listener = event_listener
        self.storage_scope = dict(storage_scope or {})
        self.allowed_tools = list(allowed_tools or [])
        self.skills = list(skills or [])
        self.agent_id = agent_id
        self.history_messages = history_messages or []  # frontend chat history for session recovery
        self.is_background = is_background
        self._queue: asyncio.Queue = asyncio.Queue()
        self._done = False
        self._session = None
        self._task: asyncio.Task | None = None
        self._images: list[dict] | None = None  # multimodal images for current turn
        self._has_user_visible_output = False
        self._is_running = False

    def _emit(self, etype: str, edata) -> None:
        """Push event to async queue (thread-safe) and session buffer."""
        if etype in ("content", "replace_content", SSEEvent.ERROR, SSEEvent.FINAL):
            self._has_user_visible_output = True
        elif (
            etype == SSEEvent.TOOL_CALL
            and isinstance(edata, dict)
            and bool(edata.get("awaitingAnswer"))
        ):
            self._has_user_visible_output = True
        try:
            loop = asyncio.get_running_loop()
            loop.call_soon_threadsafe(self._queue.put_nowait, (etype, edata))
        except RuntimeError:
            self._queue.put_nowait((etype, edata))
        if self._session:
            self._session.push_event(etype, edata)
        if self.event_listener:
            try:
                self.event_listener(etype, edata)
            except (Exception, BaseException) as e:
                if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                    raise
                logger.warning("StreamingAgentRunner event listener failed: %s", e)

    @staticmethod
    def _normalize_existing_workdir(workdir: str | None) -> str:
        """Return a server-local absolute workdir, or empty if it is unusable."""
        raw = str(workdir or "").strip()
        if not raw:
            return ""
        expanded = os.path.expanduser(raw)
        if not os.path.isdir(expanded):
            logger.warning(
                "Ignoring unavailable workdir %r; falling back to default workspace.",
                raw,
            )
            return ""
        return os.path.abspath(expanded)

    @staticmethod
    def _workspace_paths_for(workdir: str = "") -> list[str]:
        _default_workspace = Path.home() / "code"
        _default_workspace.mkdir(parents=True, exist_ok=True)
        workspace_paths = [str(_default_workspace)]
        env_roots = os.environ.get(
            "CORTEX_ALLOWED_FS_ROOTS",
            "~/Desktop,~/Downloads,~/Documents,~/Pictures,~/tmp",
        )
        if env_roots:
            for r in env_roots.split(","):
                if r.strip():
                    abs_path = os.path.abspath(os.path.expanduser(r.strip()))
                    if abs_path not in workspace_paths:
                        workspace_paths.append(abs_path)
        if workdir:
            abs_workdir = os.path.abspath(os.path.expanduser(workdir))
            if abs_workdir not in workspace_paths:
                workspace_paths.append(abs_workdir)
        return workspace_paths

    async def run_and_stream(self, msg: str, images: list[dict] | None = None) -> AsyncGenerator[str, None]:
        """Start the async engine task and yield SSE events."""
        if self._is_running:
            raise RuntimeError("Agent is already running a turn.")

        try:
            from cortex.state.db import get_db
            deleted = get_db().delete_schedules_on_wakeup(self.cascade_id)
            if deleted > 0:
                logger.info("Cleared %d cancel_on_wakeup watchdog timers for session %s", deleted, self.cascade_id[:8])
        except Exception as e:
            logger.warning("Failed to clear cancel_on_wakeup schedules: %s", e)

        self._is_running = True
        self._images = images
        self._done = False
        self._has_user_visible_output = False
        self._task = asyncio.create_task(self._run(msg))

        try:
            while True:
                try:
                    etype, edata = await asyncio.wait_for(
                        self._queue.get(), timeout=0.3
                    )
                except asyncio.TimeoutError:
                    if self._done:
                        while not self._queue.empty():
                            etype, edata = self._queue.get_nowait()
                            formatted = _format_sse_event(self.cascade_id, etype, edata)
                            if formatted:
                                yield formatted
                            if etype == "done":
                                break
                        break
                    yield ": keepalive\n\n"
                    continue

                formatted = _format_sse_event(self.cascade_id, etype, edata)
                if formatted:
                    yield formatted
                if etype == "done":
                    break

            yield "data: [DONE]\n\n"
        except asyncio.CancelledError:
            # Client disconnected (e.g. mobile app went to background).
            # Do NOT cancel the executor — let the agent keep running.
            # Events continue flowing to session._event_buffer so the
            # client can reconnect via GET /v1/cascade/{id}/resume.
            task_status = "running" if (self._task and not self._task.done()) else "done/none"
            logger.warning(
                "SSE client disconnected for cascade %s — agent task %s, done=%s",
                self.cascade_id[:8], task_status, self._done,
            )
        finally:
            self._is_running = False
            if self._task:
                if self._done or self._task.done():
                    with contextlib.suppress(asyncio.CancelledError):
                        await self._task

    async def run_headless(self, msg: str, images: list[dict] | None = None) -> None:
        """Run the agent without SSE streaming semantics.

        Scheduled/background tasks should use this path so transport-level
        disconnect handling in ``run_and_stream`` does not interfere with
        completion/cancellation semantics.
        """
        try:
            from cortex.state.db import get_db
            deleted = get_db().delete_schedules_on_wakeup(self.cascade_id)
            if deleted > 0:
                logger.info("Cleared %d cancel_on_wakeup watchdog timers for session %s", deleted, self.cascade_id[:8])
        except Exception as e:
            logger.warning("Failed to clear cancel_on_wakeup schedules: %s", e)

        self._task = asyncio.create_task(self._run(msg))
        try:
            await self._task
        finally:
            while not self._queue.empty():
                with contextlib.suppress(asyncio.QueueEmpty):
                    self._queue.get_nowait()

    def _configure_executor_callbacks(self, executor: CascadeExecutor) -> None:
        """Bind runner callbacks to an executor instance."""
        executor._on_step_start = self._on_start
        executor._on_step_complete = self._on_done
        executor._on_llm_response = self._on_llm
        executor._on_llm_chunk = self._on_llm_chunk

    def _apply_request_prompt_context(self, config: CascadeConfig) -> None:
        """Apply global and request-scoped system prompt append sections."""
        prompt_parts: list[str] = []
        if self._deps.global_rules:
            prompt_parts.append(f"<user_rules>\n{self._deps.global_rules}\n</user_rules>")
        if self.system_prompt_append:
            prompt_parts.append(self.system_prompt_append)
        config.prompt.system_prompt_append = "\n\n".join(prompt_parts) if prompt_parts else None

    def _apply_profile_config(self, config, session) -> None:
        """Apply per-agent tool whitelist and skill paths to executor config.

        Called on EVERY turn (both new and reused executor paths) so that
        profile constraints are always in effect, regardless of executor reuse.

        Priority: runner params (explicit) > session-bound profile > no limits.
        Profile is cached on this runner instance to avoid repeated file I/O
        within the same turn.
        """
        effective_allowed_tools = self.allowed_tools
        effective_skills = self.skills
        prompt_cfg = getattr(config, "prompt", None)
        if prompt_cfg is not None:
            prompt_cfg.persona_prompt = None

        # When an agent profile is bound, ALWAYS use its tool/skill config
        # (the frontend sends global skills in every request, which previously
        # prevented this branch from ever executing)
        if session.agent_id:
            cached_agent_id = getattr(self, "_cached_profile_agent_id", None)
            if cached_agent_id != session.agent_id:
                try:
                    self._cached_profile = self._deps.get_agent_profile(session.agent_id)
                    self._cached_profile_agent_id = session.agent_id
                except (OSError, json.JSONDecodeError, KeyError) as e:
                    logger.warning(
                        "Session %s: failed to load profile '%s': %s — "
                        "falling back to unrestricted tool access",
                        session.cascade_id[:8], session.agent_id, e,
                    )
                    self._cached_profile = None
                    self._cached_profile_agent_id = session.agent_id
            bound_profile = self._cached_profile
            if bound_profile:
                profile_tools = bound_profile.get("allowed_tools") or []
                profile_skills = bound_profile.get("skills") or []
                profile_tool_set = bound_profile.get("tool_set")
                role_prompt = str(bound_profile.get("role_prompt") or "").strip()

                # Apply profile persona as a dedicated prompt layer so it works
                # in every mode without overwriting the kernel system prompt.
                if role_prompt and prompt_cfg is not None:
                    prompt_cfg.persona_prompt = role_prompt

                # Profile takes precedence; runner params are fallback
                if profile_tools:
                    effective_allowed_tools = profile_tools
                if profile_skills:
                    effective_skills = profile_skills
                if profile_tool_set:
                    from cortex.config.settings import AgentToolSet

                    try:
                        config.tool_set = AgentToolSet(profile_tool_set)
                    except ValueError:
                        logger.warning(
                            "Session %s: profile '%s' has unknown tool_set=%r",
                            session.cascade_id[:8],
                            bound_profile.get("name", session.agent_id),
                            profile_tool_set,
                        )
                logger.info(
                    "Session %s: profile '%s' → %d tools, %d skills, %s",
                    session.cascade_id[:8],
                    bound_profile.get("name", session.agent_id),
                    len(effective_allowed_tools),
                    len(effective_skills),
                    "w/ role_prompt" if role_prompt else "no role_prompt"
                )
            else:
                logger.warning(
                    "Session %s: bound profile '%s' not found — "
                    "falling back to unrestricted tool access",
                    session.cascade_id[:8],
                    session.agent_id,
                )
        # Fetch active MCP tools and auto-whitelist them
        # (Since profile tools are a strict whitelist, dynamically connected MCP 
        # servers' tools would otherwise be blocked because their names aren't 
        # in the static JSON profile).
        mcp_tool_names = []
        if self._deps.mcp_manager:
            mcp_tool_names = [t.name for t in self._deps.mcp_manager.get_all_tools()]

        # Reset first so stale values from previous turns don't linger
        config.allowed_tools = set(effective_allowed_tools) if effective_allowed_tools else set()
        if effective_allowed_tools and mcp_tool_names:
            config.allowed_tools.update(mcp_tool_names)
        
        config.skills_paths = list(effective_skills) if effective_skills else []
        # Diagnostic: log final allowed_tools state
        has_search = "search_web" in config.allowed_tools
        logger.info(
            "Session %s: _apply_profile_config → agent_id=%r, "
            "allowed_tools=%d items, search_web_allowed=%s",
            session.cascade_id[:8], session.agent_id,
            len(config.allowed_tools), has_search,
        )

    @staticmethod
    def _seed_trajectory_from_history(
        trajectory: CortexTrajectory, history: list[dict]
    ) -> None:
        """Seed a fresh trajectory with prior conversation turns from the frontend.

        When the server restarts and the in-memory session is lost, the frontend
        still has the chat history. This method reconstructs lightweight trajectory
        steps from those messages so the LLM sees conversation continuity.

        Only user/assistant TEXT messages are injected (no tool calls — those are
        lost and cannot be reconstructed). This is "good enough" for context: the
        model knows what was discussed even if it doesn't have detailed tool outputs.
        """
        from cortex.tools.base import StepType, StepSource, StepStatus
        from cortex.llm.message import ChatMessage

        seeded = 0
        for msg in history:
            role = msg.get("role")
            content = msg.get("content", "")
            if not content:
                continue

            if role == "user":
                step = trajectory.create_step(
                    step_type=StepType.USER_INPUT,
                    source=StepSource.USER_EXPLICIT,
                )
                step.output = content
                step.mark_done(content)
                seeded += 1
            elif role == "assistant":
                step = trajectory.create_step(
                    step_type=StepType.INFORM,
                    source=StepSource.MODEL,
                )
                step.assistant_message = ChatMessage.assistant(content)
                step.mark_done(content)
                seeded += 1

        if seeded:
            logger.info(
                "Session recovery: seeded trajectory %s with %d historical messages",
                trajectory.id, seeded,
            )

    def _build_executor(self, session) -> CascadeExecutor:
        """Create a fresh executor for a session."""
        deps = self._deps
        config = CascadeConfig()
        import os
        if os.environ.get("LLM_MAX_INVOCATIONS"):
            config.max_invocations = int(os.environ["LLM_MAX_INVOCATIONS"])
        model_cfg = deps.resolve_model_selection(self.model)
        config.api_key = model_cfg["api_key"] or deps.default_api_key
        config.api_base = model_cfg["api_base"] or deps.default_api_base
        config.model = model_cfg["raw_model"]
        config.mode = self.mode
        config.workspace_paths = self._workspace_paths_for(self.workdir)
        config.checkpoint_enabled = True
        config.checkpoint_dir = self.storage_scope.get(
            "checkpoint_dir",
            str(deps.cortex_dir / "checkpoints"),
        )
        config.temperature = 0.0
        config.utility_model = os.environ.get("UTILITY_MODEL", "")
        # 支持 UTILITY_PROVIDER 指向不同的 provider
        utility_provider = os.environ.get("UTILITY_PROVIDER", "").strip().lower()
        if utility_provider:
            u_cfg = deps.provider_cfg_map.get(utility_provider, {})
            config.utility_api_base = u_cfg.get("api_base", "")
            config.utility_api_key = u_cfg.get("api_key", "")
        config.session_id = session.cascade_id
        config.public_base_url = self.public_base_url
        if self.workdir:
            config.workdir = self.workdir
        self._apply_request_prompt_context(config)
        self._apply_profile_config(config, session)

        config.memory_file = self.storage_scope.get(
            "memory_dir",
            str(deps.cortex_dir / "memories"),
        )
        config.core_memory_file = self.storage_scope.get(
            "core_memory_file",
            str(deps.cortex_dir / "core_memory.json"),
        )
        mem_manager = build_memory_manager(config)

        reg = ToolRegistry()
        register_configured_tools(reg, config)
        register_mcp_tools(reg, deps.mcp_manager)
        executor = CascadeExecutor(
            config=config,
            tool_registry=reg,
            memory_manager=mem_manager,
            on_step_start=self._on_start,
            on_step_complete=self._on_done,
            on_llm_response=self._on_llm,
            on_llm_chunk=self._on_llm_chunk,
        )
        if hasattr(session, "trajectory") and session.trajectory is not None:
            executor._trajectory = session.trajectory
            logger.info(
                "Injected restored trajectory (%s steps) into new executor for session %s",
                len(session.trajectory),
                session.cascade_id[:8],
            )
        session.executor = executor
        session.config = config
        # Inject notification manager for NotifyUserTool
        executor._execution_context.metadata["notification_manager"] = deps.notification_manager
        executor._execution_context.metadata["cascade_session"] = session
        from cortex.streaming.background_hooks import install_background_complete_hook

        install_background_complete_hook(executor._execution_context)
        # Tools can push live SSE via the same path as LLM chunks.
        executor._execution_context.metadata["sse_emit"] = self._emit
        return executor

    async def _wait_for_executor_idle(
        self,
        executor: CascadeExecutor | Any | None,
        *,
        timeout_s: float = 4.0,
    ) -> bool:
        """Wait for a reused executor to fully leave its previous turn."""
        from cortex.config.settings import CascadeRunStatus

        if executor is None:
            return True

        waited = 0.0
        while (
            getattr(executor, "status", CascadeRunStatus.IDLE)
            != CascadeRunStatus.IDLE
            and waited < timeout_s
        ):
            await asyncio.sleep(0.1)
            waited += 0.1

        return getattr(executor, "status", CascadeRunStatus.IDLE) == CascadeRunStatus.IDLE

    async def _wait_for_turn_shutdown(
        self,
        session,
        executor: CascadeExecutor | Any | None,
        *,
        runner_task: asyncio.Task | Any | None = None,
        timeout_s: float = 4.0,
    ) -> bool:
        """Wait until the previous turn's executor is idle.

        Only checks ``executor.status == IDLE`` — this is set as the very
        first line of ``execute_async``'s finally block, so it triggers
        almost immediately once the engine loop exits.  We intentionally
        do NOT wait for ``runner_task.done()`` because the runner's
        finally block (checkpoint / memory save) can take seconds and
        would cause the "task still canceling" timeout.  The old runner
        is guarded in ``_run()`` to skip ``finish_session()`` when it
        has been superseded, so concurrent tail cleanup is safe.
        """
        from cortex.config.settings import CascadeRunStatus

        waited = 0.0
        while waited < timeout_s:
            executor_idle = (
                executor is None
                or getattr(executor, "status", CascadeRunStatus.IDLE)
                == CascadeRunStatus.IDLE
            )
            if executor_idle:
                return True
            await asyncio.sleep(0.1)
            waited += 0.1

        return (
            executor is None
            or getattr(executor, "status", CascadeRunStatus.IDLE)
            == CascadeRunStatus.IDLE
        )

    async def _cleanup_previous_turn(self, sm, session) -> None:
        """Ensure a reused session is genuinely idle before starting a new turn."""
        from cortex.config.settings import CascadeRunStatus

        executor = session.executor
        executor_status = (
            getattr(executor, "status", CascadeRunStatus.IDLE)
            if executor is not None
            else CascadeRunStatus.IDLE
        )
        session_state = session.state
        prior_turn_active = (
            session_state in (
                CascadeRunState.RUNNING,
                CascadeRunState.BUSY,
                CascadeRunState.CANCELING,
            )
            or executor_status != CascadeRunStatus.IDLE
        )
        if not prior_turn_active:
            return

        logger.warning(
            "Session %s has unfinished prior turn: session=%s executor=%s",
            session.cascade_id[:8],
            session_state.value,
            executor_status.value,
        )

        runner_task = getattr(session, "active_runner_task", None)
        if runner_task is not None and not runner_task.done():
            runner_task.cancel()

        if executor is not None and executor_status != CascadeRunStatus.IDLE:
            executor.cancel(superseded=True)

        if session.state == CascadeRunState.BUSY:
            session.transition_to(CascadeRunState.RUNNING)
        if session.state in (CascadeRunState.RUNNING, CascadeRunState.BUSY):
            session.transition_to(CascadeRunState.CANCELING)

        old_executor = session.executor
        if not await self._wait_for_turn_shutdown(
            session,
            old_executor,
            runner_task=runner_task,
        ):
            stuck_status = getattr(
                old_executor,
                "status",
                CascadeRunStatus.RUNNING,
            )
            logger.warning(
                "Session %s: prior turn still active after cancel wait (executor=%s, task_done=%s) — forcing takeover",
                session.cascade_id[:8],
                stuck_status.value,
                True if runner_task is None else runner_task.done(),
            )
            # Force the old executor to IDLE so we can proceed.
            # The old runner_task (already cancelled + superseded) will
            # finish its cleanup in the background safely.
            if old_executor is not None:
                old_executor._status = CascadeRunStatus.IDLE
                old_executor._canceled = True
                old_executor._cancel_superseded = True

        if session.state != CascadeRunState.IDLE:
            sm.finish_session(session.cascade_id)
        session.clear_cancel()
        # Mark the old runner as superseded so its finally block
        # skips finish_session() and doesn't kill the new turn.
        session.active_runner_task = None

    async def _prepare_session_and_executor(self):
        """Get a session, enforce single active turn, and return its executor."""
        deps = self._deps
        sm = deps.session_manager(checkpoint_dir=str(deps.cortex_dir / "checkpoints"))
        session = sm.get_or_create(
            cascade_id=self.cascade_id,
            mode=self.mode,
            model=self.model,
            agent_id=self.agent_id,
        )
        self.cascade_id = session.cascade_id
        self._session = session
        session.mode = self.mode
        if self.model:
            session.model = self.model
        if self.agent_id:
            session.agent_id = self.agent_id

        runtime_context = dict(getattr(session, "runtime_context", {}) or {})
        request_workdir = self._normalize_existing_workdir(self.workdir)
        persisted_workdir = self._normalize_existing_workdir(runtime_context.get("workdir"))
        self.workdir = request_workdir or persisted_workdir
        if self.system_prompt_append:
            runtime_context["system_prompt_append"] = self.system_prompt_append
        else:
            runtime_context.setdefault("system_prompt_append", "")
        if self.storage_scope:
            runtime_context["storage_scope"] = dict(self.storage_scope)
        else:
            runtime_context.setdefault("storage_scope", {})
        if self.allowed_tools:
            runtime_context["allowed_tools"] = list(self.allowed_tools)
        else:
            runtime_context.setdefault("allowed_tools", [])
        if self.skills:
            runtime_context["skills"] = list(self.skills)
        else:
            runtime_context.setdefault("skills", [])
        if self.public_base_url:
            runtime_context["public_base_url"] = self.public_base_url
        else:
            runtime_context.setdefault("public_base_url", "")
        runtime_context["workdir"] = self.workdir
        session.runtime_context = runtime_context
        sm.persist_session(session)

        from cortex.config.settings import CascadeRunStatus

        executor_status = (
            getattr(session.executor, "status", CascadeRunStatus.IDLE)
            if session.executor is not None
            else CascadeRunStatus.IDLE
        )
        prior_turn_active = (
            session.state in (
                CascadeRunState.RUNNING,
                CascadeRunState.BUSY,
                CascadeRunState.CANCELING,
            )
            or executor_status != CascadeRunStatus.IDLE
        )

        if prior_turn_active:
            if getattr(self, "is_background", False):
                logger.debug(
                    "Session %s active (%s/%s), skipping background task",
                    session.cascade_id[:8],
                    session.state.value,
                    executor_status.value,
                )
                raise ChildProcessError("CASCADE_BUSY_SKIP")
            await self._cleanup_previous_turn(sm, session)

        if not sm.start_session(session.cascade_id):
            raise RuntimeError(
                f"⚠️ 当前会话尚未就绪，请稍候再发 (session state: {session.state.value})"
            )
        session.start_new_turn_buffer()
        session.active_runner_task = asyncio.current_task()

        if session.executor is None:
            executor = self._build_executor(session)
            # ── Session recovery: seed trajectory with frontend history ──
            # When the server restarts, in-memory sessions are lost. The frontend
            # still has the full conversation and sends it via `messages`. We inject
            # these historical messages into the new trajectory so the model sees
            # the conversation context from previous turns.
            if self.history_messages:
                # Ensure trajectory exists (normally lazy-created in execute_async)
                if executor._trajectory is None:
                    from cortex.state.trajectory import CortexTrajectory, TrajectoryType
                    executor._trajectory = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
                
                # Check gate: only seed if the trajectory is effectively 'empty'
                if not getattr(executor._trajectory, "steps", None):
                    self._seed_trajectory_from_history(executor._trajectory, self.history_messages)
                else:
                    logger.debug("Skipped seeding frontend history_msgs because trajectory already has %d restored steps", len(executor._trajectory.steps))
        else:
            executor = session.executor
            deps = self._deps
            model_cfg = deps.resolve_model_selection(self.model)
            if (
                model_cfg["raw_model"] != executor.config.model
                or (model_cfg["api_key"] or deps.default_api_key) != executor.config.api_key
                or (model_cfg["api_base"] or deps.default_api_base) != executor.config.api_base
            ):
                executor.config.model = model_cfg["raw_model"]
                executor.config.api_key = model_cfg["api_key"] or deps.default_api_key
                executor.config.api_base = model_cfg["api_base"] or deps.default_api_base
                executor.llm_client = executor._create_llm_client()
            executor.config.workdir = self.workdir or None
            executor.config.workspace_paths = self._workspace_paths_for(self.workdir)

            self._apply_request_prompt_context(executor.config)
            self._apply_profile_config(executor.config, session)  # ← every turn
            self._configure_executor_callbacks(executor)

        # Ensure notification manager is always available (both new & reused paths)
        if "notification_manager" not in executor._execution_context.metadata:
            executor._execution_context.metadata["notification_manager"] = self._deps.notification_manager
        executor._execution_context.metadata["cascade_session"] = session
        from cortex.streaming.background_hooks import install_background_complete_hook

        install_background_complete_hook(executor._execution_context)
        executor._execution_context.metadata["sse_emit"] = self._emit

        if executor.config.mode != self.mode:
            executor.set_mode(self.mode)

        return sm, session, executor

    async def _run(self, msg: str) -> None:
        session = None
        sm = None
        current_task = asyncio.current_task()
        exec_task = None
        try:
            sm, session, executor = await self._prepare_session_and_executor()

            self._emit(SSEEvent.CASCADE_ID, self.cascade_id)

            # Wrap execute_async in a task so we can decouple "result ready"
            # (executor becomes IDLE) from "tail cleanup done" (task returns).
            exec_task = asyncio.create_task(
                executor.execute_async(msg, images=self._images)
            )

            def _drain_background_result(task: asyncio.Task) -> None:
                with contextlib.suppress(asyncio.CancelledError):
                    exc = task.exception()
                    if exc is not None:
                        logger.warning(
                            "Executor task failed after SSE response closed: %s",
                            exc,
                            exc_info=(type(exc), exc, exc.__traceback__),
                        )

            exec_task.add_done_callback(_drain_background_result)

            # Concurrently watch for executor going IDLE.
            from cortex.config.settings import CascadeRunStatus

            async def _watch_idle():
                while not exec_task.done():
                    if getattr(executor, "status", None) == CascadeRunStatus.IDLE:
                        return
                    await asyncio.sleep(0.05)

            watcher = asyncio.create_task(_watch_idle())

            # Wait for the FIRST of: exec_task done, or executor IDLE
            await asyncio.wait(
                {exec_task, watcher},
                return_when=asyncio.FIRST_COMPLETED,
            )

            # Retrieve result if available
            result = None
            if exec_task.done():
                result = exec_task.result()
            elif not self._has_user_visible_output:
                result = await exec_task

            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watcher

            session.turn_count += 1
            if result is not None:
                self._emit(SSEEvent.FINAL, result)

        except ChildProcessError as e:
            if str(e) == "CASCADE_BUSY_SKIP":
                self._done = True
                return
            logger.error(f"Agent worker error: {e}", exc_info=True)
            self._emit(SSEEvent.ERROR, str(e))
        except (Exception, BaseException) as e:
            if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                raise
            logger.error(f"Agent worker error: {e}", exc_info=True)
            self._emit(SSEEvent.ERROR, str(e))
        finally:
            if session and sm:
                if getattr(session, "active_runner_task", None) is current_task:
                    sm.finish_session(session.cascade_id)
            self._emit(SSEEvent.DONE, "")
            if session and getattr(session, "active_runner_task", None) is current_task:
                session.active_runner_task = None
            self._done = True

    def _on_llm_chunk(self, chunk_type: str, chunk_data: Any) -> None:
        self._emit(chunk_type, chunk_data)

    def _on_start(self, step: CortexTrajectoryStep) -> None:
        if step.tool_call:
            name = step.tool_call.function.name
            args = step.tool_call.function.parsed_arguments()
            self._emit(SSEEvent.TOOL_CALL, {
                "stepIndex": step.step_number,
                "toolType": name,
                "status": 1,
                "title": name,
                "arguments": json.dumps(args, ensure_ascii=False)[:500],
            })

    def _on_done(self, step: CortexTrajectoryStep) -> None:
        if step.tool_call:
            name = step.tool_call.function.name
            ok = step.status.value == "done"
            out = (step.output or "")[:8000]
            meta = step.metadata or {}
            self._emit(SSEEvent.TOOL_CALL, {
                "stepIndex": step.step_number,
                "toolType": name,
                "status": 3 if ok else 5,
                "title": name,
                "content": out,
                "durationMs": round(step.duration_ms, 2),
                "commandId": meta.get("command_id"),
                "awaitingAnswer": bool(meta.get("awaiting_answer")),
                "question": meta.get("question"),
                "options": meta.get("options"),
            })
            # When finish/inform tool delivers content, build a rich
            # markdown response that includes recent command outputs.
            if name in (BuiltinTool.FINISH, BuiltinTool.INFORM) and ok and out:
                rich = self._build_rich_response(out)
                self._emit("replace_content", rich)
            elif name == BuiltinTool.ASK_USER_QUESTION and ok and out:
                # Only emit replace_content when there are no interactive options
                # (when options exist, the interactive card handles the display)
                if not meta.get("options"):
                    self._emit("replace_content", out)

    def _build_rich_response(self, finish_message: str) -> str:
        """Build a markdown response combining recent command outputs with the finish message."""
        # If the finish message is already a rich formatted answer (has markdown
        # headers, tables, lists, etc.), don't prepend raw tool outputs — the
        # model has already structured the data nicely.
        rich_markers = ("#", "|", "- ", "1.", "```")
        if any(marker in finish_message for marker in rich_markers):
            return finish_message

        parts: list[str] = []
        if self._session and self._session.executor and self._session.executor.trajectory:
            traj = self._session.executor.trajectory
            # Walk backwards to find outputs from the current turn only
            # (stop at the last user_input step)
            for s in reversed(traj.steps):
                if s.step_type.value == "user_input":
                    break
                # Only include run_command outputs with real data;
                # skip read_url_content (raw HTML is never useful to display)
                if (
                    s.output
                    and s.status.value == "done"
                    and s.step_type.value in ("run_command", "grep_search", "list_directory")
                ):
                    trimmed = s.output.strip()[:3000]
                    # Skip pure status messages with no real data
                    if trimmed.startswith("Command completed with exit code"):
                        lines = trimmed.split("\n", 2)
                        if len(lines) <= 1 or not lines[-1].strip() or lines[-1].strip() == "(no output)":
                            continue
                        trimmed = "\n".join(lines[1:]).strip()
                        if trimmed.startswith("Output:"):
                            trimmed = trimmed[len("Output:"):].strip()
                        if not trimmed or trimmed == "(no output)":
                            continue
                    parts.insert(0, f"```\n{trimmed}\n```")

        parts.append(finish_message)
        return "\n\n".join(parts)

    def _on_llm(self, result) -> None:
        """Emit real-time token usage to frontend (Claude Code StatusLine-inspired)."""
        if result and hasattr(result, 'usage') and result.usage:
            executor = getattr(self._session, 'executor', None) if self._session else None
            total_prompt = getattr(executor, '_total_prompt_tokens', 0) if executor else 0
            total_completion = getattr(executor, '_total_completion_tokens', 0) if executor else 0
            self._emit(SSEEvent.TOKEN_USAGE, {
                "prompt_tokens": result.usage.prompt_tokens,
                "completion_tokens": result.usage.completion_tokens,
                "total_prompt": total_prompt,
                "total_completion": total_completion,
                "model": getattr(result, 'model', '') or '',
                "cache_read": getattr(result.usage, 'cache_read_tokens', 0) or 0,
                "cache_write": getattr(result.usage, 'cache_creation_tokens', 0) or 0,
            })
