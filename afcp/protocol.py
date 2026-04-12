import os
import json
import time
import uuid
import logging
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

# Cap single history / blocked_reason lines to avoid runaway disk use from payloads.
_MAX_TEXT_FIELD_LEN = 8192


def _truncate_text(s: str, max_len: int = _MAX_TEXT_FIELD_LEN) -> str:
    if len(s) <= max_len:
        return s
    return s[: max_len - 3] + "..."


class TaskBoard:
    """
    Kanban-style file-based task board for Multi-Agent coordination.
    Implements AFCP (Agent File-based Communication Protocol) Version 0.1.
    """

    STATES = ["inbox", "claimed", "blocked", "done", "failed"]

    def __init__(self, root_dir: str):
        self.root_dir = os.path.abspath(root_dir)
        self._ensure_directories()

    def _ensure_directories(self):
        for state in self.STATES:
            os.makedirs(os.path.join(self.root_dir, state), exist_ok=True)

    def _now(self):
        return datetime.now(timezone.utc).isoformat()

    def _task_json_path(self, task_id: str, state: str) -> str:
        return os.path.join(self.root_dir, state, task_id, "task.json")

    def create_task(self, created_by: str, assigned_target: str, payload: dict) -> str:
        """
        Create a new task in the inbox.
        Returns the new task_id.
        """
        task_id = f"{datetime.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:8]}"
        task_dir = os.path.join(self.root_dir, "inbox", task_id)
        os.makedirs(task_dir, exist_ok=True)

        task_data = {
            "protocol": "AFCP-0.1",
            "task_id": task_id,
            "status": "pending",
            "created_at": self._now(),
            "created_by": created_by,
            "assigned_target": assigned_target,
            "assigned_to": None,
            "payload": payload,
            "result": None,
            "blocked_reason": None,
            "history_log": [
                _truncate_text(f"[{self._now()}] Task created by {created_by} in inbox.")
            ],
        }

        self._write_json_atomic(task_id, "inbox", task_data)
        return task_id

    def read_task(self, task_id: str, state: str) -> dict:
        """Read a task from a specific state directory."""
        path = self._task_json_path(task_id, state)
        if not os.path.exists(path):
            raise FileNotFoundError(f"Task {task_id} not found in state {state}")
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _write_json_atomic(self, task_id: str, state: str, data: dict):
        """Write task.json via temp file + os.replace for an all-or-nothing update."""
        path = self._task_json_path(task_id, state)
        parent = os.path.dirname(path)
        tmp = os.path.join(parent, f".task-{task_id}.json.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass
            raise

    def _move_task_dir(self, task_id: str, from_state: str, to_state: str):
        src = os.path.join(self.root_dir, from_state, task_id)
        dst = os.path.join(self.root_dir, to_state, task_id)
        if not os.path.exists(src):
            raise FileNotFoundError(f"Task dir {src} not found during atomic move.")
        # Simple rename acts as an atomic lock on POSIX
        os.rename(src, dst)

    def claim_task(self, target_name: str, worker_id: str) -> dict | None:
        """
        Atomically poll the inbox for a task matching 'target_name' and claim it.
        Returns the task payload and task_id, or None if inbox is empty.
        """
        inbox_dir = os.path.join(self.root_dir, "inbox")
        if not os.path.exists(inbox_dir):
            return None

        for task_id in sorted(os.listdir(inbox_dir)):
            task_path = os.path.join(inbox_dir, task_id)
            if not os.path.isdir(task_path):
                continue

            try:
                task_data = self.read_task(task_id, "inbox")
                if task_data.get("assigned_target") != target_name:
                    continue

                self._move_task_dir(task_id, "inbox", "claimed")
                task_data["status"] = "claimed"
                task_data["assigned_to"] = worker_id
                task_data["claimed_at"] = self._now()
                task_data["history_log"].append(
                    _truncate_text(f"[{self._now()}] Claimed by worker {worker_id}.")
                )
                try:
                    self._write_json_atomic(task_id, "claimed", task_data)
                except Exception as e:
                    logger.error(
                        "Failed to write claimed task %s, rolling back to inbox: %s",
                        task_id,
                        e,
                        exc_info=True,
                    )
                    try:
                        self._move_task_dir(task_id, "claimed", "inbox")
                    except Exception as rollback_e:
                        logger.error(
                            "Rollback inbox failed for %s: %s", task_id, rollback_e, exc_info=True
                        )
                    continue
                return task_data
            except FileNotFoundError as e:
                logger.debug("Claim skip (race or removed): %s", e)
                continue
            except OSError as e:
                logger.debug("Claim rename failed (likely race): %s", e)
                continue
            except json.JSONDecodeError as e:
                logger.warning("Invalid task.json in inbox for %s: %s", task_id, e)
                continue
            except Exception as e:
                logger.warning("Unexpected error claiming task %s: %s", task_id, e, exc_info=True)
                continue

        return None

    def complete_task(self, task_id: str, result: dict, success: bool):
        """Mark a claimed task as done or failed."""
        task_data = self.read_task(task_id, "claimed")
        final_state = "done" if success else "failed"

        task_data["status"] = final_state
        task_data["result"] = result
        task_data["history_log"].append(
            _truncate_text(f"[{self._now()}] Completed with status {final_state}.")
        )

        self._move_task_dir(task_id, "claimed", final_state)
        try:
            self._write_json_atomic(task_id, final_state, task_data)
        except Exception as e:
            logger.error(
                "Failed to write %s task %s, rolling back to claimed: %s",
                final_state,
                task_id,
                e,
                exc_info=True,
            )
            try:
                self._move_task_dir(task_id, final_state, "claimed")
            except Exception as rollback_e:
                logger.error(
                    "Rollback to claimed failed for %s: %s", task_id, rollback_e, exc_info=True
                )
            raise

    def block_task(self, task_id: str, blocked_reason: str):
        """Mark a claimed task as blocked, requesting intervention."""
        task_data = self.read_task(task_id, "claimed")

        task_data["status"] = "blocked"
        task_data["blocked_reason"] = _truncate_text(blocked_reason)
        task_data["history_log"].append(
            _truncate_text(f"[{self._now()}] Blocked: {blocked_reason}")
        )

        self._move_task_dir(task_id, "claimed", "blocked")
        try:
            self._write_json_atomic(task_id, "blocked", task_data)
        except Exception as e:
            logger.error(
                "Failed to write blocked task %s, rolling back to claimed: %s",
                task_id,
                e,
                exc_info=True,
            )
            try:
                self._move_task_dir(task_id, "blocked", "claimed")
            except Exception as rollback_e:
                logger.error(
                    "Rollback to claimed failed for %s: %s", task_id, rollback_e, exc_info=True
                )
            raise

    def _claimed_age_seconds(self, task_id: str, task_data: dict) -> float:
        """Approximate seconds since claim; uses claimed_at ISO or task.json mtime."""
        raw = task_data.get("claimed_at")
        if raw:
            try:
                ts = str(raw).replace("Z", "+00:00")
                dt = datetime.fromisoformat(ts)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return max(0.0, (datetime.now(timezone.utc) - dt).total_seconds())
            except (TypeError, ValueError):
                pass
        path = self._task_json_path(task_id, "claimed")
        try:
            return max(0.0, time.time() - os.path.getmtime(path))
        except OSError:
            return 0.0

    def reclaim_stale_claimed_tasks(self, max_age_seconds: float) -> int:
        """
        Move tasks stuck in ``claimed`` longer than ``max_age_seconds`` back to ``inbox``.
        Disabled when max_age_seconds <= 0. Returns number of reclaimed tasks.
        """
        if max_age_seconds <= 0:
            return 0
        claimed_dir = os.path.join(self.root_dir, "claimed")
        if not os.path.isdir(claimed_dir):
            return 0
        count = 0
        for task_id in list(os.listdir(claimed_dir)):
            task_path = os.path.join(claimed_dir, task_id)
            if not os.path.isdir(task_path):
                continue
            try:
                task_data = self.read_task(task_id, "claimed")
            except (OSError, json.JSONDecodeError, FileNotFoundError) as e:
                logger.warning("Skip reclaim for %s: %s", task_id, e)
                continue
            age = self._claimed_age_seconds(task_id, task_data)
            if age <= max_age_seconds:
                continue
            try:
                self._move_task_dir(task_id, "claimed", "inbox")
                task_data["status"] = "pending"
                task_data["assigned_to"] = None
                task_data.pop("claimed_at", None)
                task_data["history_log"].append(
                    _truncate_text(
                        f"[{self._now()}] Reclaimed stale claim (age {age:.0f}s > {max_age_seconds:g}s); "
                        "returned to inbox for retry."
                    )
                )
                self._write_json_atomic(task_id, "inbox", task_data)
                count += 1
            except Exception as e:
                logger.error("Reclaim failed for %s: %s", task_id, e, exc_info=True)
        return count
