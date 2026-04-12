"""
Minimal MCP stdio server for integration tests (FastMCP).

Run: python tests/fixtures/mock_stdio_mcp_server.py
"""

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("CortexMockStdio")


@mcp.tool()
def echo_tool(message: str) -> str:
    """Echo the message back."""
    return f"echo:{message}"


if __name__ == "__main__":
    mcp.run(transport="stdio")
