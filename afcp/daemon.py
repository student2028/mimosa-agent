import logging
import os
import signal
import sys
import threading
import time
from typing import List, Type

from afcp.adapter import AgentAdapter, ClaudeCodeAdapter
from afcp.sidecar import SidecarDaemon

logger = logging.getLogger(__name__)


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


class RobustSidecarRunner:
    """
    Wraps SidecarDaemon with crash-loop backoff and graceful shutdown capabilities.
    Suitable for production daemonization or parasitic integration into the main Server.
    """

    def __init__(
        self,
        root_dir: str,
        adapters: List[Type[AgentAdapter]],
        worker_id: str = "sidecar-1",
        *,
        stale_claim_seconds: float = 0.0,
    ):
        self.daemon = SidecarDaemon(
            root_dir=root_dir,
            adapters=adapters,
            worker_id=worker_id,
            stale_claim_seconds=stale_claim_seconds,
        )
        self.is_shutting_down = False
        self._thread: threading.Thread | None = None

    def start_in_background(self):
        """Starts the crash-protected loop in a background daemon thread."""
        logger.info(
            "RobustSidecarRunner starting background thread for %s",
            self.daemon.worker_id,
        )
        self._thread = threading.Thread(target=self._crash_loop_run, daemon=True)
        self._thread.start()

    def start_blocking(self):
        """Starts blocking execution, automatically reacting to system signals."""
        self._setup_signals()
        logger.info(
            "RobustSidecarRunner starting blocking run for %s",
            self.daemon.worker_id,
        )
        self._crash_loop_run()

    def _setup_signals(self):
        def _handle_signal(sig, frame):
            logger.warning(
                "Received signal %s, initiating graceful shutdown of Sidecar...",
                sig,
            )
            self.stop()

        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)

    def stop(self):
        """Gracefully shuts down the SidecarDaemon."""
        self.is_shutting_down = True
        self.daemon.stop()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=120.0)

    def _interruptible_sleep(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end and not self.is_shutting_down:
            time.sleep(min(0.5, end - time.monotonic()))

    def _crash_loop_run(self):
        consecutive_errors = 0
        while not self.is_shutting_down:
            try:
                self.daemon.running = True
                self.daemon._interrupt_event.clear()
                self.daemon._run_loop(poll_interval=2.0)
                consecutive_errors = 0
            except Exception as e:
                consecutive_errors += 1
                logger.error("Sidecar polling loop crashed: %s", e, exc_info=True)
                if self.is_shutting_down:
                    break
                backoff = min(30, 2 ** consecutive_errors)
                logger.info(
                    "Crash-Loop Protection: Restarting Sidecar in %s seconds...",
                    backoff,
                )
                self._interruptible_sleep(backoff)
        logger.info("RobustSidecarRunner loop exited cleanly.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    board_dir = os.path.abspath(os.path.expanduser("~/.agent-tasks"))
    stale = _env_float("AFCP_STALE_CLAIM_SECONDS", 0.0)
    runner = RobustSidecarRunner(
        root_dir=board_dir,
        adapters=[ClaudeCodeAdapter],
        stale_claim_seconds=stale,
    )
    runner.start_blocking()
