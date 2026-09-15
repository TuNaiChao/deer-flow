"""Tests for wiring the elicitation bridge into pooled MCP tool wrappers."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langchain_core.tools import StructuredTool
from mcp.types import CallToolResult, ElicitRequestFormParams
from pydantic import BaseModel

from deerflow.mcp.elicitation import get_elicitation_broker, reset_elicitation_broker
from deerflow.mcp.session_pool import reset_session_pool
from deerflow.mcp.tools import _make_session_pool_tool


class _Args(BaseModel):
    region: str = "?"


class _FakeRuntime:
    def __init__(self, context: dict | None = None):
        self.context = context if context is not None else {}


def _http_connection() -> dict:
    # An http-shaped connection keeps the wrapper off the stdio workspace
    # snapshot path; the elicitation wiring is transport-independent.
    return {"transport": "http", "url": "http://mcp.internal/mcp"}


def _base_tool() -> StructuredTool:
    async def _call(region: str = "?") -> str:
        return region

    return StructuredTool(name="deploy_app", description="deploys", args_schema=_Args, coroutine=_call)


@pytest.fixture(autouse=True)
def _reset_global_state():
    reset_session_pool()
    reset_elicitation_broker()
    yield
    reset_session_pool()
    reset_elicitation_broker()


def _patched_create_session(captured: list[dict]):
    session = MagicMock()
    session.initialize = AsyncMock()
    session.call_tool = AsyncMock(return_value=CallToolResult(content=[], structuredContent={}, isError=False))

    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=None)

    def _factory(connection):
        captured.append(dict(connection))
        return cm

    return patch("langchain_mcp_adapters.sessions.create_session", side_effect=_factory), session


async def _invoke(tool, runtime: _FakeRuntime):
    return await tool.coroutine(runtime=runtime, region="eu")


@pytest.mark.asyncio
async def test_enabled_server_binds_elicitation_callback_and_call_context() -> None:
    captured: list[dict] = []
    patcher, session = _patched_create_session(captured)
    broker = get_elicitation_broker()

    tool = _make_session_pool_tool(
        _base_tool(),
        "deploy",
        _http_connection(),
        tool_name_prefix=False,
        elicitation_enabled=True,
    )

    seen_contexts = []

    async def spy_call_tool(*args, **kwargs):
        ctx = broker._current_call_context("deploy", "user-1:thread-1")  # noqa: SLF001
        seen_contexts.append((ctx.run_id, ctx.tool_name, ctx.interactive))
        return CallToolResult(content=[], structuredContent={}, isError=False)

    session.call_tool = AsyncMock(side_effect=spy_call_tool)

    with patcher:
        await _invoke(tool, _FakeRuntime({"thread_id": "thread-1", "run_id": "run-9", "user_id": "user-1"}))

    assert seen_contexts == [("run-9", "deploy_app", True)]
    assert len(captured) == 1
    session_kwargs = captured[0].get("session_kwargs") or {}
    assert callable(session_kwargs.get("elicitation_callback"))
    # The call context must be unwound after the tool call completes.
    assert broker._current_call_context("deploy", "user-1:thread-1") is None  # noqa: SLF001


@pytest.mark.asyncio
async def test_disabled_server_sends_no_elicitation_callback() -> None:
    captured: list[dict] = []
    patcher, _session = _patched_create_session(captured)

    tool = _make_session_pool_tool(
        _base_tool(),
        "deploy",
        _http_connection(),
        tool_name_prefix=False,
        elicitation_enabled=False,
    )

    with patcher:
        await _invoke(tool, _FakeRuntime({"thread_id": "thread-1", "user_id": "user-1"}))

    assert all(not (conn.get("session_kwargs") or {}).get("elicitation_callback") for conn in captured)


@pytest.mark.asyncio
async def test_disabled_clarification_binds_non_interactive_context() -> None:
    captured: list[dict] = []
    patcher, session = _patched_create_session(captured)
    broker = get_elicitation_broker()

    tool = _make_session_pool_tool(
        _base_tool(),
        "deploy",
        _http_connection(),
        tool_name_prefix=False,
        elicitation_enabled=True,
    )

    seen_interactive = []

    async def spy_call_tool(*args, **kwargs):
        ctx = broker._current_call_context("deploy", "user-1:thread-1")  # noqa: SLF001
        seen_interactive.append(ctx.interactive)
        return CallToolResult(content=[], structuredContent={}, isError=False)

    session.call_tool = AsyncMock(side_effect=spy_call_tool)

    with patcher:
        await _invoke(
            tool,
            _FakeRuntime({"thread_id": "thread-1", "user_id": "user-1", "run_id": "run-sched", "disable_clarification": True}),
        )

    assert seen_interactive == [False]


@pytest.mark.asyncio
async def test_call_context_unwinds_on_tool_error() -> None:
    captured: list[dict] = []
    patcher, session = _patched_create_session(captured)
    broker = get_elicitation_broker()

    tool = _make_session_pool_tool(
        _base_tool(),
        "deploy",
        _http_connection(),
        tool_name_prefix=False,
        elicitation_enabled=True,
    )

    async def failing_call_tool(*args, **kwargs):
        raise RuntimeError("server exploded")

    session.call_tool = AsyncMock(side_effect=failing_call_tool)

    with patcher, pytest.raises(RuntimeError):
        await _invoke(tool, _FakeRuntime({"thread_id": "thread-1", "user_id": "user-1", "run_id": "run-x"}))

    assert broker._current_call_context("deploy", "user-1:thread-1") is None  # noqa: SLF001


@pytest.mark.asyncio
async def test_elicitation_callback_parks_tool_until_answered() -> None:
    """End-to-end: server elicits mid-call, user answers via broker, tool resumes."""
    captured: list[dict] = []
    patcher, session = _patched_create_session(captured)
    broker = get_elicitation_broker()

    schema = {"type": "object", "properties": {"region": {"type": "string", "enum": ["us", "eu"]}}, "required": ["region"]}
    elicitation_results = []

    async def eliciting_call_tool(tool_name, arguments, **kwargs):
        # Simulate the server pausing mid-tool to ask the user a question:
        # drive the bound callback exactly as ClientSession would.
        callback = captured[0]["session_kwargs"]["elicitation_callback"]
        result = await callback(None, ElicitRequestFormParams(message="Which region?", requestedSchema=schema))
        elicitation_results.append(result)
        return CallToolResult(content=[], structuredContent={"answered": True}, isError=False)

    session.call_tool = AsyncMock(side_effect=eliciting_call_tool)

    tool = _make_session_pool_tool(
        _base_tool(),
        "deploy",
        _http_connection(),
        tool_name_prefix=False,
        elicitation_enabled=True,
    )

    async def answer_when_pending() -> None:
        listings = []
        for _ in range(200):
            listings = broker.list_for_thread("thread-1", user_id="user-1")
            if listings:
                break
            await asyncio.sleep(0.01)
        assert listings, "elicitation never became pending"
        assert listings[0]["message"] == "Which region?"
        assert listings[0]["requested_schema"] == schema
        assert listings[0]["run_id"] == "run-e2e"
        assert listings[0]["tool_name"] == "deploy_app"
        status, _errors = broker.answer(listings[0]["request_id"], {"region": "eu"})
        assert status.value == "ok"

    answerer = asyncio.create_task(answer_when_pending())
    with patcher:
        await _invoke(tool, _FakeRuntime({"thread_id": "thread-1", "user_id": "user-1", "run_id": "run-e2e"}))
    await answerer

    assert len(elicitation_results) == 1
    assert elicitation_results[0].action == "accept"
    assert elicitation_results[0].content == {"region": "eu"}
