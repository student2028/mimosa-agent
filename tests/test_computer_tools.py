"""
Unit tests for cortex.tools.computer_tools.ComputerTool.

Tests cover:
  - Tool schema contract (name, parameters, required fields)
  - Input validation for all actions
  - Action dispatch (mocked Quartz layer)
  - Screenshot pipeline (mocked subprocess)
  - Graceful degradation when Quartz is unavailable
"""

from __future__ import annotations

import base64
import os
import sys
from typing import Any
from unittest import mock

import pytest

# ── Fixture: importable ComputerTool regardless of platform ──────────
# We mock Quartz at *module* level so the import succeeds on Linux CI too.

_MOCK_QUARTZ = mock.MagicMock()
_MOCK_QUARTZ.kCGMouseButtonLeft = 0
_MOCK_QUARTZ.kCGMouseButtonRight = 1
_MOCK_QUARTZ.kCGMouseButtonCenter = 2
_MOCK_QUARTZ.kCGEventLeftMouseDown = 1
_MOCK_QUARTZ.kCGEventLeftMouseUp = 2
_MOCK_QUARTZ.kCGEventRightMouseDown = 3
_MOCK_QUARTZ.kCGEventRightMouseUp = 4
_MOCK_QUARTZ.kCGEventOtherMouseDown = 25
_MOCK_QUARTZ.kCGEventOtherMouseUp = 26
_MOCK_QUARTZ.kCGEventMouseMoved = 5
_MOCK_QUARTZ.kCGEventLeftMouseDragged = 6
_MOCK_QUARTZ.kCGHIDEventTap = 0
_MOCK_QUARTZ.kCGMouseEventClickState = 1
_MOCK_QUARTZ.kCGEventFlagMaskCommand = 1 << 20
_MOCK_QUARTZ.kCGEventFlagMaskControl = 1 << 18
_MOCK_QUARTZ.kCGEventFlagMaskAlternate = 1 << 19
_MOCK_QUARTZ.kCGEventFlagMaskShift = 1 << 17
_MOCK_QUARTZ.kCGEventFlagMaskSecondaryFn = 1 << 23

# Mock point object
_mock_point = mock.MagicMock()
_mock_point.x = 100.0
_mock_point.y = 200.0
_mock_event = mock.MagicMock()
_MOCK_QUARTZ.CGEventCreate.return_value = _mock_event
_MOCK_QUARTZ.CGEventGetLocation.return_value = _mock_point


_MOCK_COCOA = mock.MagicMock()
_MOCK_APPLICATIONSERVICES = mock.MagicMock()

@pytest.fixture(autouse=True)
def _patch_quartz(monkeypatch: pytest.MonkeyPatch):
    """Ensure Quartz is available as a mock for every test."""
    monkeypatch.setitem(sys.modules, "Quartz", _MOCK_QUARTZ)
    monkeypatch.setitem(sys.modules, "Cocoa", _MOCK_COCOA)
    monkeypatch.setitem(sys.modules, "ApplicationServices", _MOCK_APPLICATIONSERVICES)
    # Force re-import so the module picks up the mock
    import importlib
    if "cortex.tools.computer_tools" in sys.modules:
        importlib.reload(sys.modules["cortex.tools.computer_tools"])
    else:
        import cortex.tools.computer_tools  # noqa: F401
    # Patch the module-level flag
    mod = sys.modules["cortex.tools.computer_tools"]
    monkeypatch.setattr(mod, "_HAS_QUARTZ", True)
    monkeypatch.setattr(mod, "Quartz", _MOCK_QUARTZ)
    # Rebuild modifier flags with mock values
    monkeypatch.setattr(mod, "_MODIFIER_FLAGS", {
        "cmd": _MOCK_QUARTZ.kCGEventFlagMaskCommand,
        "command": _MOCK_QUARTZ.kCGEventFlagMaskCommand,
        "ctrl": _MOCK_QUARTZ.kCGEventFlagMaskControl,
        "control": _MOCK_QUARTZ.kCGEventFlagMaskControl,
        "alt": _MOCK_QUARTZ.kCGEventFlagMaskAlternate,
        "option": _MOCK_QUARTZ.kCGEventFlagMaskAlternate,
        "opt": _MOCK_QUARTZ.kCGEventFlagMaskAlternate,
        "shift": _MOCK_QUARTZ.kCGEventFlagMaskShift,
        "fn": _MOCK_QUARTZ.kCGEventFlagMaskSecondaryFn,
    })




