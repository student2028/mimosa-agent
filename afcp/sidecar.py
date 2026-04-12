import logging
import os
import threading
import time
from typing import List, Type

from afcp.adapter import AgentAdapter, ClaudeCodeAdapter
from afcp.protocol import TaskBoard

logger = logging.getLogger(__name__)


class SidecarDaemon:
    """
    The universal polling daemon that bridges AFCP TaskBoard and concrete Agent Adapters.
    Can be run as a standalone process or a background thread.
    """

    def __init__(
        self,
        root_dir: str,
        adapters: List[Type[AgentAdapter]],
        worker_id: str = "sidecar-1",
        *,
        stale_claim_seconds: float = 0.0,
    ):
        self.board = TaskBoard(root_dir)
        self.adapters = {}
        for adapter_class in adapters:
            inst = adapter_class()
            self.adapters[inst.target_name()] = inst
        self.worker_id = worker_id
        self.running = False
        self._thread = None
        self.stale_claim_seconds = stale_claim_seconds
        self._interrupt_event = threading.Event()

    def start(self, poll_interval: float = 3.0, daemon: bool = True):
        """Start polling loop in background."""
        if self.running:
            return
        logger.info(
            "SidecarDaemon '%s' starting up. Adapters: %s",
            self.worker_id,
            list(self.adapters.keys()),
        )
        self._interrupt_event.clear()
        self.running = True
        self._thread = threading.Thread(target=self._run_loop, args=(poll_interval,), daemon=daemon)
        self._thread.start()

    def stop(self):
        """Signal polling loop to stop; interrupt any in-flight adapter execution."""
        self._interrupt_event.set()
        self.running = False
        if self._thread:
            self._thread.join(timeout=120.0)

    def _run_loop(self, poll_interval: float):
        while self.running:
            self._poll_once()
            # Interruptible sleep so stop() is responsive between polls
            end = time.monotonic() + poll_interval
            while self.running and time.monotonic() < end:
                rem = end - time.monotonic()
                if rem <= 0:
                    break
                time.sleep(min(0.2, rem))

    def _poll_once(self):
        if not self.running:
            return
        if self.stale_claim_seconds > 0:
            try:
                n = self.board.reclaim_stale_claimed_tasks(self.stale_claim_seconds)
                if n:
                    logger.info("Reclaimed %s stale claimed task(s) to inbox", n)
            except Exception as e:
                logger.warning("stale reclaim pass failed: %s", e, exc_info=True)

        for target_name, adapter in self.adapters.items():
            task_data = self.board.claim_task(target_name, self.worker_id)
            if task_data:
                self._process_task(task_data, adapter)
                return

    def _process_task(self, task_data: dict, adapter: AgentAdapter):
        task_id = task_data["task_id"]
        logger.info(
            "Sidecar '%s' executing task '%s' via %s",
            self.worker_id,
            task_id,
            adapter.target_name(),
        )

        task_dir = os.path.join(self.board.root_dir, "claimed", task_id)
        cwd = task_data["payload"].get("working_dir", os.getcwd())

        try:
            success, summary, details = adapter.execute(
                task_data["payload"],
                cwd,
                task_dir,
                interrupt_event=self._interrupt_event,
            )

            result_data = {
                "summary": summary,
                "details": details,
            }
            if details.get("requires_intervention"):
                self.board.block_task(task_id, summary)
            else:
                self.board.complete_task(task_id, result_data, success)

            logger.info("Task '%s' finished. Success=%s", task_id, success)

        except Exception as e:
            logger.error("Adapter crashed on task '%s': %s", task_id, e, exc_info=True)
            self.board.block_task(task_id, f"Sidecar crashed: {str(e)}")


if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO)

    board_dir = os.path.abspath(os.path.expanduser("~/.agent-tasks"))
    daemon = SidecarDaemon(root_dir=board_dir, adapters=[ClaudeCodeAdapter])

    logger.info("Running SidecarDaemon in blocking foreground mode for testing...")
    try:
        daemon.running = True
        daemon._interrupt_event.clear()
        daemon._run_loop(poll_interval=2.0)
    except KeyboardInterrupt:
        logger.info("Shutting down daemon...")
        sys.exit(0)
