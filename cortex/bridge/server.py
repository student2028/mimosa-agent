"""
Cortex Bridge Server
Starts an asyncio WebSocket server that listens for IDE connections.
Handles JSON-RPC requests to fetch Editor State (Cursor tracking, LSP errors).
"""
import asyncio
import json
import logging
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

class BridgeServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 9144):
        self.host = host
        self.port = port
        self.active_connections = set()
        self._latest_editor_state: Optional[Dict[str, Any]] = None

    async def _handler(self, websocket):
        self.active_connections.add(websocket)
        logger.info(f"IDE connected from {websocket.remote_address}")
        try:
            async for message in websocket:
                try:
                    data = json.loads(message)
                    method = data.get("method")
                    
                    if method == "CursorMoved":
                        # Cache the latest state broadcasted by the IDE
                        self._latest_editor_state = data.get("params", {})
                        logger.debug("Received cursor update from IDE.")
                        
                    elif method == "GetDiagnostics":
                        # Respond with a mock or buffered response if needed
                        pass
                        
                except Exception as e:
                    logger.error(f"Error parsing websocket message: {e}")
        finally:
            self.active_connections.remove(websocket)
            logger.info("IDE disconnected.")

    async def start(self):
        try:
            import websockets
        except ImportError:
            logger.warning("websockets package not installed. BridgeServer disabled. (pip install websockets)")
            return
            
        server = await websockets.serve(self._handler, self.host, self.port)
        logger.info(f"BridgeServer listening on ws://{self.host}:{self.port}")
        return server

    def get_latest_editor_state(self) -> Optional[Dict[str, Any]]:
        """Returns the most recent IDE state."""
        return self._latest_editor_state

    async def request_open_editor(self, file_path: str, line: int):
        """Asks the connected IDE to open a file at a specific line."""
        if not self.active_connections:
            raise RuntimeError("No IDE connected to Cortex Bridge.")
            
        req = {
            "jsonrpc": "2.0",
            "method": "OpenEditor",
            "params": {"file_path": file_path, "line": line}
        }
        message = json.dumps(req)
        # Broadcast to all connected IDEs
        await asyncio.gather(
            *[ws.send(message) for ws in self.active_connections]
        )

# Global singleton
_bridge_server = None

def get_bridge_server() -> Optional[BridgeServer]:
    global _bridge_server
    if _bridge_server is None:
        _bridge_server = BridgeServer()
    return _bridge_server
