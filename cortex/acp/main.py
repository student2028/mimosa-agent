#!/usr/bin/env python3
"""ACP (Agent Communication Protocol) stdio bridge entry point.

Launches a bidirectional pipe agent that translates between JSON-RPC over
stdin/stdout and the Cortex backend HTTP API.
"""
import asyncio
import argparse
import logging
from cortex.acp.transport import StdioTransport
from cortex.acp.client import CortexClient
from cortex.acp.agent import AcpAgent

async def async_main():
    parser = argparse.ArgumentParser(description="Cortex ACP Bridge")
    parser.add_argument("--api-base", default="http://127.0.0.1:8000", help="Cortex backend base URL")
    parser.add_argument("--session", default=None, help="Default Cortex Cascade ID (Session)")
    parser.add_argument("--verbose", "-v", action="store_true", help="Enable verbose stderr logging")
    args = parser.parse_args()

    # Always log to stderr to avoid breaking stdio pipe
    logging.basicConfig(
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        level=logging.DEBUG if args.verbose else logging.WARNING,
        handlers=[logging.StreamHandler()]
    )

    transport = StdioTransport()
    await transport.connect()

    client = CortexClient(api_base=args.api_base)
    agent = AcpAgent(
        transport=transport,
        client=client,
        default_cascade_id=args.session,  # FIX: was default_session_id (wrong param name)
        verbose=args.verbose,             # FIX: was missing, verbose mode never worked
    )

    try:
        await agent.start()
    except asyncio.CancelledError:
        pass
    except Exception as e:
        logging.error(f"Fatal run error: {e}", exc_info=True)
    finally:
        await client.close()  # FIX: was missing, httpx connection pool cleanup

def main():
    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        pass
    except Exception as e:
        logging.error(f"Application error: {e}")

if __name__ == "__main__":
    main()
