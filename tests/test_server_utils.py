"""
Tests for server.py utility functions — normalization, coercion, SSE formatting.

Imports tested functions directly from server module. Tests are designed
to be independent of the running server state.
"""

import asyncio
import contextlib
import importlib
import json
import sys
import time
import pytest
from types import SimpleNamespace


class TestCoerceMessageText:
    """Tests for _coerce_message_text — flattens multimodal content to text."""

    def test_string_passthrough(self):
        from server import _coerce_message_text
        assert _coerce_message_text("hello world") == "hello world"

    def test_list_text_parts(self):
        from server import _coerce_message_text
        parts = [
            {"type": "text", "text": "Hello"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}},
            {"type": "text", "text": "World"},
        ]
        result = _coerce_message_text(parts)
        assert "Hello" in result
        assert "World" in result
        assert "Image provided via UI: data:image/png;base64,..." in result

    def test_empty_list(self):
        from server import _coerce_message_text
        assert _coerce_message_text([]) == ""

    def test_none_returns_empty(self):
        from server import _coerce_message_text
        assert _coerce_message_text(None) == ""

    def test_number_returns_empty(self):
        from server import _coerce_message_text
        assert _coerce_message_text(42) == ""

    def test_single_text_part(self):
        from server import _coerce_message_text
        assert _coerce_message_text([{"type": "text", "text": "Only text"}]) == "Only text"


class TestPublicBaseUrl:
    """Tests for request origin normalization used in prompt hints."""

    def test_normalize_public_base_url_accepts_http_origin(self):
        from server import _normalize_public_base_url
        assert _normalize_public_base_url("http://example.test:9000") == "http://example.test:9000"

    def test_normalize_public_base_url_rejects_paths_and_queries(self):
        from server import _normalize_public_base_url
        assert _normalize_public_base_url("http://example.test/path") == ""
        assert _normalize_public_base_url("http://example.test?x=1") == ""

    def test_normalize_public_base_url_rejects_unsafe_chars(self):
        from server import _normalize_public_base_url
        assert _normalize_public_base_url("http://example.test\nbad") == ""
        assert _normalize_public_base_url("http://example.test/<tag>") == ""

    def test_infer_public_base_url_ignores_forwarded_headers_by_default(self, monkeypatch):
        from fastapi import FastAPI, Request
        from fastapi.testclient import TestClient
        from server import _infer_public_base_url

        monkeypatch.delenv("CORTEX_TRUST_X_FORWARDED_ORIGIN", raising=False)

        app = FastAPI()

        @app.get("/probe")
        async def probe(request: Request):
            return {"origin": _infer_public_base_url(request)}

        client = TestClient(app, base_url="http://127.0.0.1:8123")
        res = client.get(
            "/probe",
            headers={
                "x-forwarded-host": "evil.example:9999",
                "x-forwarded-proto": "https",
            },
        )
        assert res.status_code == 200
        assert res.json()["origin"] == "http://127.0.0.1:8123"

    def test_infer_public_base_url_trusts_forwarded_headers_when_opted_in(self, monkeypatch):
        from fastapi import FastAPI, Request
        from fastapi.testclient import TestClient
        from server import _infer_public_base_url

        monkeypatch.setenv("CORTEX_TRUST_X_FORWARDED_ORIGIN", "1")

        app = FastAPI()

        @app.get("/probe")
        async def probe(request: Request):
            return {"origin": _infer_public_base_url(request)}

        client = TestClient(app, base_url="http://127.0.0.1:8123")
        res = client.get(
            "/probe",
            headers={
                "x-forwarded-host": "proxy.example:9443",
                "x-forwarded-proto": "https",
            },
        )
        assert res.status_code == 200
        assert res.json()["origin"] == "https://proxy.example:9443"


class TestNormalizeAgentProfile:
    """Tests for _normalize_agent_profile."""

    def test_valid_profile(self):
        from server import _normalize_agent_profile
        result = _normalize_agent_profile({
            "name": "Einstein",
            "model": "gpt-4o",
            "role_prompt": "You are a physicist.",
        })
        assert result is not None
        assert result["name"] == "Einstein"
        assert result["model"] == "gpt-4o"
        assert "agent_id" in result  # auto-generated

    def test_missing_name_returns_none(self):
        from server import _normalize_agent_profile
        assert _normalize_agent_profile({"model": "gpt-4o"}) is None

    def test_non_dict_returns_none(self):
        from server import _normalize_agent_profile
        assert _normalize_agent_profile("not a dict") is None
        assert _normalize_agent_profile(None) is None
        assert _normalize_agent_profile(42) is None

    def test_tags_normalized(self):
        from server import _normalize_agent_profile
        result = _normalize_agent_profile({
            "name": "Test",
            "tags": ["math", "", "science"],
        })
        assert result is not None
        assert "math" in result["tags"]
        assert "" not in result["tags"]  # empty stripped

    def test_uses_provided_agent_id(self):
        from server import _normalize_agent_profile
        result = _normalize_agent_profile({
            "agent_id": "my-custom-id",
            "name": "Test Agent",
        })
        assert result["agent_id"] == "my-custom-id"

    def test_empty_name_returns_none(self):
        from server import _normalize_agent_profile
        assert _normalize_agent_profile({"name": "", "model": "gpt-4o"}) is None
        assert _normalize_agent_profile({"name": "   ", "model": "gpt-4o"}) is None

    def test_allowed_tools(self):
        from server import _normalize_agent_profile
        result = _normalize_agent_profile({
            "name": "Coder",
            "allowed_tools": ["run_command", "view_file", ""],
        })
        assert "run_command" in result["allowed_tools"]
        assert "" not in result["allowed_tools"]

    def test_skills_list(self):
        from server import _normalize_agent_profile
        result = _normalize_agent_profile({
            "name": "Pro",
            "skills": ["coding", "analysis"],
        })
        assert result["skills"] == ["coding", "analysis"]


