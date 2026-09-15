"""Bridge MCP server elicitation requests to DeerFlow's human-in-the-loop surface.

An MCP server may pause a tool mid-execution and ask the client's user for
structured input (``elicitation/create``; form mode is core since the
2025-06-18 MCP specification). langchain-mcp-adapters creates ``ClientSession``
without an ``elicitation_callback`` unless one is provided through
``session_kwargs``, so DeerFlow's previous behavior was the SDK's built-in
rejection — a tool on an eliciting server simply failed.

This module implements the park-and-answer bridge for pooled MCP sessions:

1. ``McpElicitationBroker`` — a process-level registry of pending requests.
   The elicitation callback parks on an ``asyncio.Future`` while the request
   is registered; answers arrive out-of-band through the Gateway HTTP API.
   The run itself stays alive: unlike ``ask_clarification`` (which ends the
   turn and waits for the user's next message), the MCP request/response
   pair must complete within the paused tool call, or the server-side
   protocol exchange is violated.
2. ``make_elicitation_callback`` — builds the SDK-compatible callback bound
   to one pooled session scope.
3. ``ElicitationNotifier`` — a host-installed observer so the Gateway can
   surface requests on the run's SSE stream, mirroring the ``mcp.tasks``
   process-boundary pattern.

Safety boundaries:

- URL-mode elicitation (out-of-band navigation for OAuth/credentials) is
  declined outright pending a dedicated security review; only form mode is
  bridged.
- Non-interactive runs (``disable_clarification`` in the runtime context,
  e.g. scheduled tasks and webhook channels) decline immediately instead of
  parking a tool no human will answer.
- Form content is validated against the server's ``requestedSchema`` (a
  flat, primitive-only JSON Schema subset per the spec) *before* the parked
  future is resolved, so a bad answer can be retried at the HTTP layer and
  garbage never reaches the server.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol

from mcp.types import ElicitResult

from deerflow.constants import (
    MCP_ELICITATION_MAX_PENDING,
    MCP_ELICITATION_REQUEST_MAX_BYTES,
    MCP_ELICITATION_TIMEOUT_SECONDS,
)

logger = logging.getLogger(__name__)

FORM_MODE = "form"
URL_MODE = "url"

ACCEPT = "accept"
DECLINE = "decline"
CANCEL = "cancel"


def _utcnow_iso() -> str:
    return datetime.now(UTC).isoformat()


class ElicitationAnswerStatus(StrEnum):
    """Outcome of an out-of-band answer/decline attempt."""

    OK = "ok"
    NOT_FOUND = "not_found"
    SETTLED = "settled"
    INVALID = "invalid"


@dataclass(frozen=True)
class ElicitationSnapshot:
    """JSON-friendly view of a pending request, safe to hand to the API layer."""

    request_id: str
    server_name: str
    user_id: str
    thread_id: str
    run_id: str | None
    tool_name: str | None
    mode: str
    message: str
    requested_schema: dict[str, Any]
    created_at: str
    expires_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "server_name": self.server_name,
            "thread_id": self.thread_id,
            "run_id": self.run_id,
            "tool_name": self.tool_name,
            "mode": self.mode,
            "message": self.message,
            "requested_schema": self.requested_schema,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
        }


@dataclass
class _PendingElicitation:
    snapshot: ElicitationSnapshot
    future: asyncio.Future[tuple[str, dict[str, Any] | None]]
    loop: asyncio.AbstractEventLoop


@dataclass
class _CallContext:
    """Most-recent in-flight tool-call attribution for one pooled session scope.

    The MCP elicitation request carries no correlation to the originating
    tool call, so attribution is inherently best-effort when several calls
    share one pooled session concurrently; the most recently started call is
    the one an elicitation is conventionally nested inside.
    """

    run_id: str | None
    tool_name: str | None
    interactive: bool


@dataclass
class _CallBinding:
    """A context installation plus what to restore when its call unwinds."""

    context: _CallContext
    previous: _CallBinding | None


class ElicitationNotifier(Protocol):
    """Observer installed by the host (Gateway) to surface request lifecycle."""

    async def on_elicitation_event(self, event: str, snapshot: dict[str, Any]) -> None:
        return None


# Value types the MCP elicitation schema subset permits per response field.
_SCALAR_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
}


def validate_form_content(schema: dict[str, Any] | None, content: Any) -> list[str]:
    """Validate elicitation form content against the flat schema subset.

    Returns a list of human-readable errors; empty means valid. The MCP form
    schema is restricted to top-level properties without nesting, so this
    validator deliberately rejects anything beyond the primitive subset
    (plus arrays of strings, which ``ElicitResult.content`` permits).
    """

    def _type_name(value: Any) -> str:
        return type(value).__name__

    if not isinstance(content, dict):
        return ["content must be a JSON object mapping field names to values"]

    if not isinstance(schema, dict) or not isinstance(schema.get("properties"), dict):
        # A schema without properties describes an empty form; any content
        # would send the server fields it never asked for.
        return ["requested schema declares no fields; content must be empty"] if content else []

    properties = schema["properties"]
    required = schema.get("required") or []
    if not isinstance(required, list):
        required = []

    errors: list[str] = []
    for name in content:
        if name not in properties:
            errors.append(f"unknown field '{name}'")

    for name, spec in properties.items():
        if name not in content:
            if name in required:
                errors.append(f"missing required field '{name}'")
            continue
        if not isinstance(spec, dict):
            errors.append(f"field '{name}' has an unusable schema definition")
            continue
        value = content[name]
        declared = spec.get("type")
        if declared == "array":
            if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                errors.append(f"field '{name}' must be an array of strings")
        elif declared in _SCALAR_TYPES:
            # bool is an int subclass; never let a checkbox satisfy a number.
            if isinstance(value, bool) and declared not in ("boolean",):
                errors.append(f"field '{name}' must be of type {declared}, got boolean")
            elif not isinstance(value, _SCALAR_TYPES[declared]):
                errors.append(f"field '{name}' must be of type {declared}, got {_type_name(value)}")
        else:
            errors.append(f"field '{name}' declares unsupported type {declared!r}")

        enum_values = spec.get("enum")
        if isinstance(enum_values, list) and name in content:
            if content[name] not in enum_values:
                errors.append(f"field '{name}' must be one of the declared enum values")

    return errors


class McpElicitationBroker:
    """Registry of pending elicitation requests and their parked tool calls.

    The elicitation handler (running on the session owner's event loop)
    registers a request and awaits its future; ``answer``/``decline`` may be
    called from any thread or loop (the Gateway serves HTTP on a different
    loop than sync-wrapper tool calls use), so every resolution goes through
    ``call_soon_threadsafe`` onto the loop the future was created on.
    """

    def __init__(
        self,
        *,
        timeout_seconds: float = MCP_ELICITATION_TIMEOUT_SECONDS,
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._pending: dict[str, _PendingElicitation] = {}
        # Most-recent in-flight call binding per (server_name, scope_key).
        self._call_contexts: dict[tuple[str, str], _CallBinding] = {}
        self._lock = threading.Lock()
        self._notifier: ElicitationNotifier | None = None

    # ------------------------------------------------------------------
    # Notifier boundary
    # ------------------------------------------------------------------

    def set_notifier(self, notifier: ElicitationNotifier | None) -> None:
        self._notifier = notifier

    async def _notify(self, event: str, snapshot: ElicitationSnapshot) -> None:
        notifier = self._notifier
        if notifier is None:
            return
        try:
            await notifier.on_elicitation_event(event, snapshot.to_dict())
        except Exception:
            logger.warning("MCP elicitation notifier failed for event '%s'", event, exc_info=True)

    # ------------------------------------------------------------------
    # Call-context attribution
    # ------------------------------------------------------------------

    def bind_call_context(
        self,
        server_name: str,
        scope_key: str,
        *,
        run_id: str | None,
        tool_name: str | None,
        interactive: bool,
    ) -> _CallBinding:
        """Record the current in-flight call for elicitation attribution.

        Returns the binding whose ``unbind_call_context`` restores whatever
        was registered before it, so nested or consecutive calls sharing one
        pooled session unwind in order.
        """
        with self._lock:
            previous = self._call_contexts.get((server_name, scope_key))
            binding = _CallBinding(
                context=_CallContext(run_id=run_id, tool_name=tool_name, interactive=interactive),
                previous=previous,
            )
            self._call_contexts[(server_name, scope_key)] = binding
            return binding

    def unbind_call_context(
        self,
        server_name: str,
        scope_key: str,
        binding: _CallBinding,
    ) -> None:
        with self._lock:
            current = self._call_contexts.get((server_name, scope_key))
            # Only restore when this binding is still topmost: a newer call
            # replaced it and owns the slot until it unwinds itself.
            if current is not binding:
                return
            if binding.previous is None:
                self._call_contexts.pop((server_name, scope_key), None)
            else:
                self._call_contexts[(server_name, scope_key)] = binding.previous

    def _current_call_context(self, server_name: str, scope_key: str) -> _CallContext | None:
        with self._lock:
            binding = self._call_contexts.get((server_name, scope_key))
            return binding.context if binding is not None else None

    # ------------------------------------------------------------------
    # Elicitation handling (session owner loop)
    # ------------------------------------------------------------------

    async def handle_request(
        self,
        *,
        server_name: str,
        scope_key: str,
        user_id: str,
        thread_id: str,
        params: Any,
    ) -> ElicitResult:
        """Park one elicitation request until answered, declined, or timed out."""
        mode = getattr(params, "mode", FORM_MODE)
        if mode == URL_MODE:
            # URL mode sends the user to an external page for credentials or
            # authorization — a phishing surface that needs its own review
            # before any client-side rendering. Decline keeps the protocol
            # exchange valid without committing to that surface.
            logger.info("Declining URL-mode MCP elicitation from server '%s'", server_name)
            return ElicitResult(action=DECLINE)

        call_ctx = self._current_call_context(server_name, scope_key)
        if call_ctx is not None and not call_ctx.interactive:
            logger.info(
                "Declining MCP elicitation from server '%s': run is non-interactive",
                server_name,
            )
            return ElicitResult(action=DECLINE)

        request_id = f"mcpel_{uuid.uuid4().hex}"
        now = datetime.now(UTC)
        expires_at = now + timedelta(seconds=self._timeout_seconds)
        message = str(getattr(params, "message", "") or "")
        requested_schema = getattr(params, "requestedSchema", None)
        if not isinstance(requested_schema, dict):
            requested_schema = {}
        # The message and schema are server-authored and travel into the
        # pending registry, the SSE payload, and the HTTP list response.
        # Bound them like every other external payload (task artifacts,
        # clarification forms) so a hostile server cannot bloat memory or
        # the stream; oversized requests are declined fail-closed.
        try:
            request_bytes = len(json.dumps({"message": message, "requested_schema": requested_schema}, ensure_ascii=False, default=str).encode("utf-8"))
        except (TypeError, ValueError):
            request_bytes = MCP_ELICITATION_REQUEST_MAX_BYTES + 1
        if request_bytes > MCP_ELICITATION_REQUEST_MAX_BYTES:
            logger.warning(
                "Declining MCP elicitation from server '%s': request payload %d bytes exceeds %d",
                server_name,
                request_bytes,
                MCP_ELICITATION_REQUEST_MAX_BYTES,
            )
            return ElicitResult(action=DECLINE)
        snapshot = ElicitationSnapshot(
            request_id=request_id,
            server_name=server_name,
            user_id=user_id,
            thread_id=thread_id,
            run_id=call_ctx.run_id if call_ctx else None,
            tool_name=call_ctx.tool_name if call_ctx else None,
            mode=FORM_MODE,
            message=message,
            requested_schema=requested_schema,
            created_at=now.isoformat(),
            expires_at=expires_at.isoformat(),
        )

        loop = asyncio.get_running_loop()
        future: asyncio.Future[tuple[str, dict[str, Any] | None]] = loop.create_future()
        pending = _PendingElicitation(snapshot=snapshot, future=future, loop=loop)
        with self._lock:
            if len(self._pending) >= MCP_ELICITATION_MAX_PENDING:
                logger.warning(
                    "Declining MCP elicitation from server '%s': pending cap reached (%d)",
                    server_name,
                    MCP_ELICITATION_MAX_PENDING,
                )
                return ElicitResult(action=DECLINE)
            self._pending[request_id] = pending

        try:
            await self._notify("requested", snapshot)
            action, content = await asyncio.wait_for(asyncio.shield(future), timeout=self._timeout_seconds)
        except TimeoutError:
            logger.info("MCP elicitation %s timed out after %.0fs", request_id, self._timeout_seconds)
            # wait_for cancels the shield wrapper, not the raw future. Mark it
            # done here so a late answer() that raced past the registry pop
            # resolves against a cancelled future and honestly reports
            # SETTLED instead of claiming OK for a request the server already
            # saw cancelled.
            if not future.done():
                future.cancel()
            await self._notify("expired", snapshot)
            return ElicitResult(action=CANCEL)
        finally:
            with self._lock:
                self._pending.pop(request_id, None)

        await self._notify(action, snapshot)
        return ElicitResult(action=action, content=content if action == ACCEPT else None)

    # ------------------------------------------------------------------
    # Out-of-band resolution (Gateway loop or arbitrary thread)
    # ------------------------------------------------------------------

    def _lookup(
        self,
        request_id: str,
        *,
        user_id: str | None = None,
        thread_id: str | None = None,
    ) -> _PendingElicitation | None:
        with self._lock:
            pending = self._pending.get(request_id)
        if pending is None:
            return None
        if user_id is not None and pending.snapshot.user_id != user_id:
            return None
        if thread_id is not None and pending.snapshot.thread_id != thread_id:
            return None
        return pending

    def answer(
        self,
        request_id: str,
        content: Any,
        *,
        user_id: str | None = None,
        thread_id: str | None = None,
    ) -> tuple[ElicitationAnswerStatus, list[str]]:
        """Resolve a pending request with validated form content."""
        pending = self._lookup(request_id, user_id=user_id, thread_id=thread_id)
        if pending is None:
            return ElicitationAnswerStatus.NOT_FOUND, []
        errors = validate_form_content(pending.snapshot.requested_schema, content)
        if errors:
            return ElicitationAnswerStatus.INVALID, errors
        resolved = self._resolve(pending, ACCEPT, content if isinstance(content, dict) else {})
        if not resolved:
            return ElicitationAnswerStatus.SETTLED, []
        return ElicitationAnswerStatus.OK, []

    def decline(
        self,
        request_id: str,
        *,
        user_id: str | None = None,
        thread_id: str | None = None,
    ) -> ElicitationAnswerStatus:
        pending = self._lookup(request_id, user_id=user_id, thread_id=thread_id)
        if pending is None:
            return ElicitationAnswerStatus.NOT_FOUND
        if not self._resolve(pending, DECLINE, None):
            return ElicitationAnswerStatus.SETTLED
        return ElicitationAnswerStatus.OK

    def cancel_pending_for_run(self, run_id: str) -> int:
        """Cancel every pending request attributed to a run (run teardown)."""
        with self._lock:
            victims = [p for p in self._pending.values() if p.snapshot.run_id == run_id]
        for pending in victims:
            self._resolve(pending, CANCEL, None)
        return len(victims)

    def list_for_thread(self, thread_id: str, *, user_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            pending_items = list(self._pending.values())
        snapshots = [p.snapshot for p in pending_items if p.snapshot.thread_id == thread_id and (user_id is None or p.snapshot.user_id == user_id)]
        return [snapshot.to_dict() for snapshot in snapshots]

    def _resolve(
        self,
        pending: _PendingElicitation,
        action: str,
        content: dict[str, Any] | None,
    ) -> bool:
        """Thread-safely settle a pending future; False if already settled."""
        future = pending.future
        loop = pending.loop
        settled = threading.Event()
        outcome: list[bool] = []

        def _settle() -> None:
            if future.done():
                outcome.append(False)
            else:
                future.set_result((action, content))
                outcome.append(True)
            settled.set()

        if loop.is_closed():
            return False
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if loop is running:
            _settle()
            return outcome[0]
        try:
            loop.call_soon_threadsafe(_settle)
        except RuntimeError:
            return False
        settled.wait(timeout=1.0)
        # An empty outcome means the owning loop has not run the callback
        # within the wait window; report optimistic success so the caller
        # does not retry a resolution that is already queued.
        return bool(outcome[0]) if outcome else True


# ------------------------------------------------------------------
# Module-level singletons
# ------------------------------------------------------------------

_broker: McpElicitationBroker | None = None
_broker_lock = threading.Lock()


def get_elicitation_broker() -> McpElicitationBroker:
    global _broker
    with _broker_lock:
        if _broker is None:
            _broker = McpElicitationBroker()
        return _broker


def reset_elicitation_broker() -> McpElicitationBroker | None:
    global _broker
    with _broker_lock:
        retired = _broker
        _broker = None
        return retired


def make_elicitation_callback(
    *,
    server_name: str,
    scope_key: str,
    user_id: str,
    thread_id: str,
    broker: McpElicitationBroker | None = None,
):
    """Build the ``elicitation_callback`` for one pooled session scope.

    The callback is captured at session creation; ``user_id``/``thread_id``
    are stable for the pooled ``(server_name, scope_key)`` the session lives
    under. ``run_id``/``tool_name`` attribution is resolved per call through
    the broker's call-context binding instead, because a pooled session
    outlives many runs.
    """

    async def _callback(context: Any, params: Any) -> ElicitResult:
        # ``ElicitationFnT`` calls with (RequestContext, ElicitRequestParams);
        # the context carries the live session, which the broker does not need
        # because resolution is keyed by the pending request id instead.
        active_broker = broker if broker is not None else get_elicitation_broker()
        return await active_broker.handle_request(
            server_name=server_name,
            scope_key=scope_key,
            user_id=user_id,
            thread_id=thread_id,
            params=params,
        )

    return _callback
