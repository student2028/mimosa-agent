"""
Runtime helpers for wiring the memory stack consistently.
"""

from __future__ import annotations

import os
from pathlib import Path

from cortex.config.settings import CascadeConfig
from cortex.memory.core_memory import CoreMemory
from cortex.memory.manager import MemoryManager


def resolve_db_path(config: CascadeConfig) -> str:
    """Resolve the unified memory.db path from config."""
    if config.memory_file:
        if config.memory_file.endswith(".json"):
            root_dir = os.path.dirname(config.memory_file) or "."
        else:
            root_dir = os.path.dirname(config.memory_file) or "."
    elif config.checkpoint_dir:
        root_dir = os.path.dirname(config.checkpoint_dir) or config.checkpoint_dir
    elif config.workspace_paths:
        root_dir = os.path.join(config.workspace_paths[0], ".cortex")
    else:
        root_dir = str(Path.home() / ".cortex")
    return os.path.join(root_dir, "memory.db")


def resolve_core_memory_path(config: CascadeConfig) -> str:
    """Resolve core memory JSON path from config."""
    if config.core_memory_file:
        return config.core_memory_file
    if config.memory_file:
        root = os.path.dirname(config.memory_file) or "."
    elif config.checkpoint_dir:
        root = os.path.dirname(config.checkpoint_dir) or config.checkpoint_dir
    elif config.workspace_paths:
        root = os.path.join(config.workspace_paths[0], ".cortex")
    else:
        root = str(Path.home() / ".cortex")
    return os.path.join(root, "core_memory.json")


def build_memory_manager(config: CascadeConfig) -> MemoryManager:
    """Build a fully wired UnifiedMemoryManager."""
    db_path = resolve_db_path(config)
    core_path = resolve_core_memory_path(config)
    core_memory = CoreMemory(storage_path=core_path)

    # Build embedding provider if configured
    embedding = None
    try:
        from cortex.memory.embeddings import EmbeddingProvider
        embedding = EmbeddingProvider.from_env()
    except (ImportError, OSError, ValueError):
        pass  # Embedding is optional; search falls back to keyword

    return MemoryManager(
        db_path=db_path,
        core_memory=core_memory,
        max_memories=config.max_memories,
        embedding_provider=embedding,
    )