class TestDebugRouteExposure:
    """Debug routes should be opt-in for public deployments."""

    def _load_server(self):
        sys.modules.pop("server", None)
        return importlib.import_module("server")

    def test_debug_routes_disabled_by_default(self, monkeypatch):
        monkeypatch.delenv("MIMOSA_ENABLE_DEBUG_ROUTES", raising=False)
        server = self._load_server()
        assert not any(getattr(route, "path", "").startswith("/debug/") for route in server.app.routes)
        assert not any(tag.get("name") == "debug" for tag in (server.app.openapi_tags or []))

    def test_debug_routes_enabled_with_env(self, monkeypatch):
        monkeypatch.setenv("MIMOSA_ENABLE_DEBUG_ROUTES", "1")
        server = self._load_server()
        assert any(getattr(route, "path", "").startswith("/debug/") for route in server.app.routes)


class TestProfilePromptInjection:
    """Tests for agent profile prompt layering."""

    def test_profile_role_prompt_uses_persona_layer(self, monkeypatch):
        from cortex.config import CascadeConfig
        from server import StreamingAgentRunner

        runner = StreamingAgentRunner(model="demo-model")
        session = SimpleNamespace(agent_id="agent-1", cascade_id="cascade-1")
        config = CascadeConfig()
        config.prompt.system_prompt_append = "REQUEST_APPEND"

        monkeypatch.setattr(
            "server._get_agent_profile",
            lambda _agent_id: {
                "name": "Newton",
                "role_prompt": "PROFILE_PROMPT",
                "allowed_tools": [],
                "skills": [],
            },
        )

        runner._apply_profile_config(config, session)

        assert config.prompt.persona_prompt == "PROFILE_PROMPT"
        assert config.prompt.system_prompt_append == "REQUEST_APPEND"

    def test_profile_cache_refreshes_when_agent_id_changes(self, monkeypatch):
        from cortex.config import CascadeConfig
        from server import StreamingAgentRunner

        runner = StreamingAgentRunner(model="demo-model")
        first_session = SimpleNamespace(agent_id="agent-a", cascade_id="cascade-a")
        second_session = SimpleNamespace(agent_id="agent-b", cascade_id="cascade-b")

        monkeypatch.setattr(
            "server._get_agent_profile",
            lambda agent_id: {
                "name": agent_id,
                "role_prompt": f"PROFILE_{agent_id}",
                "allowed_tools": [],
                "skills": [],
            },
        )

        first_cfg = CascadeConfig()
        runner._apply_profile_config(first_cfg, first_session)
        assert first_cfg.prompt.persona_prompt == "PROFILE_agent-a"

        second_cfg = CascadeConfig()
        runner._apply_profile_config(second_cfg, second_session)
        assert second_cfg.prompt.persona_prompt == "PROFILE_agent-b"


class TestRunnerModelResolution:
    def test_prefers_request_model_over_valid_profile_model(self, monkeypatch):
        from server import _resolve_runner_model

        monkeypatch.setattr(
            "server.MODEL_OPTIONS",
            [
                {"id": "default_model", "raw_model": "default-raw"},
                {"id": "profile_model", "raw_model": "profile-raw"},
            ],
        )
        monkeypatch.setattr(
            "server._get_agent_profile",
            lambda agent_id: {"agent_id": agent_id, "model": "profile_model"},
        )

        model, profile = _resolve_runner_model("request_model", agent_id="agent-1")
        assert model == "request_model"
        assert profile is not None
        assert profile["agent_id"] == "agent-1"

    def test_uses_valid_profile_model_when_request_model_missing(self, monkeypatch):
        from server import _resolve_runner_model

        monkeypatch.setattr(
            "server.MODEL_OPTIONS",
            [
                {"id": "default_model", "raw_model": "default-raw"},
                {"id": "profile_model", "raw_model": "profile-raw"},
            ],
        )
        monkeypatch.setattr(
            "server._get_agent_profile",
            lambda agent_id: {"agent_id": agent_id, "model": "profile_model"},
        )

        model, profile = _resolve_runner_model("", agent_id="agent-1")
        assert model == "profile_model"
        assert profile is not None
        assert profile["agent_id"] == "agent-1"

    def test_falls_back_to_request_model_when_profile_model_unknown(self, monkeypatch):
        from server import _resolve_runner_model

        monkeypatch.setattr(
            "server.MODEL_OPTIONS",
            [
                {"id": "default_model", "raw_model": "default-raw"},
                {"id": "request_model", "raw_model": "request-raw"},
            ],
        )
        monkeypatch.setattr(
            "server._get_agent_profile",
            lambda agent_id: {"agent_id": agent_id, "model": "stale_profile_model"},
        )

        model, profile = _resolve_runner_model("request_model", agent_id="agent-1")
        assert model == "request_model"
        assert profile is not None

    def test_uses_default_model_when_profile_and_request_missing(self, monkeypatch):
        from server import _resolve_runner_model

        monkeypatch.setattr(
            "server.MODEL_OPTIONS",
            [
                {"id": "default_model", "raw_model": "default-raw"},
            ],
        )
        monkeypatch.setattr("server._get_agent_profile", lambda agent_id: None)

        model, profile = _resolve_runner_model("", agent_id="agent-1")
        assert model == "default_model"
        assert profile is None


