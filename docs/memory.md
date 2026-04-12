# Mimosa Memory System

## Overview

Mimosa implements a dual-memory architecture inspired by MemGPT:

1. **Core Memory** — Always injected into the system prompt. Contains key facts about the user and the current context.
2. **Archival Memory** — Long-term storage with vector search. Recalled on demand via tools or automatic retrieval.

## Architecture

```mermaid
graph LR
    subgraph "Core Memory (always in context)"
        Human["Human Block"]
        Persona["Persona Block"]
    end

    subgraph "Archival Memory"
        Manager["MemoryManager"]
        VS["VectorStore (SQLite)"]
        FTS["FTS5 Full-Text"]
        Emb["Embeddings"]
    end

    Engine["CascadeExecutor"] -->|"inject"| Human
    Engine -->|"inject"| Persona
    Engine -->|"search"| Manager
    Manager --> VS
    Manager --> FTS
    VS --> Emb
    FTS -->|"BM25 + Vector"| HybridSearch["Hybrid Search"]
```

## Core Memory

Core memory blocks are stored in `cortex.db` and are automatically injected into every system prompt:

- **Human Block**: Facts about the user (preferences, name, context)
- **Persona Block**: The agent's identity and behavioral guidelines

### Operations
- `core_memory_append(section, content)` — Add to a block
- `core_memory_replace(section, old, new)` — Replace text in a block

## Archival Memory

Archival memories are embedded as vectors and stored in SQLite with APSW.

### Storage Schema
```sql
CREATE TABLE memories (
    id TEXT PRIMARY KEY,
    session_id TEXT,
    content TEXT NOT NULL,
    embedding BLOB,           -- float32 vector
    metadata TEXT,             -- JSON
    created_at REAL,
    importance REAL DEFAULT 0.5
);
```

### Search Modes

1. **Vector Search** — Cosine similarity over embeddings
2. **Full-Text Search** — SQLite FTS5 with BM25 ranking
3. **Hybrid Search** — Combines vector + FTS5 with RRF (Reciprocal Rank Fusion)

### Embedding Providers

Configured via environment variables:
- `EMBEDDING_PROVIDER=openai` → OpenAI `text-embedding-3-small`
- `EMBEDDING_PROVIDER=silicon` → SiliconFlow API
- Falls back to TF-IDF if no provider is configured

## Memory Lifecycle

1. **Auto-save**: Important facts from conversations are auto-extracted and saved
2. **Compaction**: Old memories are periodically compressed into digests
3. **Retrieval**: Relevant memories are recalled via hybrid search before each agent turn
4. **Pruning**: Duplicate or low-importance memories are deduplicated
