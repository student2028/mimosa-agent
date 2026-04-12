"""
Browser Snapshot — Accessibility Tree + ref system for LLM-driven browser control.

Inspired by moltbot's pw-role-snapshot and agent-browser's snapshot module.
Provides two perception modes:
  1. ARIA snapshot: Parses Playwright's ariaSnapshot() output, adds ref IDs (e1, e2...)
     to interactive/content elements for deterministic targeting.
  2. Cursor-interactive detection: Discovers elements with cursor:pointer, onclick,
     or tabindex that lack proper ARIA roles (common on Chinese websites like XHS/Taobao).

Core workflow:
  Agent calls snapshot → gets a tree with [ref=e1] labels → uses "click ref=e1" to act.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

# ─── Role Classification ───────────────────────────────────────────────

INTERACTIVE_ROLES = frozenset({
    "button", "link", "textbox", "checkbox", "radio", "combobox",
    "listbox", "menuitem", "menuitemcheckbox", "menuitemradio",
    "option", "searchbox", "slider", "spinbutton", "switch",
    "tab", "treeitem",
})

CONTENT_ROLES = frozenset({
    "heading", "cell", "gridcell", "columnheader", "rowheader",
    "listitem", "article", "region", "main", "navigation", "img",
})

STRUCTURAL_ROLES = frozenset({
    "generic", "group", "list", "table", "row", "rowgroup",
    "grid", "treegrid", "menu", "menubar", "toolbar", "tablist",
    "tree", "directory", "document", "application", "presentation",
    "none", "separator", "banner", "contentinfo", "complementary",
})


# ─── Data Types ─────────────────────────────────────────────────────────

@dataclass
class RefInfo:
    """Metadata for a snapshot ref, used to resolve refs to Playwright locators."""
    role: str
    name: str = ""
    nth: int | None = None
    selector: str | None = None  # CSS selector (for cursor-interactive elements)
    frame_idx: int = 0  # 0 is main frame, >0 is child iframe

    @property
    def is_cursor_interactive(self) -> bool:
        return self.role in ("clickable", "focusable")


@dataclass
class SnapshotResult:
    """Result of a snapshot operation."""
    tree: str
    refs: dict[str, RefInfo] = field(default_factory=dict)
    stats: dict[str, int] = field(default_factory=dict)


# ─── Role Name Tracker (for nth disambiguation) ────────────────────────

class _RoleNameTracker:
    """Tracks role+name combinations to detect and index duplicates."""

    def __init__(self):
        self._counts: dict[str, int] = {}
        self._refs_by_key: dict[str, list[str]] = {}

    def _key(self, role: str, name: str) -> str:
        return f"{role}:{name}"

    def get_next_index(self, role: str, name: str) -> int:
        key = self._key(role, name)
        idx = self._counts.get(key, 0)
        self._counts[key] = idx + 1
        return idx

    def track_ref(self, role: str, name: str, ref: str):
        key = self._key(role, name)
        self._refs_by_key.setdefault(key, []).append(ref)

    def get_duplicate_keys(self) -> set[str]:
        return {k for k, refs in self._refs_by_key.items() if len(refs) > 1}


# ─── Core Snapshot Parser ──────────────────────────────────────────────

_LINE_PATTERN = re.compile(r'^(\s*-\s*)(\w+)(?:\s+"([^"]*)")?(.*)$')


def _get_indent_level(line: str) -> int:
    """Get indentation level (spaces / 2)."""
    match = re.match(r'^(\s*)', line)
    return len(match.group(1)) // 2 if match else 0


def build_snapshot_from_aria_tree(
    aria_tree: str,
    *,
    interactive_only: bool = False,
    max_depth: int | None = None,
    compact: bool = False,
) -> SnapshotResult:
    """
    Parse Playwright's ariaSnapshot() output and add ref IDs to interactive elements.

    Args:
        aria_tree: Raw output from page.locator(':root').ariaSnapshot()
        interactive_only: If True, only include interactive elements (flat list)
        max_depth: Maximum tree depth to include
        compact: Remove empty structural branches

    Returns:
        SnapshotResult with enhanced tree text and ref map
    """
    if not aria_tree or not aria_tree.strip():
        return SnapshotResult(tree="(empty page)")

    lines = aria_tree.split("\n")
    refs: dict[str, RefInfo] = {}
    tracker = _RoleNameTracker()
    counter = 0

    def next_ref() -> str:
        nonlocal counter
        counter += 1
        return f"e{counter}"

    if interactive_only:
        result_lines = _process_interactive_only(lines, refs, tracker, next_ref, max_depth)
    else:
        result_lines = _process_full_tree(lines, refs, tracker, next_ref, max_depth)

    # Post-process: remove nth from non-duplicate refs
    _remove_nth_from_non_duplicates(refs, tracker)

    tree = "\n".join(result_lines) if result_lines else "(empty page)"
    if compact and not interactive_only:
        tree = _compact_tree(tree)

    # Compute stats
    interactive_count = sum(1 for r in refs.values() if r.role in INTERACTIVE_ROLES)
    stats = {
        "lines": len(result_lines),
        "chars": len(tree),
        "refs": len(refs),
        "interactive": interactive_count,
    }

    return SnapshotResult(tree=tree, refs=refs, stats=stats)


def _process_interactive_only(
    lines: list[str],
    refs: dict[str, RefInfo],
    tracker: _RoleNameTracker,
    next_ref,
    max_depth: int | None,
    frame_idx: int = 0,
) -> list[str]:
    """Extract only interactive elements as a flat list."""
    result = []
    for line in lines:
        if max_depth is not None and _get_indent_level(line) > max_depth:
            continue

        match = _LINE_PATTERN.match(line)
        if not match:
            continue

        _, role_raw, name, suffix = match.groups()
        if role_raw.startswith("/"):
            continue
        role = role_raw.lower()

        if role not in INTERACTIVE_ROLES:
            continue

        ref = next_ref()
        resolved_name = name or ""
        nth = tracker.get_next_index(role, resolved_name)
        tracker.track_ref(role, resolved_name, ref)
        refs[ref] = RefInfo(role=role, name=resolved_name, nth=nth, frame_idx=frame_idx)

        enhanced = f"- {role_raw}"
        if name:
            enhanced += f' "{name}"'
        enhanced += f" [ref={ref}]"
        if nth > 0:
            enhanced += f" [nth={nth}]"
        # Keep useful suffixes like [checked], [disabled], [level=2]
        if suffix and "[" in suffix:
            enhanced += suffix

        result.append(enhanced)

    return result or ["(no interactive elements)"]


def _process_full_tree(
    lines: list[str],
    refs: dict[str, RefInfo],
    tracker: _RoleNameTracker,
    next_ref,
    max_depth: int | None,
    frame_idx: int = 0,
) -> list[str]:
    """Process full ARIA tree, adding refs to interactive and content elements."""
    result = []
    for line in lines:
        depth = _get_indent_level(line)
        if max_depth is not None and depth > max_depth:
            continue

        match = _LINE_PATTERN.match(line)
        if not match:
            result.append(line)
            continue

        prefix, role_raw, name, suffix = match.groups()
        if role_raw.startswith("/"):
            result.append(line)
            continue

        role = role_raw.lower()
        is_interactive = role in INTERACTIVE_ROLES
        is_content = role in CONTENT_ROLES

        # Decide if this element should get a ref
        should_have_ref = is_interactive or (is_content and name)
        if not should_have_ref:
            result.append(line)
            continue

        ref = next_ref()
        resolved_name = name or "" if is_interactive else name
        nth = tracker.get_next_index(role, resolved_name)
        tracker.track_ref(role, resolved_name, ref)
        refs[ref] = RefInfo(role=role, name=resolved_name or "", nth=nth)

        enhanced = f"{prefix}{role_raw}"
        if name:
            enhanced += f' "{name}"'
        enhanced += f" [ref={ref}]"
        if nth > 0:
            enhanced += f" [nth={nth}]"
        if suffix:
            enhanced += suffix

        result.append(enhanced)

    return result


def _remove_nth_from_non_duplicates(refs: dict[str, RefInfo], tracker: _RoleNameTracker):
    """Remove nth from refs that ended up being unique (no disambiguation needed)."""
    duplicate_keys = tracker.get_duplicate_keys()
    for ref_data in refs.values():
        key = f"{ref_data.role}:{ref_data.name}"
        if key not in duplicate_keys:
            ref_data.nth = None


def _compact_tree(tree: str) -> str:
    """Remove structural elements that have no children with refs."""
    lines = tree.split("\n")
    result = []
    for i, line in enumerate(lines):
        # Always keep lines with refs or text content
        if "[ref=" in line:
            result.append(line)
            continue
        if ":" in line and not line.rstrip().endswith(":"):
            result.append(line)
            continue

        # Check if this structural element has ref-bearing children
        current_indent = _get_indent_level(line)
        has_relevant_children = False
        for j in range(i + 1, len(lines)):
            child_indent = _get_indent_level(lines[j])
            if child_indent <= current_indent:
                break
            if "[ref=" in lines[j]:
                has_relevant_children = True
                break

        if has_relevant_children:
            result.append(line)

    return "\n".join(result)


# ─── Cursor-Interactive Element Detection ──────────────────────────────

CURSOR_DETECTION_JS = """
(rootSelector) => {
    const results = [];
    const interactiveRoles = new Set([
        'button', 'link', 'textbox', 'checkbox', 'radio', 'combobox',
        'listbox', 'menuitem', 'menuitemcheckbox', 'menuitemradio',
        'option', 'searchbox', 'slider', 'spinbutton', 'switch', 'tab', 'treeitem'
    ]);
    const interactiveTags = new Set([
        'a', 'button', 'input', 'select', 'textarea', 'details', 'summary'
    ]);
    const root = document.querySelector(rootSelector) || document.body;
    const allElements = root.querySelectorAll('*');

    const buildSelector = (el) => {
        const testId = el.getAttribute('data-testid');
        if (testId) return `[data-testid="${testId}"]`;
        if (el.id) return `#${CSS.escape(el.id)}`;

        const path = [];
        let current = el;
        while (current && current !== document.body) {
            let sel = current.tagName.toLowerCase();
            const classes = Array.from(current.classList).filter(c => c.trim());
            if (classes.length > 0) sel += '.' + CSS.escape(classes[0]);

            const parent = current.parentElement;
            if (parent) {
                const siblings = Array.from(parent.children);
                const matching = siblings.filter(s => {
                    if (s.tagName !== current.tagName) return false;
                    if (classes.length > 0 && !s.classList.contains(classes[0])) return false;
                    return true;
                });
                if (matching.length > 1) {
                    const idx = matching.indexOf(current) + 1;
                    sel += `:nth-of-type(${idx})`;
                }
            }
            path.unshift(sel);
            current = current.parentElement;
            if (path.length >= 1) {
                try {
                    const candidate = path.join(' > ');
                    if (document.querySelectorAll(candidate).length === 1) break;
                } catch (e) { /* NOP */ }
            }
            if (path.length >= 10) break;
        }
        return path.join(' > ');
    };

    for (const el of allElements) {
        const tagName = el.tagName.toLowerCase();
        if (interactiveTags.has(tagName)) continue;

        const role = el.getAttribute('role');
        if (role && interactiveRoles.has(role.toLowerCase())) continue;

        const computedStyle = getComputedStyle(el);
        const hasCursorPointer = computedStyle.cursor === 'pointer';
        const hasOnClick = el.hasAttribute('onclick') || el.onclick !== null;
        const tabIndex = el.getAttribute('tabindex');
        const hasTabIndex = tabIndex !== null && tabIndex !== '-1';

        if (!hasCursorPointer && !hasOnClick && !hasTabIndex) continue;

        // Skip elements that only inherit cursor:pointer from ancestor
        if (hasCursorPointer && !hasOnClick && !hasTabIndex) {
            const parent = el.parentElement;
            if (parent && getComputedStyle(parent).cursor === 'pointer') continue;
        }

        const text = (el.textContent || '').trim().slice(0, 100);
        if (!text) continue;

        const rect = el.getBoundingClientRect();
        if (rect.width === 0 || rect.height === 0) continue;

        results.push({
            selector: buildSelector(el),
            text: text,
            tagName: tagName,
            hasOnClick: hasOnClick,
            hasCursorPointer: hasCursorPointer,
            hasTabIndex: hasTabIndex
        });
    }
    return results;
}
"""


async def detect_cursor_interactive_elements(page, selector: str | None = None) -> list[dict]:
    """
    Detect elements that are interactive via CSS/JS but lack ARIA roles.

    These are common on Chinese websites (XHS, Taobao, etc.) where `<div>`
    elements with `cursor:pointer` or `onclick` handlers act as buttons.

    Args:
        page: Playwright Page instance
        selector: CSS selector to scope the scan

    Returns:
        List of dicts with {selector, text, tagName, hasOnClick, hasCursorPointer, hasTabIndex}
    """
    root_selector = selector or "body"
    try:
        return await page.evaluate(CURSOR_DETECTION_JS, root_selector)
    except Exception as e:
        logger.warning(f"Cursor detection failed (non-fatal): {e}")
        return []


async def get_enhanced_snapshot(
    page,
    *,
    interactive_only: bool = False,
    cursor: bool = False,
    max_depth: int | None = None,
    compact: bool = False,
    selector: str | None = None,
) -> SnapshotResult:
    """
    Get a complete enhanced snapshot from a Playwright page including iframes.
    """
    frames_to_process = [page.main_frame]
    if not selector:
        frames_to_process = page.frames
        
    all_trees = []
    all_refs = {}
    
    counter = 0
    tracker = _RoleNameTracker()
    
    def next_ref() -> str:
        nonlocal counter
        counter += 1
        return f"e{counter}"

    for frame_idx, frame in enumerate(frames_to_process):
        # 1. Get ARIA snapshot from Playwright for this frame
        locator = frame.locator(selector) if selector and frame_idx == 0 else frame.locator(":root")
        try:
            aria_tree = await locator.aria_snapshot()
        except Exception as e:
            logger.debug(f"ariaSnapshot failed for frame {frame_idx}: {e}")
            continue

        if not aria_tree or not aria_tree.strip():
            continue

        lines = aria_tree.split("\n")
        local_refs = {}

        if interactive_only:
            result_lines = _process_interactive_only(lines, local_refs, tracker, next_ref, max_depth, frame_idx)
        else:
            result_lines = _process_full_tree(lines, local_refs, tracker, next_ref, max_depth, frame_idx)

        if result_lines:
            tree_segment = "\n".join(result_lines)
            if len(frames_to_process) > 1 and frame_idx > 0:
                frame_title = await frame.title()
                all_trees.append(f"\n[IFrame {frame_idx}] {frame_title}\n{tree_segment}")
            else:
                all_trees.append(tree_segment)

        all_refs.update(local_refs)

    # Post-process: remove nth from non-duplicate refs
    _remove_nth_from_non_duplicates(all_refs, tracker)

    tree = "\n".join(all_trees) if all_trees else "(empty page)"
    if compact and not interactive_only:
        tree = _compact_tree(tree)

    # 3. Optionally detect cursor-interactive elements (for Chinese websites etc.)
    if cursor:
        cursor_elements = await detect_cursor_interactive_elements(page, selector)

        # Dedup: skip elements whose text is already captured in the snapshot
        existing_texts = {r.name.lower() for r in all_refs.values() if r.name}
        # Also extract quoted strings from the tree
        for m in re.finditer(r'"([^"]+)"', tree):
            existing_texts.add(m.group(1).lower())

        additional_lines = []
        for el in cursor_elements:
            el_text_lower = el["text"].lower()
            if el_text_lower in existing_texts:
                continue
            existing_texts.add(el_text_lower)

            counter += 1
            ref = f"e{counter}"
            role = "clickable" if (el.get("hasCursorPointer") or el.get("hasOnClick")) else "focusable"


            all_refs[ref] = RefInfo(
                role=role,
                name=el["text"],
                selector=el["selector"],
                frame_idx=0, # cursors only run on main frame typically
            )

            # Build description of why it's interactive
            hints = []
            if el.get("hasCursorPointer"):
                hints.append("cursor:pointer")
            if el.get("hasOnClick"):
                hints.append("onclick")
            if el.get("hasTabIndex"):
                hints.append("tabindex")

            additional_lines.append(f'- {role} "{el["text"]}" [ref={ref}] [{", ".join(hints)}]')

        if additional_lines:
            separator = "\n\n# Cursor-interactive elements:\n" if tree and tree != "(empty page)" else ""
            base_tree = tree if tree != "(empty page)" else ""
            tree = base_tree + separator + "\n".join(additional_lines)

    stats = {
        "refs": len(all_refs),
        "interactive": sum(
            1 for r in all_refs.values()
            if r.role in INTERACTIVE_ROLES or getattr(r, "is_cursor_interactive", False)
        )
    }

    return SnapshotResult(
        tree=tree,
        refs=all_refs,
        stats=stats
    )


# ─── AI-Friendly Error Translation ────────────────────────────────────

def to_ai_friendly_error(error: Exception, selector: str) -> str:
    """
    Translate Playwright errors into LLM-actionable suggestions.

    Instead of cryptic stack traces, the Agent gets clear next-step guidance:
    - "Run snapshot to see current page state"
    - "Try scrolling the element into view"
    - "Dismiss any modals/cookie banners first"

    Inspired by agent-browser's toAIFriendlyError().
    """
    message = str(error)

    # Strict mode violation: multiple elements matched
    if "strict mode violation" in message:
        count_match = re.search(r"resolved to (\d+) elements", message)
        count = count_match.group(1) if count_match else "multiple"
        return (
            f'Selector "{selector}" matched {count} elements. '
            f'Run browser_snapshot to get updated refs, or use a more specific selector.'
        )

    # Element blocked by overlay (must check before timeout)
    if "intercepts pointer events" in message:
        return (
            f'Element "{selector}" is blocked by another element (likely a modal or overlay). '
            f'Try dismissing any modals/cookie banners first, or use browser_evaluate to remove the overlay.'
        )

    # Element not visible
    if "not visible" in message and "Timeout" not in message:
        return (
            f'Element "{selector}" is not visible. '
            f'Try browser_scroll to scroll it into view, or check if it\'s hidden behind a tab/accordion.'
        )

    # Timeout waiting for element
    if "Timeout" in message and "exceeded" in message:
        return (
            f'Action on "{selector}" timed out. The element may be blocked, still loading, '
            f'or not interactable. Run browser_snapshot to check the current page state.'
        )

    # Element not found
    if "waiting for" in message and ("to be visible" in message or "Timeout" in message):
        return (
            f'Element "{selector}" not found or not visible on the page. '
            f'Run browser_snapshot to see what elements are currently available.'
        )

    # Detached from DOM (page navigated or element removed)
    if "detached" in message.lower() or "execution context" in message.lower():
        return (
            f'Element "{selector}" was removed from the page (the page may have navigated). '
            f'Run browser_snapshot to get the current page state.'
        )

    # Default: return original message with a hint
    return f'Browser action failed on "{selector}": {message}. Try running browser_snapshot to inspect the page.'


# ─── Snapshot Diff ─────────────────────────────────────────────────────

def diff_snapshots(before: str, after: str) -> str:
    """
    Simple line-level diff between two snapshots.

    Shows only added (+) and removed (-) lines, keeping the output compact
    for LLM consumption. Inspired by agent-browser's diff module.

    Returns a compact diff string, or "(no changes)" if identical.
    """
    if before == after:
        return "(no changes)"

    before_lines = set(before.split("\n"))
    after_lines = set(after.split("\n"))

    added = after_lines - before_lines
    removed = before_lines - after_lines

    if not added and not removed:
        return "(no changes)"

    parts = []
    if removed:
        parts.append("# Removed:")
        for line in sorted(removed):
            if line.strip():
                parts.append(f"- {line.strip()}")
    if added:
        parts.append("# Added:")
        for line in sorted(added):
            if line.strip():
                parts.append(f"+ {line.strip()}")

    parts.append(f"\n({len(added)} added, {len(removed)} removed)")
    return "\n".join(parts)