class _FakeExecutor:
    def __init__(self, status):
        self._status = status
        self.cancel_calls = []
        self.llm_client = object()
        self.config = SimpleNamespace(
            model="demo-raw",
            api_key="",
            api_base="",
            mode="code",
            prompt=SimpleNamespace(
                system_prompt_append=None,
                persona_prompt=None,
            ),
        )
        self._execution_context = SimpleNamespace(metadata={})

    @property
    def status(self):
        return self._status

    def cancel(self, *, superseded=False):
        self.cancel_calls.append(superseded)

    def _create_llm_client(self):
        return object()

    def set_mode(self, mode):
        self.config.mode = mode


class _FakeTask:
    def __init__(self, *, on_cancel=None, done=False):
        self.cancel_calls = 0
        self._done = done
        self._on_cancel = on_cancel

    def cancel(self):
        self.cancel_calls += 1
        if self._on_cancel:
            self._on_cancel()

    def done(self):
        return self._done


class TestPrepareSessionAndExecutor:
    def test_recovers_stale_canceling_session(self, monkeypatch):
        from cortex.config import CascadeRunStatus
        from cortex.session import CascadeRunState, SessionManager
        from server import StreamingAgentRunner

        manager = SessionManager()
        session = manager.create_session(cascade_id="canceling-1")
        session.state = CascadeRunState.CANCELING
        session.executor = _FakeExecutor(CascadeRunStatus.IDLE)

        monkeypatch.setattr(
            "server.get_session_manager",
            lambda checkpoint_dir="": manager,
        )
        monkeypatch.setattr(
            "server._resolve_model_selection",
            lambda model_id: {
                "raw_model": "demo-raw",
                "api_key": "",
                "api_base": "",
            },
        )

        runner = StreamingAgentRunner(
            model="demo-raw",
            cascade_id="canceling-1",
        )

        sm, prepared_session, prepared_executor = asyncio.run(
            runner._prepare_session_and_executor()
        )

        assert sm is manager
        assert prepared_session is session
        assert prepared_executor is session.executor
        assert prepared_session.state == CascadeRunState.RUNNING

    def test_cancels_runner_task_and_recovers_session(self, monkeypatch):
        from cortex.config import CascadeRunStatus
        from cortex.session import CascadeRunState, SessionManager
        from server import StreamingAgentRunner

        manager = SessionManager()
        session = manager.create_session(cascade_id="canceling-task-1")
        session.state = CascadeRunState.CANCELING
        session.executor = _FakeExecutor(CascadeRunStatus.RUNNING)

        def _finish_prior_turn():
            session.executor._status = CascadeRunStatus.IDLE
            prior_task._done = True

        prior_task = _FakeTask(on_cancel=_finish_prior_turn)
        session.active_runner_task = prior_task

        monkeypatch.setattr(
            "server.get_session_manager",
            lambda checkpoint_dir="": manager,
        )
        monkeypatch.setattr(
            "server._resolve_model_selection",
            lambda model_id: {
                "raw_model": "demo-raw",
                "api_key": "",
                "api_base": "",
            },
        )

        runner = StreamingAgentRunner(
            model="demo-raw",
            cascade_id="canceling-task-1",
        )

        sm, prepared_session, prepared_executor = asyncio.run(
            runner._prepare_session_and_executor()
        )

        assert sm is manager
        assert prepared_session is session
        assert prepared_executor is session.executor
        assert prepared_session.state == CascadeRunState.RUNNING
        assert session.executor.cancel_calls == [True]
        assert prior_task.cancel_calls == 1
        assert session.active_runner_task is not prior_task

    def test_force_takeover_when_cancel_wait_times_out(self, monkeypatch):
        """When the prior executor stays stuck after cancel wait, the server
        should force-take-over instead of raising RuntimeError, so the user
        can immediately send a new message."""
        from cortex.config import CascadeRunStatus
        from cortex.session import CascadeRunState, SessionManager
        from server import StreamingAgentRunner

        manager = SessionManager()
        session = manager.create_session(cascade_id="canceling-2")
        session.state = CascadeRunState.CANCELING
        session.executor = _FakeExecutor(CascadeRunStatus.RUNNING)
        prior_task = _FakeTask()
        session.active_runner_task = prior_task

        monkeypatch.setattr(
            "server.get_session_manager",
            lambda checkpoint_dir="": manager,
        )
        monkeypatch.setattr(
            "server._resolve_model_selection",
            lambda model_id: {
                "raw_model": "demo-raw",
                "api_key": "",
                "api_base": "",
            },
        )

        runner = StreamingAgentRunner(
            model="demo-raw",
            cascade_id="canceling-2",
        )

        async def _never_idle(_executor, *, timeout_s=4.0):
            await asyncio.sleep(0)
            return False

        monkeypatch.setattr(runner, "_wait_for_executor_idle", _never_idle)

        # Should NOT raise — it should force-takeover
        sm, prepared_session, prepared_executor = asyncio.run(
            runner._prepare_session_and_executor()
        )

        assert sm is manager
        assert prepared_session is session
        # The old executor should have been forced to IDLE
        assert session.executor._status == CascadeRunStatus.IDLE
        assert session.executor.cancel_calls == [True]
        assert prior_task.cancel_calls == 1

    def test_frontend_history_skipped_when_checkpoint_exists(self, monkeypatch):
        """Regression test: prevents double-injection if checkpoint restored trajectory steps."""
        from cortex.config import CascadeRunStatus
        from cortex.session import CascadeRunState, SessionManager
        from cortex.trajectory import CortexTrajectory, TrajectoryType
        from server import StreamingAgentRunner

        manager = SessionManager()
        session = manager.create_session(cascade_id="test-seed-skip")
        session.state = CascadeRunState.IDLE
        session.executor = None  # Ensure we hit the _build_executor path

        # Simulate checkpoint loading
        session.trajectory = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
        session.trajectory.steps.append(SimpleNamespace(role="user", raw_content="old"))

        monkeypatch.setattr(
            "server.get_session_manager",
            lambda checkpoint_dir="": manager,
        )

        runner_seeded = False
        def fake_seed(traj, msgs):
            nonlocal runner_seeded
            runner_seeded = True

        runner = StreamingAgentRunner(
            model="demo-raw",
            cascade_id="test-seed-skip",
            history_messages=[{"role": "user", "content": "test"}]
        )
        monkeypatch.setattr(runner, "_seed_trajectory_from_history", fake_seed)

        sm, prepared_session, prepared_executor = asyncio.run(
            runner._prepare_session_and_executor()
        )

        assert not runner_seeded, "Should NOT seed if trajectory already has steps"
        assert len(prepared_executor._trajectory.steps) == 1

    def test_frontend_history_seeded_when_trajectory_empty(self, monkeypatch):
        """Regression test: ensures history is seeded if trajectory has no steps."""
        from cortex.config import CascadeRunStatus
        from cortex.session import CascadeRunState, SessionManager
        from server import StreamingAgentRunner

        manager = SessionManager()
        session = manager.create_session(cascade_id="test-seed-fires")
        session.state = CascadeRunState.IDLE
        session.executor = None

        monkeypatch.setattr(
            "server.get_session_manager",
            lambda checkpoint_dir="": manager,
        )

        runner_seeded = False
        def fake_seed(traj, msgs):
            nonlocal runner_seeded
            runner_seeded = True

        runner = StreamingAgentRunner(
            model="demo-raw",
            cascade_id="test-seed-fires",
            history_messages=[{"role": "user", "content": "test"}]
        )
        monkeypatch.setattr(runner, "_seed_trajectory_from_history", fake_seed)

        sm, prepared_session, prepared_executor = asyncio.run(
            runner._prepare_session_and_executor()
        )

        assert runner_seeded, "Should seed if trajectory is empty/None"


