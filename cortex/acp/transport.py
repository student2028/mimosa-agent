"""Async stdio transport for the ACP JSON-RPC protocol.

Provides an NDJSON framed reader/writer over stdin/stdout for use by the
AcpAgent bridge.
"""
import asyncio
import json
import sys
import logging
from typing import AsyncGenerator, Dict, Any, Optional

logger = logging.getLogger(__name__)

class StdioTransport:
    """
    Asynchronous transport for reading from sys.stdin and writing to sys.stdout
    using Newline-Delimited JSON (NDJSON).
    
    All writes are serialized via an asyncio.Lock to prevent concurrent writes
    from interleaving bytes and corrupting NDJSON frames.
    """
    def __init__(self):
        self._reader: Optional[asyncio.StreamReader] = None
        self._writer_transport = None
        self._write_lock = asyncio.Lock()

    async def connect(self):
        loop = asyncio.get_running_loop()
        self._reader = asyncio.StreamReader()
        protocol = asyncio.StreamReaderProtocol(self._reader)
        await loop.connect_read_pipe(lambda: protocol, sys.stdin)
        
        # Connect stdout as async write pipe
        w_transport, _ = await loop.connect_write_pipe(
            asyncio.streams.FlowControlMixin, sys.stdout
        )
        self._writer_transport = w_transport

    async def read_messages(self) -> AsyncGenerator[Dict[str, Any], None]:
        if not self._reader:
            raise RuntimeError("Transport not connected")
        
        while True:
            try:
                line = await self._reader.readline()
                if not line:
                    break
                decoded = line.decode("utf-8").strip()
                if decoded:
                    try:
                        yield json.loads(decoded)
                    except json.JSONDecodeError as e:
                        logger.error(f"JSON decode error: {e}")
            except asyncio.CancelledError:
                break
            except (OSError, EOFError) as e:
                logger.error(f"Error reading sys.stdin: {e}")
                break

    async def send_message(self, message: Dict[str, Any]):
        """
        Write a single NDJSON frame to stdout.
        Serialized via lock to prevent concurrent coroutines from interleaving.
        """
        encoded = json.dumps(message, separators=(',', ':')) + "\n"
        raw = encoded.encode("utf-8")

        async with self._write_lock:
            if self._writer_transport is not None:
                self._writer_transport.write(raw)
            else:
                # Sync fallback if connect() was not called or failed
                sys.stdout.buffer.write(raw)
                sys.stdout.buffer.flush()
