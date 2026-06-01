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