class TestSessionMetadataPersistence:
    def test_prepare_session_persists_latest_model_and_runtime_context(self, monkeypatch, tmp_path):
        from cortex.config import CascadeRunStatus
        from cortex.session import SessionManager
        from cortex.trajectory import CortexTrajectory, TrajectoryType
        from server import StreamingAgentRunner

        manager = SessionManager(checkpoint_dir=str(tmp_path))
        session = manager.create_session(
            cascade_id="persist-meta-1",
            mode="code",
            model="old-model",
            agent_id="old-agent",
        )
        session.executor = None

        monkeypatch.setattr(
            "server.get_session_manager",
            lambda checkpoint_dir="": manager,
        )
        monkeypatch.setattr(
            "server._resolve_model_selection",
            lambda model_id: {
                "raw_model": f"raw::{model_id}",
                "api_key": "",
                "api_base": "",
            },
        )

        runner = StreamingAgentRunner(
            model="new-model",
            cascade_id="persist-meta-1",
            system_prompt_append="REQUEST_APPEND",
            storage_scope={
                "checkpoint_dir": str(tmp_path),
                "memory_dir": str(tmp_path / "memories"),
                "core_memory_file": str(tmp_path / "core_memory.json"),
            },
            allowed_tools=["run_command"],
            skills=["/tmp/skill-a"],
            agent_id="agent-new",
            mode="plan",
            public_base_url="http://example.test:8123",
            workdir="/tmp/project-x",
        )
        fake_executor = _FakeExecutor(CascadeRunStatus.IDLE)

        def fake_build_executor(session_obj):
            session_obj.executor = fake_executor
            session_obj.config = fake_executor.config
            return fake_executor

        monkeypatch.setattr(runner, "_build_executor", fake_build_executor)

        _, prepared_session, prepared_executor = asyncio.run(
            runner._prepare_session_and_executor()
        )
        trajectory = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
        trajectory.save_checkpoint(str(tmp_path / "checkpoint_persist-meta-1.json"))
        prepared_session.trajectory = trajectory

        persisted = manager._db.get_session("persist-meta-1")
        assert persisted["model"] == "new-model"
        assert persisted["mode"] == "plan"
        assert persisted["agent_id"] == "agent-new"

        execution_context = json.loads(persisted["execution_context"])
        assert execution_context["workdir"] == "/tmp/project-x"
        assert execution_context["public_base_url"] == "http://example.test:8123"
        assert execution_context["system_prompt_append"] == "REQUEST_APPEND"
        assert execution_context["allowed_tools"] == ["run_command"]
        assert execution_context["skills"] == ["/tmp/skill-a"]
        assert execution_context["storage_scope"]["checkpoint_dir"] == str(tmp_path)

        if manager._db is not None:
            manager._db.close()

        restored_manager = SessionManager(checkpoint_dir=str(tmp_path))
        restored = restored_manager.get_or_create("persist-meta-1")
        assert restored.model == "new-model"
        assert restored.mode == "plan"
        assert restored.agent_id == "agent-new"
        assert restored.runtime_context["workdir"] == "/tmp/project-x"
        assert restored.runtime_context["public_base_url"] == "http://example.test:8123"
        assert restored.runtime_context["system_prompt_append"] == "REQUEST_APPEND"

    def test_prepare_session_preserves_bound_agent_and_context_when_request_omits_them(self, monkeypatch, tmp_path):
        from cortex.config import CascadeRunStatus
        from cortex.session import SessionManager
        from server import StreamingAgentRunner

        manager = SessionManager(checkpoint_dir=str(tmp_path))
        session = manager.create_session(
            cascade_id="persist-meta-keep",
            mode="code",
            model="old-model",
            agent_id="bound-agent",
        )
        session.runtime_context = {
            "system_prompt_append": "EXISTING_APPEND",
            "storage_scope": {
                "checkpoint_dir": str(tmp_path / "existing-checkpoints"),
            },
            "allowed_tools": ["run_command"],
            "skills": ["/tmp/existing-skill"],
            "public_base_url": "http://existing.example",
            "workdir": "/tmp/existing-project",
        }
        manager.persist_session(session)
        session.executor = None

        monkeypatch.setattr(
            "server.get_session_manager",
            lambda checkpoint_dir="": manager,
        )
        monkeypatch.setattr(
            "server._resolve_model_selection",
            lambda model_id: {
                "raw_model": f"raw::{model_id}",
                "api_key": "",
                "api_base": "",
            },
        )

        runner = StreamingAgentRunner(
            model="new-model",
            cascade_id="persist-meta-keep",
            agent_id="",
            system_prompt_append="",
            storage_scope={},
            allowed_tools=[],
            skills=[],
            mode="plan",
            public_base_url="",
            workdir="",
        )
        fake_executor = _FakeExecutor(CascadeRunStatus.IDLE)

        def fake_build_executor(session_obj):
            session_obj.executor = fake_executor
            session_obj.config = fake_executor.config
            return fake_executor

        monkeypatch.setattr(runner, "_build_executor", fake_build_executor)

        _, prepared_session, _ = asyncio.run(runner._prepare_session_and_executor())

        assert prepared_session.agent_id == "bound-agent"
        assert prepared_session.model == "new-model"
        assert prepared_session.mode == "plan"
        assert prepared_session.runtime_context["workdir"] == "/tmp/existing-project"
        assert prepared_session.runtime_context["public_base_url"] == "http://existing.example"
        assert prepared_session.runtime_context["system_prompt_append"] == "EXISTING_APPEND"
        assert prepared_session.runtime_context["allowed_tools"] == ["run_command"]
        assert prepared_session.runtime_context["skills"] == ["/tmp/existing-skill"]

        persisted = manager._db.get_session("persist-meta-keep")
        assert persisted["agent_id"] == "bound-agent"
        execution_context = json.loads(persisted["execution_context"])
        assert execution_context["workdir"] == "/tmp/existing-project"
        assert execution_context["public_base_url"] == "http://existing.example"
        assert execution_context["system_prompt_append"] == "EXISTING_APPEND"