def _make_ctx(**kw: Any):
    """Create a minimal ExecutionContext for testing."""
    from cortex.tools.base import ExecutionContext

    return ExecutionContext(**kw)


def _make_tool():
    from cortex.tools.computer_tools import ComputerTool

    return ComputerTool()


# ═════════════════════════════════════════════════════════════════════
# Schema tests
# ═════════════════════════════════════════════════════════════════════


class TestComputerToolSchema:
    def test_tool_name(self):
        assert _make_tool().tool_name() == "computer"

    def test_openai_schema_structure(self):
        schema = _make_tool().to_openai_tool()
        assert schema["type"] == "function"
        fn = schema["function"]
        assert fn["name"] == "computer"
        assert "action" in fn["parameters"]["properties"]
        assert "coordinate" in fn["parameters"]["properties"]
        assert "text" in fn["parameters"]["properties"]
        assert fn["parameters"]["required"] == ["action"]

    def test_all_actions_in_enum(self):
        props = _make_tool().tool_parameters()["properties"]
        actions = props["action"]["enum"]
        expected = {
            "key", "type", "mouse_move", "left_click",
            "left_click_drag", "right_click", "middle_click",
            "double_click", "scroll", "screenshot", "cursor_position",
            "app_list", "app_open", "app_frontmost", "ax_snapshot"
        }
        assert set(actions) == expected


# ═════════════════════════════════════════════════════════════════════
# Validation tests
# ═════════════════════════════════════════════════════════════════════


class TestValidation:
    def test_mouse_move_requires_coordinate(self):
        err = _make_tool().validate_arguments({"action": "mouse_move"})
        assert err is not None
        assert "coordinate" in err.lower()

    def test_drag_requires_coordinate(self):
        err = _make_tool().validate_arguments({"action": "left_click_drag"})
        assert err is not None

    def test_type_requires_text(self):
        err = _make_tool().validate_arguments({"action": "type"})
        assert err is not None
        assert "text" in err.lower()

    def test_key_requires_text(self):
        err = _make_tool().validate_arguments({"action": "key"})
        assert err is not None

    def test_app_open_requires_text(self):
        err = _make_tool().validate_arguments({"action": "app_open"})
        assert err is not None
        assert "text" in err.lower()

    def test_scroll_requires_four_coordinates(self):
        err = _make_tool().validate_arguments({"action": "scroll", "coordinate": [1, 2, 3]})
        assert err is not None
        assert "dx, dy" in err.lower()

    def test_screenshot_no_extra_required(self):
        err = _make_tool().validate_arguments({"action": "screenshot"})
        assert err is None

    def test_left_click_no_coord_ok(self):
        """left_click uses current position if no coordinate given."""
        err = _make_tool().validate_arguments({"action": "left_click"})
        assert err is None

    def test_coordinate_must_be_list(self):
        err = _make_tool().validate_arguments(
            {"action": "mouse_move", "coordinate": 42}
        )
        assert err is not None

    def test_coordinate_must_have_two_elements(self):
        err = _make_tool().validate_arguments(
            {"action": "mouse_move", "coordinate": [100]}
        )
        assert err is not None

    def test_scroll_requires_four_elements(self):
        err = _make_tool().validate_arguments(
            {"action": "scroll", "coordinate": [100, 200, 50]}
        )
        assert err is not None
        assert "dx, dy" in err


# ═════════════════════════════════════════════════════════════════════
# Action execution tests
# ═════════════════════════════════════════════════════════════════════


