"""
Universal Browser Tools — 10 atomic tools for LLM-driven browser control.

These tools work together with BrowserManager's active_page + ref system:

  Core Loop:
    1. browser_navigate(url) → opens page, returns title
    2. browser_snapshot()    → returns Accessibility Tree with [ref=e1] labels
    3. browser_click(ref)    → clicks element by ref or CSS selector
    4. browser_fill(ref, text) → fills input by ref
    5. browser_press_key(key) → sends keyboard events
    6. browser_scroll(direction) → scrolls page or element
    7. browser_screenshot()  → takes a screenshot for visual verification
    8. browser_evaluate(js)  → executes arbitrary JavaScript
    9. browser_wait_for(condition) → waits for navigation/selector/timeout
    10. browser_select(ref, values) → selects dropdown options

  Design principles:
    - Ref-first: prefer ref IDs from snapshot for deterministic interaction
    - AI-Friendly errors: Playwright errors are translated to actionable suggestions
    - Stateful: all tools share the same active page via BrowserManager
    - Minimal: each tool does one thing well, letting the LLM orchestrate
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool
from cortex.browser_manager import BrowserManager
from cortex.browser_snapshot import to_ai_friendly_error
from cortex.browser_diff import diff_snapshots

logger = logging.getLogger(__name__)

# Default timeout for browser operations (ms)
DEFAULT_TIMEOUT = 15000


# ── Defensive parameter helpers ─────────────────────────────────────
# These silently coerce any garbage from weak/small LLMs to valid defaults.
# Design principle: a model that passes NO params should get a useful result;
# a model that passes WRONG types should never crash.

def _safe_str(val: Any, *, default: str | None = None, allowed: tuple | None = None) -> str | None:
    """Coerce to str; if not in allowed set, return default."""
    if val is None:
        return default
    s = str(val).strip().lower()
    if allowed and s not in allowed:
        return default
    return s or default


def _safe_int(val: Any, *, default: int | None = None, min_val: int = 0) -> int | None:
    """Coerce to int; clamp to min_val. Returns default for garbage."""
    if val is None:
        return default
    try:
        n = int(float(val))  # handles "3", 3.0, "3.5" etc.
        return max(n, min_val)
    except (ValueError, TypeError):
        return default


def _safe_bool(val: Any, *, default: bool = False) -> bool:
    """Coerce to bool. Handles 'true'/'false'/1/0/'yes'/'no' etc."""
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val).strip().lower()
    if s in ("true", "1", "yes", "on"):
        return True
    if s in ("false", "0", "no", "off", ""):
        return False
    return default


# ═══════════════════════════════════════════════════════════════════════
# 1. BROWSER NAVIGATE
# ═══════════════════════════════════════════════════════════════════════

class BrowserNavigateTool(Tool):
    """Navigate the active browser page to a URL."""

    def tool_name(self) -> str:
        return StepType.BROWSER_NAVIGATE.value

    def tool_description(self) -> str:
        return (
            "Navigate the browser to a URL. Returns the page title and current URL. "
            "This is the entry point for browser interactions. After navigating, "
            "use browser_snapshot to see the page elements."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "The URL to navigate to (e.g. 'https://www.google.com')",
                },
                "wait_until": {
                    "type": "string",
                    "enum": ["load", "domcontentloaded", "networkidle"],
                    "description": "When to consider navigation done. Default: 'domcontentloaded'",
                },
            },
            "required": ["url"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return asyncio.get_event_loop().run_until_complete(
            self.async_execute(arguments, context)
        )

    async def async_execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        url = arguments.get("url", "").strip()
        if not url:
            return StepResult.error_result("URL is required", StepType.BROWSER_NAVIGATE)

        # Auto-add https:// if missing
        if not url.startswith(("http://", "https://", "file://")):
            url = f"https://{url}"

        wait_until = arguments.get("wait_until", "domcontentloaded")

        try:
            manager = await BrowserManager.get_instance()
            page = await manager.get_active_page()

            response = await page.goto(url, wait_until=wait_until, timeout=DEFAULT_TIMEOUT)
            title = await page.title()
            current_url = page.url

            status = response.status if response else "unknown"
            result = f"✅ Navigated to: {current_url}\nTitle: {title}\nStatus: {status}"
            result += "\n\n💡 Use browser_snapshot to see page elements and get ref IDs for interaction."

            return StepResult(output=result, step_type=StepType.BROWSER_NAVIGATE)

        except Exception as e:
            error_msg = to_ai_friendly_error(e, url)
            return StepResult.error_result(error_msg, StepType.BROWSER_NAVIGATE)


# ═══════════════════════════════════════════════════════════════════════
# 2. BROWSER SNAPSHOT
# ═══════════════════════════════════════════════════════════════════════

class BrowserSnapshotTool(Tool):
    """Take an Accessibility Tree snapshot with ref IDs for element interaction."""

    def tool_name(self) -> str:
        return StepType.BROWSER_SNAPSHOT.value

    def tool_description(self) -> str:
        return (
            "Capture the current page's DOM for interaction or reading.\n\n"
            "FORMAT SELECTION:\n"
            "- format='text': Pure readable text. Best for READING content (articles, posts). Very token-efficient.\n"
            "- format='aria': Interactive tree with ref IDs for clicking/typing. Best for UI INTERACTION.\n\n"
            "EFFICIENCY TIPS for aria mode on complex/heavy pages:\n"
            "- Set compact=true to strip empty structural nodes (always recommended).\n"
            "- Set max_depth=5 to limit tree nesting and reduce noise.\n"
            "- Set interactive_only=true when you only need buttons, links, and inputs.\n"
            "- Set diff=true after the first snapshot to see only changes.\n"
            "- Set max_chars to limit output length for tight context windows."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "format": {
                    "type": "string",
                    "description": "Output format: 'aria' for interactive tree (default), 'text' for clean readable text.",
                    "enum": ["aria", "text"],
                },
                "max_chars": {
                    "type": "integer",
                    "description": "Maximum characters to return. Default is 10000.",
                },
                "max_depth": {
                    "type": "integer",
                    "description": "Limit nesting depth for ARIA tree. Helps reduce noise on heavy sites.",
                },
                "interactive_only": {
                    "type": "boolean",
                    "description": "Only show interactive elements (buttons, links). Default: false",
                },
                "cursor": {
                    "type": "boolean",
                    "description": "Also detect cursor:pointer/onclick elements without roles.",
                },
                "diff": {
                    "type": "boolean",
                    "description": "Show only changes since last snapshot.",
                },
                "compact": {
                    "type": "boolean",
                    "description": "Remove empty structural branches. Default: false",
                },
                "selector": {
                    "type": "string",
                    "description": "CSS selector to scope the snapshot.",
                },
            },
            "required": [],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return asyncio.get_event_loop().run_until_complete(
            self.async_execute(arguments, context)
        )

    async def async_execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        # ── Defensive parameter normalization ──
        # Weak/small models may pass wrong types, garbage values, or skip params entirely.
        # We silently coerce everything to valid defaults so any model works without errors.
        fmt = _safe_str(arguments.get("format"), default="aria", allowed=("aria", "text"))
        max_chars = _safe_int(arguments.get("max_chars"), default=10000, min_val=50)
        max_depth = _safe_int(arguments.get("max_depth"), default=None, min_val=1)
        interactive_only = _safe_bool(arguments.get("interactive_only"), default=False)
        cursor = _safe_bool(arguments.get("cursor"), default=False)
        diff_mode = _safe_bool(arguments.get("diff"), default=False)
        compact = _safe_bool(arguments.get("compact"), default=False)
        selector = _safe_str(arguments.get("selector"), default=None)

        try:
            manager = await BrowserManager.get_instance()
            page = await manager.get_active_page()
            current_url = page.url
            title = await page.title()

            parts = [f"Page: {title}", f"URL: {current_url}", ""]

            if fmt == "text":
                # PinchTab-style coarse-grained pure text extraction
                text_content = await manager.get_text(selector)
                if len(text_content) > max_chars:
                    text_content = text_content[:max_chars] + f"\n... [Truncated at {max_chars} chars]"
                parts.append("## Readable Text Content Focus")
                parts.append(text_content)
            else:
                # Save previous snapshot for diff
                prev_snapshot = manager.last_snapshot

                snapshot_kwargs = {
                    "interactive_only": interactive_only,
                    "cursor": cursor,
                    "compact": compact,
                }
                if max_depth is not None:
                    snapshot_kwargs["max_depth"] = max_depth
                if selector:
                    snapshot_kwargs["selector"] = selector

                result = await manager.get_snapshot(**snapshot_kwargs)

                if result.stats:
                    stats_str = ", ".join(f"{k}={v}" for k, v in result.stats.items())
                    parts.insert(2, f"Stats: {stats_str}")

                if diff_mode and prev_snapshot:
                    diff_result = diff_snapshots(prev_snapshot, result.tree)
                    parts.append("## Changes since last snapshot:")
                    diff_str = diff_result["diff"]
                    if len(diff_str) > max_chars:
                        diff_str = diff_str[:max_chars] + f"\n... [Truncated at {max_chars} chars]"
                    parts.append(diff_str)
                else:
                    tree_str = result.tree
                    if len(tree_str) > max_chars:
                        tree_str = tree_str[:max_chars] + f"\n... [Truncated at {max_chars} chars]"
                    parts.append(tree_str)

            return StepResult(output="\n".join(parts), step_type=StepType.BROWSER_SNAPSHOT)

        except Exception as e:
            error_msg = to_ai_friendly_error(e, "snapshot")
            return StepResult.error_result(error_msg, StepType.BROWSER_SNAPSHOT)


# ═══════════════════════════════════════════════════════════════════════
# 3. BROWSER SCREENSHOT
# ═══════════════════════════════════════════════════════════════════════

class BrowserScreenshotTool(Tool):
    """Take a screenshot of the current browser page."""

    def tool_name(self) -> str:
        return StepType.BROWSER_SCREENSHOT.value

    def tool_description(self) -> str:
        return (
            "Take a screenshot of the current browser page and return it as base64 PNG. "
            "Useful for visual verification of page state, debugging, or when the "
            "Accessibility Tree doesn't capture enough visual context."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "full_page": {
                    "type": "boolean",
                    "description": "Capture the entire scrollable page. Default: false (viewport only)",
                },
                "selector": {
                    "type": "string",
                    "description": "CSS selector to screenshot a specific element instead of the full page.",
                },
                "save_path": {
                    "type": "string",
                    "description": "File path to save the screenshot (optional). If omitted, returns base64.",
                },
                "highlight_refs": {
                    "type": "boolean",
                    "description": "If true, draws bounding boxes around all refs from the last snapshot before screenshotting. Default: false.",
                },
            },
            "required": [],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return asyncio.get_event_loop().run_until_complete(
            self.async_execute(arguments, context)
        )

    async def async_execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        full_page = arguments.get("full_page", False)
        selector = arguments.get("selector")
        save_path = arguments.get("save_path")
        highlight_refs = arguments.get("highlight_refs", False)

        try:
            manager = await BrowserManager.get_instance()
            page = await manager.get_active_page()

            screenshot_args = {"full_page": full_page, "type": "png"}

            if highlight_refs and manager.ref_map:
                boxes_data = []
                for ref_id, info in manager.ref_map.items():
                    try:
                        loc = manager.get_locator(ref_id, page)
                        box = await loc.bounding_box(timeout=500)
                        if box:
                            boxes_data.append({
                                "ref": ref_id,
                                "x": box["x"],
                                "y": box["y"],
                                "w": box["width"],
                                "h": box["height"]
                            })
                    except Exception:
                        pass
                
                boxes_script = """
                (boxes) => {
                    const container = document.createElement('div');
                    container.id = 'cortex-overlay-container';
                    container.style.position = 'absolute';
                    container.style.top = '0';
                    container.style.left = '0';
                    container.style.width = '100%';
                    container.style.height = '100%';
                    container.style.pointerEvents = 'none';
                    container.style.zIndex = '2147483647';
                    document.documentElement.appendChild(container);
                    
                    boxes.forEach(box => {
                        const el = document.createElement('div');
                        el.style.position = 'absolute';
                        el.style.left = box.x + 'px';
                        el.style.top = box.y + 'px';
                        el.style.width = box.w + 'px';
                        el.style.height = box.h + 'px';
                        el.style.border = '2px solid red';
                        el.style.backgroundColor = 'rgba(255,0,0,0.1)';
                        el.style.boxSizing = 'border-box';
                        
                        const label = document.createElement('span');
                        label.textContent = box.ref;
                        label.style.position = 'absolute';
                        label.style.top = '-15px';
                        label.style.left = '0';
                        label.style.backgroundColor = 'red';
                        label.style.color = 'white';
                        label.style.fontSize = '12px';
                        label.style.padding = '0 2px';
                        
                        el.appendChild(label);
                        container.appendChild(el);
                    });
                }
                """
                await page.evaluate(boxes_script, boxes_data)

            if selector:
                element = page.locator(selector)
                screenshot_bytes = await element.screenshot(**screenshot_args)
            else:
                screenshot_bytes = await page.screenshot(**screenshot_args)

            if highlight_refs and manager.ref_map:
                await page.evaluate("() => { const c = document.getElementById('cortex-overlay-container'); if(c) c.remove(); }")

            if save_path:
                save_path = os.path.expanduser(save_path)
                os.makedirs(os.path.dirname(save_path) or ".", exist_ok=True)
                with open(save_path, "wb") as f:
                    f.write(screenshot_bytes)
                size_kb = len(screenshot_bytes) / 1024
                return StepResult(
                    output=f"✅ Screenshot saved to: {save_path} ({size_kb:.1f} KB)",
                    step_type=StepType.BROWSER_SCREENSHOT,
                )

            # Return as base64
            b64 = base64.b64encode(screenshot_bytes).decode()
            size_kb = len(screenshot_bytes) / 1024
            return StepResult(
                output=f"✅ Screenshot captured ({size_kb:.1f} KB)\nBase64 (first 200 chars): {b64[:200]}...",
                step_type=StepType.BROWSER_SCREENSHOT,
                metadata={"image_base64": b64, "mime_type": "image/png"},
            )

        except Exception as e:
            error_msg = to_ai_friendly_error(e, selector or "page")
            return StepResult.error_result(error_msg, StepType.BROWSER_SCREENSHOT)


# ═══════════════════════════════════════════════════════════════════════
# 4. BROWSER CLICK
# ═══════════════════════════════════════════════════════════════════════

class BrowserClickTool(Tool):
    """Click an element using ref ID or CSS selector."""

    def tool_name(self) -> str:
        return StepType.BROWSER_CLICK.value

    def tool_description(self) -> str:
        return (
            "Click an element on the page. Use a ref ID from browser_snapshot (e.g. 'e3') "
            "or a CSS selector. After clicking, use browser_snapshot to see the updated page.\n"
            "Examples:\n"
            "  - browser_click(selector='e3')     → click element with ref=e3\n"
            "  - browser_click(selector='@e3')    → same as above\n"
            "  - browser_click(selector='#login') → click by CSS selector"
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "selector": {
                    "type": "string",
                    "description": "Ref ID (e.g. 'e3', '@e3') or CSS selector for the element to click.",
                },
                "button": {
                    "type": "string",
                    "enum": ["left", "right", "middle"],
                    "description": "Mouse button. Default: 'left'",
                },
                "click_count": {
                    "type": "integer",
                    "description": "Number of clicks (2 for double-click). Default: 1",
                },
                "delay": {
                    "type": "integer",
                    "description": "Delay between mousedown and mouseup in ms. Default: 0",
                },
            },
            "required": ["selector"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return asyncio.get_event_loop().run_until_complete(
            self.async_execute(arguments, context)
        )

    async def async_execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        selector = arguments.get("selector", "").strip()
        if not selector:
            return StepResult.error_result("selector is required", StepType.BROWSER_CLICK)

        button = arguments.get("button", "left")
        click_count = arguments.get("click_count", 1)
        delay = arguments.get("delay", 0)

        try:
            manager = await BrowserManager.get_instance()
            page = await manager.get_active_page()
            locator = manager.get_locator(selector, page)

            await locator.click(
                button=button,
                click_count=click_count,
                delay=delay,
                timeout=DEFAULT_TIMEOUT,
            )

            # Wait a beat for any navigation/animation
            await page.wait_for_timeout(300)

            current_url = page.url
            return StepResult(
                output=f'✅ Clicked "{selector}"\nCurrent URL: {current_url}\n\n'
                       f'💡 Use browser_snapshot to see the updated page.',
                step_type=StepType.BROWSER_CLICK,
            )

        except ValueError as e:
            # Ref not found — this is already an AI-friendly message
            return StepResult.error_result(str(e), StepType.BROWSER_CLICK)
        except Exception as e:
            error_msg = to_ai_friendly_error(e, selector)
            return StepResult.error_result(error_msg, StepType.BROWSER_CLICK)


# ═══════════════════════════════════════════════════════════════════════
# 5. BROWSER FILL
# ═══════════════════════════════════════════════════════════════════════

class BrowserFillTool(Tool):
    """Fill a text input or textarea."""

    def tool_name(self) -> str:
        return StepType.BROWSER_FILL.value

    def tool_description(self) -> str:
        return (
            "Fill text into an input field, textarea, or contenteditable element. "
            "Use a ref ID from browser_snapshot (e.g. 'e2') or a CSS selector.\n"
            "- fill: replaces existing content (fast, uses Playwright's fill())\n"
            "- type: simulates keyboard input character by character (use for autocomplete fields)\n"
            "Set 'clear' to false to append instead of replacing."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "selector": {
                    "type": "string",
                    "description": "Ref ID (e.g. 'e2') or CSS selector for the input element.",
                },
                "text": {
                    "type": "string",
                    "description": "The text to type or fill.",
                },
                "clear": {
                    "type": "boolean",
                    "description": "Clear existing content before filling. Default: true",
                },
                "simulate_typing": {
                    "type": "boolean",
                    "description": "Type character by character instead of using fill(). Default: false",
                },
            },
            "required": ["selector", "text"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return asyncio.get_event_loop().run_until_complete(
            self.async_execute(arguments, context)
        )

    async def async_execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        selector = arguments.get("selector", "").strip()
        text = arguments.get("text", "")
        clear = arguments.get("clear", True)
        simulate = arguments.get("simulate_typing", False)

        if not selector:
            return StepResult.error_result("selector is required", StepType.BROWSER_FILL)
            
        if "text" not in arguments:
            return StepResult.error_result("text is required", StepType.BROWSER_FILL)

        try:
            manager = await BrowserManager.get_instance()
            page = await manager.get_active_page()
            locator = manager.get_locator(selector, page)

            if simulate:
                # Character-by-character typing (for autocomplete, search suggestions)
                if clear:
                    await locator.clear(timeout=DEFAULT_TIMEOUT)
                await locator.press_sequentially(text, delay=50, timeout=DEFAULT_TIMEOUT)
            else:
                if clear:
                    await locator.fill(text, timeout=DEFAULT_TIMEOUT)
                else:
                    # Append to existing value
                    await locator.click(timeout=DEFAULT_TIMEOUT)
                    await page.keyboard.press("End")
                    await locator.press_sequentially(text, delay=20, timeout=DEFAULT_TIMEOUT)

            display_text = text[:50] + "..." if len(text) > 50 else text
            return StepResult(
                output=f'✅ Filled "{selector}" with: "{display_text}"',
                step_type=StepType.BROWSER_FILL,
            )

        except ValueError as e:
            return StepResult.error_result(str(e), StepType.BROWSER_FILL)
        except Exception as e:
            error_msg = to_ai_friendly_error(e, selector)
            return StepResult.error_result(error_msg, StepType.BROWSER_FILL)


# ═══════════════════════════════════════════════════════════════════════
# 6. BROWSER PRESS KEY
# ═══════════════════════════════════════════════════════════════════════

class BrowserPressKeyTool(Tool):
    """Send keyboard events."""

    def tool_name(self) -> str:
        return StepType.BROWSER_PRESS_KEY.value

    def tool_description(self) -> str:
        return (
            "Press keyboard keys on the current page. Supports:\n"
            "- Single keys: Enter, Escape, Tab, Backspace, Delete, ArrowDown, etc.\n"
            "- Key combinations: Meta+a, Control+c, Shift+Enter, Alt+Tab\n"
            "- Special: F1-F12, Home, End, PageUp, PageDown\n"
            "Optionally target a specific element with a ref or CSS selector."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "key": {
                    "type": "string",
                    "description": "Key or key combination (e.g. 'Enter', 'Meta+a', 'Shift+Enter')",
                },
                "selector": {
                    "type": "string",
                    "description": "Optional ref or CSS selector to focus before pressing. If omitted, presses on the focused element.",
                },
            },
            "required": ["key"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return asyncio.get_event_loop().run_until_complete(
            self.async_execute(arguments, context)
        )

    async def async_execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        key = arguments.get("key", "").strip()
        selector = arguments.get("selector", "").strip()

        if not key:
            return StepResult.error_result("key is required", StepType.BROWSER_PRESS_KEY)

        try:
            manager = await BrowserManager.get_instance()
            page = await manager.get_active_page()

            if selector:
                locator = manager.get_locator(selector, page)
                await locator.press(key, timeout=DEFAULT_TIMEOUT)
            else:
                await page.keyboard.press(key)

            return StepResult(
                output=f'✅ Pressed "{key}"' + (f' on "{selector}"' if selector else ""),
                step_type=StepType.BROWSER_PRESS_KEY,
            )

        except ValueError as e:
            return StepResult.error_result(str(e), StepType.BROWSER_PRESS_KEY)
        except Exception as e:
            error_msg = to_ai_friendly_error(e, selector or "page")
            return StepResult.error_result(error_msg, StepType.BROWSER_PRESS_KEY)


# ═══════════════════════════════════════════════════════════════════════
# 7. BROWSER SCROLL
# ═══════════════════════════════════════════════════════════════════════

class BrowserScrollTool(Tool):
    """Scroll the page or a specific element."""

    def tool_name(self) -> str:
        return "browser_scroll"

    def step_type(self) -> StepType:
        return StepType.BROWSER_SCROLL

    def tool_description(self) -> str:
        return (
            "Scroll the page or a specific element. Directions:\n"
            "- 'down': Scroll down one viewport\n"
            "- 'up': Scroll up one viewport\n"
            "- 'bottom': Scroll to page bottom\n"
            "- 'top': Scroll to page top\n"
            "- A ref or CSS selector: Scroll that element into view"
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "direction": {
                    "type": "string",
                    "enum": ["down", "up", "bottom", "top"],
                    "description": "Scroll direction. Default: 'down'",
                },
                "selector": {
                    "type": "string",
                    "description": "Ref or CSS selector to scroll into view. Overrides direction.",
                },
                "amount": {
                    "type": "integer",
                    "description": "Pixels to scroll (for up/down). Default: 500",
                },
            },
            "required": [],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return asyncio.get_event_loop().run_until_complete(
            self.async_execute(arguments, context)
        )

    async def async_execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        direction = arguments.get("direction", "down")
        selector = arguments.get("selector", "").strip()
        amount = arguments.get("amount", 500)

        try:
            manager = await BrowserManager.get_instance()
            page = await manager.get_active_page()

            if selector:
                # Scroll element into view
                locator = manager.get_locator(selector, page)
                await locator.scroll_into_view_if_needed(timeout=DEFAULT_TIMEOUT)
                return StepResult(
                    output=f'✅ Scrolled "{selector}" into view',
                    step_type=self.step_type(),
                )

            # Direction-based scrolling
            if direction == "bottom":
                await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            elif direction == "top":
                await page.evaluate("window.scrollTo(0, 0)")
            elif direction == "up":
                await page.evaluate(f"window.scrollBy(0, -{amount})")
            else:  # down
                await page.evaluate(f"window.scrollBy(0, {amount})")

            # Report scroll position
            position = await page.evaluate(
                "() => ({ y: Math.round(window.scrollY), max: Math.round(document.body.scrollHeight - window.innerHeight) })"
            )
            y = position.get("y", 0)
            max_y = position.get("max", 0)
            pct = round(y / max_y * 100) if max_y > 0 else 0

            return StepResult(
                output=f'✅ Scrolled {direction}. Position: {y}/{max_y}px ({pct}%)',
                step_type=self.step_type(),
            )

        except ValueError as e:
            return StepResult.error_result(str(e), self.step_type())
        except Exception as e:
            error_msg = to_ai_friendly_error(e, selector or "page")
            return StepResult.error_result(error_msg, self.step_type())


# ═══════════════════════════════════════════════════════════════════════
# 8. BROWSER EVALUATE
# ═══════════════════════════════════════════════════════════════════════

class BrowserEvaluateTool(Tool):
    """Execute JavaScript in the browser page."""

    def tool_name(self) -> str:
        return StepType.BROWSER_EVALUATE.value

    def tool_description(self) -> str:
        return (
            "Execute JavaScript code in the current page context. Returns the result as a string.\n"
            "Use cases:\n"
            "- Extract data: 'document.title'\n"
            "- Modify DOM: 'document.querySelector(\".modal\").remove()'\n"
            "- Get computed values: 'getComputedStyle(document.body).backgroundColor'\n"
            "- Complex interactions not covered by other tools"
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "script": {
                    "type": "string",
                    "description": "JavaScript code to execute. Can be an expression or a function body.",
                },
            },
            "required": ["script"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return asyncio.get_event_loop().run_until_complete(
            self.async_execute(arguments, context)
        )

    async def async_execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        script = arguments.get("script", "").strip()
        if not script:
            return StepResult.error_result("script is required", StepType.BROWSER_EVALUATE)

        try:
            manager = await BrowserManager.get_instance()
            page = await manager.get_active_page()

            result = await page.evaluate(script)

            # Format result for display
            if result is None:
                result_str = "(undefined/null)"
            elif isinstance(result, (dict, list)):
                import json
                result_str = json.dumps(result, ensure_ascii=False, indent=2)
                # Truncate large outputs
                if len(result_str) > 5000:
                    result_str = result_str[:5000] + f"\n... (truncated, total {len(result_str)} chars)"
            else:
                result_str = str(result)
                if len(result_str) > 5000:
                    result_str = result_str[:5000] + f"\n... (truncated, total {len(result_str)} chars)"

            return StepResult(
                output=f"✅ JavaScript executed:\n{result_str}",
                step_type=StepType.BROWSER_EVALUATE,
            )

        except Exception as e:
            error_msg = f'JavaScript execution failed: {str(e)}'
            return StepResult.error_result(error_msg, StepType.BROWSER_EVALUATE)


# ═══════════════════════════════════════════════════════════════════════
# 9. BROWSER WAIT FOR
# ═══════════════════════════════════════════════════════════════════════

class BrowserWaitForTool(Tool):
    """Wait for page conditions."""

    def tool_name(self) -> str:
        return StepType.BROWSER_WAIT_FOR.value

    def tool_description(self) -> str:
        return (
            "Wait for a condition before proceeding. Useful after actions that trigger loading.\n"
            "Conditions:\n"
            "- selector: Wait for a CSS selector to appear on the page\n"
            "- navigation: Wait for page URL to change\n"
            "- load_state: Wait for 'load', 'domcontentloaded', or 'networkidle'\n"
            "- timeout: Simply wait for a specified number of milliseconds"
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "selector": {
                    "type": "string",
                    "description": "CSS selector to wait for (element must become visible).",
                },
                "load_state": {
                    "type": "string",
                    "enum": ["load", "domcontentloaded", "networkidle"],
                    "description": "Wait for a specific page load state.",
                },
                "timeout": {
                    "type": "integer",
                    "description": "Timeout in milliseconds. Default: 10000",
                },
                "url": {
                    "type": "string",
                    "description": "Wait for URL to contain this string (partial match).",
                },
            },
            "required": [],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return asyncio.get_event_loop().run_until_complete(
            self.async_execute(arguments, context)
        )

    async def async_execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        selector = arguments.get("selector", "").strip()
        load_state = arguments.get("load_state", "").strip()
        timeout = arguments.get("timeout", 10000)
        url_pattern = arguments.get("url", "").strip()

        try:
            manager = await BrowserManager.get_instance()
            page = await manager.get_active_page()

            waited_for = []

            if selector:
                await page.wait_for_selector(selector, state="visible", timeout=timeout)
                waited_for.append(f'selector "{selector}" appeared')

            if load_state:
                await page.wait_for_load_state(load_state, timeout=timeout)
                waited_for.append(f'load state "{load_state}" reached')

            if url_pattern:
                await page.wait_for_url(f"**{url_pattern}**", timeout=timeout)
                waited_for.append(f'URL contains "{url_pattern}"')

            if not waited_for:
                # Just a simple timeout
                await page.wait_for_timeout(timeout)
                waited_for.append(f'{timeout}ms elapsed')

            current_url = page.url
            result = f'✅ Wait complete: {", ".join(waited_for)}\nCurrent URL: {current_url}'
            return StepResult(output=result, step_type=StepType.BROWSER_WAIT_FOR)

        except Exception as e:
            error_msg = to_ai_friendly_error(e, selector or "page")
            return StepResult.error_result(error_msg, StepType.BROWSER_WAIT_FOR)


# ═══════════════════════════════════════════════════════════════════════
# 10. BROWSER SELECT
# ═══════════════════════════════════════════════════════════════════════

class BrowserSelectTool(Tool):
    """Select options from a dropdown/select element."""

    def tool_name(self) -> str:
        return "browser_select"

    def step_type(self) -> StepType:
        return StepType.BROWSER_SELECT

    def tool_description(self) -> str:
        return (
            "Select one or more options from a <select> dropdown element. "
            "Use a ref from browser_snapshot or a CSS selector.\n"
            "Values can be the option's value attribute, label text, or index."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "selector": {
                    "type": "string",
                    "description": "Ref ID or CSS selector for the <select> element.",
                },
                "values": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Option values or labels to select.",
                },
                "by_index": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "Select options by 0-based index instead of value.",
                },
            },
            "required": ["selector"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return asyncio.get_event_loop().run_until_complete(
            self.async_execute(arguments, context)
        )

    async def async_execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        selector = arguments.get("selector", "").strip()
        values = arguments.get("values", [])
        by_index = arguments.get("by_index", [])

        if not selector:
            return StepResult.error_result("selector is required", self.step_type())

        try:
            manager = await BrowserManager.get_instance()
            page = await manager.get_active_page()
            locator = manager.get_locator(selector, page)

            if by_index:
                selected = await locator.select_option(
                    index=by_index, timeout=DEFAULT_TIMEOUT
                )
            elif values:
                # Try by value first, fall back to label
                try:
                    selected = await locator.select_option(
                        value=values, timeout=DEFAULT_TIMEOUT
                    )
                except Exception:
                    selected = await locator.select_option(
                        label=values, timeout=DEFAULT_TIMEOUT
                    )
            else:
                return StepResult.error_result(
                    "Either 'values' or 'by_index' is required", self.step_type()
                )

            return StepResult(
                output=f'✅ Selected {selected} in "{selector}"',
                step_type=self.step_type(),
            )

        except ValueError as e:
            return StepResult.error_result(str(e), self.step_type())
        except Exception as e:
            error_msg = to_ai_friendly_error(e, selector)
            return StepResult.error_result(error_msg, self.step_type())


# ═══════════════════════════════════════════════════════════════════════
# 11. BROWSER TAB MANAGER
# ═══════════════════════════════════════════════════════════════════════

class BrowserTabTool(Tool):
    """Manage browser tabs (list, switch, close)."""

    _VALID_ACTIONS = {"list", "switch", "close"}

    def tool_name(self) -> str:
        return "browser_tab"

    def step_type(self) -> StepType:
        return StepType.BROWSER_NAVIGATE # Reuse navigate step for now

    def tool_description(self) -> str:
        return (
            "Manage open browser tabs. Provides tab tracking and navigation.\n"
            "- list: List all open tabs and mark the active one.\n"
            "- switch: Switch the active context to a specific tab index.\n"
            "- close: Close a specific tab index (or the active one if omitted)."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "switch", "close"],
                    "default": "list",
                    "description": "What to do with tabs. Default: 'list'",
                },
                "index": {
                    "type": "integer",
                    "description": "Tab index for switch or close operations (0-based).",
                },
            },
        }

    def validate_arguments(self, arguments: dict[str, Any]) -> str | None:
        raw_action = arguments.get("action")
        if raw_action is None:
            return None

        action = str(raw_action).strip().lower()
        if not action:
            return None

        if action not in self._VALID_ACTIONS:
            valid = ", ".join(sorted(self._VALID_ACTIONS))
            return f"Invalid action: '{raw_action}'. Expected one of: {valid}"

        return None

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return asyncio.get_event_loop().run_until_complete(
            self.async_execute(arguments, context)
        )

    async def async_execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        action = str(arguments.get("action") or "list").strip().lower() or "list"
        index = arguments.get("index")

        try:
            manager = await BrowserManager.get_instance()
            pages = getattr(manager, "_pages", [])
            active_page = getattr(manager, "_active_page", None)
            
            if not pages:
                # Fallback if _pages got out of sync
                if active_page:
                    pages = [active_page]

            if action == "list":
                output = []
                for i, p in enumerate(pages):
                    try:
                        title = await p.title()
                        url = p.url
                        is_active = (p == active_page)
                        prefix = "👉" if is_active else "  "
                        output.append(f"{prefix} [{i}] {title[:30]} ({url})")
                    except Exception as e:
                        output.append(f"  [{i}] (Error reading page: {e})")
                
                return StepResult(output="Open Tabs:\n" + "\n".join(output) if output else "No tabs open.", step_type=self.step_type())

            elif action == "switch":
                if index is None or index < 0 or index >= len(pages):
                    return StepResult.error_result(f"Invalid tab index: {index}", self.step_type())
                await manager.set_active_page(pages[index])
                # Bring to front visually
                await pages[index].bring_to_front()
                title = await pages[index].title()
                return StepResult(output=f"✅ Switched to tab [{index}]: {title}", step_type=self.step_type())

            elif action == "close":
                idx_to_close = index if index is not None else pages.index(active_page) if active_page in pages else -1
                if idx_to_close < 0 or idx_to_close >= len(pages):
                    return StepResult.error_result(f"Invalid tab index to close: {idx_to_close}", self.step_type())
                
                p = pages[idx_to_close]
                await p.close()
                # page.on('close') will handle removing it from manager._pages and updating active_page
                return StepResult(output=f"✅ Closed tab [{idx_to_close}]", step_type=self.step_type())
            else:
                return StepResult.error_result(f"Invalid action: '{action}'", self.step_type())

        except Exception as e:
            from cortex.browser_snapshot import to_ai_friendly_error
            error_msg = to_ai_friendly_error(e, "browser_tab")
            return StepResult.error_result(error_msg, self.step_type())

# ═══════════════════════════════════════════════════════════════════════
# 12. BROWSER ASK HUMAN
# ═══════════════════════════════════════════════════════════════════════

class BrowserAskHumanTool(Tool):
    """Pause execution and ask the human user for assistance."""

    def tool_name(self) -> str:
        return "browser_ask_human"

    def step_type(self) -> StepType:
        return StepType.BROWSER_ASK_HUMAN

    def tool_description(self) -> str:
        return (
            "Request human assistance for visual or out-of-band tasks. "
            "Use this ONLY when you are blocked by a CAPTCHA, a QR code that "
            "needs scanning (like WeChat login), or an SMS verification code. "
            "It will snap a screenshot of the current page and pause execution "
            "until the user replies. You can optionally focus the screenshot on a specific CSS selector."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "question": {
                    "type": "string",
                    "description": "Clear instructions for the human user (e.g. 'Please scan this WeChat QR code with your phone').",
                },
                "selector": {
                    "type": "string",
                    "description": "Optional CSS selector to screenshot only a specific element (like the QR code) instead of the whole page.",
                },
            },
            "required": ["question"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return asyncio.get_event_loop().run_until_complete(
            self.async_execute(arguments, context)
        )

    async def async_execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        question = arguments.get("question") or arguments.get("Question")
        selector = arguments.get("selector") or arguments.get("Selector")
        
        from time import time
        
        try:
            manager = await BrowserManager.get_instance()
            if not getattr(manager, "_active_page", None):
                return StepResult.error_result("No active page to screenshot.", self.step_type())
                
            page = getattr(manager, "_active_page") # safe because we checked above
            
            # Save to /tmp which is in the allowed FS roots for /v1/fs
            save_path = f"/tmp/cortex_screenshots/ask_human_{int(time())}.png"
            os.makedirs(os.path.dirname(save_path), exist_ok=True)
            
            if selector:
                element = page.locator(selector)
                await element.screenshot(path=save_path)
            else:
                await page.screenshot(path=save_path)
                
            # Build a proper HTTP URL using the system's configured base URL and /v1/fs.
            # This allows external clients (like mobile apps over Tailscale or Ngrok)
            # to fetch the image correctly without proxying/CORS errors.
            import urllib.parse
            encoded_path = urllib.parse.quote(save_path)
            
            # The context has the public base URL inferred from the client request
            base_url = "http://127.0.0.1:8000"
            if context and getattr(context, "config", None) and getattr(context.config, "public_base_url", None):
                base_url = context.config.public_base_url.rstrip("/")
                
            public_url = f"{base_url}/v1/fs?path={encoded_path}"
                
            return StepResult(
                output=f"🤔 {question}\n![Screenshot]({public_url})",
                step_type=self.step_type(),
                metadata={"awaiting_answer": True},
            )
        except Exception as e:
            from cortex.browser_snapshot import to_ai_friendly_error
            error_msg = to_ai_friendly_error(e, selector or "page")
            return StepResult.error_result(error_msg, self.step_type())

# ═══════════════════════════════════════════════════════════════════════
# Export all tools for registration
# ═══════════════════════════════════════════════════════════════════════

ALL_UNIVERSAL_BROWSER_TOOLS = [
    BrowserNavigateTool,
    BrowserSnapshotTool,
    BrowserScreenshotTool,
    BrowserClickTool,
    BrowserFillTool,
    BrowserPressKeyTool,
    BrowserScrollTool,
    BrowserEvaluateTool,
    BrowserWaitForTool,
    BrowserSelectTool,
    BrowserTabTool,
    BrowserAskHumanTool,
]

def create_all_tools() -> list:
    """Create instances of all universal browser tools."""
    return [cls() for cls in ALL_UNIVERSAL_BROWSER_TOOLS]
