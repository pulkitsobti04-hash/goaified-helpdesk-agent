"""MCP client wrapper that connects to `mcp_server/server.py` over real MCP stdio JSON-RPC."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

SERVER_SCRIPT = Path(__file__).resolve().parent.parent / "mcp_server" / "server.py"


async def call_mcp_tool(tool_name: str, arguments: dict[str, Any], use_stdio: bool = True) -> dict[str, Any]:
    """Execute a tool on the Postgres MCP server via official MCP stdio transport."""
    if not use_stdio:
        return _call_inprocess(tool_name, arguments)

    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    env = dict(os.environ)
    server_params = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER_SCRIPT)],
        env=env,
    )
    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            result = await session.call_tool(tool_name, arguments=arguments)
            text_parts = [c.text for c in result.content if hasattr(c, "text")]
            raw = "\n".join(text_parts).strip()
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return {"raw": raw}


def _call_inprocess(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    from mcp_server import server as mcp_srv

    fn = getattr(mcp_srv, tool_name)
    raw = fn(**arguments)
    return json.loads(raw)
