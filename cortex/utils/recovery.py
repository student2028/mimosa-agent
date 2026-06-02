import asyncio
import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

RECOVERY_RESUME_PROMPT = (
    "System recovery: the previous turn was interrupted by a server restart. "
    "Continue from the latest valid state, ignore any partial trailing tool-call "
    "or half-finished response, and do not restart the task from scratch."
)

class BackgroundAgentRunnerMixin:
    """
    Mixin for BackgroundAgentRunner to override the _emit method.
    The primary goal is to use StreamingAgentRunner exactly as-is but intercept 
    network-bound SSE emits and pipe them directly into the session's internal event buffer.
    """
    def _emit(self, chunk_type: str, chunk_data: Any) -> None:
        if hasattr(self, "_session") and self._session is not None:
            self._session.push_event(chunk_type, chunk_data)


class AutoRecoveryManager:
    """
    Handles automatic resumption of abruptly interrupted Cascade sessions (e.g. server crash).
    """
    
    @classmethod
    async def start_auto_recovery(
        cls, 
        session_manager, 
        base_runner_cls, 
        notification_manager=None,
        hours_limit: float = 2.0
    ):
        """
        Scan and recover interrupted sessions.
        
        Args:
            session_manager: The Cache/DB SessionManager instance.
            base_runner_cls: The StreamingAgentRunner class (passed to avoid circular imports).
            notification_manager: Optional NotificationManager to alert users.
            hours_limit: Only recover sessions active within this time window.
        """
        try:
            from cortex.state.trajectory import TerminationReason
            from host.app_state import get_mimosa_state

            host = get_mimosa_state()
            _resolve_model_selection = host.resolve_model_selection
            DEFAULT_API_KEY = host.default_api_key
            DEFAULT_API_BASE = host.default_api_base
            _notification_manager = host.notification_manager
            
            # Create a dynamic subclass so we inherit all robust parsing/Markdown logic
            class BackgroundAgentRunner(BackgroundAgentRunnerMixin, base_runner_cls):
                pass
                
            sessions = session_manager.list_sessions()
            now = time.time()
            cutoff = now - (hours_limit * 3600)
            
            recent_sessions = [s for s in sessions if s.get("last_active", 0) > cutoff]
            resumed_count = 0
            
            for s_meta in recent_sessions:
                cascade_id = s_meta["cascade_id"]
                # get_or_create transparently lazily restores from checkpoint
                session = session_manager.get_or_create(
                    cascade_id=cascade_id,
                    mode=s_meta.get("mode", "code"),
                    model=s_meta.get("model", ""),
                    agent_id=s_meta.get("agent_id", "")
                )
                if not session:
                    continue

                runtime_context = getattr(session, "runtime_context", {}) or {}
                    
                trajectory = getattr(session.executor, "trajectory", None) if getattr(session, "executor", None) else getattr(session, "trajectory", None)
                
                # Identify interrupted tasks: not terminated gracefully, but had started steps
                if trajectory and trajectory.termination_reason == TerminationReason.UNSPECIFIED and len(trajectory.steps) > 0:
                    trimmed = trajectory.trim_incomplete_tail_for_recovery()
                    if trimmed:
                        logger.warning(
                            "Auto-recovery trimmed %d dangling recovery step(s) from session %s",
                            trimmed,
                            cascade_id[:8],
                        )
                    
                    # Create the background runner
                    runner = BackgroundAgentRunner(
                        history_messages=[],
                        cascade_id=cascade_id,
                        model=session.model or s_meta.get("model", ""),
                        system_prompt_append=str(runtime_context.get("system_prompt_append") or ""),
                        storage_scope=dict(runtime_context.get("storage_scope") or {}),
                        allowed_tools=list(runtime_context.get("allowed_tools") or []),
                        skills=list(runtime_context.get("skills") or []),
                        mode=session.mode or s_meta.get("mode", "code"),
                        agent_id=session.agent_id or s_meta.get("agent_id", ""),
                        public_base_url=str(runtime_context.get("public_base_url") or ""),
                        workdir=str(runtime_context.get("workdir") or ""),
                        is_background=True
                    )
                    runner._session = session
                    
                    # Manually construct executor since we bypass the FastAPI request dependency
                    if session.executor is None:
                        executor = runner._build_executor(session)
                    else:
                        executor = session.executor
                        
                    # Reapply settings
                    model_cfg = _resolve_model_selection(session.model or s_meta.get("model", ""))
                    executor.config.model = model_cfg["raw_model"]
                    executor.config.api_key = model_cfg["api_key"] or DEFAULT_API_KEY
                    executor.config.api_base = model_cfg["api_base"] or DEFAULT_API_BASE
                    executor.llm_client = executor._create_llm_client()
                    
                    runner._apply_request_prompt_context(executor.config)
                    runner._apply_profile_config(executor.config, session)
                    runner._configure_executor_callbacks(executor)
                    
                    if "notification_manager" not in executor._execution_context.metadata:
                        executor._execution_context.metadata["notification_manager"] = _notification_manager
                    executor._execution_context.metadata["cascade_session"] = session
                    from cortex.streaming.background_hooks import install_background_complete_hook

                    install_background_complete_hook(executor._execution_context)
                    executor._execution_context.metadata["sse_emit"] = session.push_event

                    session_manager.start_session(cascade_id)
                    session.start_new_turn_buffer()
                    
                    # Offload to a runner wrapper that handles cleanup
                    async def _run_worker(bg_runner, exec, cid, sess):
                        try:
                            # Resume with a non-empty recovery prompt so model APIs
                            # always see a valid terminal user message.
                            result = await exec.execute_async(RECOVERY_RESUME_PROMPT)
                            sess.turn_count += 1
                            if result is not None:
                                bg_runner._emit("final", result)
                        except ChildProcessError as e:
                            if str(e) == "CASCADE_BUSY_SKIP":
                                return
                            logger.error(f"Auto-resume worker rejected session: {e}")
                        except Exception as e:
                            logger.error(f"Auto-resume worker error: {e}", exc_info=True)
                            bg_runner._emit("error", str(e))
                        finally:
                            session_manager.finish_session(cid)
                            bg_runner._emit("done", "")
                            sess.active_runner_task = None

                    session.active_runner_task = asyncio.create_task(_run_worker(runner, executor, cascade_id, session))
                    resumed_count += 1
                    
            if resumed_count > 0:
                msg = f"🛡️ 系统刚从意外宕机中恢复。我们已自动为您寻回并继续执行了 {resumed_count} 个断线的后台思考任务！"
                logger.warning(msg)
                if notification_manager:
                    # Send a global system notification (desktop/webhook/wechat)
                    try:
                        notification_manager.notify(
                            title="灾备接管启动",
                            body=msg,
                            priority="high"
                        )
                    except Exception as e:
                        logger.error(f"Failed to dispatch recovery notification: {e}")
                    
        except Exception as e:
            logger.error(f"Background recovery failed to initialize: {e}")
            import traceback
            traceback.print_exc()
