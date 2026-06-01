"""Tests for StatefulTerminal (pexpect PTY implementation)."""
import os
import time
import pytest

from cortex.utils.terminal import StatefulTerminal


def test_env_persistence():
    """Environment variables set in one command persist in subsequent commands."""
    term = StatefulTerminal(cwd="/tmp")
    try:
        code, out = term.run_command("export MY_TEST_VAR=hello_world")
        assert code == 0

        code, out = term.run_command("echo $MY_TEST_VAR")
        assert code == 0
        assert "hello_world" in out
    finally:
        term.terminate()


def test_cwd_persistence():
    """Directory changes persist across commands and are tracked."""
    term = StatefulTerminal(cwd="/tmp")
    try:
        code, out = term.run_command("cd /")
        assert code == 0
        assert term.get_cwd() == "/"

        code, out = term.run_command("pwd")
        assert code == 0
        assert "/" == out.strip()

        # Explicit cwd override
        code, out = term.run_command("pwd", explicit_cwd="/tmp")
        assert code == 0
        assert "/tmp" in out
        assert term.get_cwd() == "/private/tmp" or term.get_cwd() == "/tmp"
    finally:
        term.terminate()


def test_timeout_background():
    """Commands that exceed timeout return None exit_code (background)."""
    term = StatefulTerminal(cwd="/tmp")
    try:
        code, out = term.run_command("echo 'starting'; sleep 3; echo 'done'", timeout=1)
        assert code is None  # timed out
        assert "starting" in out
        assert term.bg_running is True

        # Another command should be rejected while background is running
        code2, out2 = term.run_command("echo hello")
        assert code2 == -1
        assert "already running" in out2.lower()

        # Wait for it to finish and check status
        time.sleep(4)
        code, out, elapsed = term.check_status()
        assert code == 0
        assert "done" in out
        assert term.bg_running is False
    finally:
        term.terminate()


def test_exit_code_tracking():
    """Non-zero exit codes are properly detected."""
    term = StatefulTerminal(cwd="/tmp")
    try:
        code, out = term.run_command("exit_code_test_nonexistent_command_xyz")
        assert code != 0

        code, out = term.run_command("true")
        assert code == 0

        code, out = term.run_command("false")
        assert code == 1
    finally:
        term.terminate()


def test_multiline_output():
    """Multi-line output is captured correctly."""
    term = StatefulTerminal(cwd="/tmp")
    try:
        code, out = term.run_command("echo 'line1'; echo 'line2'; echo 'line3'")
        assert code == 0
        assert "line1" in out
        assert "line2" in out
        assert "line3" in out
    finally:
        term.terminate()


def test_clean_output_no_ansi():
    """Output should be free of ANSI escape codes."""
    term = StatefulTerminal(cwd="/tmp")
    try:
        code, out = term.run_command("printf '\\033[31mred text\\033[0m'")
        assert code == 0
        assert "\\033" not in out
        assert "\x1b" not in out
        assert "red text" in out
    finally:
        term.terminate()


# ── strip_ansi pure function tests ──────────────────────────────────

from cortex.utils.terminal import strip_ansi


class TestStripAnsi:
    """Tests for ANSI escape code removal."""

    def test_plain_text_unchanged(self):
        assert strip_ansi("hello world") == "hello world"

    def test_strips_color_codes(self):
        assert strip_ansi("\x1b[31mred\x1b[0m") == "red"

    def test_strips_bold(self):
        assert strip_ansi("\x1b[1mbold\x1b[22m") == "bold"

    def test_strips_cursor_movement(self):
        assert strip_ansi("\x1b[3Ahello") == "hello"

    def test_strips_osc_sequences(self):
        assert strip_ansi("\x1b]0;title\x07text") == "text"

    def test_collapses_blank_lines(self):
        result = strip_ansi("a\n\n\n\n\nb")
        assert result == "a\n\nb"

    def test_strips_control_chars(self):
        assert strip_ansi("hello\x01\x02world") == "helloworld"

    def test_empty_string(self):
        assert strip_ansi("") == ""

    def test_complex_sequence(self):
        raw = "\x1b[32m✓\x1b[0m tests passed \x1b[1;34m(42ms)\x1b[0m"
        result = strip_ansi(raw)
        assert "✓" in result
        assert "tests passed" in result
        assert "42ms" in result
        assert "\x1b" not in result

    def test_preserves_unicode(self):
        assert strip_ansi("日本語テスト") == "日本語テスト"

    def test_nested_sequences(self):
        raw = "\x1b[1m\x1b[31mbold red\x1b[0m"
        assert strip_ansi(raw) == "bold red"


class TestTerminalEdgeCases:
    """Additional terminal edge cases."""

    def test_special_chars_in_command(self):
        t = StatefulTerminal(cwd="/tmp")
        try:
            code, output = t.run_command("echo 'hello \"world\"'")
            assert code == 0
            assert "hello" in output
        finally:
            t.terminate()

    def test_pipe_commands(self):
        t = StatefulTerminal(cwd="/tmp")
        try:
            code, output = t.run_command("echo -e 'c\\nb\\na' | sort")
            assert code == 0
            lines = [l for l in output.strip().split('\n') if l.strip()]
            assert lines[0].strip() == 'a'
        finally:
            t.terminate()

    def test_explicit_cwd_nonexistent(self):
        t = StatefulTerminal(cwd="/tmp")
        try:
            code, output = t.run_command("pwd", explicit_cwd="/nonexistent_path_xyz")
            assert code == -1
            assert "not found" in output.lower() or "Directory" in output
        finally:
            t.terminate()

    def test_interrupt_safe(self):
        t = StatefulTerminal(cwd="/tmp")
        try:
            t.interrupt()  # should not crash when no bg command
        finally:
            t.terminate()

    def test_send_input_when_closed(self):
        t = StatefulTerminal(cwd="/tmp")
        t.terminate()
        ok, msg = t.send_input("hello")
        assert ok is False

