from abc import ABC, abstractmethod

class AbstractCommandSession(ABC):
    """
    Unified interface for interacting with running shell commands,
    regardless of whether they are PTY-based or plain subprocesses.
    """

    @property
    @abstractmethod
    def command(self) -> str:
        """The original command string."""

    @property
    @abstractmethod
    def is_done(self) -> bool:
        """Whether the command has finished executing."""

    @property
    @abstractmethod
    def exit_code(self) -> int | None:
        """The exit code if finished, otherwise None."""

    @property
    @abstractmethod
    def elapsed(self) -> float:
        """Seconds elapsed since the command started."""

    @abstractmethod
    def get_output(self, max_chars: int = 5000) -> str:
        """Get the accumulated standard output and error."""

    @abstractmethod
    def kill(self) -> None:
        """Terminate the process unconditionally."""

    # ── Interactive methods (PTY usually) ──

    def interrupt(self) -> None:
        """Send a SIGINT (Ctrl-C) to the session."""
        raise NotImplementedError("This session type does not support interrupt.")

    def send_input(self, text: str, submit: bool = True) -> tuple[bool, str]:
        """
        Send text to the command's stdin.
        Returns: (success_bool, status_message)
        """
        return False, "This session type does not support stdin interaction."

    # ── Async interactive methods ──

    async def async_get_output(self, max_chars: int = 5000) -> str:
        """Async version of get_output (defaults to sync wrapper if not overridden)."""
        return self.get_output(max_chars=max_chars)

    async def async_interrupt(self) -> None:
        """Async version of interrupt."""
        self.interrupt()

    async def async_send_input(self, text: str, submit: bool = True) -> tuple[bool, str]:
        """Async version of send_input."""
        return self.send_input(text, submit)
