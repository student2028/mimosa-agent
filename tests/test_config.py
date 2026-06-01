"""
Tests for cortex/config.py — CascadeConfig, enums, and configuration logic.
"""

import pytest

from cortex.config.settings import (
    CascadeConfig,
    CascadeRunStatus,
    AgentToolSet,
    CommandAutoExecution,
    PlanMode,
    HookAction,
    HookConfig,
    PromptSectionConfig,
)


class TestEnums:
    """Tests for configuration enums."""

    def test_cascade_run_status_values(self):
        assert CascadeRunStatus.IDLE == "idle"
        assert CascadeRunStatus.RUNNING == "running"
        assert CascadeRunStatus.BUSY == "busy"
        assert CascadeRunStatus.CANCELING == "canceling"

    def test_agent_tool_set_values(self):
        assert AgentToolSet.FULL.value == "full"
        assert AgentToolSet.COMMAND_AND_EDITS.value == "command_and_edits"
        assert AgentToolSet.UNSPECIFIED.value == "unspecified"

    def test_command_auto_execution_values(self):
        assert CommandAutoExecution.DISABLED.value == "disabled"
        assert CommandAutoExecution.AUTO.value == "auto"
        assert CommandAutoExecution.EAGER.value == "eager"

    def test_plan_mode_values(self):
        assert PlanMode.OFF.value == "off"
        assert PlanMode.AGENTIC.value == "agentic"
        assert PlanMode.CONVERSATIONAL.value == "conversational"

    def test_hook_action_values(self):
        assert HookAction.PRE_USER_PROMPT.value == "pre_user_prompt"
        assert HookAction.PRE_WRITE_CODE.value == "pre_write_code"
        assert HookAction.PRE_RUN_COMMAND.value == "pre_run_command"


class TestCascadeConfig:
    """Tests for CascadeConfig defaults and behavior."""

    def test_has_model(self):
        config = CascadeConfig()
        assert isinstance(config.model, str)
        assert len(config.model) > 0  # has a default

    def test_default_mode(self):
        config = CascadeConfig()
        assert config.mode == "code"

    def test_max_invocations(self):
        config = CascadeConfig()
        assert config.max_invocations > 0

    def test_checkpoint_enabled(self):
        config = CascadeConfig()
        assert config.checkpoint_enabled is True

    def test_workspace_paths_default(self):
        config = CascadeConfig()
        assert isinstance(config.workspace_paths, list)

    def test_feature_flags_default(self):
        config = CascadeConfig()
        assert isinstance(config.feature_flags, dict)

    def test_memory_defaults(self):
        config = CascadeConfig()
        assert config.memory_enabled is True
        assert config.max_memories > 0

    def test_set_values(self):
        config = CascadeConfig()
        config.model = "test-model"
        config.api_key = "test-api-key"
        config.temperature = 0.7
        assert config.model == "test-model"
        assert config.api_key == "test-api-key"
        assert config.temperature == 0.7


class TestPromptSectionConfig:
    """Tests for PromptSectionConfig."""

    def test_default_values(self):
        psc = PromptSectionConfig()
        assert psc.system_prompt_override is None
        assert psc.system_prompt_override_is_final is False
        assert psc.persona_prompt is None
        assert psc.system_prompt_append is None

    def test_set_values(self):
        psc = PromptSectionConfig()
        psc.system_prompt_override = "Custom system prompt"
        psc.system_prompt_override_is_final = True
        psc.persona_prompt = "Profile persona"
        psc.system_prompt_append = "Extra context"
        assert psc.system_prompt_override == "Custom system prompt"
        assert psc.system_prompt_override_is_final is True
        assert psc.persona_prompt == "Profile persona"
        assert psc.system_prompt_append == "Extra context"


class TestHookConfig:
    """Tests for HookConfig."""

    def test_create_with_action(self):
        hc = HookConfig(action=HookAction.PRE_RUN_COMMAND)
        assert hc.action == HookAction.PRE_RUN_COMMAND
        assert hc.enabled is True

    def test_disabled_hook(self):
        hc = HookConfig(action=HookAction.PRE_WRITE_CODE, enabled=False)
        assert hc.enabled is False
