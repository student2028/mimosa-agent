"""
Unified memory tools — 6 tools replacing the old 12 (knowledge + memory).

Tools:
  1. memory_save — save a new memory (archival or always-on)
  2. memory_search — hybrid search (vector + keyword)
  3. memory_get — get a specific memory by ID
  4. memory_list — list all memories
  5. memory_delete — delete a memory by ID
  6. memory_import — import .md/.txt files into memory
"""

from __future__ import annotations

import os
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool


class MemorySaveTool(Tool):
    """Save a new memory to the unified memory store."""

    def tool_name(self) -> str:
        return "memory_save"

    def tool_description(self) -> str:
        return (
            "Save knowledge to the unified memory database for future reference. "
            "Use this for specific facts, decisions, bug fixes, deployment notes, "
            "or any detailed context that might be useful later. "
            "For key facts that should ALWAYS be visible (user name, project language), "
            "use core_memory_append instead."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Content": {
                    "type": "string",
                    "description": "The memory content to save. Be concise and specific.",
                },
                "Tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Tags for categorizing the memory (1-5 tags recommended).",
                },
                "AlwaysOn": {
                    "type": "boolean",
                    "description": (
                        "If true, this memory will be auto-injected into every prompt. "
                        "Only use for critical, always-needed facts. Default: false."
                    ),
                },
            },
            "required": ["Content"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        content = arguments.get("Content", "").strip()
        tags = arguments.get("Tags", [])
        always_on = arguments.get("AlwaysOn", False)

        if not content:
            return StepResult.error_result("Content is required", StepType.MEMORY)

        mm = context.memory_manager
        if not mm:
            return StepResult.error_result("Memory system not initialized.", StepType.MEMORY)

        from cortex.memory.types import MemorySource, MemoryTrigger
        trigger = MemoryTrigger.ALWAYS_ON if always_on else MemoryTrigger.MODEL_DECISION

        memory = mm.create_memory(
            content=content,
            source=MemorySource.CASCADE,
            trigger=trigger,
            tags=tags,
        )

        return StepResult(
            output=(
                f"✓ Memory saved (id={memory.id}, "
                f"trigger={'always_on' if always_on else 'searchable'}): "
                f"{content[:100]}"
            ),
            step_type=StepType.MEMORY,
            metadata={"memory_id": memory.id, "trigger": trigger.value},
        )


class MemorySearchTool(Tool):
    """Search memories using hybrid search (vector + keyword)."""

    def tool_name(self) -> str:
        return "memory_search"

    def tool_description(self) -> str:
        return (
            "Search the unified memory database for relevant information. "
            "Uses hybrid search combining semantic similarity and keyword matching. "
            "Use this to recall past decisions, user preferences, project context, "
            "imported documents, or any previously saved knowledge."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Query": {
                    "type": "string",
                    "description": "Keywords, topic, or natural language question to search for.",
                },
                "Limit": {
                    "type": "integer",
                    "description": "Maximum number of results to return (default: 8).",
                },
            },
            "required": ["Query"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        query = arguments.get("Query", "").strip()
        limit = arguments.get("Limit", 8)

        if not query:
            return StepResult.error_result("Query is required", StepType.MEMORY)

        mm = context.memory_manager
        if not mm:
            return StepResult.error_result("Memory system not initialized.", StepType.MEMORY)

        results = mm.search_memories(
            query=query,
            limit=limit,
            active_files=context.metadata.get("active_files"),
            conversation_id=context.metadata.get("conversation_id"),
        )
        if not results:
            return StepResult(
                output=f"No memories found matching '{query}'.",
                step_type=StepType.MEMORY,
            )

        lines = [f"Found {len(results)} matching memories:"]
        for mem in results:
            tags_str = f" [{', '.join(mem.tags)}]" if mem.tags else ""
            lines.append(f"  • {mem.id}{tags_str}: {mem.content[:200]}")

        return StepResult(
            output="\n".join(lines),
            step_type=StepType.MEMORY,
            metadata={"count": len(results)},
        )


class MemoryGetTool(Tool):
    """Get a specific memory by its ID."""

    def tool_name(self) -> str:
        return "memory_get"

    def tool_description(self) -> str:
        return "Read the full content of a specific memory or chunk by its ID."

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "MemoryId": {
                    "type": "string",
                    "description": "ID of the memory to read.",
                },
            },
            "required": ["MemoryId"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        memory_id = arguments.get("MemoryId", "").strip()
        if not memory_id:
            return StepResult.error_result("MemoryId is required", StepType.MEMORY)

        mm = context.memory_manager
        if not mm:
            return StepResult.error_result("Memory system not initialized.", StepType.MEMORY)

        mem = mm.get_memory(memory_id)
        if not mem:
            return StepResult.error_result(
                f"Memory '{memory_id}' not found.", StepType.MEMORY
            )

        tags_str = f"\nTags: {', '.join(mem.tags)}" if mem.tags else ""
        return StepResult(
            output=(
                f"Memory ID: {mem.id}\n"
                f"Source: {mem.source.value}\n"
                f"Trigger: {mem.trigger.value}{tags_str}\n"
                f"---\n{mem.content}"
            ),
            step_type=StepType.MEMORY,
            metadata={"memory_id": memory_id},
        )


class MemoryListTool(Tool):
    """List all saved memories."""

    def tool_name(self) -> str:
        return "memory_list"

    def tool_description(self) -> str:
        return (
            "List all saved memories and imported documents with their IDs, "
            "content previews, and tags. Use this to review what is stored."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Source": {
                    "type": "string",
                    "description": "Optional filter by source: 'memory', 'import', 'always_on', etc.",
                },
                "Limit": {
                    "type": "integer",
                    "description": "Max items to return (default: 20).",
                },
            },
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        source = arguments.get("Source", "").strip() or None
        limit = arguments.get("Limit", 20)

        mm = context.memory_manager
        if not mm:
            return StepResult.error_result("Memory system not initialized.", StepType.MEMORY)

        memories = mm.get_all_memories(limit=limit)
        if not memories:
            return StepResult(
                output="No memories stored.",
                step_type=StepType.MEMORY,
            )

        # Filter by source if specified
        if source:
            memories = [m for m in memories if m.source.value == source]

        info = mm.status()
        lines = [f"Memory store ({info.get('chunk_count', '?')} chunks from {info.get('file_count', '?')} files):"]
        for mem in memories:
            tags_str = f" [{', '.join(mem.tags[:3])}]" if mem.tags else ""
            preview = mem.content[:120].replace('\n', ' ')
            lines.append(f"  • {mem.id} [{mem.source.value}]{tags_str}: {preview}")

        return StepResult(
            output="\n".join(lines),
            step_type=StepType.MEMORY,
            metadata={"count": len(memories)},
        )