class TestAutoRecoveryManager:
    def test_auto_recovery_reuses_persisted_runtime_context(self, monkeypatch):
        from cortex.recovery import AutoRecoveryManager
        from cortex.session import CascadeSession
        from cortex.llm.message import ChatMessage, ToolCall
        from cortex.tools.base import StepSource, StepType
        from cortex.trajectory import CortexTrajectory, TrajectoryType
        from cortex.llm.message import Role

        trajectory = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
        step = trajectory.create_step(
            step_type=StepType.USER_INPUT,
            source=StepSource.USER_EXPLICIT,
        )
        step.output = "resume pending task"
        step.mark_done("resume pending task")

        tool_call = ToolCall.create(
            "run_command",
            {"CommandLine": "echo hi", "Cwd": "/tmp"},
        )
        dangling = trajectory.create_step(
            step_type=StepType.RUN_COMMAND,
            source=StepSource.MODEL,
            tool_call=tool_call,
            arguments=tool_call.function.parsed_arguments(),
        )
        dangling.assistant_message = ChatMessage.assistant(tool_calls=[tool_call])
        dangling.mark_running()

        session = CascadeSession(
            cascade_id="recover-ctx-1",
            mode="plan",
            model="restored-model",
            agent_id="agent-ctx",
        )
        session.trajectory = trajectory
        session.runtime_context = {
            "workdir": "/tmp/recovery-project",
            "public_base_url": "http://resume.example",
            "system_prompt_append": "PERSISTED_APPEND",
            "allowed_tools": ["run_command"],
            "skills": ["/tmp/recovery-skill"],
            "storage_scope": {
                "checkpoint_dir": "/tmp/recovery-checkpoints",
                "memory_dir": "/tmp/recovery-memories",
            },
        }

        captured: dict[str, object] = {}

        class FakeExecutor:
            def __init__(self):
                self.config = SimpleNamespace(
                    model="",
                    api_key="",
                    api_base="",
                    prompt=SimpleNamespace(system_prompt_append=None),
                )
                self._execution_context = SimpleNamespace(metadata={})

            async def execute_async(self, msg):
                captured["resume_msg"] = msg
                return "recovered"

            def _create_llm_client(self):
                return object()

        class FakeRunner:
            def __init__(self, **kwargs):
                captured["runner_kwargs"] = kwargs

            def _build_executor(self, session_obj):
                executor = FakeExecutor()
                session_obj.executor = executor
                return executor

            def _apply_request_prompt_context(self, config):
                captured["prompt_append"] = getattr(config.prompt, "system_prompt_append", None)

            def _apply_profile_config(self, config, session_obj):
                captured["profile_session"] = session_obj.cascade_id

            def _configure_executor_callbacks(self, executor):
                captured["callbacks_configured"] = True

        class FakeSessionManager:
            def list_sessions(self):
                return [{
                    "cascade_id": "recover-ctx-1",
                    "mode": "plan",
                    "model": "restored-model",
                    "agent_id": "agent-ctx",
                    "last_active": time.time(),
                }]

            def get_or_create(self, cascade_id, mode="", model="", agent_id=""):
                return session

            def start_session(self, cascade_id):
                captured["started_session"] = cascade_id
                return True

            def finish_session(self, cascade_id):
                captured["finished_session"] = cascade_id
                return True

        monkeypatch.setattr(
            "server._resolve_model_selection",
            lambda model_id: {
                "raw_model": f"raw::{model_id}",
                "api_key": "",
                "api_base": "",
            },
        )
        monkeypatch.setattr("server.DEFAULT_API_KEY", "")
        monkeypatch.setattr("server.DEFAULT_API_BASE", "")
        monkeypatch.setattr("server._notification_manager", None)

        async def run_case():
            await AutoRecoveryManager.start_auto_recovery(
                session_manager=FakeSessionManager(),
                base_runner_cls=FakeRunner,
                notification_manager=None,
                hours_limit=2.0,
            )
            if session.active_runner_task is not None:
                await session.active_runner_task

        asyncio.run(run_case())

        runner_kwargs = captured["runner_kwargs"]
        assert runner_kwargs["model"] == "restored-model"
        assert runner_kwargs["workdir"] == "/tmp/recovery-project"
        assert runner_kwargs["public_base_url"] == "http://resume.example"
        assert runner_kwargs["system_prompt_append"] == "PERSISTED_APPEND"
        assert runner_kwargs["allowed_tools"] == ["run_command"]
        assert runner_kwargs["skills"] == ["/tmp/recovery-skill"]
        assert runner_kwargs["storage_scope"]["checkpoint_dir"] == "/tmp/recovery-checkpoints"
        assert isinstance(captured["resume_msg"], str)
        assert captured["resume_msg"].strip()

        history = session.trajectory.build_message_history()
        assert [msg.role for msg in history] == [Role.USER]
        assert history[0].content == "resume pending task"

        events, _, done = session.get_buffered_events(0)
        assert done is True
        assert [etype for etype, _ in events] == ["final", "done"]


