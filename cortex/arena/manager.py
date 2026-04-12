"""Arena manager — lifecycle management, persistence, and singleton access."""

from __future__ import annotations

import json
import logging
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
import uuid

from cortex.arena.enums import (
    ArenaMode,
    ArenaStatus,
    OrchestrationPolicy,
)
from cortex.arena.models import (
    ArenaEvent,
    ArenaMessage,
)
from cortex.arena.arena_core import Arena, _NON_PERSISTED_EVENT_TYPES

logger = logging.getLogger(__name__)


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    tmp_path.replace(path)


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    _atomic_write_text(path, json.dumps(data, indent=2, sort_keys=True))



# Events that trigger an immediate full flush (not debounced)
_CRITICAL_PERSIST_EVENTS = {
    "message.created",
    "arena.created",
    "arena.status.updated",
    "work_item.created",
    "work_item.updated",
    "discussion.concluded",
}


class ArenaManager:
    def __init__(self, max_arenas: int = 100, storage_dir: str | Path | None = None) -> None:
        self._arenas: dict[str, Arena] = {}
        self._lock = threading.Lock()
        self._storage_locks: dict[str, threading.Lock] = {}
        self._max_arenas = max_arenas
        self._storage_dir = Path(storage_dir).expanduser() if storage_dir else None
        # Background thread pool for non-blocking file I/O
        self._io_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="arena-io")
        # Coalescing: pending debounce timers per arena_id
        self._pending_timers: dict[str, threading.Timer] = {}
        self._pending_lock = threading.Lock()
        if self._storage_dir:
            self._storage_dir.mkdir(parents=True, exist_ok=True)
            self._load_from_disk()

    def _arena_dir(self, arena_id: str) -> Path | None:
        if self._storage_dir is None:
            return None
        return self._storage_dir / arena_id

    def _persist_arena(self, arena: Arena, event_type: str = "") -> None:
        """Persist arena state to disk with coalescing and incremental events.

        Critical events (message.created, work_item changes) trigger immediate
        full flush. Low-frequency events are debounced over 300ms to coalesce
        multiple rapid-fire events into a single disk write.

        Events are written incrementally (append-only) when only new events
        need flushing. Full snapshots rewrite all 3 files.
        """
        arena_dir = self._arena_dir(arena.arena_id)
        if arena_dir is None:
            return
        if event_type in _NON_PERSISTED_EVENT_TYPES:
            return

        if event_type in _CRITICAL_PERSIST_EVENTS:
            # Cancel any pending debounced write and flush immediately (full snapshot)
            self._cancel_pending_timer(arena.arena_id)
            self._do_persist(arena, arena_dir, incremental=False)
        else:
            # Debounce: schedule a write in 300ms, cancel any prior pending
            self._schedule_debounced_persist(arena, arena_dir)

    def _cancel_pending_timer(self, arena_id: str) -> None:
        with self._pending_lock:
            timer = self._pending_timers.pop(arena_id, None)
            if timer:
                timer.cancel()

    def _schedule_debounced_persist(self, arena: Arena, arena_dir: Path) -> None:
        with self._pending_lock:
            existing = self._pending_timers.pop(arena.arena_id, None)
            if existing:
                existing.cancel()
            timer = threading.Timer(0.3, self._do_persist, args=(arena, arena_dir), kwargs={"incremental": True})
            timer.daemon = True
            self._pending_timers[arena.arena_id] = timer
            timer.start()

    def flush_pending(self) -> None:
        """Drain all pending debounce timers immediately and wait for I/O completion.

        Call this before shutdown or when a synchronous persist guarantee is needed.
        """
        with self._pending_lock:
            pending = list(self._pending_timers.items())
            self._pending_timers.clear()
        for arena_id, timer in pending:
            timer.cancel()
        # Flush the arenas that had pending timers
        for arena_id, _ in pending:
            arena = self._arenas.get(arena_id)
            if arena:
                arena_dir = self._arena_dir(arena_id)
                if arena_dir:
                    self._do_persist(arena, arena_dir, incremental=False)
        # Wait for all background I/O and safely swap the executor under lock
        with self._pending_lock:
            self._io_executor.shutdown(wait=True)
            self._io_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="arena-io")

    def _do_persist(self, arena: Arena, arena_dir: Path, *, incremental: bool = False) -> None:
        """Persist arena state. incremental=True appends new messages/events only.

        Thread-safety:
          - Serialization is protected by arena._state_lock to prevent
            RuntimeError from dict/list mutation during iteration.
          - executor.submit is protected by _pending_lock to prevent
            submitting to a shutdown executor during flush_pending().
          - _persisted_*_count are updated only after successful I/O
            to avoid advancing the counter when background writes fail.
        """
        # Clean up timer reference
        with self._pending_lock:
            self._pending_timers.pop(arena.arena_id, None)

        try:
            # Snapshot arena state under _state_lock to prevent concurrent mutation
            with arena._state_lock:
                arena_data = arena.to_persisted_dict()
                all_persisted_events = arena.persisted_events()
                all_messages = list(arena.messages)
                evt_start = arena._persisted_event_count
                msg_start = arena._persisted_message_count
                new_events = all_persisted_events[evt_start:]
                new_messages = all_messages[msg_start:]
                target_evt_count = len(all_persisted_events)
                target_msg_count = len(all_messages)
                transcript = arena.transcript_markdown()

            use_incremental = (
                incremental
                and (new_events or new_messages)
                and evt_start > 0
                and arena_dir.exists()
                and (arena_dir / "events.jsonl").exists()
                and (arena_dir / "messages.jsonl").exists()
            )

            if use_incremental:
                new_event_lines = [
                    json.dumps(event.to_dict(), sort_keys=True)
                    for event in new_events
                ]
                new_msg_lines = [
                    json.dumps(m.to_dict(), sort_keys=True)
                    for m in new_messages
                ]
                # Guard submit with _pending_lock to prevent race with flush_pending
                with self._pending_lock:
                    self._io_executor.submit(
                        self._write_arena_files_incremental,
                        arena_dir, arena_data, new_event_lines, new_msg_lines,
                        transcript, arena, target_evt_count, target_msg_count,
                    )
            else:
                all_event_lines = [
                    json.dumps(event.to_dict(), sort_keys=True)
                    for event in all_persisted_events
                ]
                all_msg_lines = [
                    json.dumps(m.to_dict(), sort_keys=True)
                    for m in all_messages
                ]
                with self._pending_lock:
                    self._io_executor.submit(
                        self._write_arena_files, arena_dir, arena_data,
                        all_event_lines, all_msg_lines, transcript,
                        arena, target_evt_count, target_msg_count,
                    )
        except (TypeError, ValueError) as exc:
            logger.warning("Arena serialization failed for %s: %s", arena.arena_id, exc)

    def _write_arena_files(
        self,
        arena_dir: Path,
        arena_data: dict,
        events_list: list[str],
        messages_list: list[str],
        transcript: str,
        arena: Arena,
        target_evt_count: int,
        target_msg_count: int,
    ) -> None:
        """Full rewrite of all arena files to disk (runs in background thread)."""
        # Skip write if arena was deleted while task was queued (prevent zombie resurrection)
        if arena.arena_id not in self._arenas:
            return
        try:
            arena_lock = self._storage_locks.setdefault(arena_dir.name, threading.Lock())
            with arena_lock:
                arena_dir.mkdir(parents=True, exist_ok=True)
                _atomic_write_json(arena_dir / "arena.json", arena_data)
                events_content = "\n".join(events_list)
                if events_content:
                    events_content += "\n"
                _atomic_write_text(arena_dir / "events.jsonl", events_content)
                msg_content = "\n".join(messages_list)
                if msg_content:
                    msg_content += "\n"
                _atomic_write_text(arena_dir / "messages.jsonl", msg_content)
                _atomic_write_text(arena_dir / "transcript.md", transcript)
            # Update counts only after successful I/O
            arena._persisted_event_count = max(arena._persisted_event_count, target_evt_count)
            arena._persisted_message_count = max(arena._persisted_message_count, target_msg_count)
        except OSError as exc:
            logger.warning("Arena disk write failed for %s: %s", arena_dir.name, exc)

    def _write_arena_files_incremental(
        self,
        arena_dir: Path,
        arena_data: dict,
        new_event_lines: list[str],
        new_msg_lines: list[str],
        transcript: str,
        arena: Arena,
        target_evt_count: int,
        target_msg_count: int,
    ) -> None:
        """Incremental persist: append new events/messages, rewrite arena.json + transcript."""
        # Skip write if arena was deleted while task was queued (prevent zombie resurrection)
        if arena.arena_id not in self._arenas:
            return
        try:
            arena_lock = self._storage_locks.setdefault(arena_dir.name, threading.Lock())
            with arena_lock:
                arena_dir.mkdir(parents=True, exist_ok=True)
                _atomic_write_json(arena_dir / "arena.json", arena_data)
                # Append-only for events
                if new_event_lines:
                    with open(arena_dir / "events.jsonl", "a", encoding="utf-8") as f:
                        for line in new_event_lines:
                            f.write(line + "\n")
                # Append-only for messages
                if new_msg_lines:
                    with open(arena_dir / "messages.jsonl", "a", encoding="utf-8") as f:
                        for line in new_msg_lines:
                            f.write(line + "\n")
                _atomic_write_text(arena_dir / "transcript.md", transcript)
            # Update counts only after successful I/O
            arena._persisted_event_count = max(arena._persisted_event_count, target_evt_count)
            arena._persisted_message_count = max(arena._persisted_message_count, target_msg_count)
        except OSError as exc:
            logger.warning("Arena incremental write failed for %s: %s", arena_dir.name, exc)

    def _delete_arena_files(self, arena_id: str) -> None:
        # Cancel any pending debounced persist for this arena (prevent zombie resurrection)
        self._cancel_pending_timer(arena_id)
        arena_dir = self._arena_dir(arena_id)
        if arena_dir is None or not arena_dir.exists():
            return
        # Per-arena lock for deletion
        arena_lock = self._storage_locks.setdefault(arena_id, threading.Lock())
        with arena_lock:
            shutil.rmtree(arena_dir, ignore_errors=True)
        self._storage_locks.pop(arena_id, None)

    def _load_from_disk(self) -> None:
        assert self._storage_dir is not None
        loaded: dict[str, Arena] = {}
        for child in sorted(self._storage_dir.iterdir()):
            if not child.is_dir():
                continue
            room_file = child / "arena.json"
            if not room_file.exists():
                continue
            try:
                raw = json.loads(room_file.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    continue
                arena = Arena.from_persisted_dict(raw)
                arena.set_persist_callback(self._persist_arena)

                # Load messages from messages.jsonl (preferred) or legacy arena.json
                messages_file = child / "messages.jsonl"
                if messages_file.exists():
                    arena.messages = []
                    for line in messages_file.read_text(encoding="utf-8").splitlines():
                        line = line.strip()
                        if line:
                            try:
                                arena.messages.append(ArenaMessage.from_dict(json.loads(line)))
                            except (json.JSONDecodeError, KeyError, TypeError):
                                pass  # skip malformed lines

                # Load events from events.jsonl (preferred) or legacy arena.json
                events_file = child / "events.jsonl"
                if events_file.exists():
                    arena.events = []
                    for line in events_file.read_text(encoding="utf-8").splitlines():
                        line = line.strip()
                        if line:
                            try:
                                arena.events.append(ArenaEvent.from_dict(json.loads(line)))
                            except (json.JSONDecodeError, KeyError, TypeError):
                                pass  # skip malformed lines

                # Set persisted counts so first persist uses incremental mode
                arena._persisted_event_count = len(arena.persisted_events())
                arena._persisted_message_count = len(arena.messages)
                loaded[arena.arena_id] = arena
            except (OSError, json.JSONDecodeError, KeyError, ValueError) as exc:
                logger.warning("Failed to restore arena from %s: %s", room_file, exc)
        self._arenas = loaded

    def create_arena(
        self,
        title: str = "",
        mode: ArenaMode = ArenaMode.DISCUSS,
        orchestration_policy: OrchestrationPolicy = OrchestrationPolicy.HANDOFF,
        arena_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        task_goal: str = "",
    ) -> Arena:
        with self._lock:
            if len(self._arenas) >= self._max_arenas:
                self._evict_oldest_arena()
            arena = Arena(
                arena_id=arena_id or uuid.uuid4().hex[:16],
                title=title.strip(),
                mode=mode,
                orchestration_policy=orchestration_policy,
                metadata=dict(metadata or {}),
            )
            arena.set_persist_callback(self._persist_arena)
            if task_goal.strip():
                arena.task_state.goal = task_goal.strip()
            self._arenas[arena.arena_id] = arena
        arena.append_event("arena.created", {"arena": arena.to_summary()})
        return arena

    def get_arena(self, arena_id: str) -> Arena | None:
        with self._lock:
            arena = self._arenas.get(arena_id)
            if arena:
                arena.touch()
            return arena

    def list_arenas(self) -> list[dict[str, Any]]:
        with self._lock:
            arenas = [arena.to_summary() for arena in self._arenas.values()]
        arenas.sort(key=lambda item: item.get("last_active", 0), reverse=True)
        return arenas

    def delete_arena(self, arena_id: str) -> bool:
        with self._lock:
            arena = self._arenas.pop(arena_id, None)
        if arena is not None:
            self._delete_arena_files(arena_id)
        return arena is not None

    def _evict_oldest_arena(self) -> None:
        if not self._arenas:
            return
        oldest_arena_id = min(
            self._arenas.items(),
            key=lambda item: item[1].last_active,
        )[0]
        self._arenas.pop(oldest_arena_id, None)
        self._delete_arena_files(oldest_arena_id)


_global_arena_manager: ArenaManager | None = None
_arena_manager_lock = threading.Lock()
_global_arena_manager_storage_dir: str | None = None


def get_arena_manager(storage_dir: str | Path | None = None) -> ArenaManager:
    global _global_arena_manager
    global _global_arena_manager_storage_dir
    normalized_storage_dir = str(Path(storage_dir).expanduser()) if storage_dir else None
    if _global_arena_manager is None:
        with _arena_manager_lock:
            if _global_arena_manager is None:
                _global_arena_manager_storage_dir = normalized_storage_dir
                _global_arena_manager = ArenaManager(storage_dir=normalized_storage_dir)
    elif normalized_storage_dir and _global_arena_manager_storage_dir != normalized_storage_dir:
        logger.warning(
            "get_arena_manager called with different storage_dir: existing=%s new=%s",
            _global_arena_manager_storage_dir,
            normalized_storage_dir,
        )
    return _global_arena_manager

