"""Thread-scoped API for pending MCP elicitation requests.

A tool call on an elicitation-enabled MCP server parks mid-execution until
the user answers a form (see ``deerflow.mcp.elicitation``). These endpoints
are the out-of-band answer channel: the run stays alive while the frontend
renders the requested schema, then resolves the parked call here.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.gateway.authz import require_permission
from app.gateway.deps import get_current_user
from deerflow.mcp.elicitation import ElicitationAnswerStatus, get_elicitation_broker
from deerflow.utils.thread_id import ThreadId

router = APIRouter(prefix="/api/threads/{thread_id}/mcp-elicitations", tags=["mcp-elicitations"])


class BridgeElicitationNotifier:
    """Publish elicitation lifecycle onto the owning run's SSE stream.

    Frames ride the protocol's ``custom`` SSE event name — the JS SDK's
    stream manager dispatches to ``onCustomEvent`` only for that exact event
    name, so a bespoke ``mcp_elicitation`` frame would be silently dropped.
    The payload discriminates via ``type: "mcp_elicitation"`` plus ``phase``.

    ``run_id`` attribution is best-effort (see the broker's call-context
    binding): events without one are dropped — the thread-scoped list
    endpoint remains the fallback for discovering pending requests.
    """

    def __init__(self, app: Any) -> None:
        self._app = app

    async def on_elicitation_event(self, event: str, snapshot: dict[str, Any]) -> None:
        run_id = snapshot.get("run_id")
        if not run_id:
            return
        bridge = getattr(self._app.state, "stream_bridge", None)
        if bridge is None:
            return
        await bridge.publish(
            run_id,
            "custom",
            {"type": "mcp_elicitation", "phase": event, **snapshot},
        )


class ElicitationAnswerBody(BaseModel):
    """Form values keyed by the field names of the server's requestedSchema."""

    content: dict[str, Any]


async def _current_user_id(request: Request) -> str:
    user_id = await get_current_user(request)
    if user_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return user_id


def _list_item(snapshot: dict[str, Any]) -> dict[str, Any]:
    return {
        "request_id": snapshot["request_id"],
        "server_name": snapshot["server_name"],
        # The frontend panel keys restored/polled entries by thread_id; the
        # SSE payload carries it, and omitting it here made polled entries
        # fail the thread filter so the card never rendered.
        "thread_id": snapshot["thread_id"],
        "run_id": snapshot["run_id"],
        "tool_name": snapshot["tool_name"],
        "mode": snapshot["mode"],
        "message": snapshot["message"],
        "requested_schema": snapshot["requested_schema"],
        "created_at": snapshot["created_at"],
        "expires_at": snapshot["expires_at"],
    }


@router.get("")
@require_permission("threads", "read", owner_check=True)
async def list_mcp_elicitations(
    thread_id: ThreadId,
    request: Request,
) -> list[dict[str, Any]]:
    user_id = await _current_user_id(request)
    broker = get_elicitation_broker()
    return [_list_item(snapshot) for snapshot in broker.list_for_thread(thread_id, user_id=user_id)]


@router.post("/{request_id}/answer")
@require_permission("threads", "write", owner_check=True)
async def answer_mcp_elicitation(
    thread_id: ThreadId,
    request_id: str,
    body: ElicitationAnswerBody,
    request: Request,
) -> dict[str, Any]:
    user_id = await _current_user_id(request)
    broker = get_elicitation_broker()
    status, errors = broker.answer(
        request_id,
        body.content,
        user_id=user_id,
        thread_id=thread_id,
    )
    if status is ElicitationAnswerStatus.NOT_FOUND:
        # Unknown, already settled, or owned by another user/thread: do not
        # distinguish, so the endpoint cannot be used to probe other people's
        # pending requests.
        raise HTTPException(status_code=404, detail="MCP elicitation not found")
    if status is ElicitationAnswerStatus.SETTLED:
        raise HTTPException(status_code=409, detail="MCP elicitation already settled")
    if status is ElicitationAnswerStatus.INVALID:
        raise HTTPException(status_code=422, detail={"message": "Form content does not match the requested schema", "errors": errors})
    return {"status": "accepted"}


@router.post("/{request_id}/decline")
@require_permission("threads", "write", owner_check=True)
async def decline_mcp_elicitation(
    thread_id: ThreadId,
    request_id: str,
    request: Request,
) -> dict[str, Any]:
    user_id = await _current_user_id(request)
    broker = get_elicitation_broker()
    status = broker.decline(request_id, user_id=user_id, thread_id=thread_id)
    if status is ElicitationAnswerStatus.NOT_FOUND:
        raise HTTPException(status_code=404, detail="MCP elicitation not found")
    if status is ElicitationAnswerStatus.SETTLED:
        raise HTTPException(status_code=409, detail="MCP elicitation already settled")
    return {"status": "declined"}