class TestStreamingAgentRunner:
    def test_run_and_stream_emits_done_without_waiting_for_tail_cleanup(self):
        from cortex.config import CascadeRunStatus
        from cortex.session import CascadeRunState, SessionManager
        from server import StreamingAgentRunner

        class DelayedCleanupExecutor:
            def __init__(self):
                self._status = CascadeRunStatus.RUNNING
                self._on_llm_chunk = None
                self.config = SimpleNamespace(
                    model="demo-raw",
                    api_key="",
                    api_base="",
                    mode="code",
                    prompt=SimpleNamespace(
                        system_prompt_append=None,
                        persona_prompt=None,
                    ),
                )
                self._execution_context = SimpleNamespace(metadata={})
                self.tail_release = asyncio.Event()

            @property
            def status(self):
                return self._status

            async def execute_async(self, msg, images=None):
                assert msg == "prompt"
                if self._on_llm_chunk:
                    self._on_llm_chunk("content", "final answer")
                self._status = CascadeRunStatus.IDLE
                await self.tail_release.wait()
                return "final answer"

        async def _run_case():
            manager = SessionManager()
            session = manager.create_session(cascade_id="stream-tail-1")
            session.state = CascadeRunState.RUNNING

            runner = StreamingAgentRunner(
                model="demo-model",
                cascade_id="stream-tail-1",
            )
            executor = DelayedCleanupExecutor()
            executor._on_llm_chunk = runner._on_llm_chunk

            async def fake_prepare():
                runner._session = session
                session.active_runner_task = asyncio.current_task()
                return manager, session, executor

            runner._prepare_session_and_executor = fake_prepare

            async def next_non_keepalive(stream, timeout=0.5):
                while True:
                    item = await asyncio.wait_for(anext(stream), timeout=timeout)
                    if item != ": keepalive\n\n":
                        return item

            stream = runner.run_and_stream("prompt")
            try:
                first = await next_non_keepalive(stream)
                second = await next_non_keepalive(stream)
                third = await next_non_keepalive(stream, timeout=0.15)
                return first, second, third, session, executor, stream
            finally:
                executor.tail_release.set()

        first, second, third, session, executor, stream = asyncio.run(_run_case())
        assert "cascade_id" in first
        assert "final answer" in second
        assert third == "data: [DONE]\n\n"
        assert session.state == "idle"
        executor.tail_release.set()
        asyncio.run(stream.aclose())

    def test_run_and_stream_waits_for_final_only_result_before_done(self):
        from cortex.config import CascadeRunStatus
        from cortex.session import CascadeRunState, SessionManager
        from server import StreamingAgentRunner

        class FinalOnlyExecutor:
            def __init__(self):
                self._status = CascadeRunStatus.RUNNING
                self._on_llm_chunk = None
                self.config = SimpleNamespace(
                    model="demo-raw",
                    api_key="",
                    api_base="",
                    mode="code",
                    prompt=SimpleNamespace(
                        system_prompt_append=None,
                        persona_prompt=None,
                    ),
                )
                self._execution_context = SimpleNamespace(metadata={})

            @property
            def status(self):
                return self._status

            async def execute_async(self, msg, images=None):
                assert msg == "prompt"
                self._status = CascadeRunStatus.IDLE
                await asyncio.sleep(0.12)
                return "FINAL-ONLY"

        async def _run_case():
            manager = SessionManager()
            session = manager.create_session(cascade_id="stream-final-only-1")
            session.state = CascadeRunState.RUNNING

            runner = StreamingAgentRunner(
                model="demo-model",
                cascade_id="stream-final-only-1",
            )
            executor = FinalOnlyExecutor()

            async def fake_prepare():
                runner._session = session
                session.active_runner_task = asyncio.current_task()
                return manager, session, executor

            runner._prepare_session_and_executor = fake_prepare

            async def next_non_keepalive(stream, timeout=0.5):
                while True:
                    item = await asyncio.wait_for(anext(stream), timeout=timeout)
                    if item != ": keepalive\n\n":
                        return item

            stream = runner.run_and_stream("prompt")
            try:
                first = await next_non_keepalive(stream)
                second = await next_non_keepalive(stream)
                third = await next_non_keepalive(stream)
                return first, second, third, session, stream
            finally:
                await stream.aclose()

        first, second, third, session, stream = asyncio.run(_run_case())
        assert "cascade_id" in first
        assert "FINAL-ONLY" in second
        assert third == "data: [DONE]\n\n"
        assert session.state == "idle"
        asyncio.run(stream.aclose())