class TestMouseActions:
    def test_mouse_move(self):
        tool = _make_tool()
        result = tool.execute(
            {"action": "mouse_move", "coordinate": [500, 300]}, _make_ctx()
        )
        assert result.success
        assert "500" in result.output and "300" in result.output

    def test_left_click_at_current_position(self):
        tool = _make_tool()
        result = tool.execute({"action": "left_click"}, _make_ctx())
        assert result.success
        assert "Left click" in result.output

    def test_left_click_at_coordinate(self):
        tool = _make_tool()
        result = tool.execute(
            {"action": "left_click", "coordinate": [250, 350]}, _make_ctx()
        )
        assert result.success
        assert "250" in result.output

    def test_right_click(self):
        result = _make_tool().execute({"action": "right_click"}, _make_ctx())
        assert result.success
        assert "Right click" in result.output

    def test_double_click(self):
        result = _make_tool().execute({"action": "double_click"}, _make_ctx())
        assert result.success
        assert "Double click" in result.output

    def test_middle_click(self):
        result = _make_tool().execute({"action": "middle_click"}, _make_ctx())
        assert result.success
        assert "Middle click" in result.output

    def test_drag(self):
        result = _make_tool().execute(
            {"action": "left_click_drag", "coordinate": [800, 600]}, _make_ctx()
        )
        assert result.success
        assert "Dragged" in result.output

    def test_scroll(self):
        result = _make_tool().execute(
            {"action": "scroll", "coordinate": [100, 200, 5, -10]}, _make_ctx()
        )
        assert result.success
        assert "Scrolled" in result.output
        assert "dx=5" in result.output
        assert "dy=-10" in result.output


class TestAppActions:
    def test_app_list(self):
        # Mock some applications
        app1 = mock.MagicMock()
        app1.localizedName.return_value = "App1"
        app1.activationPolicy.return_value = _MOCK_COCOA.NSApplicationActivationPolicyRegular
        
        app2 = mock.MagicMock()
        app2.localizedName.return_value = "App2"
        app2.activationPolicy.return_value = _MOCK_COCOA.NSApplicationActivationPolicyRegular
        
        ws = _MOCK_COCOA.NSWorkspace.sharedWorkspace.return_value
        ws.runningApplications.return_value = [app1, app2]
        
        result = _make_tool().execute({"action": "app_list"}, _make_ctx())
        assert result.success
        assert "App1, App2" in result.output

    def test_app_open(self):
        ws = _MOCK_COCOA.NSWorkspace.sharedWorkspace.return_value
        ws.launchApplication_.return_value = True
        
        result = _make_tool().execute({"action": "app_open", "text": "Preview"}, _make_ctx())
        assert result.success
        assert "Preview" in result.output

    def test_app_frontmost(self):
        app = mock.MagicMock()
        app.localizedName.return_value = "Safari"
        app.processIdentifier.return_value = 1234
        
        ws = _MOCK_COCOA.NSWorkspace.sharedWorkspace.return_value
        ws.frontmostApplication.return_value = app
        
        result = _make_tool().execute({"action": "app_frontmost"}, _make_ctx())
        assert result.success
        assert "Safari" in result.output
        assert "1234" in result.output

    def test_ax_snapshot(self):
        # Extremely basic mock for ax_snapshot so it won't crash
        # It relies heavily on out parameters which are tricky to mock perfectly for C functions,
        # but we can return basic valid responses for the first calls.
        app = mock.MagicMock()
        app.processIdentifier.return_value = 1234
        ws = _MOCK_COCOA.NSWorkspace.sharedWorkspace.return_value
        ws.frontmostApplication.return_value = app
        
        _MOCK_APPLICATIONSERVICES.AXUIElementCreateApplication.return_value = mock.MagicMock()
        
        def mock_copy_attr(element, attr, _out):
            if attr == "AXRole": return (0, "AXWindow")
            if attr == "AXTitle": return (0, "Test Window")
            if attr == "AXPosition": return (0, "pos")
            if attr == "AXSize": return (0, "size")
            if attr == "AXChildren":
                if hasattr(element, "is_child"): return (1, None)
                child = mock.MagicMock()
                child.is_child = True
                return (0, [child])
            return (1, None)
            
        _MOCK_APPLICATIONSERVICES.AXUIElementCopyAttributeValue.side_effect = mock_copy_attr
        _MOCK_APPLICATIONSERVICES.kAXValueCGPointType = 1
        _MOCK_APPLICATIONSERVICES.kAXValueCGSizeType = 2
        
        mock_struct = mock.MagicMock()
        mock_struct.x = 10
        mock_struct.y = 20
        mock_struct.width = 100
        mock_struct.height = 200
        _MOCK_APPLICATIONSERVICES.AXValueGetValue.return_value = (True, mock_struct)
        
        # Test execute
        result = _make_tool().execute({"action": "ax_snapshot"}, _make_ctx())
        assert result.success
        assert "UI Tree" in result.output

    def test_app_open_failure(self):
        ws = _MOCK_COCOA.NSWorkspace.sharedWorkspace.return_value
        ws.launchApplication_.return_value = False
        result = _make_tool().execute({"action": "app_open", "text": "NonExistentApp"}, _make_ctx())
        assert not result.success
        assert "Failed to launch" in result.error

    def test_app_frontmost_none(self):
        ws = _MOCK_COCOA.NSWorkspace.sharedWorkspace.return_value
        ws.frontmostApplication.return_value = None
        result = _make_tool().execute({"action": "app_frontmost"}, _make_ctx())
        assert not result.success
        assert "No frontmost application found" in result.error

    def test_ax_snapshot_missing_os_frameworks(self, monkeypatch):
        # Temporarily mock missing Cocoa and ApplicationServices to test graceful degradation
        mod = sys.modules["cortex.tools.computer_tools"]
        monkeypatch.setattr(mod, "Cocoa", None)
        monkeypatch.setattr(mod, "ApplicationServices", None)
        
        result = _make_tool().execute({"action": "ax_snapshot"}, _make_ctx())
        assert not result.success
        assert "missing Cocoa" in result.error

    def test_ax_snapshot_missing_pos_and_size(self):
        # A deep test handling nodes returning no size or position and checking depth formatting
        app = mock.MagicMock()
        ws = _MOCK_COCOA.NSWorkspace.sharedWorkspace.return_value
        ws.frontmostApplication.return_value = app
        def mock_copy_attr(element, attr, _out):
            if attr == "AXRole": return (0, "AXGroup")
            if attr == "AXTitle": return (0, "")
            # Return err on position and size
            if attr == "AXPosition": return (1, None)
            if attr == "AXSize": return (1, None)
            return (1, None)
        _MOCK_APPLICATIONSERVICES.AXUIElementCopyAttributeValue.side_effect = mock_copy_attr
        result = _make_tool().execute({"action": "ax_snapshot"}, _make_ctx())
        assert result.success
        # AXGroup with no title should be skipped from printing natively, so fallback statement prints
        assert "(No semantic UI elements found" in result.output

    def test_execute_unknown_action(self):
        result = _make_tool().execute({"action": "magic_unknown", "coordinate": [1, 2]}, _make_ctx())
        assert not result.success
        assert "Unknown action" in result.error