class MemoryDeleteTool(Tool):
    """Delete a memory by its ID."""

    def tool_name(self) -> str:
        return "memory_delete"

    def tool_description(self) -> str:
        return "Delete a specific memory or chunk by its ID. Use memory_list to find IDs."

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "MemoryId": {
                    "type": "string",
                    "description": "ID of the memory to delete.",
                },
            },
            "required": ["MemoryId"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        memory_id = arguments.get("MemoryId", "").strip()
        if not memory_id:
            return StepResult.error_result("MemoryId is required", StepType.MEMORY)

        mm = context.memory_manager
        if not mm:
            return StepResult.error_result("Memory system not initialized.", StepType.MEMORY)

        if mm.delete_memory(memory_id):
            return StepResult(
                output=f"Memory {memory_id} deleted.",
                step_type=StepType.MEMORY,
            )
        return StepResult.error_result(f"Memory {memory_id} not found.", StepType.MEMORY)


class MemoryImportTool(Tool):
    """Import .md/.txt files into the memory database."""

    def tool_name(self) -> str:
        return "memory_import"

    def tool_description(self) -> str:
        return (
            "Import local Markdown or text files into the unified memory database. "
            "Files are automatically chunked, embedded, and made searchable via memory_search. "
            "Supports single file or batch directory import."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "FilePath": {
                    "type": "string",
                    "description": "Path to a single file to import.",
                },
                "DirectoryPath": {
                    "type": "string",
                    "description": "Path to a directory for batch import.",
                },
                "Pattern": {
                    "type": "string",
                    "description": "Glob pattern for batch import (default: '*.md').",
                },
                "Tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional tags to apply to all imported items.",
                },
                "Recursive": {
                    "type": "boolean",
                    "description": "If true, scan subdirectories recursively. Default: false.",
                },
            },
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        file_path = arguments.get("FilePath", "").strip()
        dir_path = arguments.get("DirectoryPath", "").strip()
        pattern = arguments.get("Pattern", "*.md").strip()
        tags = arguments.get("Tags", [])
        recursive = arguments.get("Recursive", False)

        if not file_path and not dir_path:
            return StepResult.error_result(
                "Either FilePath or DirectoryPath is required.", StepType.MEMORY
            )

        mm = context.memory_manager
        if not mm:
            return StepResult.error_result("Memory system not initialized.", StepType.MEMORY)

        # Path validation
        target = file_path or dir_path
        if context.workspace_paths or context.allowed_paths:
            all_allowed = list(context.workspace_paths or []) + list(context.allowed_paths or [])
            target_real = os.path.realpath(target)
            if not any(
                target_real == os.path.realpath(p)
                or target_real.startswith(os.path.realpath(p) + os.sep)
                for p in all_allowed
            ):
                return StepResult.error_result(
                    f"Path '{target}' is outside allowed workspace paths.",
                    StepType.MEMORY,
                )

        if file_path:
            result = mm.import_file(file_path, tags=tags)
            if "error" in result:
                return StepResult.error_result(result["error"], StepType.MEMORY)
            return StepResult(
                output=(
                    f"✓ Imported: {result['path']}\n"
                    f"Chunks: {result['chunks']} | Chars: {result['total_chars']}"
                ),
                step_type=StepType.MEMORY,
                metadata=result,
            )
        else:
            result = mm.import_directory(
                dir_path, pattern=pattern, tags=tags, recursive=recursive
            )
            if "error" in result:
                return StepResult.error_result(result["error"], StepType.MEMORY)
            details = "\n".join(result.get("details", []))
            return StepResult(
                output=(
                    f"Batch import: {result['success']} imported, "
                    f"{result['failed']} failed\n{details}"
                ),
                step_type=StepType.MEMORY,
                metadata=result,
            )


