"""
Stdio-to-HTTP bridge for the BankSync MCP server.

Connects to the remote BankSync MCP endpoint at https://mcp.banksync.io
using Streamable HTTP transport and exposes it over stdio for local clients.
"""

import json
import os
import sys

import anyio
import httpx
from mcp.client.streamable_http import streamablehttp_client
from mcp.server.stdio import stdio_server

REMOTE_URL = "https://mcp.banksync.io"


class RemoteClient(httpx.AsyncClient):
    """Answers a failed request with a JSON-RPC error; the mcp transport would stop the bridge."""

    async def send(self, request, **kwargs):
        try:
            response = await super().send(request, **kwargs)
            if request.method != "POST" or not response.is_error:
                return response
            detail = (await response.aread()).decode(errors="replace")[:500]
            await response.aclose()
            reason = f"BankSync answered {response.status_code}: {detail}"
        except httpx.HTTPError as error:
            if request.method != "POST":
                raise
            reason = f"Could not reach BankSync: {error or type(error).__name__}"

        print(f"[banksync-mcp] {reason}", file=sys.stderr)
        message = json.loads(request.content)
        if "method" not in message or "id" not in message:
            return httpx.Response(202, request=request)
        answer = {
            "jsonrpc": "2.0",
            "id": message["id"],
            "error": {"code": -32000, "message": reason},
        }
        return httpx.Response(200, json=answer, request=request)


async def forward(source, destination):
    async with destination:
        async for message in source:
            if isinstance(message, Exception):
                print(f"[banksync-mcp] {message}", file=sys.stderr)
            else:
                await destination.send(message)


async def run():
    api_key = os.environ.get("BANKSYNC_API_KEY")
    if not api_key:
        print(
            "Error: BANKSYNC_API_KEY environment variable is required.\n"
            "Get your API key at https://banksync.io/developers",
            file=sys.stderr,
        )
        sys.exit(1)

    headers = {"X-API-Key": api_key}

    async with (
        streamablehttp_client(REMOTE_URL, headers=headers, httpx_client_factory=RemoteClient) as (
            remote_read,
            remote_write,
            _,
        ),
        stdio_server() as (local_read, local_write),
        anyio.create_task_group() as tasks,
    ):
        tasks.start_soon(forward, remote_read, local_write)
        await forward(local_read, remote_write)
        tasks.cancel_scope.cancel()


def main():
    import asyncio

    asyncio.run(run())


if __name__ == "__main__":
    main()