class TestSseEvent:
    """Tests for SSE event formatting."""

    def test_sse_event_format(self):
        from server import _sse_event
        result = _sse_event({"type": "text", "content": "hello"})
        assert result.startswith("data: ")
        assert result.endswith("\n\n")
        # Should be valid JSON after stripping "data: " and "\n\n"
        payload = json.loads(result[6:-2])
        assert payload["type"] == "text"

    def test_format_sse_event_content(self):
        from server import _format_sse_event
        result = _format_sse_event("session-1", "content", "hello world")
        assert result is not None
        parsed = json.loads(result[6:-2])
        assert parsed["cascade_id"] == "session-1"

    def test_format_sse_event_error(self):
        from server import _format_sse_event
        result = _format_sse_event("session-1", "error", "something broke")
        assert result is not None
        assert "Error" in result

    def test_format_sse_event_unknown_returns_none(self):
        from server import _format_sse_event
        result = _format_sse_event("session-1", "nonexistent_type", "data")
        assert result is None


class TestScheduledPromptRunner:
    def test_run_scheduled_prompt_prefers_headless_runner_when_supported(self, monkeypatch):
        from server import _run_scheduled_prompt

        class HeadlessCapableRunner:
            def __init__(self, *args, **kwargs):
                self.cascade_id = ""
                self._done = False
                self._task = None

            async def run_headless(self, prompt):
                self.cascade_id = "headless-cascade"
                self._done = True

            async def run_and_stream(self, prompt):
                raise AssertionError("run_and_stream should not be used")
                if False:
                    yield "never"

        monkeypatch.setattr("server.StreamingAgentRunner", HeadlessCapableRunner)
        monkeypatch.setattr("server._default_model_id", lambda: "demo-model")

        schedule = SimpleNamespace(
            title="Headless task",
            source="manual",
            category="",
            cascade_id="",
            prompt="Run without SSE streaming.",
            metadata={},
        )

        result = asyncio.run(_run_scheduled_prompt(schedule))

        assert "Execution completed in cascade headless" in result

    def test_run_scheduled_prompt_returns_on_fast_runner(self, monkeypatch):
        from server import _run_scheduled_prompt

        class FastRunner:
            def __init__(self, *args, **kwargs):
                self.cascade_id = ""
                self._done = False
                self._task = None

            async def run_and_stream(self, prompt):
                self.cascade_id = "fast-cascade"
                yield "done"
                self._done = True

        monkeypatch.setattr("server.StreamingAgentRunner", FastRunner)
        monkeypatch.setattr("server._default_model_id", lambda: "demo-model")

        schedule = SimpleNamespace(
            title="Fast task",
            source="manual",
            category="",
            cascade_id="",
            prompt="Run quickly.",
            metadata={},
        )

        result = asyncio.run(_run_scheduled_prompt(schedule))

        assert "Execution completed in cascade fast-cas" in result

    def test_run_scheduled_prompt_times_out_and_cancels_runner(self, monkeypatch):
        from server import _run_scheduled_prompt

        created = []

        class HangingRunner:
            def __init__(self, *args, **kwargs):
                self.cascade_id = "hang-cascade"
                self._task = asyncio.create_task(asyncio.sleep(3600))
                created.append(self)

            async def run_and_stream(self, prompt):
                try:
                    await self._task
                except asyncio.CancelledError:
                    raise
                if False:
                    yield "never"

        monkeypatch.setattr("server.StreamingAgentRunner", HangingRunner)
        monkeypatch.setattr("server._default_model_id", lambda: "demo-model")
        monkeypatch.setenv("CORTEX_SCHEDULE_TASK_TIMEOUT_SECONDS", "0.01")

        schedule = SimpleNamespace(
            title="Slow task",
            source="planner",
            category="reminder",
            cascade_id="",
            prompt="This will hang.",
            metadata={"reason": "test", "context_query": "test"},
        )

        result = asyncio.run(_run_scheduled_prompt(schedule))

        assert "timed out after 0.01s" in result
        assert created
        assert created[0]._task.cancelled()

    def test_run_scheduled_prompt_rejects_incomplete_runner_exit(self, monkeypatch):
        from server import _run_scheduled_prompt

        created = []

        class IncompleteRunner:
            def __init__(self, *args, **kwargs):
                self.cascade_id = "partial-cascade"
                self._done = False
                self._task = asyncio.create_task(asyncio.sleep(3600))
                created.append(self)

            async def run_and_stream(self, prompt):
                if False:
                    yield "never"
                return

        monkeypatch.setattr("server.StreamingAgentRunner", IncompleteRunner)
        monkeypatch.setattr("server._default_model_id", lambda: "demo-model")

        schedule = SimpleNamespace(
            title="Partial task",
            source="manual",
            category="",
            cascade_id="",
            prompt="This runner will exit early.",
            metadata={},
        )

        result = asyncio.run(_run_scheduled_prompt(schedule))

        assert "exited before completion" in result
        assert created
        assert created[0]._task.cancelled()


