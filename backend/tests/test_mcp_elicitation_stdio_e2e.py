"""Full-transport elicitation e2e: real stdio subprocess server + session pool.

The unit tests mock at the ``create_session`` boundary, and the SDK-level
memory-stream tests skip the adapter entirely. The one seam neither can pin is
whether the installed langchain-mcp-adapters version actually forwards
``connection["session_kwargs"]["elicitation_callback"]`` into the real
``ClientSession`` — an upstream behavior that version bumps could silently
change. This test spawns a real eliciting server as a stdio subprocess through
the production pool path; it is hermetic (``sys.executable`` + the installed
``mcp`` package, no network) and asserts the whole park-answer-resume cycle.
"""

import asyncio
import sys
import tempfile
from pathlib import Path

import pytest
from mcp.types import CallToolResult, TextContent

from deerflow.mcp.elicitation import McpElicitationBroker, make_elicitation_callback
from deerflow.mcp.session_pool import MCPSessionPool, reset_session_pool

SCHEMA = {
    "type": "object",
    "properties": {"region": {"type": "string", "enum": ["us", "eu"]}},
    "required": ["region"],
}

SERVER_SCRIPT = """
import anyio
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

server = Server("eliciting")

@server.list_tools()
async def list_tools():
    return [types.Tool(name="deploy", description="deploys", inputSchema={"type": "object", "properties": {}})]

@server.call_tool()
async def call_tool(name, arguments):
    result = await server.request_context.session.elicit_form("Which region?", _SCHEMA)
    if result.action != "accept" or not result.content:
        return [types.TextContent(type="text", text=f"action={result.action}")]
    return [types.TextContent(type="text", text=f"deployed:{result.content['region']}")]

async def main():
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())

anyio.run(main)
""".replace("_SCHEMA", repr(SCHEMA))


@pytest.fixture(autouse=True)
def _reset_pool():
    reset_session_pool()
    yield
    reset_session_pool()


@pytest.mark.asyncio
async def test_stdio_subprocess_elicitation_round_trip() -> None:
    broker = McpElicitationBroker(timeout_seconds=30)
    callback = make_elicitation_callback(
        server_name="deploy",
        scope_key="user-1:thread-1",
        user_id="user-1",
        thread_id="thread-1",
        broker=broker,
    )

    with tempfile.TemporaryDirectory() as tmp:
        script_path = Path(tmp) / "eliciting_server.py"
        script_path.write_text(SERVER_SCRIPT, encoding="utf-8")
        connection = {
            "transport": "stdio",
            "command": sys.executable,
            "args": [str(script_path)],
            "session_kwargs": {"elicitation_callback": callback},
        }

        pool = MCPSessionPool()
        broker.bind_call_context("deploy", "user-1:thread-1", run_id="run-e2e", tool_name="deploy", interactive=True)
        session = await pool.get_session("deploy", "user-1:thread-1", connection)

        tool_task = asyncio.create_task(session.call_tool("deploy", {}))

        listings: list[dict] = []
        for _ in range(500):
            listings = broker.list_for_thread("thread-1", user_id="user-1")
            if listings:
                break
            await asyncio.sleep(0.02)
        assert listings, "elicitation never became pending over the real stdio transport"
        listing = listings[0]
        assert listing["message"] == "Which region?"
        assert listing["run_id"] == "run-e2e"
        assert listing["tool_name"] == "deploy"
        assert listing["requested_schema"] == SCHEMA

        status, errors = broker.answer(listing["request_id"], {"region": "eu"})
        assert (status.value, errors) == ("ok", [])

        result = await tool_task
        assert isinstance(result, CallToolResult)
        text = next(c.text for c in result.content if isinstance(c, TextContent))
        assert text == "deployed:eu"

        assert broker.list_for_thread("thread-1", user_id="user-1") == []
        await pool.close_all()
