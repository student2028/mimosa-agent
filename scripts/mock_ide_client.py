#!/usr/bin/env python3
"""
Mock IDE client for Cortex Bridge (ws://localhost:9144).

Simulates an editor: sends periodic CursorMoved updates with a fake snippet and
diagnostics, and prints when the backend requests OpenEditor (jump to line).

Usage:
  python scripts/mock_ide_client.py
  python scripts/mock_ide_client.py --host 127.0.0.1 --port 9144 --interval 2
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys

try:
    import websockets
except ImportError:
    print("Install websockets: pip install websockets", file=sys.stderr)
    raise SystemExit(1)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("mock_ide")


def _cursor_payload(line: int) -> dict:
    return {
        "method": "CursorMoved",
        "params": {
            "file_path": "/mock/workspace/src/example.py",
            "cursor_position": {"line": line, "character": 4},
            "content_snippet": (
                f'def hello():\n    print("line {line}")\n    oops_undefined()\n'
            ),
            "diagnostics": [
                {
                    "severity": "error",
                    "message": "Name 'oops_undefined' is not defined",
                    "range": {
                        "start": {"line": line + 1, "character": 4},
                        "end": {"line": line + 1, "character": 19},
                    },
                },
                {
                    "severity": "warning",
                    "message": "Missing return type annotation",
                    "range": {
                        "start": {"line": line - 1, "character": 0},
                        "end": {"line": line - 1, "character": 10},
                    },
                },
            ],
        },
    }


async def _receiver(ws) -> None:
    async for raw in ws:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("Non-JSON from server: %s", raw[:200])
            continue
        method = data.get("method")
        if method == "OpenEditor":
            p = data.get("params") or {}
            fp = p.get("file_path", "?")
            ln = p.get("line", "?")
            print(f"[IDE] 正在翻页至 {fp} 第 {ln} 行", flush=True)
        else:
            logger.debug("Server message: %s", data)


async def _sender(ws, interval: float) -> None:
    line = 10
    while True:
        await asyncio.sleep(interval)
        line += 1
        msg = json.dumps(_cursor_payload(line))
        await ws.send(msg)
        logger.info("Sent CursorMoved @ line %s", line)


async def main() -> None:
    ap = argparse.ArgumentParser(description="Mock IDE → Cortex Bridge")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9144)
    ap.add_argument(
        "--interval",
        type=float,
        default=2.0,
        help="Seconds between CursorMoved broadcasts",
    )
    args = ap.parse_args()
    uri = f"ws://{args.host}:{args.port}"
    logger.info("Connecting to %s ...", uri)
    async with websockets.connect(uri) as ws:
        logger.info("Connected. Broadcasting CursorMoved every %ss.", args.interval)
        await asyncio.gather(
            _receiver(ws),
            _sender(ws, args.interval),
        )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nBye.", file=sys.stderr)