class TestChatCompletionsHistoryPathSmoke:
    """POST /v1/chat/completions must build recovery history without errors.

    Regression: history cap must use ``CascadeConfig.prompt.max_history_messages``,
    not a non-existent top-level ``CascadeConfig.max_history_messages``.
    """

    def test_chat_completions_truncates_history_and_reaches_runner(self, monkeypatch):
        import server
        from tests.helpers import AuthedTestClient

        monkeypatch.setattr(
            server,
            "MODEL_OPTIONS",
            [{"id": "smoke-model", "raw_model": "smoke-raw"}],
        )

        captured: dict = {}

        class RecordingRunner(server.StreamingAgentRunner):
            async def run_and_stream(self, msg, images=None):
                captured["history_len"] = len(self.history_messages)
                yield "data: [DONE]\n\n"

        monkeypatch.setattr(server, "StreamingAgentRunner", RecordingRunner)

        msgs = []
        for i in range(60):
            msgs.append({"role": "user", "content": f"u{i}"})
            msgs.append({"role": "assistant", "content": f"a{i}"})
        msgs.append({"role": "user", "content": "current turn"})

        client = AuthedTestClient(server.app, server.AUTH_TOKEN)
        r = client.post(
            "/v1/chat/completions",
            json={
                "model": "smoke-model",
                "cascade_id": "smoke-cascade-recovery",
                "messages": msgs,
            },
        )
        assert r.status_code == 200, r.text
        assert captured.get("history_len") == server.CascadeConfig().prompt.max_history_messages


class TestAgentProfileSummary:
    """Tests for agent profile summary extraction."""

    def test_summary(self):
        import time
        from server import _agent_profile_summary
        now = time.time()
        profile = {
            "agent_id": "abc",
            "name": "Einstein",
            "model": "gpt-4o",
            "role_prompt": "You are a physicist.",
            "avatar": "🧑\u200d🔬",
            "tags": ["physics"],
            "allowed_tools": ["run_command"],
            "skills": [],
            "created_at": now,
            "updated_at": now,
        }
        summary = _agent_profile_summary(profile)
        assert summary["agent_id"] == "abc"
        assert summary["name"] == "Einstein"
        assert "role_prompt" in summary
        assert summary["role_prompt"] == "You are a physicist."