class TestKeyboardActions:
    def test_type_text(self):
        result = _make_tool().execute(
            {"action": "type", "text": "hello"}, _make_ctx()
        )
        assert result.success
        assert "5 characters" in result.output

    def test_key_return(self):
        result = _make_tool().execute(
            {"action": "key", "text": "Return"}, _make_ctx()
        )
        assert result.success
        assert "Return" in result.output

    def test_key_combo_cmd_c(self):
        result = _make_tool().execute(
            {"action": "key", "text": "cmd+c"}, _make_ctx()
        )
        assert result.success
        assert "cmd+c" in result.output

    def test_key_combo_ctrl_shift_tab(self):
        result = _make_tool().execute(
            {"action": "key", "text": "ctrl+shift+tab"}, _make_ctx()
        )
        assert result.success

    def test_unknown_key_error(self):
        result = _make_tool().execute(
            {"action": "key", "text": "nonexistentkey"}, _make_ctx()
        )
        assert not result.success
        assert "Unknown key" in result.output


class TestCursorPosition:
    def test_cursor_position(self):
        result = _make_tool().execute({"action": "cursor_position"}, _make_ctx())
        assert result.success
        # Mock returns (100, 200)
        assert "100" in result.output
        assert "200" in result.output


class TestScreenshot:
    @mock.patch("subprocess.run")
    def test_screenshot_success(self, mock_run: mock.MagicMock, tmp_path):
        # Create a small fake PNG
        fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100

        def _fake_screencapture(*args, **kwargs):
            # The path is now dynamic with UUID, extract it from the command args
            cmd_args = args[0] if args else kwargs.get('args', [])
            png_path = cmd_args[-1] if cmd_args else "/tmp/cortex_screenshot_test.png"
            with open(png_path, "wb") as f:
                f.write(fake_png)
            return mock.MagicMock(returncode=0)

        mock_run.side_effect = _fake_screencapture

        result = _make_tool().execute({"action": "screenshot"}, _make_ctx())
        assert result.success
        assert "captured" in result.output.lower()
        assert "screenshot_base64" in result.metadata

        # Verify roundtrip
        decoded = base64.b64decode(result.metadata["screenshot_base64"])
        assert decoded == fake_png

    @mock.patch("subprocess.run")
    def test_screenshot_failure(self, mock_run: mock.MagicMock):
        mock_run.return_value = mock.MagicMock(
            returncode=1, stderr=b"permission denied"
        )
        result = _make_tool().execute({"action": "screenshot"}, _make_ctx())
        assert not result.success
        assert "failed" in result.output.lower()

    @mock.patch("subprocess.run", side_effect=OSError("disk full"))
    def test_screenshot_os_error(self, _):
        result = _make_tool().execute({"action": "screenshot"}, _make_ctx())
        assert not result.success
        assert "I/O error" in result.output or "disk full" in result.output


