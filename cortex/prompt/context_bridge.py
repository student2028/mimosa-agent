"""
Cortex Bridge Context Formatter
Injects real-time IDE focus, cursor position, and LSP diagnostics into the LLM context.
"""

from typing import Optional
from cortex.bridge.server import get_bridge_server

def build_bridge_context() -> str:
    """
    Returns a markdown block containing the current user's cursor position
    and any visible diagnostics (errors).
    Called by engine.py right before computing token budgets.
    """
    srv = get_bridge_server()
    if not srv:
        return ""
        
    state = srv.get_latest_editor_state()
    if not state:
        return ""
        
    lines = []
    lines.append("### 👁️ Live IDE Context from User's Screen")
    file_path = state.get("file_path", "Unknown Document")
    pos = state.get("cursor_position", {})
    l, c = pos.get("line", 1), pos.get("character", 0)
    lines.append(f"- **Active Focus**: `[ {file_path} @ Line {l}:{c} ]`")
    
    snippet = state.get("content_snippet")
    if snippet:
        # e.g. snippet around cursor
        lines.append(f"- **Cursor View**:\n```python\n{snippet}\n```")
        
    diags = state.get("diagnostics", [])
    if diags:
        lines.append("- **LSP Errors / Warnings in View**:")
        for i, d in enumerate(diags):
            sev = str(d.get("severity", "Error")).upper()
            msg = d.get("message", "")
            dl = d.get("range", {}).get("start", {}).get("line", "?")
            lines.append(f"  {i+1}. [{sev} at L{dl}] {msg}")
    
    return "\n".join(lines) + "\n\n"
