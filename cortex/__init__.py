"""
Mimosa Agent Framework — powered by the Cortex execution engine.

Core features:
1. Agent Loop (CascadeExecutor)
2. Tool System (ToolConverter + StepHandler)
3. LLM Interface (OpenAI-compatible)
4. Memory System (multi-source, multi-trigger)
"""

from cortex.config import CascadeConfig
from cortex.core import CascadeExecutor, register_default_tools, register_mcp_tools

__version__ = "0.2.1"

__all__ = [
    "__version__",
    "CascadeConfig",
    "CascadeExecutor",
    "register_default_tools",
    "register_mcp_tools",
]
