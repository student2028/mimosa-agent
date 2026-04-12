# Mimosa Multi-Agent Arena

## Overview

The Arena system enables multiple AI agents to collaborate on complex tasks through structured communication, shared memory, and task decomposition.

## Key Concepts

### Arena
A shared workspace where agents collaborate. Each arena has:
- **Participants**: Agent profiles assigned to the arena
- **Messages**: Communication history between agents
- **Work Items**: A DAG (Directed Acyclic Graph) of decomposed tasks
- **Events**: Audit log of all actions

### Orchestration Modes

```mermaid
graph TD
    subgraph "Handoff Mode"
        A1["Agent A"] -->|"handoff"| A2["Agent B"]
        A2 -->|"handoff"| A3["Agent C"]
        A3 -->|"handoff"| A1
    end

    subgraph "Round Robin Mode"
        B1["Agent A"] --> B2["Agent B"]
        B2 --> B3["Agent C"]
        B3 --> B1
    end

    subgraph "Manual Mode"
        User["User"] -->|"select"| C1["Agent A"]
        User -->|"select"| C2["Agent B"]
    end
```

| Mode | Description | Use Case |
|------|-------------|----------|
| **Handoff** | Agents explicitly pass control | Complex multi-step tasks |
| **Round Robin** | Agents take turns automatically | Brainstorming, review |
| **Manual** | User selects next agent | Guided collaboration |

### Work Item DAG

Tasks can be decomposed into a dependency graph:

```mermaid
graph LR
    Design["Design API"] --> Impl["Implement"]
    Design --> Tests["Write Tests"]
    Impl --> Review["Code Review"]
    Tests --> Review
    Review --> Deploy["Deploy"]
```

Work items flow through statuses:
`PENDING → READY → IN_PROGRESS → COMPLETED/FAILED`

## API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/v1/arenas` | GET | List all arenas |
| `/v1/arenas` | POST | Create arena |
| `/v1/arenas/{id}` | GET | Get arena details |
| `/v1/arenas/{id}/messages` | POST | Send message to arena |
| `/v1/arenas/{id}/run` | POST | Trigger agent turn |

## Persistence

Arenas are persisted as:
- `arena.json` — Arena metadata and participant list
- `events.jsonl` — Append-only event log for full audit trail

Both are stored under `.cortex/rooms/{arena_id}/`.
