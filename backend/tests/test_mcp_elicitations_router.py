"""Tests for the thread-scoped MCP elicitation answer router."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.gateway.app import create_app
from app.gateway.routers import mcp_elicitations
from deerflow.mcp.elicitation import McpElicitationBroker


@pytest.fixture(autouse=True)
def _fresh_broker(monkeypatch):
    broker = McpElicitationBroker(timeout_seconds=30)
    # Patch the accessor the router imported so every call site observes the
    # fresh instance; the module global under the lock stays untouched.
    monkeypatch.setattr(mcp_elicitations, "get_elicitation_broker", lambda: broker)
    yield broker
    broker.set_notifier(None)


def _request():
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))


def _schema():
    return {"type": "object", "properties": {"region": {"type": "string", "enum": ["us", "eu"]}}, "required": ["region"]}


async def _park(broker: McpElicitationBroker):
    """Register one pending elicitation and return its request_id."""
    import asyncio

    from mcp.types import ElicitRequestFormParams

    broker.bind_call_context("deploy", "user-1:thread-1", run_id="run-1", tool_name="deploy_app", interactive=True)
    task = asyncio.create_task(
        broker.handle_request(
            server_name="deploy",
            scope_key="user-1:thread-1",
            user_id="user-1",
            thread_id="thread-1",
            params=ElicitRequestFormParams(message="Which region?", requestedSchema=_schema()),
        )
    )
    for _ in range(200):
        listings = broker.list_for_thread("thread-1", user_id="user-1")
        if listings:
            return task, listings[0]["request_id"]
        await asyncio.sleep(0.01)
    raise AssertionError("elicitation never became pending")


def test_gateway_mounts_thread_scoped_mcp_elicitation_routes() -> None:
    paths = {route.path for route in create_app().routes}
    assert "/api/threads/{thread_id}/mcp-elicitations" in paths
    assert "/api/threads/{thread_id}/mcp-elicitations/{request_id}/answer" in paths
    assert "/api/threads/{thread_id}/mcp-elicitations/{request_id}/decline" in paths


@pytest.mark.asyncio
async def test_list_returns_pending_for_current_user_thread(monkeypatch, _fresh_broker) -> None:
    broker = _fresh_broker
    task, _request_id = await _park(broker)
    monkeypatch.setattr(mcp_elicitations, "get_current_user", AsyncMock(return_value="user-1"))

    response = await mcp_elicitations.list_mcp_elicitations.__wrapped__(
        thread_id="thread-1",
        request=_request(),
    )

    assert len(response) == 1
    item = response[0]
    assert item["message"] == "Which region?"
    assert item["server_name"] == "deploy"
    assert item["tool_name"] == "deploy_app"
    assert item["run_id"] == "run-1"
    # The panel filters restored/polled entries by thread_id; it must be
    # present or polled cards silently never render.
    assert item["thread_id"] == "thread-1"
    assert "user_id" not in item

    broker.answer(_request_id, {"region": "us"})
    await task


@pytest.mark.asyncio
async def test_answer_requires_authentication(monkeypatch, _fresh_broker) -> None:
    monkeypatch.setattr(mcp_elicitations, "get_current_user", AsyncMock(return_value=None))
    with pytest.raises(HTTPException) as exc_info:
        await mcp_elicitations.answer_mcp_elicitation.__wrapped__(
            thread_id="thread-1",
            request_id="whatever",
            body=mcp_elicitations.ElicitationAnswerBody(content={"region": "us"}),
            request=_request(),
        )
    assert exc_info.value.status_code == 401


@pytest.mark.asyncio
async def test_answer_resolves_pending_request(monkeypatch, _fresh_broker) -> None:
    broker = _fresh_broker
    task, request_id = await _park(broker)
    monkeypatch.setattr(mcp_elicitations, "get_current_user", AsyncMock(return_value="user-1"))

    response = await mcp_elicitations.answer_mcp_elicitation.__wrapped__(
        thread_id="thread-1",
        request_id=request_id,
        body=mcp_elicitations.ElicitationAnswerBody(content={"region": "eu"}),
        request=_request(),
    )

    assert response == {"status": "accepted"}
    assert (await task).content == {"region": "eu"}


@pytest.mark.asyncio
async def test_answer_rejects_invalid_content_with_422(monkeypatch, _fresh_broker) -> None:
    broker = _fresh_broker
    task, request_id = await _park(broker)
    monkeypatch.setattr(mcp_elicitations, "get_current_user", AsyncMock(return_value="user-1"))

    with pytest.raises(HTTPException) as exc_info:
        await mcp_elicitations.answer_mcp_elicitation.__wrapped__(
            thread_id="thread-1",
            request_id=request_id,
            body=mcp_elicitations.ElicitationAnswerBody(content={"region": "ap"}),
            request=_request(),
        )
    assert exc_info.value.status_code == 422
    assert "enum" in str(exc_info.value.detail)

    # The request is still pending after a rejected answer.
    assert broker.list_for_thread("thread-1", user_id="user-1")
    broker.decline(request_id)
    await task


@pytest.mark.asyncio
async def test_answer_hides_foreign_requests_as_404(monkeypatch, _fresh_broker) -> None:
    broker = _fresh_broker
    task, request_id = await _park(broker)
    monkeypatch.setattr(mcp_elicitations, "get_current_user", AsyncMock(return_value="attacker"))

    with pytest.raises(HTTPException) as exc_info:
        await mcp_elicitations.answer_mcp_elicitation.__wrapped__(
            thread_id="thread-1",
            request_id=request_id,
            body=mcp_elicitations.ElicitationAnswerBody(content={"region": "eu"}),
            request=_request(),
        )
    assert exc_info.value.status_code == 404
    broker.decline(request_id)
    await task


@pytest.mark.asyncio
async def test_decline_resolves_pending_request(monkeypatch, _fresh_broker) -> None:
    broker = _fresh_broker
    task, request_id = await _park(broker)
    monkeypatch.setattr(mcp_elicitations, "get_current_user", AsyncMock(return_value="user-1"))

    response = await mcp_elicitations.decline_mcp_elicitation.__wrapped__(
        thread_id="thread-1",
        request_id=request_id,
        request=_request(),
    )

    assert response == {"status": "declined"}
    assert (await task).action == "decline"


@pytest.mark.asyncio
async def test_settled_request_answers_409(monkeypatch, _fresh_broker) -> None:
    broker = _fresh_broker
    task, request_id = await _park(broker)
    monkeypatch.setattr(mcp_elicitations, "get_current_user", AsyncMock(return_value="user-1"))

    await mcp_elicitations.answer_mcp_elicitation.__wrapped__(
        thread_id="thread-1",
        request_id=request_id,
        body=mcp_elicitations.ElicitationAnswerBody(content={"region": "eu"}),
        request=_request(),
    )

    # The handler task has not resumed yet (same loop, no await since the
    # answer), so the registry entry lingers with a settled future.
    with pytest.raises(HTTPException) as exc_info:
        await mcp_elicitations.decline_mcp_elicitation.__wrapped__(
            thread_id="thread-1",
            request_id=request_id,
            request=_request(),
        )
    assert exc_info.value.status_code == 409
    await task


@pytest.mark.asyncio
async def test_bridge_notifier_publishes_on_the_custom_sse_event_name() -> None:
    """Pin the wire contract: the JS SDK dispatches only ``event: custom``.

    A bespoke ``mcp_elicitation`` SSE event name is silently dropped by
    ``StreamManager.matchEventType`` in @langchain/langgraph-sdk, so the
    notifier must publish under ``custom`` with a discriminating payload.
    """
    from unittest.mock import AsyncMock

    bridge = SimpleNamespace(publish=AsyncMock())
    notifier_app = SimpleNamespace(state=SimpleNamespace(stream_bridge=bridge))
    notifier = mcp_elicitations.BridgeElicitationNotifier(notifier_app)
    snapshot = {
        "request_id": "mcpel_1",
        "server_name": "deploy",
        "thread_id": "thread-1",
        "run_id": "run-1",
        "tool_name": "deploy",
        "mode": "form",
        "message": "Which region?",
        "requested_schema": {},
        "created_at": "2026-09-14T00:00:00+00:00",
        "expires_at": "2026-09-14T00:05:00+00:00",
    }

    await notifier.on_elicitation_event("requested", dict(snapshot))

    bridge.publish.assert_awaited_once()
    args = bridge.publish.await_args.args
    assert args[0] == "run-1"
    assert args[1] == "custom"
    assert args[2]["type"] == "mcp_elicitation"
    assert args[2]["phase"] == "requested"
    assert args[2]["request_id"] == "mcpel_1"


@pytest.mark.asyncio
async def test_bridge_notifier_drops_events_without_run_id() -> None:
    from unittest.mock import AsyncMock

    bridge = SimpleNamespace(publish=AsyncMock())
    notifier = mcp_elicitations.BridgeElicitationNotifier(SimpleNamespace(state=SimpleNamespace(stream_bridge=bridge)))
    await notifier.on_elicitation_event("requested", {"request_id": "mcpel_2", "run_id": None})
    bridge.publish.assert_not_awaited()
