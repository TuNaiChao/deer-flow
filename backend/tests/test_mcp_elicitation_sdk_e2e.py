"""Real-protocol elicitation tests against actual MCP Server/ClientSession.

These tests drive the full SDK dispatch path — a real ``Server`` running over
memory streams, a real ``ClientSession`` performing ``initialize()`` (so the
elicitation capability is genuinely negotiated), and the server pausing a tool
mid-call through ``elicit_form()`` — with only the answer channel stubbed to
the in-test broker calls. They pin the callback contract ``ElicitationFnT``
actually invokes, which a hand-rolled callback invocation cannot.
"""

import asyncio

import pytest
from mcp import types
from mcp.server import Server
from mcp.shared.memory import create_connected_server_and_client_session

from deerflow.mcp.elicitation import McpElicitationBroker, make_elicitation_callback

SCHEMA = {
    "type": "object",
    "properties": {"region": {"type": "string", "enum": ["us", "eu"]}},
    "required": ["region"],
}


@pytest.fixture
def broker() -> McpElicitationBroker:
    return McpElicitationBroker(timeout_seconds=10)


def _callback(broker: McpElicitationBroker):
    return make_elicitation_callback(
        server_name="deploy",
        scope_key="user-1:thread-1",
        user_id="user-1",
        thread_id="thread-1",
        broker=broker,
    )


def _eliciting_server() -> Server:
    server = Server("eliciting-server")

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return [
            types.Tool(
                name="deploy",
                description="deploys after asking the user",
                inputSchema={"type": "object", "properties": {}},
            )
        ]

    @server.call_tool()
    async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
        result = await server.request_context.session.elicit_form("Which region?", SCHEMA)
        if result.action != "accept" or not result.content:
            return [types.TextContent(type="text", text=f"action={result.action}")]
        return [types.TextContent(type="text", text=f"deployed:{result.content['region']}")]

    return server


async def _answer_when_pending(broker: McpElicitationBroker, content: dict | None, *, decline: bool = False):
    listings: list[dict] = []
    for _ in range(500):
        listings = broker.list_for_thread("thread-1", user_id="user-1")
        if listings:
            break
        await asyncio.sleep(0.01)
    assert listings, "elicitation never became pending on the broker"
    listing = listings[0]
    assert listing["message"] == "Which region?"
    assert listing["requested_schema"] == SCHEMA
    assert listing["server_name"] == "deploy"
    if decline:
        assert broker.decline(listing["request_id"]).value == "ok"
    else:
        status, errors = broker.answer(listing["request_id"], content)
        assert (status.value, errors) == ("ok", [])


@pytest.mark.asyncio
async def test_real_protocol_parks_tool_and_resumes_on_answer(broker) -> None:
    broker.bind_call_context("deploy", "user-1:thread-1", run_id="run-1", tool_name="deploy", interactive=True)

    async with create_connected_server_and_client_session(
        _eliciting_server(),
        elicitation_callback=_callback(broker),
    ) as client_session:
        answerer = asyncio.create_task(_answer_when_pending(broker, {"region": "eu"}))
        result = await client_session.call_tool("deploy", {})
        await answerer

    assert not result.isError
    assert result.content[0].text == "deployed:eu"
    assert broker.list_for_thread("thread-1", user_id="user-1") == []


@pytest.mark.asyncio
async def test_real_protocol_decline_reaches_the_tool_result(broker) -> None:
    async with create_connected_server_and_client_session(
        _eliciting_server(),
        elicitation_callback=_callback(broker),
    ) as client_session:
        answerer = asyncio.create_task(_answer_when_pending(broker, None, decline=True))
        result = await client_session.call_tool("deploy", {})
        await answerer

    assert not result.isError
    assert result.content[0].text == "action=decline"


@pytest.mark.asyncio
async def test_real_protocol_timeout_cancels_back_to_the_server(broker) -> None:
    timed_out_broker = McpElicitationBroker(timeout_seconds=0.2)
    timed_out_broker.bind_call_context("deploy", "user-1:thread-1", run_id="run-1", tool_name="deploy", interactive=True)

    async with create_connected_server_and_client_session(
        _eliciting_server(),
        elicitation_callback=_callback(timed_out_broker),
    ) as client_session:
        result = await client_session.call_tool("deploy", {})

    assert not result.isError
    assert result.content[0].text == "action=cancel"


@pytest.mark.asyncio
async def test_real_protocol_invalid_answer_is_retryable_before_settling(broker) -> None:
    async with create_connected_server_and_client_session(
        _eliciting_server(),
        elicitation_callback=_callback(broker),
    ) as client_session:

        async def answer_after_rejected_attempt() -> None:
            listings: list[dict] = []
            for _ in range(500):
                listings = broker.list_for_thread("thread-1", user_id="user-1")
                if listings:
                    break
                await asyncio.sleep(0.01)
            request_id = listings[0]["request_id"]
            status, errors = broker.answer(request_id, {"region": "ap"})
            assert status.value == "invalid" and errors
            status, _ = broker.answer(request_id, {"region": "us"})
            assert status.value == "ok"

        answerer = asyncio.create_task(answer_after_rejected_attempt())
        result = await client_session.call_tool("deploy", {})
        await answerer

    assert result.content[0].text == "deployed:us"
