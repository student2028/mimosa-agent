"""
Native macOS Computer Use Tool.

Provides direct OS-level control of the macOS desktop via PyObjC/CoreGraphics.
Designed as the cortex equivalent of Anthropic's computer-use tool, but
optimized exclusively for macOS with zero cross-platform overhead.

Architecture decisions:
  - Uses Quartz.CGEvent* APIs for sub-millisecond input injection.
  - Screenshot via macOS native `screencapture` for Retina-aware captures.
  - Smooth cubic-ease mouse movement to avoid bot-detection heuristics.
  - Full modifier key support (cmd, ctrl, option, shift) for hotkey combos.
"""

from __future__ import annotations

import base64
import logging
import os
import subprocess
import time
import uuid
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool

logger = logging.getLogger(__name__)

# ── Platform guard ────────────────────────────────────────────────────
# Quartz is macOS-only. We fail gracefully at execute() time instead of
# crashing at import so the tool can still be *registered* on any OS
# (schema generation, tests, etc.).
try:
    import Quartz  # type: ignore[import-untyped]
    import Cocoa  # type: ignore[import-untyped]
    import ApplicationServices  # type: ignore[import-untyped]

    _HAS_QUARTZ = True
except ImportError:
    Quartz = None  # type: ignore[assignment]
    Cocoa = None
    ApplicationServices = None
    _HAS_QUARTZ = False


# ── macOS virtual keycode map ─────────────────────────────────────────
# Reference: Events.h / Carbon HIToolbox
# fmt: off
_KEYCODE_MAP: dict[str, int] = {
    # Letters
    "a": 0, "b": 11, "c": 8, "d": 2, "e": 14, "f": 3, "g": 5, "h": 4,
    "i": 34, "j": 38, "k": 40, "l": 37, "m": 46, "n": 45, "o": 31,
    "p": 35, "q": 12, "r": 15, "s": 1, "t": 17, "u": 32, "v": 9,
    "w": 13, "x": 7, "y": 16, "z": 6,
    # Numbers
    "0": 29, "1": 18, "2": 19, "3": 20, "4": 21, "5": 23, "6": 22,
    "7": 26, "8": 28, "9": 25,
    # Special
    "return": 36, "enter": 36, "tab": 48, "space": 49,
    "escape": 53, "esc": 53, "delete": 51, "backspace": 51,
    "forwarddelete": 117,
    # Arrows
    "up": 126, "down": 125, "left": 123, "right": 124,
    # Navigation
    "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    # Function keys
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 94,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    # Punctuation / symbols
    "-": 27, "=": 24, "[": 33, "]": 30, "\\": 42, ";": 41,
    "'": 39, ",": 43, ".": 47, "/": 44, "`": 50,
    # Modifier keys (needed for physical keydown/keyup of modifiers)
    "cmd": 55, "command": 55, "shift": 56, "ctrl": 59, "control": 59,
    "alt": 58, "option": 58, "opt": 58,
}
# fmt: on

# Modifier key → CGEvent flag
_MODIFIER_FLAGS: dict[str, int] = {}
if _HAS_QUARTZ:
    _MODIFIER_FLAGS = {
        "cmd": Quartz.kCGEventFlagMaskCommand,
        "command": Quartz.kCGEventFlagMaskCommand,
        "ctrl": Quartz.kCGEventFlagMaskControl,
        "control": Quartz.kCGEventFlagMaskControl,
        "alt": Quartz.kCGEventFlagMaskAlternate,
        "option": Quartz.kCGEventFlagMaskAlternate,
        "opt": Quartz.kCGEventFlagMaskAlternate,
        "shift": Quartz.kCGEventFlagMaskShift,
        "fn": Quartz.kCGEventFlagMaskSecondaryFn,
    }