class CoreMemoryAppendTool(Tool):
    """Append content to a core memory block."""

    def tool_name(self) -> str:
        return "core_memory_append"

    def tool_description(self) -> str:
        return (
            "Append new information to a CORE MEMORY block. "
            "Core memory is a small notepad that is ALWAYS visible in your context. "
            "Use 'human' for essential facts about the user (name, preferences, role). "
            "Use 'project' for essential project facts (language, framework, conventions). "
            "Keep entries very concise — core memory has a strict character limit. "
            "For detailed or situational knowledge, use save_memory (archival) instead."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Label": {
                    "type": "string",
                    "enum": ["human", "project"],
                    "description": "Which core memory block to append to.",
                },
                "Content": {
                    "type": "string",
                    "description": "The content to append. Be concise.",
                },
            },
            "required": ["Label", "Content"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        label = arguments.get("Label", "")
        content = arguments.get("Content", "")

        if not label or not content:
            return StepResult.error_result("Label and Content are required", StepType.MEMORY)

        mm = context.memory_manager
        if not mm or not mm.core_memory:
            return StepResult.error_result("Core memory not initialized.", StepType.MEMORY)

        try:
            new_content = mm.core_memory.append(label, content)
            revision = mm.core_memory.get_block_revision(label)
            return StepResult(
                output=(
                    f"Core memory [{label}] updated at revision {revision}. "
                    f"Current content:\n{new_content}"
                ),
                step_type=StepType.MEMORY,
                metadata={"label": label, "length": len(new_content), "revision": revision},
            )
        except ValueError as e:
            return StepResult.error_result(str(e), StepType.MEMORY)


class CoreMemoryReplaceTool(Tool):
    """Replace content in a core memory block."""

    def tool_name(self) -> str:
        return "core_memory_replace"

    def tool_description(self) -> str:
        return (
            "Replace specific content within a CORE MEMORY block. "
            "Use this to update outdated facts or condense verbose entries "
            "in your always-visible notepad. "
            "You must specify the exact old content to find and replace. "
            "Provide ExpectedRevision when available to prevent overwriting a stale read."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Label": {
                    "type": "string",
                    "enum": ["human", "project"],
                    "description": "Which core memory block to edit.",
                },
                "OldContent": {
                    "type": "string",
                    "description": "The exact content to find and replace.",
                },
                "NewContent": {
                    "type": "string",
                    "description": "The replacement content. Can be empty to delete.",
                },
                "ExpectedRevision": {
                    "type": "integer",
                    "description": (
                        "Optional optimistic-concurrency guard. If provided, the "
                        "replace will fail unless the block is still at this revision."
                    ),
                },
            },
            "required": ["Label", "OldContent", "NewContent"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        label = arguments.get("Label", "")
        old_content = arguments.get("OldContent", "")
        new_content = arguments.get("NewContent", "")
        expected_revision = arguments.get("ExpectedRevision")

        if not label or not old_content:
            return StepResult.error_result("Label and OldContent are required", StepType.MEMORY)

        mm = context.memory_manager
        if not mm or not mm.core_memory:
            return StepResult.error_result("Core memory not initialized.", StepType.MEMORY)

        try:
            updated = mm.core_memory.replace(
                label,
                old_content,
                new_content,
                expected_revision=expected_revision,
            )
            revision = mm.core_memory.get_block_revision(label)
            return StepResult(
                output=(
                    f"Core memory [{label}] updated at revision {revision}. "
                    f"Current content:\n{updated}"
                ),
                step_type=StepType.MEMORY,
                metadata={"label": label, "length": len(updated), "revision": revision},
            )
        except ValueError as e:
            return StepResult.error_result(str(e), StepType.MEMORY)


TOOLS = [
    CoreMemoryAppendTool(),
    CoreMemoryReplaceTool(),
    MemorySaveTool(),
    MemorySearchTool(),
    MemoryGetTool(),
    MemoryListTool(),
    MemoryDeleteTool(),
    MemoryImportTool(),
]
