"""
Tests for cortex.memory — CoreMemory + MemoryManager.

Covers:
  - CoreMemory: CRUD, block limits, rendering, persistence, revision control
  - MemoryManager: CRUD, dedup, search, import, prune, status
"""

import json
import os
import tempfile
import time
import threading
import pytest
from pathlib import Path
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient

# ── CoreMemory Tests ──

from cortex.llm.message import ChatMessage, Role, ToolCall
from cortex.memory.core_memory import CoreMemory, BLOCK_CHAR_LIMIT, DEFAULT_BLOCKS
from cortex.memory.manager import TOOL_RESULT_CLEAR_MAX_CHARS, compact_tool_results_for_llm
from cortex.memory.types import MemorySource, MemoryTrigger
from cortex.tools.base import StepSource, StepType
from cortex.tools.base import ExecutionContext
from cortex.tools.memory_tools import MemorySearchTool


class TestCoreMemory:
    """Tests for the always-in-context memory blocks."""

    def _make(self, path=None):
        return CoreMemory(storage_path=path)

    def test_default_blocks_exist(self):
        cm = self._make()
        blocks = cm.get_all_blocks()
        for label in DEFAULT_BLOCKS:
            assert label in blocks

    def test_get_unknown_block_returns_none(self):
        cm = self._make()
        assert cm.get_block("nonexistent") is None

    def test_append_and_get(self):
        cm = self._make()
        result = cm.append("human", "User prefers Python")
        assert "User prefers Python" in result
        assert cm.get_block("human") == "User prefers Python"

    def test_append_separates_with_newline(self):
        cm = self._make()
        cm.append("human", "Fact 1")
        cm.append("human", "Fact 2")
        content = cm.get_block("human")
        assert content == "Fact 1\nFact 2"

    def test_append_unknown_block_raises(self):
        cm = self._make()
        with pytest.raises(ValueError, match="Unknown block"):
            cm.append("nosuchblock", "data")

    def test_append_exceeds_limit_raises(self):
        cm = self._make()
        cm.append("human", "x" * (BLOCK_CHAR_LIMIT - 1))
        with pytest.raises(ValueError, match="exceed"):
            cm.append("human", "yy")

    def test_replace_basic(self):
        cm = self._make()
        cm.append("human", "Likes Java")
        result = cm.replace("human", "Java", "Python")
        assert "Likes Python" in result
        assert cm.get_block("human") == "Likes Python"

    def test_replace_not_found_raises(self):
        cm = self._make()
        cm.append("human", "Hello world")
        with pytest.raises(ValueError, match="not found"):
            cm.replace("human", "nonexistent text", "replacement")

    def test_replace_unknown_block_raises(self):
        cm = self._make()
        with pytest.raises(ValueError, match="Unknown block"):
            cm.replace("nosuchblock", "a", "b")

    def test_replace_exceeds_limit_raises(self):
        cm = self._make()
        cm.append("human", "small")
        with pytest.raises(ValueError, match="exceed"):
            cm.replace("human", "small", "x" * (BLOCK_CHAR_LIMIT + 10))

    def test_revision_increments(self):
        cm = self._make()
        assert cm.get_block_revision("human") == 0
        cm.append("human", "fact1")
        assert cm.get_block_revision("human") == 1
        cm.append("human", "fact2")
        assert cm.get_block_revision("human") == 2
        cm.replace("human", "fact1", "updated_fact")
        assert cm.get_block_revision("human") == 3

    def test_revision_unknown_block_returns_none(self):
        cm = self._make()
        assert cm.get_block_revision("nosuch") is None

    def test_get_snapshot(self):
        cm = self._make()
        cm.append("project", "Build Agent")
        content, rev = cm.get_snapshot("project")
        assert content == "Build Agent"
        assert rev == 1

    def test_get_snapshot_unknown(self):
        cm = self._make()
        content, rev = cm.get_snapshot("nosuch")
        assert content is None
        assert rev is None

    def test_replace_with_stale_revision_raises(self):
        cm = self._make()
        cm.append("human", "original")
        with pytest.raises(ValueError, match="Revision mismatch"):
            cm.replace("human", "original", "new", expected_revision=99)

    def test_replace_with_correct_revision_succeeds(self):
        cm = self._make()
        cm.append("human", "original")
        rev = cm.get_block_revision("human")
        result = cm.replace("human", "original", "new", expected_revision=rev)
        assert result == "new"

    def test_render_empty(self):
        cm = self._make()
        assert cm.render() == ""

    def test_render_with_content(self):
        cm = self._make()
        cm.append("human", "Prefers dark mode")
        rendered = cm.render()
        assert "<core_memory>" in rendered
        assert "[human]" in rendered
        assert "Prefers dark mode" in rendered

    def test_block_stats(self):
        cm = self._make()
        cm.append("human", "Hello")
        stats = cm.block_stats()
        assert "human" in stats
        assert stats["human"]["length"] == 5
        assert stats["human"]["limit"] == BLOCK_CHAR_LIMIT

    def test_persistence_save_and_load(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "core_memory.json")
            cm1 = CoreMemory(storage_path=path)
            cm1.append("human", "Persistent fact")
            cm1.append("project", "Project X")

            # Load into new instance
            cm2 = CoreMemory(storage_path=path)
            assert cm2.get_block("human") == "Persistent fact"
            assert cm2.get_block("project") == "Project X"
            assert cm2.get_block_revision("human") == 1

    def test_persistence_legacy_format(self):
        """Test loading legacy flat JSON format (v1 without blocks wrapper)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "core_memory.json")
            with open(path, "w") as f:
                json.dump({"human": "Legacy data", "project": ""}, f)

            cm = CoreMemory(storage_path=path)
            assert cm.get_block("human") == "Legacy data"

    def test_persistence_corrupt_file(self):
        """Corrupt file should not crash, just warn."""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "core_memory.json")
            with open(path, "w") as f:
                f.write("{invalid json")

            cm = CoreMemory(storage_path=path)
            # Should still have defaults
            assert cm.get_block("human") == ""

    def test_replace_with_normalized_whitespace(self):
        """Test that whitespace-normalized matching works."""
        cm = self._make()
        cm.append("human", "Hello   World\nFoo")
        # Try replacement with normalized whitespace
        result = cm.replace("human", "Hello World Foo", "Replaced")
        assert result == "Replaced"

    def test_thread_safety(self):
        cm = self._make()
        errors = []

        def appender(label, n):
            try:
                for i in range(n):
                    try:
                        cm.append(label, f"thread_{threading.current_thread().name}_{i}")
                    except ValueError:
                        break
            except Exception as e:
                errors.append(e)

        threads = [
            threading.Thread(target=appender, args=("human", 10)),
            threading.Thread(target=appender, args=("human", 10)),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        content = cm.get_block("human")
        lines = content.split("\n")
        assert len(lines) <= 20


# ── MemoryManager Tests ──

class TestMemoryManager:
    """Tests for the unified memory CRUD and search."""

    @pytest.fixture
    def manager(self, tmp_path):
        """Create a MemoryManager with a temp SQLite database."""
        db_path = str(tmp_path / "test_memory.db")
        from cortex.memory.manager import MemoryManager
        return MemoryManager(db_path=db_path)

    def test_create_and_get_memory(self, manager):
        mem = manager.create_memory("Test memory content")
        assert mem.content == "Test memory content"
        assert mem.id

        retrieved = manager.get_memory(mem.id)
        assert retrieved is not None
        assert retrieved.content == "Test memory content"

    def test_get_nonexistent_memory(self, manager):
        result = manager.get_memory("nonexistent_id")
        assert result is None

    def test_create_with_tags(self, manager):
        mem = manager.create_memory(
            "Tagged content",
            tags=["python", "coding"],
        )
        assert "python" in mem.tags
        assert "coding" in mem.tags

    def test_create_with_trigger(self, manager):
        from cortex.memory.manager import MemoryTrigger
        mem = manager.create_memory(
            "User triggered memory",
            trigger=MemoryTrigger.MANUAL,
        )
        assert mem is not None
        assert mem.content == "User triggered memory"

    def test_update_memory_content(self, manager):
        mem = manager.create_memory("Original content")
        updated = manager.update_memory(mem.id, content="Updated content")
        assert updated is not None
        assert updated.content == "Updated content"

    def test_update_memory_tags(self, manager):
        mem = manager.create_memory("Content", tags=["old"])
        updated = manager.update_memory(mem.id, tags=["new", "updated"])
        assert "new" in updated.tags
        assert "updated" in updated.tags

    def test_update_nonexistent_memory(self, manager):
        result = manager.update_memory("nonexistent", content="new")
        assert result is None

    def test_delete_memory(self, manager):
        mem = manager.create_memory("To be deleted")
        result = manager.delete_memory(mem.id)
        assert result is True
        assert manager.get_memory(mem.id) is None

    def test_delete_nonexistent_memory(self, manager):
        result = manager.delete_memory("nonexistent")
        assert result is False

    def test_get_all_memories(self, manager):
        manager.create_memory("Unique memory alpha one")
        manager.create_memory("Unique memory beta two")
        manager.create_memory("Unique memory gamma three")
        all_mems = manager.get_all_memories()
        assert len(all_mems) >= 3

    def test_get_all_memories_limit(self, manager):
        contents = [
            "Python programming guide for beginners",
            "JavaScript async await patterns explained",
            "Rust memory safety ownership model",
            "Go concurrency with goroutines channels",
            "TypeScript type system advanced features",
        ]
        for c in contents:
            manager.create_memory(c)
        all_mems = manager.get_all_memories()
        # Just verify limit param works (dedup may reduce actual count)
        limited = manager.get_all_memories(limit=2)
        assert len(limited) <= 2

    def test_dedup_identical_content(self, manager):
        mem1 = manager.create_memory("Duplicate content for dedup test")
        mem2 = manager.create_memory("Duplicate content for dedup test")
        # Dedup should return the same ID
        assert mem1.id == mem2.id

    def test_distinct_user_preferences_are_not_deduped(self, manager):
        mem1 = manager.create_memory(
            "User prefers Chinese answers",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
        )
        mem2 = manager.create_memory(
            "User prefers concise answers",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
        )

        assert mem1.id != mem2.id
        assert len(manager.get_all_memories()) == 2

    def test_duplicate_memory_can_promote_trigger(self, manager):
        mem1 = manager.create_memory(
            "User prefers Chinese answers",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            tags=["language"],
        )
        mem2 = manager.create_memory(
            "User prefers Chinese answers",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["preference"],
        )

        stored = manager.get_memory(mem1.id)
        assert mem1.id == mem2.id
        assert stored is not None
        assert stored.trigger == MemoryTrigger.ALWAYS_ON
        assert set(stored.tags) == {"language", "preference"}

    def test_duplicate_memory_does_not_cross_conversation_scope(self, manager):
        mem1 = manager.create_memory(
            "Shared preference text",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            conversation_id="conv1",
        )
        mem2 = manager.create_memory(
            "Shared preference text",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            conversation_id="conv2",
        )

        assert mem1.id != mem2.id
        assert sorted(m.conversation_id for m in manager.get_all_memories()) == [
            "conv1",
            "conv2",
        ]

    def test_search_memories(self, manager):
        manager.create_memory("Python programming is great")
        manager.create_memory("JavaScript for web development")
        manager.create_memory("Python machine learning tutorial")

        results = manager.search_memories("Python programming")
        assert len(results) > 0
        # At least one result should mention Python
        contents = [r.content for r in results]
        assert any("Python" in c for c in contents)

    def test_search_memories_empty_query(self, manager):
        manager.create_memory("Some content")
        results = manager.search_memories("")
        # Should still return results (fallback)
        assert isinstance(results, list)

    def test_search_memories_no_results(self, manager):
        manager.create_memory("Apple orange banana")
        results = manager.search_memories("zzzxxyynonsense")
        assert isinstance(results, list)

    def test_search_memories_filters_by_conversation(self, manager):
        manager.create_memory(
            "Conversation one prefers Chinese",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            conversation_id="conv1",
        )
        manager.create_memory(
            "Conversation two prefers English",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            conversation_id="conv2",
        )

        conv1 = manager.search_memories("prefers", conversation_id="conv1")
        conv2 = manager.search_memories("prefers", conversation_id="conv2")

        assert [m.content for m in conv1] == ["Conversation one prefers Chinese"]
        assert [m.content for m in conv2] == ["Conversation two prefers English"]

    def test_search_memories_excludes_manual_when_requested(self, manager):
        manager.create_memory(
            "Manual note about preferred tone",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MANUAL,
        )
        manager.create_memory(
            "Active note about preferred tone",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
        )

        results = manager.search_memories(
            "preferred tone",
            include_manual=False,
        )

        assert [m.content for m in results] == ["Active note about preferred tone"]

    def test_get_activated_memories_includes_matching_glob(self, manager):
        manager.create_memory(
            "Use pytest for backend work",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.GLOB,
            glob_pattern="*.py",
        )
        manager.create_memory(
            "Use vitest for frontend work",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.GLOB,
            glob_pattern="*.ts",
        )

        py_results = manager.get_activated_memories(active_files=["api/server.py"])
        ts_results = manager.get_activated_memories(active_files=["web/app.ts"])

        assert [m.content for m in py_results] == ["Use pytest for backend work"]
        assert [m.content for m in ts_results] == ["Use vitest for frontend work"]

    def test_get_activated_memories_not_starved_by_other_scopes(self, manager):
        import time

        manager.create_memory(
            "Conversation one active preference",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            conversation_id="conv1",
        )
        samples = [
            "Conversation two active apricot lantern meadow",
            "Conversation two active cobalt harbor violin",
            "Conversation two active quartz bamboo circuit",
            "Conversation two active ember glacier toolkit",
            "Conversation two active saffron rocket cedar",
            "Conversation two active marble thunder kettle",
        ]
        for sample in samples:
            time.sleep(0.01)
            manager.create_memory(
                sample,
                source=MemorySource.CASCADE,
                trigger=MemoryTrigger.ALWAYS_ON,
                conversation_id="conv2",
            )

        results = manager.get_activated_memories(
            conversation_id="conv1",
            limit=1,
        )

        assert [m.content for m in results] == ["Conversation one active preference"]

    def test_inject_into_prompt_retrieves_relevant_model_decision_memory(self, manager):
        manager.create_memory(
            "Repository keeps API schemas under schemas/api",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            tags=["api", "schema"],
        )
        manager.create_memory(
            "Manual API schema review checklist",
            source=MemorySource.USER,
            trigger=MemoryTrigger.MANUAL,
            tags=["api", "manual"],
        )

        injected = manager.inject_into_prompt(
            [ChatMessage.system("BASE SYSTEM")],
            retrieval_query="Where are API schemas kept?",
            retrieved_limit=3,
        )

        text = injected[0].content
        assert "<retrieved_memories>" in text
        assert "Repository keeps API schemas under schemas/api" in text
        assert "Manual API schema review checklist" not in text

    def test_inject_into_prompt_deduplicates_retrieved_from_activated(self, manager):
        manager.create_memory(
            "Always use pytest for backend verification",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["testing", "python"],
        )

        injected = manager.inject_into_prompt(
            [ChatMessage.system("BASE SYSTEM")],
            active_files=["api/server.py"],
            retrieval_query="Should I use pytest for backend verification?",
            retrieved_limit=3,
        )

        text = injected[0].content
        assert text.count("Always use pytest for backend verification") == 1

    def test_inject_into_prompt_only_activates_contextual_preference_when_relevant(self, manager):
        manager.create_memory(
            "User prefers JSON output for API payload summaries",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["preference", "format"],
        )

        pricing_prompt = manager.inject_into_prompt(
            [ChatMessage.system("BASE SYSTEM"), ChatMessage.user("Explain the pricing page")],
            retrieval_query="Explain the pricing page",
        )
        payload_prompt = manager.inject_into_prompt(
            [ChatMessage.system("BASE SYSTEM"), ChatMessage.user("Give me an API payload summary")],
            retrieval_query="Give me an API payload summary",
        )

        pricing_text = "\n".join(str(msg.content) for msg in pricing_prompt if msg.role == Role.SYSTEM)
        payload_text = "\n".join(str(msg.content) for msg in payload_prompt if msg.role == Role.SYSTEM)

        assert "User prefers JSON output for API payload summaries" not in pricing_text
        assert "User prefers JSON output for API payload summaries" in payload_text

    def test_inject_into_prompt_records_access_for_activated_memories(self, manager):
        pref = manager.create_memory(
            "User prefers Chinese responses",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["preference", "language"],
        )
        manager.create_memory(
            "Working note alpha",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            tags=["alpha"],
        )
        manager.create_memory(
            "Working note beta",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            tags=["beta"],
        )

        manager.inject_into_prompt(
            [ChatMessage.system("BASE SYSTEM")],
            retrieval_query="Explain the pricing page",
        )
        manager.inject_into_prompt(
            [ChatMessage.system("BASE SYSTEM")],
            retrieval_query="Explain the pricing page",
        )
        manager.search_memories("alpha", limit=5)

        assert manager.get_memory(pref.id).access_count == 2

        pruned = manager.prune(max_count=2)
        remaining = {m.content for m in manager.get_all_memories(limit=10)}

        assert pruned == 1
        assert "User prefers Chinese responses" in remaining

    def test_inject_into_prompt_skips_behavior_habits_for_non_action_query(self, manager):
        for content, tags in [
            ("User often searches the codebase before making changes.", ["behavior", "workflow", "code_search"]),
            ("User usually inspects context before making changes.", ["behavior", "workflow", "inspection"]),
            ("User usually verifies work before finishing.", ["behavior", "workflow", "verification"]),
            ("User often verifies changes with terminal-based test commands.", ["behavior", "workflow", "terminal_verification"]),
        ]:
            manager.record_behavior_observation(content, tags=tags)
            manager.record_behavior_observation(content, tags=tags)

        injected = manager.inject_into_prompt(
            [ChatMessage.system("BASE SYSTEM"), ChatMessage.user("Explain the pricing page architecture.")],
            retrieval_query="Explain the pricing page architecture.",
        )

        text = "\n".join(str(msg.content) for msg in injected if msg.role == Role.SYSTEM)
        assert "User often searches the codebase before making changes." not in text
        assert "User usually inspects context before making changes." not in text
        assert "User usually verifies work before finishing." not in text
        assert "User often verifies changes with terminal-based test commands." not in text

    def test_inject_into_prompt_includes_behavior_habits_for_action_query(self, manager):
        for content, tags in [
            ("User often searches the codebase before making changes.", ["behavior", "workflow", "code_search"]),
            ("User usually inspects context before making changes.", ["behavior", "workflow", "inspection"]),
            ("User usually verifies work before finishing.", ["behavior", "workflow", "verification"]),
            ("User often verifies changes with terminal-based test commands.", ["behavior", "workflow", "terminal_verification"]),
        ]:
            manager.record_behavior_observation(content, tags=tags)
            manager.record_behavior_observation(content, tags=tags)

        injected = manager.inject_into_prompt(
            [
                ChatMessage.system("BASE SYSTEM"),
                ChatMessage.user("Please fix the failing calculator test and verify the result."),
            ],
            retrieval_query="Please fix the failing calculator test and verify the result.",
        )

        text = "\n".join(str(msg.content) for msg in injected if msg.role == Role.SYSTEM)
        assert "User often searches the codebase before making changes." in text
        assert "User usually inspects context before making changes." in text
        assert "User usually verifies work before finishing." in text
        assert "User often verifies changes with terminal-based test commands." in text

    def test_inject_into_prompt_applies_behavior_habits_for_chinese_action_query(self, manager):
        for content, tags in [
            ("User often searches the codebase before making changes.", ["behavior", "workflow", "code_search"]),
            ("User usually inspects context before making changes.", ["behavior", "workflow", "inspection"]),
            ("User usually verifies work before finishing.", ["behavior", "workflow", "verification"]),
            ("User often verifies changes with terminal-based test commands.", ["behavior", "workflow", "terminal_verification"]),
        ]:
            manager.record_behavior_observation(content, tags=tags)
            manager.record_behavior_observation(content, tags=tags)

        injected = manager.inject_into_prompt(
            [
                ChatMessage.system("BASE SYSTEM"),
                ChatMessage.user("请修复失败的计算器测试，并验证结果。"),
            ],
            retrieval_query="请修复失败的计算器测试，并验证结果。",
        )

        text = "\n".join(str(msg.content) for msg in injected if msg.role == Role.SYSTEM)
        assert "User often searches the codebase before making changes." in text
        assert "User usually inspects context before making changes." in text
        assert "User usually verifies work before finishing." in text
        assert "User often verifies changes with terminal-based test commands." in text

    def test_inject_into_prompt_respects_explicit_no_change_or_test_request(self, manager):
        for content, tags in [
            ("User often searches the codebase before making changes.", ["behavior", "workflow", "code_search"]),
            ("User usually inspects context before making changes.", ["behavior", "workflow", "inspection"]),
            ("User usually verifies work before finishing.", ["behavior", "workflow", "verification"]),
            ("User often verifies changes with terminal-based test commands.", ["behavior", "workflow", "terminal_verification"]),
        ]:
            manager.record_behavior_observation(content, tags=tags)
            manager.record_behavior_observation(content, tags=tags)

        injected = manager.inject_into_prompt(
            [
                ChatMessage.system("BASE SYSTEM"),
                ChatMessage.user("Please explain the likely fix, but do not change files or run tests."),
            ],
            retrieval_query="Please explain the likely fix, but do not change files or run tests.",
        )

        text = "\n".join(str(msg.content) for msg in injected if msg.role == Role.SYSTEM)
        assert "User often searches the codebase before making changes." not in text
        assert "User usually inspects context before making changes." not in text
        assert "User usually verifies work before finishing." not in text
        assert "User often verifies changes with terminal-based test commands." not in text

    def test_inject_into_prompt_skips_verification_habits_when_user_says_no_tests(self, manager):
        for content, tags in [
            ("User often searches the codebase before making changes.", ["behavior", "workflow", "code_search"]),
            ("User usually inspects context before making changes.", ["behavior", "workflow", "inspection"]),
            ("User usually verifies work before finishing.", ["behavior", "workflow", "verification"]),
            ("User often verifies changes with terminal-based test commands.", ["behavior", "workflow", "terminal_verification"]),
        ]:
            manager.record_behavior_observation(content, tags=tags)
            manager.record_behavior_observation(content, tags=tags)

        injected = manager.inject_into_prompt(
            [
                ChatMessage.system("BASE SYSTEM"),
                ChatMessage.user("Please update the helper, but do not run tests this time."),
            ],
            retrieval_query="Please update the helper, but do not run tests this time.",
        )

        text = "\n".join(str(msg.content) for msg in injected if msg.role == Role.SYSTEM)
        assert "User often searches the codebase before making changes." in text
        assert "User usually inspects context before making changes." in text
        assert "User usually verifies work before finishing." not in text
        assert "User often verifies changes with terminal-based test commands." not in text

    def test_inject_into_prompt_respects_chinese_no_test_explain_only_request(self, manager):
        for content, tags in [
            ("User often searches the codebase before making changes.", ["behavior", "workflow", "code_search"]),
            ("User usually inspects context before making changes.", ["behavior", "workflow", "inspection"]),
            ("User usually verifies work before finishing.", ["behavior", "workflow", "verification"]),
            ("User often verifies changes with terminal-based test commands.", ["behavior", "workflow", "terminal_verification"]),
        ]:
            manager.record_behavior_observation(content, tags=tags)
            manager.record_behavior_observation(content, tags=tags)

        injected = manager.inject_into_prompt(
            [
                ChatMessage.system("BASE SYSTEM"),
                ChatMessage.user("不要运行测试，只告诉我失败原因。"),
            ],
            retrieval_query="不要运行测试，只告诉我失败原因。",
        )

        text = "\n".join(str(msg.content) for msg in injected if msg.role == Role.SYSTEM)
        assert "User often searches the codebase before making changes." not in text
        assert "User usually inspects context before making changes." not in text
        assert "User usually verifies work before finishing." not in text
        assert "User often verifies changes with terminal-based test commands." not in text

    def test_inject_into_prompt_applies_search_habits_for_where_to_look_query(self, manager):
        for content, tags in [
            ("User often searches the codebase before making changes.", ["behavior", "workflow", "code_search"]),
            ("User usually inspects context before making changes.", ["behavior", "workflow", "inspection"]),
            ("User usually verifies work before finishing.", ["behavior", "workflow", "verification"]),
            ("User often verifies changes with terminal-based test commands.", ["behavior", "workflow", "terminal_verification"]),
        ]:
            manager.record_behavior_observation(content, tags=tags)
            manager.record_behavior_observation(content, tags=tags)

        injected = manager.inject_into_prompt(
            [
                ChatMessage.system("BASE SYSTEM"),
                ChatMessage.user("Just tell me where to look first, do not modify anything."),
            ],
            retrieval_query="Just tell me where to look first, do not modify anything.",
        )

        text = "\n".join(str(msg.content) for msg in injected if msg.role == Role.SYSTEM)
        assert "User often searches the codebase before making changes." in text
        assert "User usually inspects context before making changes." in text
        assert "User usually verifies work before finishing." not in text
        assert "User often verifies changes with terminal-based test commands." not in text

    def test_inject_into_prompt_applies_search_habits_for_chinese_where_to_look_query(self, manager):
        for content, tags in [
            ("User often searches the codebase before making changes.", ["behavior", "workflow", "code_search"]),
            ("User usually inspects context before making changes.", ["behavior", "workflow", "inspection"]),
            ("User usually verifies work before finishing.", ["behavior", "workflow", "verification"]),
            ("User often verifies changes with terminal-based test commands.", ["behavior", "workflow", "terminal_verification"]),
        ]:
            manager.record_behavior_observation(content, tags=tags)
            manager.record_behavior_observation(content, tags=tags)

        injected = manager.inject_into_prompt(
            [
                ChatMessage.system("BASE SYSTEM"),
                ChatMessage.user("先告诉我该从哪里看，不要修改任何东西。"),
            ],
            retrieval_query="先告诉我该从哪里看，不要修改任何东西。",
        )

        text = "\n".join(str(msg.content) for msg in injected if msg.role == Role.SYSTEM)
        assert "User often searches the codebase before making changes." in text
        assert "User usually inspects context before making changes." in text
        assert "User usually verifies work before finishing." not in text
        assert "User often verifies changes with terminal-based test commands." not in text

    def test_inject_into_prompt_respects_short_chinese_no_test_reason_query(self, manager):
        for content, tags in [
            ("User often searches the codebase before making changes.", ["behavior", "workflow", "code_search"]),
            ("User usually inspects context before making changes.", ["behavior", "workflow", "inspection"]),
            ("User usually verifies work before finishing.", ["behavior", "workflow", "verification"]),
            ("User often verifies changes with terminal-based test commands.", ["behavior", "workflow", "terminal_verification"]),
        ]:
            manager.record_behavior_observation(content, tags=tags)
            manager.record_behavior_observation(content, tags=tags)

        injected = manager.inject_into_prompt(
            [
                ChatMessage.system("BASE SYSTEM"),
                ChatMessage.user("不要测试，先告诉我原因。"),
            ],
            retrieval_query="不要测试，先告诉我原因。",
        )

        text = "\n".join(str(msg.content) for msg in injected if msg.role == Role.SYSTEM)
        assert "User often searches the codebase before making changes." not in text
        assert "User usually inspects context before making changes." not in text
        assert "User usually verifies work before finishing." not in text
        assert "User often verifies changes with terminal-based test commands." not in text

    def test_get_activated_memories_prioritizes_profile_preferences(self, manager):
        manager.create_memory(
            "User prefers Chinese responses",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["preference", "language"],
        )
        for idx in range(6):
            time.sleep(0.01)
            manager.create_memory(
                f"Newer always-on note {idx}",
                source=MemorySource.CASCADE,
                trigger=MemoryTrigger.ALWAYS_ON,
                tags=["style"],
            )

        results = manager.get_activated_memories(limit=6)
        contents = [m.content for m in results]

        assert len(contents) == 6
        assert "User prefers Chinese responses" in contents

    def test_get_activated_memories_skips_irrelevant_auto_generated_always_on_notes(self, manager):
        manager.create_memory(
            "User prefers Chinese responses",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["preference", "language"],
        )
        manager.create_memory(
            "Repository keeps API schemas under schemas/api",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["api", "schema"],
        )
        manager.create_memory(
            "Sprint retro template lives in docs/retro-template.md",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["docs", "retro"],
        )

        results = manager.get_activated_memories(
            limit=6,
            query="Explain the pricing page",
        )
        contents = [m.content for m in results]

        assert "User prefers Chinese responses" in contents
        assert "Repository keeps API schemas under schemas/api" not in contents
        assert "Sprint retro template lives in docs/retro-template.md" not in contents

    def test_get_activated_memories_keeps_relevant_auto_generated_always_on_notes(self, manager):
        manager.create_memory(
            "User prefers Chinese responses",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["preference", "language"],
        )
        manager.create_memory(
            "User prefers YAML output for api payload summary",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["preference", "format"],
        )
        manager.create_memory(
            "Sprint retro template lives in docs/retro-template.md",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["docs", "retro"],
        )

        results = manager.get_activated_memories(
            limit=6,
            query="Give me an API payload summary",
        )
        contents = [m.content for m in results]

        assert "User prefers Chinese responses" in contents
        assert "User prefers YAML output for api payload summary" in contents
        assert "Sprint retro template lives in docs/retro-template.md" not in contents

    def test_new_language_preference_replaces_older_conflicting_preference(self, manager):
        old_pref = manager.create_memory(
            "User prefers Chinese responses for product explanations",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["preference", "language"],
        )

        new_pref = manager.create_memory(
            "User prefers English responses for product explanations",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["preference", "language"],
        )

        activated = [m.content for m in manager.get_activated_memories(limit=10)]
        all_memories = [m.content for m in manager.get_all_memories(limit=10)]

        assert new_pref.id == old_pref.id
        assert activated == ["User prefers English responses for product explanations"]
        assert all_memories == ["User prefers English responses for product explanations"]

    def test_contextual_format_preferences_can_coexist(self, manager):
        manager.create_memory(
            "User prefers Markdown bullet points for explanations",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["preference", "format"],
        )
        manager.create_memory(
            "User prefers JSON output for API payload summaries",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["preference", "format"],
        )

        activated = [m.content for m in manager.get_activated_memories(limit=10)]

        assert activated == [
            "User prefers JSON output for API payload summaries",
            "User prefers Markdown bullet points for explanations",
        ]

    def test_contextual_format_preference_replaces_paraphrased_same_scope(self, manager):
        first = manager.create_memory(
            "User prefers JSON output for API payload summaries",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["preference", "format"],
        )
        second = manager.create_memory(
            "User prefers YAML output when discussing API payload summaries",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["preference", "format"],
        )

        activated = [m.content for m in manager.get_activated_memories(limit=10)]

        assert second.id == first.id
        assert activated == ["User prefers YAML output when discussing API payload summaries"]

    def test_status(self, manager):
        manager.create_memory("Status test")
        status = manager.status()
        assert isinstance(status, dict)
        assert "chunk_count" in status or "total_memories" in status or "db_path" in status

    def test_prune(self, manager):
        samples = [
            "Cascade prune sample alpha oranges violin mountain",
            "Cascade prune sample beta circuits lantern bamboo",
            "Cascade prune sample gamma harbor graphite meadow",
            "Cascade prune sample delta prism kettle thunder",
            "Cascade prune sample epsilon marble rocket cedar",
        ]
        for i in range(5):
            manager.create_memory(
                samples[i],
                source=MemorySource.CASCADE,
            )
        count_before = len(manager.get_all_memories())
        pruned = manager.prune(max_count=2)
        count_after = len(manager.get_all_memories())
        assert pruned == 3
        assert count_after == 2
        assert count_after < count_before

    def test_prune_counts_cascade_memories(self, manager):
        for i in range(5):
            manager.create_memory(
                f"Cascade prune sample {i} alpha beta gamma delta {i}",
                source=MemorySource.CASCADE,
            )

        pruned = manager.prune(max_count=2)

        assert pruned == 3
        assert len(manager.get_all_memories()) == 2

    def test_import_file(self, tmp_path, manager):
        """Test importing a text file into memory."""
        test_file = tmp_path / "sample.txt"
        test_file.write_text("This is a test file for memory import.")
        result = manager.import_file(str(test_file))
        assert result is not None

    def test_import_nonexistent_file(self, manager):
        """Importing a nonexistent file should not crash."""
        result = manager.import_file("/nonexistent/path/file.txt")
        # Should return error dict or None
        assert result is None or isinstance(result, dict)

    def test_list_files(self, tmp_path, manager):
        test_file = tmp_path / "indexed.txt"
        test_file.write_text("Indexed file content for memory.")
        manager.import_file(str(test_file))
        files = manager.list_files()
        assert isinstance(files, list)

    def test_memory_to_dict(self, manager):
        mem = manager.create_memory("Dict serialization unique", tags=["test"])
        d = mem.to_dict()
        assert d["content"] == "Dict serialization unique"
        assert "test" in d["tags"]
        assert "id" in d

    def test_memory_from_dict(self, manager):
        from cortex.memory.manager import Memory
        data = {
            "id": "m_test123",
            "content": "From dict",
            "source": "user",
            "trigger": "model_decision",
            "glob_pattern": None,
            "tags": ["restored"],
            "created_at": time.time(),
            "updated_at": time.time(),
            "access_count": 5,
            "last_accessed_at": time.time(),
            "conversation_id": None,
            "metadata": {},
        }
        mem = Memory.from_dict(data)
        assert mem.content == "From dict"
        assert mem.id == "m_test123"
        assert "restored" in mem.tags

    def test_concurrent_create(self, manager):
        """Concurrent memory creation should not crash."""
        errors = []

        def creator(start):
            try:
                for i in range(10):
                    manager.create_memory(f"Thread concurrent {start + i}")
            except Exception as e:
                errors.append(e)

        threads = [
            threading.Thread(target=creator, args=(i * 10,))
            for i in range(3)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors


# ── Arena LayeredMemoryStore Tests ──

from cortex.arena import LayeredMemoryStore, MemoryEntry, ParticipantMemory


class TestLayeredMemoryStore:
    """Tests for the Arena layered memory system."""

    def test_add_entry(self):
        store = LayeredMemoryStore()
        entry = store.add("Test entry content")
        assert entry.content == "Test entry content"
        assert entry.entry_id
        assert len(store.entries) == 1

    def test_add_with_tags(self):
        store = LayeredMemoryStore()
        entry = store.add("Tagged", tags=["important", "code"])
        assert "important" in entry.tags
        assert "code" in entry.tags

    def test_add_with_source_refs(self):
        store = LayeredMemoryStore()
        entry = store.add("Referenced", source_refs=["msg_001", "msg_002"])
        assert "msg_001" in entry.source_refs

    def test_search_basic(self):
        store = LayeredMemoryStore()
        store.add("Python is a programming language")
        store.add("JavaScript runs in browsers")
        store.add("Python machine learning guide")
        hits = store.search("Python programming")
        assert len(hits) > 0
        assert any("Python" in h.text for h in hits)

    def test_search_empty_query_returns_fallback(self):
        store = LayeredMemoryStore()
        store.add("Some content here")
        hits = store.search("")
        assert isinstance(hits, list)

    def test_search_no_match(self):
        store = LayeredMemoryStore()
        store.add("Apple banana cherry")
        hits = store.search("zzzxxyynonsense")
        # Should return fallback hits
        assert isinstance(hits, list)

    def test_auto_digest(self):
        store = LayeredMemoryStore(digest_every=3)
        for i in range(5):
            store.add(f"Entry {i} with unique content about topic {i}")
        assert len(store.digests) >= 1

    def test_digest_contains_entry_ids(self):
        store = LayeredMemoryStore(digest_every=2)
        e1 = store.add("First entry unique")
        e2 = store.add("Second entry unique")
        assert len(store.digests) == 1
        assert e1.entry_id in store.digests[0].entry_ids
        assert e2.entry_id in store.digests[0].entry_ids

    def test_stats(self):
        store = LayeredMemoryStore()
        store.add("Entry one")
        store.add("Entry two")
        stats = store.stats()
        assert stats["entry_count"] == 2
        assert stats["indexed_terms"] > 0

    def test_assemble_context(self):
        store = LayeredMemoryStore()
        store.add("Python tip: use list comprehensions")
        store.add("Python performance: use generators for large data")
        context = store.assemble_context(query="Python performance", char_budget=500, tag="memory")
        assert "<memory>" in context
        assert "</memory>" in context

    def test_assemble_context_empty_store(self):
        store = LayeredMemoryStore()
        context = store.assemble_context(query="anything", char_budget=500, tag="test")
        assert context == ""

    def test_assemble_context_budget_limit(self):
        store = LayeredMemoryStore()
        for i in range(20):
            store.add(f"Long entry number {i} with substantial content about topics and ideas")
        context = store.assemble_context(query="topics", char_budget=100, tag="mem")
        assert len(context) <= 300  # some overhead for tags

    def test_to_dict_and_from_dict(self):
        store = LayeredMemoryStore(digest_every=2)
        store.add("Entry A", tags=["tag1"])
        store.add("Entry B", tags=["tag2"])

        d = store.to_dict()
        restored = LayeredMemoryStore.from_dict(d)
        assert len(restored.entries) == 2
        assert len(restored.digests) == len(store.digests)
        assert restored.entries[0].content == "Entry A"

    def test_from_dict_empty(self):
        store = LayeredMemoryStore.from_dict({})
        assert len(store.entries) == 0
        assert len(store.digests) == 0


class TestParticipantMemory:
    """Tests for the per-participant memory wrapper."""

    def test_add_note(self):
        pm = ParticipantMemory()
        entry = pm.add("Agent learned something")
        assert entry.content == "Agent learned something"

    def test_render(self):
        pm = ParticipantMemory()
        pm.add("Important observation about user preferences")
        rendered = pm.render("user preferences")
        assert "<your_memory>" in rendered

    def test_render_empty(self):
        pm = ParticipantMemory()
        rendered = pm.render("anything")
        assert rendered == ""

    def test_to_list(self):
        pm = ParticipantMemory()
        pm.add("Note 1")
        pm.add("Note 2")
        notes = pm.to_list()
        assert len(notes) == 2
        assert "Note 1" in notes

    def test_stats(self):
        pm = ParticipantMemory()
        pm.add("Test")
        stats = pm.stats()
        assert stats["entry_count"] == 1

    def test_to_dict_from_dict(self):
        pm = ParticipantMemory()
        pm.add("Persisted note", tags=["memory_test"])
        d = pm.to_dict()
        restored = ParticipantMemory.from_dict(d)
        assert len(restored.to_list()) == 1
        assert restored.to_list()[0] == "Persisted note"


# ── MemoryEntry Tests ──

class TestMemoryEntry:
    def test_to_dict(self):
        entry = MemoryEntry(
            entry_id="e1",
            content="test",
            tags=["a", "b"],
            source_refs=["ref1"],
        )
        d = entry.to_dict()
        assert d["entry_id"] == "e1"
        assert d["content"] == "test"
        assert d["tags"] == ["a", "b"]

    def test_from_dict(self):
        data = {
            "entry_id": "e2",
            "content": "from dict",
            "tags": ["restored"],
            "source_refs": [],
            "created_at": 1000.0,
            "metadata": {"key": "val"},
        }
        entry = MemoryEntry.from_dict(data)
        assert entry.content == "from dict"
        assert entry.metadata["key"] == "val"

    def test_from_dict_defaults(self):
        entry = MemoryEntry.from_dict({})
        assert entry.content == ""
        assert entry.tags == []
        assert entry.entry_id  # auto-generated


# ── Function result clearing (LLM prompt) ──


class TestToolResultClearing:
    def test_keeps_all_when_at_most_five_tool_messages(self):
        big = "x" * 5000
        msgs = [
            ChatMessage.assistant(content="a", tool_calls=None),
            *[ChatMessage.tool_result(f"c{i}", big) for i in range(5)],
        ]
        out = compact_tool_results_for_llm(msgs)
        assert [m.content for m in out if m.role == Role.TOOL] == [big] * 5

    def test_discards_oldest_large_tool_payload(self):
        old_big = "o" * 2000
        recent = ["r0", "r1", "r2", "r3", "r4"]
        msgs: list = [ChatMessage.user("hi")]
        for i, t in enumerate([old_big] + recent):
            msgs.append(ChatMessage.tool_result(f"id{i}", t))
        out = compact_tool_results_for_llm(msgs)
        tools = [m for m in out if m.role == Role.TOOL]
        assert "Result discarded" in (tools[0].content or "")
        assert "2000" in (tools[0].content or "")
        for t, expected in zip(tools[1:], recent, strict=True):
            assert t.content == expected

    def test_keeps_short_old_tool_results(self):
        short_old = "y" * TOOL_RESULT_CLEAR_MAX_CHARS
        recent = ["a", "b", "c", "d", "e"]
        msgs = [ChatMessage.tool_result("id0", short_old)] + [
            ChatMessage.tool_result(f"id{i + 1}", t) for i, t in enumerate(recent)
        ]
        out = compact_tool_results_for_llm(msgs)
        tools = [m for m in out if m.role == Role.TOOL]
        assert tools[0].content == short_old
        assert all(t.content == e for t, e in zip(tools[1:], recent, strict=True))

    def test_over_threshold_cleared_only_when_not_in_recent_five(self):
        over = "z" * (TOOL_RESULT_CLEAR_MAX_CHARS + 1)
        msgs = [
            ChatMessage.tool_result("old", over),
            *[ChatMessage.tool_result(f"r{i}", "ok") for i in range(5)],
        ]
        out = compact_tool_results_for_llm(msgs)
        tools = [m for m in out if m.role == Role.TOOL]
        assert "Result discarded" in (tools[0].content or "")
        assert str(TOOL_RESULT_CLEAR_MAX_CHARS + 1) in (tools[0].content or "")

    def test_exactly_max_chars_not_cleared_when_old(self):
        at_limit = "z" * TOOL_RESULT_CLEAR_MAX_CHARS
        msgs = [
            ChatMessage.tool_result("old", at_limit),
            *[ChatMessage.tool_result(f"r{i}", "ok") for i in range(5)],
        ]
        out = compact_tool_results_for_llm(msgs)
        tools = [m for m in out if m.role == Role.TOOL]
        assert tools[0].content == at_limit


# ── Session Core Memory extractor ──


class TestSessionMemoryExtractor:
    """Passive extraction into Core Memory (cortex.memory.extractor)."""

    @pytest.mark.parametrize(
        ("fact", "expected_block"),
        [
            ("User prefers Chinese responses", "human"),
            ("Please be concise.", "human"),
            ("Use bullet points.", "human"),
            ("Preferred language is Chinese.", "human"),
            ("The format is markdown.", "human"),
            ("Project prefers uv for Python environments", "project"),
            ("Please use uv for repo tooling.", "project"),
            ("Use uv for project tooling.", "project"),
            ("Code style is black.", "project"),
            ("The output format is JSON.", "project"),
        ],
    )
    def test_target_core_block_case_matrix(self, fact, expected_block):
        from cortex.memory.extractor import _target_core_block

        assert _target_core_block(fact) == expected_block

    @pytest.mark.parametrize(
        ("messages", "should_signal"),
        [
            ([ChatMessage.user("Use bullets.")], True),
            ([ChatMessage.user("Format is markdown.")], True),
            ([ChatMessage.user("The output format is JSON.")], True),
            ([ChatMessage.assistant("OK"), ChatMessage.user("Use bullets.")], True),
            ([ChatMessage.user("What format is this file?")], False),
            ([ChatMessage.user("hi")], False),
        ],
    )
    def test_preference_signal_short_log_case_matrix(self, messages, should_signal):
        from cortex.memory.extractor import (
            _preference_signal_in_log,
            format_messages_for_extraction,
        )

        rendered = format_messages_for_extraction(messages)
        if should_signal:
            assert _preference_signal_in_log(rendered) is True
        else:
            assert _preference_signal_in_log(rendered) is False

    def test_format_messages_for_extraction(self):
        from cortex.memory.extractor import format_messages_for_extraction

        msgs = [
            ChatMessage.user("Run tests"),
            ChatMessage.assistant("OK"),
        ]
        text = format_messages_for_extraction(msgs)
        assert "USER" in text
        assert "Run tests" in text

    def test_is_none_response(self):
        from cortex.memory.extractor import _is_none_response

        assert _is_none_response("NONE")
        assert _is_none_response("none.\nextra")
        assert not _is_none_response("Use pytest -q for quiet runs.")

    def test_extract_skips_when_llm_returns_none(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.llm.client import CompletionResult
        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("NONE"),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [ChatMessage.user("hi")],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert not (core.get_block("project") or "").strip()

    def test_extract_appends_fact(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        from cortex.llm.client import CompletionResult

        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant(
                    "The API server must run on PORT from .env."
                ),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [
                    ChatMessage.user(
                        "We fixed the API server: it must read PORT from the workspace .env file."
                    )
                ],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "PORT" in (core.get_block("project") or "")

    def test_extract_user_preference_to_human_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("User prefers Chinese responses"),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [
                    ChatMessage.user(
                        "Please always answer in Chinese in future replies."
                    )
                ],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "Chinese" in (core.get_block("human") or "")
        assert not (core.get_block("project") or "").strip()

    def test_extract_short_user_preference_still_persists(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("User prefers Chinese responses"),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [ChatMessage.user("Answer in Chinese.")],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "Chinese" in (core.get_block("human") or "")

    def test_extract_project_preference_stays_in_project_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant(
                    "Project prefers uv for Python environments"
                ),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [
                    ChatMessage.user(
                        "In this repo, prefer uv instead of pip for Python environments."
                    )
                ],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "uv" in (core.get_block("project") or "")
        assert not (core.get_block("human") or "").strip()

    def test_extract_imperative_user_preference_to_human_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("Always answer in Chinese."),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [ChatMessage.user("Please use Chinese for replies.")],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "Chinese" in (core.get_block("human") or "")
        assert not (core.get_block("project") or "").strip()

    def test_extract_short_concise_preference_to_human_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("Please be concise."),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [ChatMessage.user("Please be concise.")],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "concise" in (core.get_block("human") or "").lower()
        assert not (core.get_block("project") or "").strip()

    def test_extract_repo_imperative_preference_stays_in_project_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant(
                    "Please use uv in this repository."
                ),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [ChatMessage.user("Please use uv in this repository.")],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "repository" in (core.get_block("project") or "").lower()
        assert not (core.get_block("human") or "").strip()

    def test_extract_generic_use_preference_to_human_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("Please use bullet points."),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [ChatMessage.user("Please use bullet points.")],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "bullet points" in (core.get_block("human") or "").lower()
        assert not (core.get_block("project") or "").strip()

    def test_extract_bare_use_preference_to_human_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("Use bullet points."),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [ChatMessage.user("Use bullet points.")],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "bullet points" in (core.get_block("human") or "").lower()
        assert not (core.get_block("project") or "").strip()

    def test_extract_bare_use_preference_after_short_reply_to_human_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import (
            extract_session_memories,
            format_messages_for_extraction,
        )
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("Use bullet points."),
                model="x",
            )
        )
        messages = [
            ChatMessage.assistant("OK"),
            ChatMessage.user("Use bullets."),
        ]
        assert len(format_messages_for_extraction(messages).strip()) < 40

        async def _go():
            await extract_session_memories(
                messages,
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "bullet points" in (core.get_block("human") or "").lower()
        assert not (core.get_block("project") or "").strip()

    def test_extract_user_subject_with_project_terms_to_human_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant(
                    "User prefers project updates in Chinese."
                ),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [ChatMessage.user("Please keep project updates in Chinese.")],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "project updates" in (core.get_block("human") or "").lower()
        assert not (core.get_block("project") or "").strip()

    def test_extract_declarative_language_preference_to_human_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("Preferred language is Chinese."),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [ChatMessage.user("Please answer in Chinese.")],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "preferred language" in (core.get_block("human") or "").lower()
        assert not (core.get_block("project") or "").strip()

    def test_extract_declarative_response_format_to_human_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("Response format is bullet points."),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [ChatMessage.user("Please use bullet points.")],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "response format" in (core.get_block("human") or "").lower()
        assert not (core.get_block("project") or "").strip()

    def test_extract_project_updates_language_preference_to_human_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant(
                    "Please keep the project updates in Chinese."
                ),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [ChatMessage.user("Please keep the project updates in Chinese.")],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "project updates" in (core.get_block("human") or "").lower()
        assert not (core.get_block("project") or "").strip()

    def test_extract_repo_tooling_preference_stays_in_project_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("Please use uv for repo tooling."),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [ChatMessage.user("Please use uv for repo tooling.")],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "repo tooling" in (core.get_block("project") or "").lower()
        assert not (core.get_block("human") or "").strip()

    def test_extract_project_tooling_preference_stays_in_project_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("Use uv for project tooling."),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [ChatMessage.user("Please use uv for project tooling.")],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "project tooling" in (core.get_block("project") or "").lower()
        assert not (core.get_block("human") or "").strip()

    def test_extract_project_scripts_preference_stays_in_project_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("Use the project scripts for setup."),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [ChatMessage.user("Use the project scripts for setup.")],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "project scripts" in (core.get_block("project") or "").lower()
        assert not (core.get_block("human") or "").strip()

    def test_extract_project_style_summary_stays_in_project_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("Project style is black."),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [ChatMessage.user("Please use black formatting in this repo.")],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "project style" in (core.get_block("project") or "").lower()
        assert not (core.get_block("human") or "").strip()

    def test_extract_project_response_format_summary_stays_in_project_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant(
                    "The project response format is markdown."
                ),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [ChatMessage.user("Please document repo conventions in markdown.")],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "response format" in (core.get_block("project") or "").lower()
        assert not (core.get_block("human") or "").strip()

    def test_extract_bare_format_summary_to_human_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import (
            extract_session_memories,
            format_messages_for_extraction,
        )
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("Format is markdown."),
                model="x",
            )
        )
        messages = [ChatMessage.user("Format is markdown.")]
        assert len(format_messages_for_extraction(messages).strip()) < 40

        async def _go():
            await extract_session_memories(
                messages,
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "format is markdown" in (core.get_block("human") or "").lower()
        assert not (core.get_block("project") or "").strip()

    def test_short_format_question_skips_extractor_call(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import (
            extract_session_memories,
            format_messages_for_extraction,
        )
        from cortex.memory.manager import MemoryManager

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock()
        messages = [ChatMessage.user("What format is this file?")]
        assert len(format_messages_for_extraction(messages).strip()) < 40

        async def _go():
            await extract_session_memories(
                messages,
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        mock_llm.request_chat_completion_async.assert_not_awaited()
        assert not (core.get_block("human") or "").strip()
        assert not (core.get_block("project") or "").strip()

    def test_extract_code_style_summary_stays_in_project_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("Code style is black."),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [ChatMessage.user("Please use black for code style.")],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "code style" in (core.get_block("project") or "").lower()
        assert not (core.get_block("human") or "").strip()

    def test_extract_output_format_summary_stays_in_project_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import (
            extract_session_memories,
            format_messages_for_extraction,
        )
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("Output format is JSON."),
                model="x",
            )
        )
        messages = [ChatMessage.user("Output format is JSON.")]
        assert len(format_messages_for_extraction(messages).strip()) < 40

        async def _go():
            await extract_session_memories(
                messages,
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "output format" in (core.get_block("project") or "").lower()
        assert not (core.get_block("human") or "").strip()

    def test_extract_the_output_format_summary_stays_in_project_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import (
            extract_session_memories,
            format_messages_for_extraction,
        )
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("The output format is JSON."),
                model="x",
            )
        )
        messages = [ChatMessage.user("The output format is JSON.")]
        assert len(format_messages_for_extraction(messages).strip()) < 40

        async def _go():
            await extract_session_memories(
                messages,
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "output format" in (core.get_block("project") or "").lower()
        assert not (core.get_block("human") or "").strip()

    def test_extract_the_format_summary_to_human_block(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        mm = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("The format is markdown."),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [ChatMessage.user("The format is markdown.")],
                mm,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert "format is markdown" in (core.get_block("human") or "").lower()
        assert not (core.get_block("project") or "").strip()


class TestAutoSummarizePolicy:
    def test_auto_summarize_promotes_user_preference_to_always_on(self, tmp_path):
        from cortex.llm.client import CompletionResult
        from cortex.memory.manager import MemoryManager

        class MockLLM:
            def request_chat_completion(self, **kwargs):
                return CompletionResult(
                    message=ChatMessage.assistant(
                        '[{"content":"User prefers Chinese responses","tags":["preference","language"]}]'
                    ),
                    model="x",
                )

        manager = MemoryManager(db_path=str(tmp_path / "test_memory.db"))
        created = manager.auto_summarize_conversation(
            conversation_text=(
                "User: Please answer in Chinese. "
                "Assistant: I will keep future answers in Chinese and concise."
            )
            * 3,
            llm_client=MockLLM(),
            model="cheap-model",
        )

        assert len(created) == 1
        assert created[0].trigger == MemoryTrigger.ALWAYS_ON
        assert [m.content for m in manager.get_activated_memories()] == [
            "User prefers Chinese responses"
        ]

    def test_auto_summarize_scopes_created_memories_to_conversation(self, tmp_path):
        from cortex.llm.client import CompletionResult
        from cortex.memory.manager import MemoryManager

        class MockLLM:
            def request_chat_completion(self, **kwargs):
                return CompletionResult(
                    message=ChatMessage.assistant(
                        '[{"content":"Temporary migration keeps schemas under tmp/demo-schemas","tags":["migration","schema"]}]'
                    ),
                    model="x",
                )

        manager = MemoryManager(db_path=str(tmp_path / "test_memory.db"))
        created = manager.auto_summarize_conversation(
            conversation_text=(
                "User: Remember this for the migration only. "
                "Assistant: I will keep the schema path in mind for this conversation."
            )
            * 3,
            llm_client=MockLLM(),
            model="cheap-model",
            conversation_id="conv-migration",
        )

        assert len(created) == 1
        assert created[0].conversation_id == "conv-migration"
        assert [m.content for m in manager.search_memories("tmp/demo-schemas", conversation_id="conv-migration")] == [
            "Temporary migration keeps schemas under tmp/demo-schemas"
        ]
        assert manager.search_memories("tmp/demo-schemas", conversation_id="conv-other") == []

    def test_auto_summarize_keeps_user_preferences_global_across_sessions(self, tmp_path):
        from cortex.llm.client import CompletionResult
        from cortex.memory.manager import MemoryManager

        class MockLLM:
            def request_chat_completion(self, **kwargs):
                return CompletionResult(
                    message=ChatMessage.assistant(
                        '[{"content":"User prefers Chinese responses for product explanations","tags":["preference","language"]}]'
                    ),
                    model="x",
                )

        manager = MemoryManager(db_path=str(tmp_path / "test_memory.db"))
        created = manager.auto_summarize_conversation(
            conversation_text=(
                "User: Please keep future product explanations in Chinese and concise. "
                "Assistant: I will keep that preference around for future product explanations."
            )
            * 3,
            llm_client=MockLLM(),
            model="cheap-model",
            conversation_id="conv-preference",
        )

        assert len(created) == 1
        assert created[0].trigger == MemoryTrigger.ALWAYS_ON
        assert created[0].conversation_id is None
        assert [m.content for m in manager.get_activated_memories(conversation_id="conv-other")] == [
            "User prefers Chinese responses for product explanations"
        ]

    def test_auto_summarize_keeps_session_only_preference_scoped_even_if_summary_overgeneralizes(self, tmp_path):
        from cortex.llm.client import CompletionResult
        from cortex.memory.manager import MemoryManager

        class MockLLM:
            def request_chat_completion(self, **kwargs):
                return CompletionResult(
                    message=ChatMessage.assistant(
                        '[{"content":"User prefers Chinese responses","tags":["preference","language"]}]'
                    ),
                    model="x",
                )

        manager = MemoryManager(db_path=str(tmp_path / "test_memory.db"))
        created = manager.auto_summarize_conversation(
            conversation_text=(
                "User: For this migration only, please answer in Chinese. "
                "Assistant: I will keep that in mind only for this migration session. "
                "User: This is temporary and should not become my long-term default. "
                "Assistant: Understood, I will not keep it beyond this migration."
            ),
            llm_client=MockLLM(),
            model="cheap-model",
            conversation_id="conv-migration",
        )

        assert len(created) == 1
        assert created[0].trigger == MemoryTrigger.ALWAYS_ON
        assert created[0].conversation_id == "conv-migration"
        assert manager.get_activated_memories(conversation_id="conv-other") == []


class TestImmediatePreferenceCapture:
    def test_store_immediate_user_preference_captures_chinese_future_global_preference(self, tmp_path):
        from cortex.memory.extractor import store_immediate_user_preference
        from cortex.memory.manager import MemoryManager

        manager = MemoryManager(db_path=str(tmp_path / "test_memory.db"))

        captured = store_immediate_user_preference(
            [ChatMessage.user("以后都用中文。")],
            manager,
            conversation_id="conv-cn-future",
        )

        assert captured is True
        memories = manager.get_all_memories(limit=10)
        assert [m.content for m in memories] == ["User prefers Chinese responses"]
        assert memories[0].conversation_id is None

    def test_store_immediate_user_preference_captures_chinese_future_concise_preference(self, tmp_path):
        from cortex.memory.extractor import store_immediate_user_preference
        from cortex.memory.manager import MemoryManager

        manager = MemoryManager(db_path=str(tmp_path / "test_memory.db"))

        captured = store_immediate_user_preference(
            [ChatMessage.user("之后请尽量简洁一点。")],
            manager,
            conversation_id="conv-cn-future",
        )

        assert captured is True
        memories = manager.get_all_memories(limit=10)
        assert [m.content for m in memories] == ["User prefers concise responses"]
        assert memories[0].conversation_id is None

    def test_store_immediate_user_preference_captures_chinese_future_contextual_format_preference(self, tmp_path):
        from cortex.memory.extractor import store_immediate_user_preference
        from cortex.memory.manager import MemoryManager

        manager = MemoryManager(db_path=str(tmp_path / "test_memory.db"))

        captured = store_immediate_user_preference(
            [ChatMessage.user("以后 API payload summary 都用 YAML。")],
            manager,
            conversation_id="conv-cn-future",
        )

        assert captured is True
        memories = manager.get_all_memories(limit=10)
        assert len(memories) == 1
        assert memories[0].content.lower() == "user prefers yaml output for api payload summary"
        assert memories[0].conversation_id is None

    def test_store_immediate_user_preference_captures_colloquial_chinese_session_preference(self, tmp_path):
        from cortex.memory.extractor import store_immediate_user_preference
        from cortex.memory.manager import MemoryManager

        manager = MemoryManager(db_path=str(tmp_path / "test_memory.db"))

        captured = store_immediate_user_preference(
            [ChatMessage.user("这次先用中文。")],
            manager,
            conversation_id="conv-cn-temp",
        )

        assert captured is True
        memories = manager.get_all_memories(limit=10)
        assert [m.content for m in memories] == ["User prefers Chinese responses"]
        assert memories[0].conversation_id == "conv-cn-temp"

    def test_store_immediate_user_preference_captures_temporary_chinese_phrase(self, tmp_path):
        from cortex.memory.extractor import store_immediate_user_preference
        from cortex.memory.manager import MemoryManager

        manager = MemoryManager(db_path=str(tmp_path / "test_memory.db"))

        captured = store_immediate_user_preference(
            [ChatMessage.user("暂时用中文。")],
            manager,
            conversation_id="conv-cn-temp",
        )

        assert captured is True
        memories = manager.get_all_memories(limit=10)
        assert [m.content for m in memories] == ["User prefers Chinese responses"]
        assert memories[0].conversation_id == "conv-cn-temp"

    def test_extract_session_memories_skips_colloquial_chinese_temporary_preference(self, tmp_path):
        import asyncio
        from unittest.mock import AsyncMock

        from cortex.memory.core_memory import CoreMemory
        from cortex.memory.extractor import extract_session_memories
        from cortex.memory.manager import MemoryManager
        from cortex.llm.client import CompletionResult

        core_path = tmp_path / "core.json"
        core = CoreMemory(storage_path=str(core_path))
        manager = MemoryManager(db_path=None, core_memory=core)

        mock_llm = AsyncMock()
        mock_llm.request_chat_completion_async = AsyncMock(
            return_value=CompletionResult(
                message=ChatMessage.assistant("User prefers Chinese responses"),
                model="x",
            )
        )

        async def _go():
            await extract_session_memories(
                [ChatMessage.user("这次先用中文。")],
                manager,
                llm_client=mock_llm,
                model="cheap-model",
            )

        asyncio.run(_go())
        assert not (core.get_block("human") or "").strip()
        assert not (core.get_block("project") or "").strip()


class TestBehaviorMemory:
    def test_derive_behavior_observations_extracts_general_workflow_habits(self):
        from cortex.memory.extractor import derive_behavior_observations
        from cortex.trajectory import CortexTrajectory

        trajectory = CortexTrajectory()

        user_step = trajectory.create_step(
            step_type=StepType.USER_INPUT,
            source=StepSource.USER_EXPLICIT,
        )
        user_step.output = "Update the calculator and verify it."
        user_step.mark_done(user_step.output)

        inspect_step = trajectory.create_step(
            step_type=StepType.VIEW_FILE,
            source=StepSource.MODEL,
            tool_call=ToolCall.create(
                "view_file",
                {"AbsolutePath": "/tmp/project/src/calculator.py"},
            ),
        )
        inspect_step.mark_done("calculator source")

        edit_step = trajectory.create_step(
            step_type=StepType.WRITE_TO_FILE,
            source=StepSource.MODEL,
            tool_call=ToolCall.create(
                "write_to_file",
                {
                    "TargetFile": "/tmp/project/src/calculator.py",
                    "CodeContent": "VALUE = 2\n",
                    "Overwrite": True,
                },
            ),
        )
        edit_step.mark_done("file updated")

        verify_step = trajectory.create_step(
            step_type=StepType.RUN_COMMAND,
            source=StepSource.MODEL,
            tool_call=ToolCall.create(
                "run_command",
                {
                    "CommandLine": "pytest -q /tmp/project/tests/test_calculator.py",
                    "Cwd": "/tmp/project",
                },
            ),
        )
        verify_step.mark_done("1 passed")

        finish_step = trajectory.create_step(
            step_type=StepType.FINISH,
            source=StepSource.MODEL,
            tool_call=ToolCall.create("finish", {"Message": "Done."}),
        )
        finish_step.mark_done("Done.")

        observations = derive_behavior_observations(trajectory)
        contents = [content for content, _ in observations]

        assert "User usually inspects context before making changes." in contents
        assert "User usually verifies work before finishing." in contents
        assert "User often works through multi-step tool-assisted workflows." in contents
        assert all("/tmp/project" not in content for content in contents)
        assert all("pytest -q" not in content for content in contents)

    def test_derive_behavior_observations_extracts_search_and_terminal_verification_habits(self):
        from cortex.memory.extractor import derive_behavior_observations
        from cortex.trajectory import CortexTrajectory

        trajectory = CortexTrajectory()

        user_step = trajectory.create_step(
            step_type=StepType.USER_INPUT,
            source=StepSource.USER_EXPLICIT,
        )
        user_step.output = "Find the bug, patch it, and verify the fix."
        user_step.mark_done(user_step.output)

        search_step = trajectory.create_step(
            step_type=StepType.GREP_SEARCH,
            source=StepSource.MODEL,
            tool_call=ToolCall.create(
                "grep_search",
                {"Query": "calculate_total", "SearchPath": "/tmp/project"},
            ),
        )
        search_step.mark_done("found usage")

        edit_step = trajectory.create_step(
            step_type=StepType.WRITE_TO_FILE,
            source=StepSource.MODEL,
            tool_call=ToolCall.create(
                "write_to_file",
                {
                    "TargetFile": "/tmp/project/src/calculator.py",
                    "CodeContent": "VALUE = 2\n",
                    "Overwrite": True,
                },
            ),
        )
        edit_step.mark_done("file updated")

        verify_step = trajectory.create_step(
            step_type=StepType.RUN_COMMAND,
            source=StepSource.MODEL,
            tool_call=ToolCall.create(
                "run_command",
                {
                    "CommandLine": "pytest -q /tmp/project/tests/test_calculator.py",
                    "Cwd": "/tmp/project",
                },
            ),
        )
        verify_step.mark_done("1 passed")

        observations = derive_behavior_observations(trajectory)
        contents = [content for content, _ in observations]

        assert "User often searches the codebase before making changes." in contents
        assert "User often verifies changes with terminal-based test commands." in contents

    def test_derive_behavior_observations_ignores_non_test_terminal_commands(self):
        from cortex.memory.extractor import derive_behavior_observations
        from cortex.trajectory import CortexTrajectory

        trajectory = CortexTrajectory()

        user_step = trajectory.create_step(
            step_type=StepType.USER_INPUT,
            source=StepSource.USER_EXPLICIT,
        )
        user_step.output = "Update the file quickly."
        user_step.mark_done(user_step.output)

        edit_step = trajectory.create_step(
            step_type=StepType.WRITE_TO_FILE,
            source=StepSource.MODEL,
            tool_call=ToolCall.create(
                "write_to_file",
                {
                    "TargetFile": "/tmp/project/src/calculator.py",
                    "CodeContent": "VALUE = 2\n",
                    "Overwrite": True,
                },
            ),
        )
        edit_step.mark_done("file updated")

        command_step = trajectory.create_step(
            step_type=StepType.RUN_COMMAND,
            source=StepSource.MODEL,
            tool_call=ToolCall.create(
                "run_command",
                {
                    "CommandLine": "python /tmp/project/scripts/report.py",
                    "Cwd": "/tmp/project",
                },
            ),
        )
        command_step.mark_done("report generated")

        observations = derive_behavior_observations(trajectory)
        contents = [content for content, _ in observations]

        assert "User often verifies changes with terminal-based test commands." not in contents

    def test_record_behavior_observation_promotes_after_repeated_evidence(self, tmp_path):
        from cortex.memory.manager import MemoryManager

        manager = MemoryManager(db_path=str(tmp_path / "test_memory.db"))

        first = manager.record_behavior_observation(
            "User usually verifies work before finishing.",
            tags=["behavior", "workflow", "verification"],
        )
        second = manager.record_behavior_observation(
            "User usually verifies work before finishing.",
            tags=["behavior", "workflow", "verification"],
        )

        assert first.id == second.id
        stored = manager.get_memory(first.id)
        assert stored is not None
        assert stored.trigger == MemoryTrigger.ALWAYS_ON
        assert stored.metadata["behavior_observations"] == 2
        assert stored.metadata["behavior_kind"] == "workflow_habit"

    def test_derive_behavior_observations_ignores_inspect_only_sessions(self):
        from cortex.memory.extractor import derive_behavior_observations
        from cortex.trajectory import CortexTrajectory

        trajectory = CortexTrajectory()

        user_step = trajectory.create_step(
            step_type=StepType.USER_INPUT,
            source=StepSource.USER_EXPLICIT,
        )
        user_step.output = "Read the file and summarize it."
        user_step.mark_done(user_step.output)

        inspect_step = trajectory.create_step(
            step_type=StepType.VIEW_FILE,
            source=StepSource.MODEL,
            tool_call=ToolCall.create(
                "view_file",
                {"AbsolutePath": "/tmp/project/src/calculator.py"},
            ),
        )
        inspect_step.mark_done("calculator source")

        finish_step = trajectory.create_step(
            step_type=StepType.FINISH,
            source=StepSource.MODEL,
            tool_call=ToolCall.create("finish", {"Message": "Done."}),
        )
        finish_step.mark_done("Done.")

        assert derive_behavior_observations(trajectory) == []

    def test_behavior_habits_rank_above_generic_always_on_notes(self, tmp_path):
        from cortex.memory.manager import MemoryManager

        manager = MemoryManager(db_path=str(tmp_path / "test_memory.db"))
        manager.record_behavior_observation(
            "User usually verifies work before finishing.",
            tags=["behavior", "workflow", "verification"],
        )
        manager.record_behavior_observation(
            "User usually verifies work before finishing.",
            tags=["behavior", "workflow", "verification"],
        )
        manager.record_behavior_observation(
            "User usually inspects context before making changes.",
            tags=["behavior", "workflow", "inspection"],
        )
        manager.record_behavior_observation(
            "User usually inspects context before making changes.",
            tags=["behavior", "workflow", "inspection"],
        )
        for idx in range(8):
            manager.create_memory(
                f"Recent note {idx}",
                trigger=MemoryTrigger.ALWAYS_ON,
                tags=["note"],
            )

        activated = [m.content for m in manager.get_activated_memories(limit=4)]

        assert "User usually verifies work before finishing." in activated
        assert "User usually inspects context before making changes." in activated

    def test_generic_multi_step_behavior_needs_more_evidence_before_always_on(self, tmp_path):
        from cortex.memory.manager import MemoryManager

        manager = MemoryManager(db_path=str(tmp_path / "test_memory.db"))
        manager.record_behavior_observation(
            "User often works through multi-step tool-assisted workflows.",
            tags=["behavior", "workflow", "multi_step"],
        )
        stored = manager.record_behavior_observation(
            "User often works through multi-step tool-assisted workflows.",
            tags=["behavior", "workflow", "multi_step"],
        )

        assert stored.trigger == MemoryTrigger.MODEL_DECISION
        assert stored.metadata["behavior_observations"] == 2


class TestQuestionObservationExtraction:
    def test_derive_question_observations_captures_runtime_recall_validation_and_ux(self):
        from cortex.memory.extractor import derive_question_observations
        from cortex.trajectory import CortexTrajectory

        trajectory = CortexTrajectory()
        for text in [
            "关键不是总结，关键是能不能调用起来，而不是每次都放进去。",
            "不要停留在 pytest 绿了，最最重要的是实际测试。",
            "用户的体验好是最最最重要的，我们的目标是长期记忆，让用户感知到好用。",
        ]:
            user_step = trajectory.create_step(
                step_type=StepType.USER_INPUT,
                source=StepSource.USER_EXPLICIT,
            )
            user_step.output = text
            user_step.mark_done(text)

        observations = derive_question_observations(trajectory)
        contents = [content for content, _ in observations]

        assert (
            "User repeatedly asks whether memory is actually recalled at the right moment, not just stored."
            in contents
        )
        assert (
            "User asks for real-world validation instead of relying on synthetic test-only confidence."
            in contents
        )
        assert (
            "User is focused on whether long-term memory makes the product feel better with continued use."
            in contents
        )

    def test_derive_question_observations_captures_reason_first_pattern(self):
        from cortex.memory.extractor import derive_question_observations
        from cortex.trajectory import CortexTrajectory

        trajectory = CortexTrajectory()
        for text in [
            "不要测试，先告诉我原因。",
            "先解释为什么会这样，再决定怎么修。",
        ]:
            user_step = trajectory.create_step(
                step_type=StepType.USER_INPUT,
                source=StepSource.USER_EXPLICIT,
            )
            user_step.output = text
            user_step.mark_done(text)

        observations = derive_question_observations(trajectory)
        contents = [content for content, _ in observations]

        assert (
            "User often asks for reasons and root-cause explanations before settling on a fix."
            in contents
        )

    def test_record_question_observation_promotes_after_repeated_evidence(self, tmp_path):
        from cortex.memory.manager import MemoryManager

        manager = MemoryManager(db_path=str(tmp_path / "test_memory.db"))

        first = manager.record_question_observation(
            "User asks for real-world validation instead of relying on synthetic test-only confidence.",
            tags=["user_goal", "testing", "validation", "real"],
        )
        second = manager.record_question_observation(
            "User asks for real-world validation instead of relying on synthetic test-only confidence.",
            tags=["user_goal", "testing", "validation", "real"],
        )

        assert first.id == second.id
        stored = manager.get_memory(first.id)
        assert stored is not None
        assert stored.trigger == MemoryTrigger.ALWAYS_ON
        assert stored.metadata["question_observations"] == 2
        assert stored.metadata["question_kind"] == "user_focus"


class TestMemoryRuntimeWiring:
    def test_build_memory_manager_disables_embeddings_without_api_key(self, tmp_path, monkeypatch):
        from cortex.config import CascadeConfig
        from cortex.memory.runtime import build_memory_manager

        monkeypatch.delenv("EMBEDDING_API_KEY", raising=False)
        monkeypatch.delenv("SILICON_API_KEY", raising=False)

        config = CascadeConfig()
        config.workspace_paths = [str(tmp_path)]
        config.checkpoint_enabled = False

        manager = build_memory_manager(config)
        status = manager.status()
        created = manager.create_memory(
            "Repository keeps API schemas under schemas/api",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
        )

        assert created.content == "Repository keeps API schemas under schemas/api"
        assert "embedding" not in status


class TestMemorySearchEntrypoints:
    @pytest.mark.parametrize(
        "query",
        [
            "Where do we store interface definitions?",
            "Where are the schema files?",
            "Where are request and response models stored?",
        ],
    )
    def test_search_memories_expands_common_schema_paraphrases(self, tmp_path, query):
        from cortex.memory.manager import MemoryManager

        mm = MemoryManager(db_path=str(tmp_path / "test_memory.db"))
        mm.create_memory(
            "Repository keeps API schemas under schemas/api",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            tags=["schema", "api"],
        )

        results = mm.search_memories(query, limit=3, include_manual=False)

        assert [m.content for m in results] == [
            "Repository keeps API schemas under schemas/api"
        ]

    def test_search_memories_supports_common_chinese_schema_query(self, tmp_path):
        from cortex.memory.manager import MemoryManager

        mm = MemoryManager(db_path=str(tmp_path / "test_memory.db"))
        mm.create_memory(
            "Repository keeps API schemas under schemas/api",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            tags=["schema", "api"],
        )

        results = mm.search_memories("接口定义放在哪个目录？", limit=3, include_manual=False)

        assert [m.content for m in results] == [
            "Repository keeps API schemas under schemas/api"
        ]

    def test_search_memories_supports_chinese_runtime_recall_question_query(self, tmp_path):
        from cortex.memory.manager import MemoryManager

        mm = MemoryManager(db_path=str(tmp_path / "test_memory.db"))
        mm.create_memory(
            "User repeatedly asks whether memory is actually recalled at the right moment, not just stored.",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            tags=["question_pattern", "memory", "recall"],
        )

        results = mm.search_memories(
            "关键是 memory 能不能被召回，而不是只存着。",
            limit=3,
            include_manual=False,
        )

        assert [m.content for m in results] == [
            "User repeatedly asks whether memory is actually recalled at the right moment, not just stored."
        ]

    def test_search_memories_supports_chinese_question_intent_query(self, tmp_path):
        from cortex.memory.manager import MemoryManager

        mm = MemoryManager(db_path=str(tmp_path / "test_memory.db"))
        mm.create_memory(
            "User wants memory to retain repeated question themes and the intent behind them.",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            tags=["user_goal", "memory", "questions", "intent"],
        )

        results = mm.search_memories(
            "记录我问了哪些问题和背后的意图。",
            limit=3,
            include_manual=False,
        )

        assert [m.content for m in results] == [
            "User wants memory to retain repeated question themes and the intent behind them."
        ]

    def test_search_memories_reranks_relevant_schema_memory_above_noise(self, tmp_path):
        from cortex.memory.manager import MemoryManager

        mm = MemoryManager(db_path=str(tmp_path / "test_memory.db"))
        mm.create_memory(
            "Repository keeps API schemas under schemas/api",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            tags=["schema", "api"],
        )
        mm.create_memory(
            "Analytics models live in warehouse/models",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            tags=["analytics", "models"],
        )
        mm.create_memory(
            "Pricing spec lives in docs/pricing-spec.md",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            tags=["pricing", "spec"],
        )

        results = mm.search_memories(
            "Where are request and response models stored?",
            limit=3,
            include_manual=False,
        )

        assert results[0].content == "Repository keeps API schemas under schemas/api"

    def test_memory_search_tool_uses_execution_scope(self, tmp_path):
        from cortex.memory.manager import MemoryManager

        mm = MemoryManager(db_path=str(tmp_path / "test_memory.db"))
        mm.create_memory(
            "Conversation one remembers backend workflow",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            conversation_id="conv1",
        )
        mm.create_memory(
            "Conversation two remembers frontend workflow",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            conversation_id="conv2",
        )

        tool = MemorySearchTool()
        ctx = ExecutionContext(memory_manager=mm)
        ctx.metadata["conversation_id"] = "conv1"
        result = tool.execute({"Query": "workflow", "Limit": 5}, ctx)

        assert "Conversation one remembers backend workflow" in result.output
        assert "Conversation two remembers frontend workflow" not in result.output

    def test_memory_search_route_accepts_scope_filters(self, tmp_path):
        from routes.memories import router
        from cortex.memory.manager import MemoryManager

        app = FastAPI()
        app.include_router(router)
        mm = MemoryManager(db_path=str(tmp_path / "test_memory.db"))
        app.state.memory_manager = mm

        mm.create_memory(
            "Conversation one route memory",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            conversation_id="conv1",
        )
        mm.create_memory(
            "Conversation two route memory",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            conversation_id="conv2",
        )

        client = TestClient(app)
        response = client.get(
            "/v1/memories/search",
            params={"q": "route memory", "conversation_id": "conv1"},
        )

        assert response.status_code == 200
        payload = response.json()
        assert [item["content"] for item in payload["data"]] == [
            "Conversation one route memory"
        ]

    def test_memory_search_route_passes_active_files_to_glob_scope(self, tmp_path):
        from routes.memories import router
        from cortex.memory.manager import MemoryManager

        app = FastAPI()
        app.include_router(router)
        mm = MemoryManager(db_path=str(tmp_path / "test_memory.db"))
        app.state.memory_manager = mm

        mm.create_memory(
            "Use pytest for backend files",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.GLOB,
            glob_pattern="*.py",
        )

        client = TestClient(app)
        response = client.get(
            "/v1/memories/search",
            params=[("q", "pytest"), ("active_files", "api/server.py")],
        )

        assert response.status_code == 200
        payload = response.json()
        assert [item["content"] for item in payload["data"]] == [
            "Use pytest for backend files"
        ]

    def test_memory_search_route_supports_legacy_active_file_param(self, tmp_path):
        from routes.memories import router
        from cortex.memory.manager import MemoryManager

        app = FastAPI()
        app.include_router(router)
        mm = MemoryManager(db_path=str(tmp_path / "test_memory.db"))
        app.state.memory_manager = mm

        mm.create_memory(
            "Use pytest for backend files",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.GLOB,
            glob_pattern="*.py",
        )

        client = TestClient(app)
        response = client.get(
            "/v1/memories/search",
            params=[("q", "pytest"), ("active_file", "api/server.py")],
        )

        assert response.status_code == 200
        payload = response.json()
        assert [item["content"] for item in payload["data"]] == [
            "Use pytest for backend files"
        ]

    def test_search_memories_like_fallback_respects_scope(self, tmp_path):
        import time

        from cortex.memory.manager import MemoryManager

        manager = MemoryManager(db_path=str(tmp_path / "test_memory.db"))
        manager._features["fts_available"] = False
        manager._embedding = None

        manager.create_memory(
            "Scoped fallback memory target",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            conversation_id="conv1",
        )
        samples = [
            "Other scope fallback memory target apricot lantern meadow",
            "Other scope fallback memory target cobalt harbor violin",
            "Other scope fallback memory target quartz bamboo circuit",
            "Other scope fallback memory target ember glacier toolkit",
            "Other scope fallback memory target saffron rocket cedar",
            "Other scope fallback memory target marble thunder kettle",
        ]
        for sample in samples:
            time.sleep(0.01)
            manager.create_memory(
                sample,
                source=MemorySource.CASCADE,
                trigger=MemoryTrigger.MODEL_DECISION,
                conversation_id="conv2",
            )

        results = manager.search_memories(
            "fallback memory target",
            conversation_id="conv1",
            limit=1,
        )

        assert [m.content for m in results] == ["Scoped fallback memory target"]
