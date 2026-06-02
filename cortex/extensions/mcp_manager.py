"""
MCP Manager — connects to external MCP Servers and manages their lifecycle.

This module implements the MCP *client* side, making the Cortex Agent an MCP
client that can connect to any standard MCP Server and proxy its tools into
the Agent's tool loop.

Supported transports:
  - **stdio**: Launch MCP server as a subprocess (command + args)
  - **sse**: Connect to a remote MCP server via Server-Sent Events (url)
  - **streamable-http**: Connect via the newer Streamable HTTP transport (url)

Architecture (standard MCP architecture):
  1. User configures MCP servers via JSON (name -> command/url + args + env)
  2. MCPManager connects via the appropriate transport
  3. Tools are discovered via session.list_tools()
  4. Tool calls are proxied via session.call_tool()
  5. Tools appear in the Agent's ToolRegistry like native tools
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamablehttp_client

from cortex.integrations.mcp_client import (
    default_mcp_config_path,
    resolve_mcp_config_path,
)

logger = logging.getLogger(__name__)


class MCPToolError(RuntimeError):
    """Raised when an MCP tool call fails (transport error, isError result, or disconnected)."""


class MCPConnectionState(str, Enum):
    """Connection state for an MCP server."""
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    ERROR = "error"


@dataclass
class MCPServerConfig:
    """
    Configuration for a single MCP server.

    Transport is auto-detected:
      - If `url` is set -> HTTP transport (SSE or Streamable HTTP)
      - If `command` is set -> stdio subprocess transport
      - `transport` field can explicitly choose: "stdio", "sse", "streamable-http"

    Examples:
      Stdio:  {"command": "npx", "args": ["-y", "@mcp/server-foo"]}
      SSE:    {"url": "http://localhost:3001/sse"}
      HTTP:   {"url": "http://localhost:3001/mcp", "transport": "streamable-http"}
    """
    name: str
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    url: str = ""                # For HTTP transports (SSE / Streamable HTTP)
    headers: dict[str, str] = field(default_factory=dict)  # HTTP headers
    transport: str = ""          # Explicit: "stdio", "sse", "streamable-http"
    enabled: bool = True

    @property
    def resolved_transport(self) -> str:
        """Auto-detect transport type from config fields."""
        if self.transport:
            return self.transport
        if self.url:
            # Default to Streamable HTTP (new MCP spec recommendation)
            return "streamable-http"
        return "stdio"

    @classmethod
    def from_dict(cls, name: str, data: dict) -> MCPServerConfig:
        # Support both 'url' and 'serverUrl' (editor compatibility)
        url = data.get("url", "") or data.get("serverUrl", "")
        # Support both 'enabled: true' and 'disabled: false'
        if "enabled" in data:
            enabled = bool(data["enabled"])
        elif "disabled" in data:
            enabled = not bool(data["disabled"])
        else:
            enabled = True
        return cls(
            name=name,
            command=data.get("command", ""),
            args=data.get("args", []),
            env=data.get("env", {}),
            url=url,
            headers=data.get("headers", {}),
            transport=data.get("transport", ""),
            enabled=enabled,
        )

    def to_dict(self) -> dict:
        d: dict[str, Any] = {}
        if self.command:
            d["command"] = self.command
        if self.args:
            d["args"] = self.args
        if self.env:
            d["env"] = self.env
        if self.url:
            d["url"] = self.url
        if self.headers:
            d["headers"] = self.headers
        if self.transport:
            d["transport"] = self.transport
        if not self.enabled:
            d["enabled"] = False
        return d


@dataclass
class MCPToolInfo:
    """Schema info for a tool discovered from an MCP server."""
    name: str
    description: str
    input_schema: dict
    server_name: str  # Which MCP server provides this tool


@dataclass
class MCPServerConnection:
    """Runtime state for a connected MCP server."""
    config: MCPServerConfig
    state: MCPConnectionState = MCPConnectionState.DISCONNECTED
    session: ClientSession | None = None
    tools: list[MCPToolInfo] = field(default_factory=list)
    error: str | None = None
    exit_stack: AsyncExitStack | None = None
    connected_at: float = 0.0

    def to_status_dict(self) -> dict:
        return {
            "name": self.config.name,
            "transport": self.config.resolved_transport,
            "state": self.state.value,
            "tools": [t.name for t in self.tools],
            "error": self.error,
            "connected_at": self.connected_at,
        }


class MCPManager:
    """
    Manages connections to external MCP Servers.

    Usage:
        mgr = MCPManager(config_dir="/path/to/.cortex")
        mgr.load_config()           # Load from mcp.json or mcp_config.json
        mgr.connect_all()           # Connect to all configured servers
        tools = mgr.get_all_tools() # Get discovered tool schemas
        result = mgr.call_tool("server_name", "tool_name", {"arg": "val"})
        mgr.disconnect_all()        # Cleanup
    """

    def __init__(self, config_dir: str = "") -> None:
        self._config_dir = config_dir
        self._servers: dict[str, MCPServerConfig] = {}
        self._connections: dict[str, MCPServerConnection] = {}
        # Event loop used for MCP ClientSession (set in connect_all_async). Used to
        # bridge sync Tool.execute (e.g. ThreadPoolExecutor in _run_loop) safely.
        self._owner_loop: asyncio.AbstractEventLoop | None = None
        self._op_lock = asyncio.Lock()

    @property
    def config_path(self) -> Path:
        """Default path for new saves (``mcp.json``)."""
        return default_mcp_config_path(self._config_dir)

    # ── Config Persistence ──

    def load_config(self) -> dict:
        """Load MCP configuration from disk (``mcp.json`` first, else ``mcp_config.json``)."""
        path = resolve_mcp_config_path(self._config_dir)
        if path is not None and path.exists():
            try:
                data = json.loads(path.read_text("utf-8"))
                servers = data.get("mcpServers", {})
                self._servers = {
                    name: MCPServerConfig.from_dict(name, cfg)
                    for name, cfg in servers.items()
                }
                logger.info(f"Loaded MCP config from {path.name}: {len(self._servers)} server(s)")
                return data
            except (Exception, BaseException) as e:
                if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                    raise
                logger.error(f"Failed to load MCP config: {e}")
        return {"mcpServers": {}}

    def save_config(self, data: dict) -> None:
        """Save MCP configuration to ``mcp.json`` and update internal state."""
        Path(self._config_dir).mkdir(parents=True, exist_ok=True)
        out_path = default_mcp_config_path(self._config_dir)
        out_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        servers = data.get("mcpServers", {})
        self._servers = {
            name: MCPServerConfig.from_dict(name, cfg)
            for name, cfg in servers.items()
        }
        logger.info(f"Saved MCP config: {len(self._servers)} server(s)")

    def get_config(self) -> dict:
        """Get current config as dict."""
        return {
            "mcpServers": {
                name: cfg.to_dict() for name, cfg in self._servers.items()
            }
        }

    # ── Connection Management ──

    def connect_all(self) -> None:
        """
        Legacy sync wrapper.

        MCPManager is now async-native and should be driven from application
        startup/shutdown hooks. The sync wrapper is intentionally unsupported to
        avoid reviving the old background-loop-thread architecture.
        """
        raise RuntimeError("MCPManager is async-native. Use await connect_all_async().")

    async def connect_all_async(self) -> None:
        """Connect to all configured and enabled MCP servers."""
        self._owner_loop = asyncio.get_running_loop()
        async with self._op_lock:
            for name, config in self._servers.items():
                if not config.enabled:
                    logger.info(f"MCP server '{name}' is disabled, skipping")
                    continue
                try:
                    await self._connect_server_async(name, config)
                except (Exception, BaseException) as e:
                    if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                        raise
                    logger.error(f"Failed to connect MCP server '{name}': {e}")
                    self._connections[name] = MCPServerConnection(
                        config=config,
                        state=MCPConnectionState.ERROR,
                        error=str(e),
                    )

    async def _connect_server_async(self, name: str, config: MCPServerConfig) -> None:
        """Connect to a single MCP server."""
        transport_type = config.resolved_transport
        if transport_type == "stdio":
            detail = f"{config.command} {config.args}"
        else:
            detail = f"{transport_type} -> {config.url}"
        logger.info(f"Connecting to MCP server '{name}' ({detail})")

        conn = MCPServerConnection(
            config=config,
            state=MCPConnectionState.CONNECTING,
        )
        self._connections[name] = conn

        try:
            await self._async_connect(name, config, conn)
        except (Exception, BaseException) as e:
            if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                raise
            conn.state = MCPConnectionState.ERROR
            conn.error = str(e)
            raise

    async def _async_connect(
        self, name: str, config: MCPServerConfig, conn: MCPServerConnection
    ) -> None:
        """Async implementation of server connection (stdio / SSE / streamable-http)."""
        exit_stack = AsyncExitStack()
        conn.exit_stack = exit_stack

        try:
            transport_type = config.resolved_transport

            if transport_type == "stdio":
                read_stream, write_stream = await self._open_stdio(config, exit_stack)
            elif transport_type == "sse":
                read_stream, write_stream = await self._open_sse(config, exit_stack)
            elif transport_type == "streamable-http":
                try:
                    read_stream, write_stream = await self._open_streamable_http(config, exit_stack)
                except (Exception, BaseException) as e:
                    if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                        raise
                    # Auto-fallback: if transport wasn't explicitly set, try SSE
                    if not config.transport:
                        logger.info(
                            f"MCP server '{name}' Streamable HTTP failed ({e}), "
                            f"falling back to SSE"
                        )
                        # Reset exit stack for retry
                        await exit_stack.aclose()
                        exit_stack = AsyncExitStack()
                        conn.exit_stack = exit_stack
                        read_stream, write_stream = await self._open_sse(config, exit_stack)
                        transport_type = "sse"
                    else:
                        raise
            else:
                raise ValueError(f"Unknown transport: {transport_type}")

            session = await exit_stack.enter_async_context(
                ClientSession(read_stream, write_stream)
            )
            await session.initialize()

            # Discover tools
            response = await session.list_tools()
            tools = [
                MCPToolInfo(
                    name=tool.name,
                    description=tool.description or "",
                    input_schema=tool.inputSchema if hasattr(tool, 'inputSchema') else {},
                    server_name=name,
                )
                for tool in response.tools
            ]

            conn.session = session
            conn.tools = tools
            conn.state = MCPConnectionState.CONNECTED
            conn.connected_at = time.time()

            tool_names = [t.name for t in tools]
            logger.info(
                f"MCP server '{name}' [{transport_type}] connected "
                f"with {len(tools)} tool(s): {tool_names}"
            )

        except (Exception, BaseException) as e:
            if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                raise
            await exit_stack.aclose()
            conn.exit_stack = None
            raise

    async def _open_stdio(self, config: MCPServerConfig, exit_stack: AsyncExitStack):
        """Open a stdio transport (subprocess)."""
        env = dict(os.environ)
        if config.env:
            env.update(config.env)

        server_params = StdioServerParameters(
            command=config.command,
            args=config.args,
            env=env,
        )
        transport = await exit_stack.enter_async_context(
            stdio_client(server_params)
        )
        return transport  # (read_stream, write_stream)

    async def _open_sse(self, config: MCPServerConfig, exit_stack: AsyncExitStack):
        """Open an SSE (Server-Sent Events) transport."""
        if not config.url:
            raise ValueError("SSE transport requires 'url' in config")

        headers = dict(config.headers) if config.headers else None
        transport = await exit_stack.enter_async_context(
            sse_client(url=config.url, headers=headers)
        )
        return transport  # (read_stream, write_stream)

    async def _open_streamable_http(
        self, config: MCPServerConfig, exit_stack: AsyncExitStack
    ):
        """Open a Streamable HTTP transport."""
        if not config.url:
            raise ValueError("Streamable HTTP transport requires 'url' in config")

        headers = dict(config.headers) if config.headers else None
        transport = await exit_stack.enter_async_context(
            streamablehttp_client(url=config.url, headers=headers)
        )
        # streamablehttp_client returns (read, write, get_session_id)
        read_stream, write_stream = transport[0], transport[1]
        return read_stream, write_stream

    def disconnect_all(self) -> None:
        raise RuntimeError("MCPManager is async-native. Use await disconnect_all_async().")

    async def disconnect_all_async(self) -> None:
        """Disconnect from all MCP servers."""
        async with self._op_lock:
            for name in list(self._connections.keys()):
                await self._disconnect_server_async(name)

    async def _disconnect_server_async(self, name: str) -> None:
        """Disconnect a single MCP server."""
        conn = self._connections.get(name)
        if not conn:
            return

        if conn.exit_stack:
            try:
                await conn.exit_stack.aclose()
            except (Exception, BaseException) as e:
                if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                    raise
                # Cross-task cancel scope errors are expected and harmless
                logger.debug(f"MCP server '{name}' cleanup note: {e}")

        conn.session = None
        conn.exit_stack = None
        conn.tools = []
        conn.state = MCPConnectionState.DISCONNECTED
        logger.info(f"MCP server '{name}' disconnected")

    def reconnect_all(self) -> None:
        raise RuntimeError("MCPManager is async-native. Use await reconnect_all_async().")

    async def reconnect_all_async(self) -> None:
        """Disconnect all and reconnect."""
        async with self._op_lock:
            for name in list(self._connections.keys()):
                await self._disconnect_server_async(name)
            for name, config in self._servers.items():
                if not config.enabled:
                    logger.info(f"MCP server '{name}' is disabled, skipping")
                    continue
                try:
                    await self._connect_server_async(name, config)
                except (Exception, BaseException) as e:
                    if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                        raise
                    logger.error(f"Failed to connect MCP server '{name}': {e}")
                    self._connections[name] = MCPServerConnection(
                        config=config,
                        state=MCPConnectionState.ERROR,
                        error=str(e),
                    )

    # ── Tool Discovery ──

    def get_all_tools(self) -> list[MCPToolInfo]:
        """Get all discovered tools from all connected MCP servers."""
        tools = []
        for conn in self._connections.values():
            if conn.state == MCPConnectionState.CONNECTED:
                tools.extend(conn.tools)
        return tools

    def get_server_states(self) -> list[dict]:
        """Get connection states for all servers."""
        return [conn.to_status_dict() for conn in self._connections.values()]

    # ── Tool Execution ──

    def call_tool(self, server_name: str, tool_name: str, arguments: dict) -> str:
        raise RuntimeError("MCPManager is async-native. Use await async_call_tool().")

    async def async_call_tool(
        self, server_name: str, tool_name: str, arguments: dict
    ) -> str:
        """
        Async tool invocation for native async executor paths.

        Call a tool on a connected MCP server from the application's event loop.
        Raises ``MCPToolError`` on failure (do not rely on parsing error strings).
        """
        conn = self._connections.get(server_name)
        if not conn or conn.state != MCPConnectionState.CONNECTED:
            raise MCPToolError(f"MCP server '{server_name}' is not connected")
        if not conn.session:
            raise MCPToolError(f"MCP server '{server_name}' has no active session")

        try:
            result = await conn.session.call_tool(tool_name, arguments)
        except (Exception, BaseException) as e:
            if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                raise
            detail = str(e) or repr(e)
            logger.error(
                "MCP tool call failed (%s/%s): %s",
                server_name,
                tool_name,
                detail,
            )
            raise MCPToolError(f"Error calling MCP tool '{tool_name}': {detail}") from e

        text = self._format_tool_result(result)
        if getattr(result, "isError", False):
            detail = text or "(empty MCP error payload)"
            logger.error(
                "MCP tool returned isError (%s/%s): %s",
                server_name,
                tool_name,
                detail[:500],
            )
            raise MCPToolError(f"Error calling MCP tool '{tool_name}': {detail}")
        return text

    def _format_tool_result(self, result: Any) -> str:
        """Normalize MCP content objects into a single text payload."""
        parts = []
        for content in result.content:
            if hasattr(content, "text"):
                parts.append(content.text)
            elif hasattr(content, "data"):
                parts.append(str(content.data))
            else:
                parts.append(str(content))
        return "\n".join(parts) if parts else "(empty result)"

    # ── Tool Registration ──

    def register_tools_to_registry(self, registry) -> int:
        """
        Register all discovered MCP tools into a ToolRegistry.

        Returns the number of tools registered.
        """
        from cortex.tools.mcp_tools import MCPProxyTool

        count = 0
        for tool_info in self.get_all_tools():
            proxy = MCPProxyTool(tool_info=tool_info, mcp_manager=self)
            registry.register(proxy)
            count += 1
            logger.debug(f"Registered MCP tool: {tool_info.name} (from {tool_info.server_name})")

        if count:
            logger.info(f"Registered {count} MCP tool(s) into Agent registry")
        return count