class ComputerTool(Tool):
    """
    Native macOS Computer Use Tool.

    Mimics the Anthropic ``computer_use`` schema but executes directly
    via PyObjC CoreGraphics for near-zero latency on macOS.

    Supported actions:
      - mouse_move, left_click, right_click, middle_click, double_click
      - left_click_drag
      - type  (arbitrary Unicode text)
      - key   (hotkey combos like "cmd+c", "ctrl+shift+tab")
      - screenshot
      - cursor_position
    """

    # ── Schema ────────────────────────────────────────────────────────

    def tool_name(self) -> str:
        return "computer"

    def tool_description(self) -> str:
        return (
            "A native macOS computer-use tool for controlling the desktop. "
            "Use this to interact with any GUI application: move the mouse, "
            "click buttons, type text, press hotkeys, and take screenshots.\n\n"
            "BEST PRACTICES & WORKFLOW:\n"
            "1. PREFER NATIVE AUTOMATION: When possible, use 'ax_snapshot' to get the exact UI accessibility tree, "
            "or use the terminal (osascript / AppleScript via run_command) to automate apps reliably. Avoid brittle coordinate clicks if possible.\n"
            "2. VERIFY CRITICAL STEPS: You MUST explicitly call action='screenshot' to verify the UI state at the start "
            "of a visual task, and crucially, TO VERIFY THE FINAL RESULT at the end of the task.\n"
            "3. CONTINUOUS LOOP: If you must rely on visual coordinates, the standard loop is: screenshot -> analyze -> click/type -> screenshot to verify.\n\n"
            "IMPORTANT: Do not chain multiple blind coordinate actions without taking screenshots in between to check if the UI changed. "
            "Never claim success without a final verification screenshot that proves the outcome."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "key",
                        "type",
                        "mouse_move",
                        "left_click",
                        "left_click_drag",
                        "right_click",
                        "middle_click",
                        "double_click",
                        "scroll",
                        "screenshot",
                        "cursor_position",
                        "app_list",
                        "app_open",
                        "app_frontmost",
                        "ax_snapshot",
                    ],
                    "description": "The action to perform on the computer.",
                },
                "coordinate": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": (
                        "[x, y] pixel coordinates. Required for mouse_move, "
                        "left_click_drag. Optional for click actions (defaults "
                        "to current cursor position). For scroll: [x, y, dx, dy] "
                        "where dx/dy are scroll amounts."
                    ),
                },
                "text": {
                    "type": "string",
                    "description": (
                        "For 'type': the text string to type. "
                        "For 'key': a hotkey combo like 'Return', 'cmd+c', "
                        "'ctrl+shift+tab'. Modifier names: cmd/command, "
                        "ctrl/control, alt/option/opt, shift, fn."
                    ),
                },
            },
            "required": ["action"],
        }

    def validate_arguments(self, arguments: dict[str, Any]) -> str | None:
        action = arguments.get("action", "")
        if action in ("mouse_move", "left_click_drag"):
            coord = arguments.get("coordinate") or arguments.get("Coordinate")
            if not coord or not isinstance(coord, list) or len(coord) < 2:
                return f"Action '{action}' requires a [x, y] coordinate array."
        if action == "scroll":
            coord = arguments.get("coordinate") or arguments.get("Coordinate")
            if not coord or not isinstance(coord, list) or len(coord) < 4:
                return f"Action '{action}' requires a [x, y, dx, dy] coordinate array."
        if action in ("type", "key", "app_open"):
            text = arguments.get("text") or arguments.get("Text", "")
            if not text:
                return f"Action '{action}' requires the 'text' parameter."
        return None

    # ── Low-level helpers ─────────────────────────────────────────────

    @staticmethod
    def _get_cursor_position() -> tuple[float, float]:
        """Return current (x, y) cursor position via CoreGraphics."""
        if not _HAS_QUARTZ:
            return 0.0, 0.0
        event = Quartz.CGEventCreate(None)
        point = Quartz.CGEventGetLocation(event)
        return float(point.x), float(point.y)

    @staticmethod
    def _post_mouse_event(
        event_type: int,
        x: float,
        y: float,
        button: int | None = None,
        click_count: int = 1,
    ) -> None:
        """Post a single CG mouse event."""
        if not _HAS_QUARTZ:
            return
        if button is None:
            button = Quartz.kCGMouseButtonLeft
        ev = Quartz.CGEventCreateMouseEvent(None, event_type, (x, y), button)
        Quartz.CGEventSetIntegerValueField(
            ev, Quartz.kCGMouseEventClickState, click_count
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)

    @staticmethod
    def _smooth_move(
        sx: float,
        sy: float,
        tx: float,
        ty: float,
        duration: float = 0.12,
    ) -> None:
        """Cubic ease-out mouse move from (sx,sy) to (tx,ty)."""
        if not _HAS_QUARTZ:
            return
        steps = max(1, int(duration * 60))
        dt = duration / steps
        for i in range(1, steps + 1):
            t = 1.0 - pow(1.0 - i / steps, 3)  # ease-out cubic
            cx = sx + (tx - sx) * t
            cy = sy + (ty - sy) * t
            ev = Quartz.CGEventCreateMouseEvent(
                None, Quartz.kCGEventMouseMoved, (cx, cy), Quartz.kCGMouseButtonLeft
            )
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
            time.sleep(dt)

    @staticmethod
    def _resolve_keycode(key_name: str) -> int:
        """Resolve a key name to its macOS virtual keycode, or -1."""
        return _KEYCODE_MAP.get(key_name.lower(), -1)

    @staticmethod
    def _resolve_modifiers(mod_names: list[str]) -> int:
        """OR-combine modifier flag masks from a list of modifier names."""
        flags = 0
        for m in mod_names:
            flag = _MODIFIER_FLAGS.get(m.lower(), 0)
            if flag == 0:
                logger.warning("Unknown modifier key: %s", m)
            flags |= flag
        return flags

    # ── Action implementations ────────────────────────────────────────

    def _action_app_list(self) -> StepResult:
        if Cocoa is None:
            return StepResult.error_result("Cocoa unavailable")
        workspace = Cocoa.NSWorkspace.sharedWorkspace()
        apps = workspace.runningApplications()
        names = []
        for app in apps:
            if app.activationPolicy() == Cocoa.NSApplicationActivationPolicyRegular:
                names.append(app.localizedName())
        out = ", ".join(sorted(filter(None, names)))
        return StepResult(output=f"Running applications: {out}", step_type=StepType.COMPUTER_USE)

    def _action_app_open(self, app_name: str) -> StepResult:
        if Cocoa is None:
            return StepResult.error_result("Cocoa unavailable")
        workspace = Cocoa.NSWorkspace.sharedWorkspace()
        success = workspace.launchApplication_(app_name)
        if success:
            return StepResult(output=f"Launched or activated: {app_name}", step_type=StepType.COMPUTER_USE)
        return StepResult.error_result(f"Failed to launch or activate: {app_name}")

    def _action_app_frontmost(self) -> StepResult:
        if Cocoa is None:
            return StepResult.error_result("Cocoa unavailable")
        workspace = Cocoa.NSWorkspace.sharedWorkspace()
        app = workspace.frontmostApplication()
        if app:
            out = f"Frontmost app: {app.localizedName()} (PID: {app.processIdentifier()})"
            return StepResult(output=out, step_type=StepType.COMPUTER_USE)
        return StepResult.error_result("No frontmost application found.")

    def _action_ax_snapshot(self) -> StepResult:
        if Cocoa is None or ApplicationServices is None:
            return StepResult.error_result("macOS native UI extraction unavailable (missing Cocoa/ApplicationServices).")
            
        workspace = Cocoa.NSWorkspace.sharedWorkspace()
        app = workspace.frontmostApplication()
        if not app:
            return StepResult.error_result("No frontmost application found.")
            
        pid = app.processIdentifier()
        ax_app = ApplicationServices.AXUIElementCreateApplication(pid)
        
        def traverse(element, depth=0) -> list[str]:
            if depth > 7: return []  # Depth limit to prevent infinite loops
            
            lines = []
            try:
                err, role = ApplicationServices.AXUIElementCopyAttributeValue(element, "AXRole", None)
                role_str = role if err == 0 else "Unknown"
                
                err, title = ApplicationServices.AXUIElementCopyAttributeValue(element, "AXTitle", None)
                title_str = title if err == 0 else ""
                
                if not title_str:
                    err, desc = ApplicationServices.AXUIElementCopyAttributeValue(element, "AXDescription", None)
                    if err == 0 and desc:
                        title_str = desc
                        
                err, pos_val = ApplicationServices.AXUIElementCopyAttributeValue(element, "AXPosition", None)
                err2, size_val = ApplicationServices.AXUIElementCopyAttributeValue(element, "AXSize", None)
                
                pos_str = ""
                if err == 0 and pos_val and err2 == 0 and size_val:
                    success, point = ApplicationServices.AXValueGetValue(pos_val, ApplicationServices.kAXValueCGPointType, None)
                    success2, size = ApplicationServices.AXValueGetValue(size_val, ApplicationServices.kAXValueCGSizeType, None)
                    if success and success2:
                        cx = point.x + size.width / 2
                        cy = point.y + size.height / 2
                        if cx >= 0 and cy >= 0:
                            pos_str = f"at [{int(cx)}, {int(cy)}]"
                
                repr_str = ""
                if role_str not in ("AXGroup", "AXScrollArea", "AXUnknown", "AXSplitGroup", "AXWebArea", "AXColumn"):
                    if title_str:
                        repr_str = f"{role_str} \"{title_str}\""
                    else:
                        repr_str = f"{role_str}"
                    if pos_str:
                        repr_str += f" {pos_str}"
                        
                if repr_str:
                    lines.append("  " * depth + repr_str)
                    next_depth = depth + 1
                else:
                    next_depth = depth
                    
                err, children = ApplicationServices.AXUIElementCopyAttributeValue(element, "AXChildren", None)
                if err == 0 and children:
                    for child in children[:40]:  # Limit children to prevent explosion
                        lines.extend(traverse(child, next_depth))
            except Exception as exc:
                logger.debug("AX traverse error at depth %d: %s", depth, exc)
                    
            return lines

        out = traverse(ax_app, 0)
        final_str = "\n".join(out)
        if not final_str:
            final_str = "(No semantic UI elements found. Application might not support Accessibility API.)"
            
        return StepResult(
            output=f"UI Tree for {app.localizedName()}:\n{final_str}", 
            step_type=StepType.COMPUTER_USE
        )

    def _action_mouse_move(self, tx: float, ty: float) -> StepResult:
        cx, cy = self._get_cursor_position()
        self._smooth_move(cx, cy, tx, ty)
        return StepResult(
            output=f"Mouse moved to ({int(tx)}, {int(ty)})",
            step_type=StepType.COMPUTER_USE,
        )

    def _action_click(
        self,
        x: float,
        y: float,
        button: int,
        down_type: int,
        up_type: int,
        click_count: int = 1,
        label: str = "click",
    ) -> StepResult:
        for c in range(1, click_count + 1):
            self._post_mouse_event(down_type, x, y, button, c)
            time.sleep(0.02)
            self._post_mouse_event(up_type, x, y, button, c)
            if c < click_count:
                time.sleep(0.04)
        return StepResult(
            output=f"{label} at ({int(x)}, {int(y)})",
            step_type=StepType.COMPUTER_USE,
        )

    def _action_drag(
        self, sx: float, sy: float, tx: float, ty: float
    ) -> StepResult:
        if not _HAS_QUARTZ:
            return StepResult.error_result("Quartz unavailable")
        self._post_mouse_event(
            Quartz.kCGEventLeftMouseDown, sx, sy, Quartz.kCGMouseButtonLeft
        )
        time.sleep(0.05)
        # Intermediate drag events for smooth visual feedback
        steps = max(1, int(0.15 * 60))
        dt = 0.15 / steps
        for i in range(1, steps + 1):
            t = i / steps
            cx = sx + (tx - sx) * t
            cy = sy + (ty - sy) * t
            self._post_mouse_event(
                Quartz.kCGEventLeftMouseDragged, cx, cy, Quartz.kCGMouseButtonLeft
            )
            time.sleep(dt)
        self._post_mouse_event(
            Quartz.kCGEventLeftMouseUp, tx, ty, Quartz.kCGMouseButtonLeft
        )
        return StepResult(
            output=f"Dragged from ({int(sx)}, {int(sy)}) to ({int(tx)}, {int(ty)})",
            step_type=StepType.COMPUTER_USE,
        )

    def _action_type_clipboard(self, text: str) -> StepResult:
        """Type text via clipboard (pbcopy -> cmd+v)."""
        # Save clipboard
        original_clip = None
        try:
            res = subprocess.run(["pbpaste"], capture_output=True, text=True)
            original_clip = res.stdout if res.returncode == 0 else ""
        except Exception:
            pass

        try:
            # Write new text
            p = subprocess.Popen(["pbcopy"], stdin=subprocess.PIPE)
            p.communicate(text.encode("utf-8"))
            if p.returncode != 0:
                raise RuntimeError("pbcopy failed")
                
            # Press cmd+v
            res = self._action_key("cmd+v")
            if not res.success:
                raise RuntimeError("cmd+v failed")
            time.sleep(0.1) # Wait for paste effect
        finally:
            if original_clip is not None:
                try:
                    p = subprocess.Popen(["pbcopy"], stdin=subprocess.PIPE)
                    p.communicate(original_clip.encode("utf-8"))
                except Exception:
                    logger.debug("Failed to restore clipboard")

        return StepResult(output=f"Typed {len(text)} characters (via clipboard)", step_type=StepType.COMPUTER_USE)

    def _action_type(self, text: str) -> StepResult:
        """Type arbitrary Unicode text character-by-character or via clipboard."""
        if not _HAS_QUARTZ:
            return StepResult.error_result("Quartz unavailable")
        if not text:
            return StepResult(output="Typed 0 characters", step_type=StepType.COMPUTER_USE)
        if len(text) > 20 or "\n" in text:
            return self._action_type_clipboard(text)
            
        for ch in text:
            ev_down = Quartz.CGEventCreateKeyboardEvent(None, 0, True)
            ev_up = Quartz.CGEventCreateKeyboardEvent(None, 0, False)
            Quartz.CGEventKeyboardSetUnicodeString(ev_down, 1, ch)
            Quartz.CGEventKeyboardSetUnicodeString(ev_up, 1, ch)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev_down)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev_up)
            time.sleep(0.008)
        return StepResult(
            output=f"Typed {len(text)} characters",
            step_type=StepType.COMPUTER_USE,
        )

    def _action_key(self, combo: str) -> StepResult:
        """Press a key combo like 'cmd+c', 'ctrl+shift+tab', 'Return'."""
        if not _HAS_QUARTZ:
            return StepResult.error_result("Quartz unavailable")

        parts = [p.strip() for p in combo.split("+")]
        main_key = parts[-1]
        mod_names = parts[:-1]

        code = self._resolve_keycode(main_key)
        if code < 0:
            return StepResult.error_result(
                f"Unknown key: '{main_key}'. Available keys: "
                f"{sorted(_KEYCODE_MAP.keys())}"
            )

        mod_codes = [self._resolve_keycode(m) for m in mod_names if self._resolve_keycode(m) >= 0]
        flags = self._resolve_modifiers(mod_names)

        # Press modifiers safely using actual keydown events, just like claude-code
        pressed_mods = []
        try:
            for m_code in mod_codes:
                ev = Quartz.CGEventCreateKeyboardEvent(None, m_code, True)
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
                pressed_mods.append(m_code)
                time.sleep(0.008)

            ev_down = Quartz.CGEventCreateKeyboardEvent(None, code, True)
            ev_up = Quartz.CGEventCreateKeyboardEvent(None, code, False)
            if flags:
                Quartz.CGEventSetFlags(ev_down, flags)
                Quartz.CGEventSetFlags(ev_up, flags)
            
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev_down)
            time.sleep(0.02)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev_up)

        finally:
            # Release all pressed modifiers in reverse order
            for m_code in reversed(pressed_mods):
                ev = Quartz.CGEventCreateKeyboardEvent(None, m_code, False)
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
                time.sleep(0.008)

        return StepResult(
            output=f"Pressed key combo: {combo}",
            step_type=StepType.COMPUTER_USE,
        )

    def _action_scroll(self, x: float, y: float, dx: float, dy: float) -> StepResult:
        if not _HAS_QUARTZ:
            return StepResult.error_result("Quartz unavailable")
        
        # Settle first
        cx, cy = self._get_cursor_position()
        self._smooth_move(cx, cy, x, y, duration=0.08)
        time.sleep(0.05)
        
        # Scroll - CoreGraphics event
        # CGEventCreateScrollWheelEvent(source, units, wheelCount, wheel1 (Y), wheel2 (X))
        # Note: units=0 (lines), 1 (pixels)
        ev = Quartz.CGEventCreateScrollWheelEvent(None, 0, 2, int(dy), int(dx))
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)

        return StepResult(output=f"Scrolled dx={dx}, dy={dy} at ({int(x)}, {int(y)})", step_type=StepType.COMPUTER_USE)

    def _action_screenshot(self) -> StepResult:
        """Capture full screen via macOS screencapture, return base64 PNG."""
        path = f"/tmp/cortex_screenshot_{uuid.uuid4().hex[:8]}.png"
        try:
            if os.path.exists(path):
                os.remove(path)
            result = subprocess.run(
                ["screencapture", "-x", "-C", path],
                capture_output=True,
                timeout=10,
            )
            if result.returncode != 0:
                return StepResult.error_result(
                    f"screencapture failed (exit {result.returncode}): "
                    f"{result.stderr.decode(errors='replace')}"
                )
            with open(path, "rb") as f:
                img_bytes = f.read()
            b64 = base64.b64encode(img_bytes).decode("ascii")
            return StepResult(
                output=f"Screenshot captured ({len(img_bytes)} bytes).",
                step_type=StepType.COMPUTER_USE,
                metadata={"screenshot_base64": b64, "format": "png"},
            )
        except subprocess.TimeoutExpired:
            return StepResult.error_result("screencapture timed out (10s)")
        except OSError as e:
            return StepResult.error_result(f"Screenshot I/O error: {e}")
        finally:
            if os.path.exists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass

    # Actions that modify screen state and should return a screenshot
    _MUTATING_ACTIONS = frozenset({
        "left_click", "right_click", "middle_click", "double_click",
        "left_click_drag", "scroll", "type", "key",
        "mouse_move", "app_open",
    })

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        if not _HAS_QUARTZ:
            return StepResult.error_result(
                "pyobjc-framework-Quartz is not installed or not available. "
                "This tool requires macOS. Install with: "
                "pip install pyobjc-framework-Quartz"
            )

        # Enforce mutual exclusion: ensure this turn acquired the lock in engine.py
        session_id = context.metadata.get("root_conversation_id") or context.metadata.get("conversation_id")
        if session_id:
            from cortex.tools.computer_lock import is_lock_held_by_session
            if not is_lock_held_by_session(session_id):
                return StepResult.error_result(
                    "Cannot execute action: The computer is currently locked and being used by another session. "
                    "You cannot control the desktop right now. Please wait or cancel the other session."
                )

        return self._dispatch_with_auto_screenshot(arguments)

    def _dispatch_with_auto_screenshot(self, arguments: dict[str, Any]) -> StepResult:
        """Dispatch action, then auto-capture screenshot for mutating actions."""
        result = self._dispatch(arguments)
        action = arguments.get("action", "")

        # Auto-screenshot is disabled by default to save tokens unless strictly opted-in.
        if os.getenv("CORTEX_COMPUTER_AUTO_SCREENSHOT", "false").lower() not in ("true", "1", "yes"):
            return result

        # Only auto-screenshot if action succeeded and is mutating
        if not result.success or action not in self._MUTATING_ACTIONS:
            return result

        # Wait briefly for UI to settle after the action
        time.sleep(0.3)

        # Take follow-up screenshot
        try:
            screenshot_result = self._action_screenshot()
            if screenshot_result.success and screenshot_result.metadata.get("screenshot_base64"):
                # Merge screenshot into the action result
                result.metadata["screenshot_base64"] = screenshot_result.metadata["screenshot_base64"]
                result.metadata["format"] = screenshot_result.metadata.get("format", "png")
                result.output = f"{result.output}\n[Auto-screenshot attached after action]"
        except Exception as e:
            logger.warning("Auto-screenshot after %s failed (non-fatal): %s", action, e)

        return result

    def _dispatch(self, arguments: dict[str, Any]) -> StepResult:
        """Internal action dispatcher."""
        action: str = arguments.get("action", "")
        coord = arguments.get("coordinate") or arguments.get("Coordinate")
        text: str = arguments.get("text") or arguments.get("Text", "")

        # Parse target coordinates (if provided)
        tx: float | None = None
        ty: float | None = None
        if coord and isinstance(coord, list) and len(coord) >= 2:
            tx, ty = float(coord[0]), float(coord[1])

        cx, cy = self._get_cursor_position()

        try:
            if action == "mouse_move":
                if tx is None or ty is None:
                    return StepResult.error_result(
                        f"Action '{action}' requires a valid [x, y] coordinate."
                    )
                return self._action_mouse_move(tx, ty)

            elif action == "left_click":
                click_x, click_y = (tx, ty) if tx is not None else (cx, cy)
                # Move to target first if coordinates specified
                if tx is not None and ty is not None:
                    self._smooth_move(cx, cy, tx, ty, duration=0.08)
                return self._action_click(
                    click_x, click_y,
                    Quartz.kCGMouseButtonLeft,
                    Quartz.kCGEventLeftMouseDown,
                    Quartz.kCGEventLeftMouseUp,
                    label="Left click",
                )

            elif action == "right_click":
                click_x, click_y = (tx, ty) if tx is not None else (cx, cy)
                if tx is not None and ty is not None:
                    self._smooth_move(cx, cy, tx, ty, duration=0.08)
                return self._action_click(
                    click_x, click_y,
                    Quartz.kCGMouseButtonRight,
                    Quartz.kCGEventRightMouseDown,
                    Quartz.kCGEventRightMouseUp,
                    label="Right click",
                )

            elif action == "middle_click":
                click_x, click_y = (tx, ty) if tx is not None else (cx, cy)
                if tx is not None and ty is not None:
                    self._smooth_move(cx, cy, tx, ty, duration=0.08)
                return self._action_click(
                    click_x, click_y,
                    Quartz.kCGMouseButtonCenter,
                    Quartz.kCGEventOtherMouseDown,
                    Quartz.kCGEventOtherMouseUp,
                    label="Middle click",
                )

            elif action == "double_click":
                click_x, click_y = (tx, ty) if tx is not None else (cx, cy)
                if tx is not None and ty is not None:
                    self._smooth_move(cx, cy, tx, ty, duration=0.08)
                return self._action_click(
                    click_x, click_y,
                    Quartz.kCGMouseButtonLeft,
                    Quartz.kCGEventLeftMouseDown,
                    Quartz.kCGEventLeftMouseUp,
                    click_count=2,
                    label="Double click",
                )

            elif action == "left_click_drag":
                if tx is None or ty is None:
                    return StepResult.error_result(
                        f"Action '{action}' requires a valid [x, y] coordinate."
                    )
                return self._action_drag(cx, cy, tx, ty)

            elif action == "scroll":
                if tx is None or ty is None or not coord or len(coord) < 4:
                    return StepResult.error_result(
                        f"Action '{action}' requires a valid [x, y, dx, dy] coordinate."
                    )
                dx, dy = float(coord[2]), float(coord[3])
                return self._action_scroll(tx, ty, dx, dy)

            elif action == "type":
                return self._action_type(text)

            elif action == "key":
                return self._action_key(text)

            elif action == "cursor_position":
                return StepResult(
                    output=f"Cursor position: [{int(cx)}, {int(cy)}]",
                    step_type=StepType.COMPUTER_USE,
                )

            elif action == "screenshot":
                return self._action_screenshot()

            elif action == "app_list":
                return self._action_app_list()

            elif action == "app_open":
                return self._action_app_open(text)

            elif action == "app_frontmost":
                return self._action_app_frontmost()

            elif action == "ax_snapshot":
                return self._action_ax_snapshot()

            else:
                return StepResult.error_result(
                    f"Unknown action: '{action}'. Supported: "
                    "key, type, mouse_move, left_click, right_click, "
                    "middle_click, double_click, left_click_drag, scroll, "
                    "screenshot, cursor_position, app_list, app_open, "
                    "app_frontmost, ax_snapshot"
                )
        except Exception as e:
            logger.exception("ComputerTool.execute failed for action=%s", action)
            return StepResult.error_result(f"Computer tool error: {e}")