class TestUnknownAction:
    def test_unknown_action(self):
        result = _make_tool().execute(
            {"action": "fly_to_moon"}, _make_ctx()
        )
        assert not result.success
        assert "Unknown action" in result.output

    def test_execute_invalid_type_text(self):
        # Passing None for text triggers the empty-text fast path
        tool = _make_tool()
        result = tool.execute({"action": "type", "text": None}, _make_ctx())
        assert result.success
        assert "0 characters" in result.output

    def test_cursor_position_without_quartz(self, monkeypatch):
        """Cursor position when Quartz is unavailable should fail gracefully."""
        import cortex.tools.computer_tools as mod
        monkeypatch.setattr(mod, "_HAS_QUARTZ", False)
        result = _make_tool().execute({"action": "cursor_position"}, _make_ctx())
        assert not result.success
        assert "quartz" in result.output.lower() or "pyobjc" in result.output.lower()

    @mock.patch("subprocess.run")
    def test_screenshot_subprocess_timeout(self, mock_run: mock.MagicMock):
        import subprocess
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="screencapture", timeout=10)
        result = _make_tool().execute({"action": "screenshot"}, _make_ctx())
        assert not result.success
        assert "timed out" in result.output


# ═════════════════════════════════════════════════════════════════════
# Graceful degradation when Quartz is missing
# ═════════════════════════════════════════════════════════════════════


class TestNoQuartzFallback:
    def test_execute_without_quartz(self, monkeypatch):
        import cortex.tools.computer_tools as mod

        monkeypatch.setattr(mod, "_HAS_QUARTZ", False)
        result = _make_tool().execute({"action": "left_click"}, _make_ctx())
        assert not result.success
        assert "pyobjc" in result.output.lower() or "quartz" in result.output.lower()


# ═════════════════════════════════════════════════════════════════════
# Keycode map coverage
# ═════════════════════════════════════════════════════════════════════


class TestKeycodeMap:
    def test_all_letters(self):
        from cortex.tools.computer_tools import _KEYCODE_MAP

        for ch in "abcdefghijklmnopqrstuvwxyz":
            assert ch in _KEYCODE_MAP, f"Missing keycode for '{ch}'"

    def test_all_digits(self):
        from cortex.tools.computer_tools import _KEYCODE_MAP

        for d in "0123456789":
            assert d in _KEYCODE_MAP, f"Missing keycode for '{d}'"

    def test_special_keys(self):
        from cortex.tools.computer_tools import _KEYCODE_MAP

        for key in ("return", "escape", "tab", "space", "delete", "backspace"):
            assert key in _KEYCODE_MAP, f"Missing keycode for '{key}'"

    def test_arrow_keys(self):
        from cortex.tools.computer_tools import _KEYCODE_MAP

        for key in ("up", "down", "left", "right"):
            assert key in _KEYCODE_MAP, f"Missing keycode for '{key}'"

    def test_function_keys(self):
        from cortex.tools.computer_tools import _KEYCODE_MAP

        for i in range(1, 13):
            assert f"f{i}" in _KEYCODE_MAP, f"Missing keycode for 'f{i}'"
