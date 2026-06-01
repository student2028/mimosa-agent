# Cortex persistence layout

Mimosa stores durable state under `.cortex/` at the project root.

## Single SQLite database

All relational metadata lives in **one** file:

```
.cortex/cortex.db
```

This database holds:

- **Sessions** — cascade IDs, agent bindings, execution context, titles
- **Chats** — web UI chat metadata and message history
- **Notifications** — outbound notification queue entries
- **Schedules** — cron timers and one-shot agent wakeups (`schedules` table)

`SessionManager`, chat REST routes, and `/v1/schedules` all use the same `CortexDB` instance injected at bootstrap (`host/app_state.bootstrap_mimosa_state`).

## Checkpoint JSON (trajectories only)

Per-turn trajectory snapshots are written as JSON files:

```
.cortex/checkpoints/checkpoint_{cascade_id}.json
```

The `checkpoints/` directory does **not** contain a second `cortex.db`. Legacy installs that had `checkpoints/cortex.db` are migrated automatically on first open of the main database (see `cortex/state/db.py::_migrate_legacy_db`).

## Bootstrap initialization

Application startup must:

1. Open `CortexDB` at `.cortex/cortex.db` via `get_db(path)`.
2. Call `init_session_manager(db, checkpoint_dir)` **once** before any route or runner uses `get_session_manager()`.

Tests should call `reset_session_manager()` in teardown and either construct `SessionManager(db=..., checkpoint_dir=...)` directly or use `init_session_manager`.

## Related but separate stores

| Path | Purpose |
|------|---------|
| `.cortex/memory.db` | Long-term memory vectors and metadata (MemoryManager) |
| `.cortex/checkpoints/*.json` | Trajectory checkpoint files for crash recovery |

These are intentionally separate from session/chat persistence.
