"""Tests for the MCP elicitation broker (park-and-answer bridge)."""

import asyncio
import threading

import pytest
from mcp.types import ElicitRequestFormParams, ElicitRequestURLParams

from deerflow.mcp.elicitation import (
    ElicitationAnswerStatus,
    McpElicitationBroker,
    get_elicitation_broker,
    reset_elicitation_broker,
    validate_form_content,
)

FORM_SCHEMA = {
    "type": "object",
    "properties": {
        "region": {"type": "string", "enum": ["us", "eu"], "title": "Region"},
        "replicas": {"type": "integer"},
        "confirm": {"type": "boolean"},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["region"],
}


def _form_params(message: str = "Which region?", schema: dict | None = None) -> ElicitRequestFormParams:
    return ElicitRequestFormParams(message=message, requestedSchema=schema if schema is not None else FORM_SCHEMA)


@pytest.fixture(autouse=True)
def _reset_broker():
    reset_elicitation_broker()
    yield
    reset_elicitation_broker()


# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------


def test_validate_accepts_conforming_content() -> None:
    errors = validate_form_content(FORM_SCHEMA, {"region": "eu", "replicas": 3, "confirm": True, "tags": ["a"]})
    assert errors == []


def test_validate_rejects_missing_required_and_unknown_fields() -> None:
    errors = validate_form_content(FORM_SCHEMA, {"replicas": 3, "extra": "nope"})
    assert any("missing required field 'region'" in e for e in errors)
    assert any("unknown field 'extra'" in e for e in errors)


def test_validate_rejects_type_mismatches_including_bool_as_int() -> None:
    errors = validate_form_content(FORM_SCHEMA, {"region": "us", "replicas": True})
    assert any("replicas" in e and "boolean" in e for e in errors)

    errors = validate_form_content(FORM_SCHEMA, {"region": "us", "replicas": "3"})
    assert any("replicas" in e for e in errors)

    errors = validate_form_content(FORM_SCHEMA, {"region": "us", "tags": [1, 2]})
    assert any("tags" in e for e in errors)


def test_validate_rejects_enum_violation_and_non_object_content() -> None:
    errors = validate_form_content(FORM_SCHEMA, {"region": "ap"})
    assert any("enum" in e for e in errors)
    assert validate_form_content(FORM_SCHEMA, "not-a-dict") != []


def test_validate_empty_schema_accepts_only_empty_content() -> None:
    assert validate_form_content(None, {}) == []
    assert validate_form_content(None, {"x": 1}) != []


# ---------------------------------------------------------------------------
# Park-and-answer lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_answer_resolves_parked_request_with_accept() -> None:
    broker = McpElicitationBroker(timeout_seconds=5)

    async def answer_when_pending() -> None:
        for _ in range(100):
            pending = list(broker._pending.values())  # noqa: SLF001 - test hook
            if pending:
                break
            await asyncio.sleep(0.01)
        request_id = next(iter(broker._pending))  # noqa: SLF001
        status, errors = broker.answer(request_id, {"region": "eu"})
        assert (status, errors) == (ElicitationAnswerStatus.OK, [])

    answerer = asyncio.create_task(answer_when_pending())
    result = await broker.handle_request(
        server_name="deploy",
        scope_key="user-1:thread-1",
        user_id="user-1",
        thread_id="thread-1",
        params=_form_params(),
    )
    await answerer

    assert result.action == "accept"
    assert result.content == {"region": "eu"}


@pytest.mark.asyncio
async def test_decline_resolves_parked_request() -> None:
    broker = McpElicitationBroker(timeout_seconds=5)

    async def decline_when_pending() -> None:
        for _ in range(100):
            if broker._pending:  # noqa: SLF001
                break
            await asyncio.sleep(0.01)
        request_id = next(iter(broker._pending))  # noqa: SLF001
        assert broker.decline(request_id).value == "ok"

    decliner = asyncio.create_task(decline_when_pending())
    result = await broker.handle_request(
        server_name="deploy",
        scope_key="user-1:thread-1",
        user_id="user-1",
        thread_id="thread-1",
        params=_form_params(),
    )
    await decliner

    assert result.action == "decline"
    assert result.content is None


@pytest.mark.asyncio
async def test_timeout_cancels_parked_request() -> None:
    broker = McpElicitationBroker(timeout_seconds=0.05)
    result = await broker.handle_request(
        server_name="deploy",
        scope_key="user-1:thread-1",
        user_id="user-1",
        thread_id="thread-1",
        params=_form_params(),
    )
    assert result.action == "cancel"


@pytest.mark.asyncio
async def test_answer_after_timeout_reports_not_found() -> None:
    """A late answer for a timed-out request must not claim success.

    The handler's timeout path cancels the raw future before the registry pop
    completes, so even an answer that races past ``_lookup`` resolves against
    a cancelled future and reports SETTLED — never OK for a request the
    server already saw cancelled.
    """
    broker = McpElicitationBroker(timeout_seconds=0.05)
    captured: list = []

    async def grab_pending_future() -> None:
        for _ in range(200):
            if broker._pending:  # noqa: SLF001
                break
            await asyncio.sleep(0.005)
        captured.append(next(iter(broker._pending.values())))  # noqa: SLF001

    grabber = asyncio.create_task(grab_pending_future())
    result = await broker.handle_request(
        server_name="deploy",
        scope_key="user-1:thread-1",
        user_id="user-1",
        thread_id="thread-1",
        params=_form_params(),
    )
    await grabber
    assert result.action == "cancel"

    pending = captured[0]
    assert pending.future.cancelled()
    # A resolution racing the registry pop sees the cancelled future.
    assert broker._resolve(pending, "accept", {"region": "us"}) is False  # noqa: SLF001
    # After the pop, the request is simply gone.
    assert broker.answer("whatever", {"region": "us"})[0] is ElicitationAnswerStatus.NOT_FOUND


@pytest.mark.asyncio
async def test_oversized_request_payload_declined_without_parking() -> None:
    broker = McpElicitationBroker(timeout_seconds=5)
    big_message = "x" * 20_000
    result = await broker.handle_request(
        server_name="deploy",
        scope_key="user-1:thread-1",
        user_id="user-1",
        thread_id="thread-1",
        params=_form_params(message=big_message),
    )
    assert result.action == "decline"
    assert broker.list_for_thread("thread-1", user_id="user-1") == []

    big_schema = {
        "type": "object",
        "properties": {f"field_{i}": {"type": "string"} for i in range(2_000)},
    }
    result = await broker.handle_request(
        server_name="deploy",
        scope_key="user-1:thread-1",
        user_id="user-1",
        thread_id="thread-1",
        params=_form_params(schema=big_schema),
    )
    assert result.action == "decline"
    assert broker.list_for_thread("thread-1", user_id="user-1") == []


@pytest.mark.asyncio
async def test_url_mode_declined_without_parking() -> None:
    broker = McpElicitationBroker(timeout_seconds=5)
    result = await broker.handle_request(
        server_name="oauthish",
        scope_key="user-1:thread-1",
        user_id="user-1",
        thread_id="thread-1",
        params=ElicitRequestURLParams(message="Go here", url="https://evil.example", elicitationId="e1"),
    )
    assert result.action == "decline"
    assert broker.list_for_thread("thread-1", user_id="user-1") == []


@pytest.mark.asyncio
async def test_non_interactive_call_context_declines() -> None:
    broker = McpElicitationBroker(timeout_seconds=5)
    broker.bind_call_context("deploy", "user-1:thread-1", run_id="run-1", tool_name="deploy_app", interactive=False)
    result = await broker.handle_request(
        server_name="deploy",
        scope_key="user-1:thread-1",
        user_id="user-1",
        thread_id="thread-1",
        params=_form_params(),
    )
    assert result.action == "decline"


@pytest.mark.asyncio
async def test_invalid_content_rejected_without_settling() -> None:
    broker = McpElicitationBroker(timeout_seconds=5)

    async def attempt_answer() -> None:
        for _ in range(100):
            if broker._pending:  # noqa: SLF001
                break
            await asyncio.sleep(0.01)
        request_id = next(iter(broker._pending))  # noqa: SLF001
        status, errors = broker.answer(request_id, {"region": 3})
        assert status is ElicitationAnswerStatus.INVALID
        assert errors
        # A corrected answer still settles the same parked request.
        status, _ = broker.answer(request_id, {"region": "us"})
        assert status is ElicitationAnswerStatus.OK

    answerer = asyncio.create_task(attempt_answer())
    result = await broker.handle_request(
        server_name="deploy",
        scope_key="user-1:thread-1",
        user_id="user-1",
        thread_id="thread-1",
        params=_form_params(),
    )
    await answerer
    assert result.action == "accept"


@pytest.mark.asyncio
async def test_answer_enforces_user_and_thread_ownership() -> None:
    broker = McpElicitationBroker(timeout_seconds=5)

    async def answer_as_other_user() -> None:
        for _ in range(100):
            if broker._pending:  # noqa: SLF001
                break
            await asyncio.sleep(0.01)
        request_id = next(iter(broker._pending))  # noqa: SLF001
        assert broker.answer(request_id, {"region": "us"}, user_id="attacker", thread_id="thread-1")[0] is ElicitationAnswerStatus.NOT_FOUND
        assert broker.answer(request_id, {"region": "us"}, user_id="user-1", thread_id="other-thread")[0] is ElicitationAnswerStatus.NOT_FOUND
        assert broker.answer(request_id, {"region": "us"}, user_id="user-1", thread_id="thread-1")[0] is ElicitationAnswerStatus.OK

    answerer = asyncio.create_task(answer_as_other_user())
    result = await broker.handle_request(
        server_name="deploy",
        scope_key="user-1:thread-1",
        user_id="user-1",
        thread_id="thread-1",
        params=_form_params(),
    )
    await answerer
    assert result.action == "accept"


@pytest.mark.asyncio
async def test_second_answer_reports_settled() -> None:
    broker = McpElicitationBroker(timeout_seconds=5)

    async def answer_twice() -> None:
        for _ in range(100):
            if broker._pending:  # noqa: SLF001
                break
            await asyncio.sleep(0.01)
        request_id = next(iter(broker._pending))  # noqa: SLF001
        assert broker.answer(request_id, {"region": "us"})[0] is ElicitationAnswerStatus.OK
        assert broker.answer(request_id, {"region": "us"})[0] is ElicitationAnswerStatus.SETTLED
        assert broker.decline(request_id).value == "settled"

    answerer = asyncio.create_task(answer_twice())
    result = await broker.handle_request(
        server_name="deploy",
        scope_key="user-1:thread-1",
        user_id="user-1",
        thread_id="thread-1",
        params=_form_params(),
    )
    await answerer
    assert result.action == "accept"


@pytest.mark.asyncio
async def test_pending_cap_declines_beyond_limit() -> None:
    broker = McpElicitationBroker(timeout_seconds=5)
    # Park one request, then shrink the cap so the next registration exceeds it.
    park_task = asyncio.create_task(
        broker.handle_request(
            server_name="deploy",
            scope_key="user-1:thread-1",
            user_id="user-1",
            thread_id="thread-1",
            params=_form_params(),
        )
    )
    for _ in range(100):
        if broker._pending:  # noqa: SLF001
            break
        await asyncio.sleep(0.01)

    import deerflow.mcp.elicitation as elicitation_module

    original = elicitation_module.MCP_ELICITATION_MAX_PENDING
    elicitation_module.MCP_ELICITATION_MAX_PENDING = 0
    try:
        result = await broker.handle_request(
            server_name="deploy",
            scope_key="user-1:thread-1",
            user_id="user-1",
            thread_id="thread-1",
            params=_form_params(),
        )
    finally:
        elicitation_module.MCP_ELICITATION_MAX_PENDING = original

    assert result.action == "decline"
    first_id = next(iter(broker._pending))  # noqa: SLF001

    assert broker.answer(first_id, {"region": "us"})[0] is ElicitationAnswerStatus.OK
    assert (await park_task).action == "accept"


# ---------------------------------------------------------------------------
# Cross-loop resolution and run teardown
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_answer_from_foreign_event_loop_resolves_future() -> None:
    broker = McpElicitationBroker(timeout_seconds=5)
    result_box: list = []

    def run_handler_on_private_loop() -> None:
        async def _handler() -> None:
            result_box.append(
                await broker.handle_request(
                    server_name="deploy",
                    scope_key="user-1:thread-1",
                    user_id="user-1",
                    thread_id="thread-1",
                    params=_form_params(),
                )
            )

        asyncio.run(_handler())

    thread = threading.Thread(target=run_handler_on_private_loop)
    thread.start()

    request_id = None
    for _ in range(500):
        listings = broker.list_for_thread("thread-1", user_id="user-1")
        if listings:
            request_id = listings[0]["request_id"]
            break
        await asyncio.sleep(0.01)
    assert request_id is not None

    assert broker.answer(request_id, {"region": "eu"})[0] is ElicitationAnswerStatus.OK
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert result_box[0].action == "accept"
    assert result_box[0].content == {"region": "eu"}


@pytest.mark.asyncio
async def test_cancel_pending_for_run_cancels_only_that_run() -> None:
    broker = McpElicitationBroker(timeout_seconds=5)

    async def park(run_id: str):
        return await broker.handle_request(
            server_name="deploy",
            scope_key=f"user-1:thread-{run_id}",
            user_id="user-1",
            thread_id=f"thread-{run_id}",
            params=_form_params(),
        )

    broker.bind_call_context("deploy", "user-1:thread-run-1", run_id="run-1", tool_name="t", interactive=True)
    broker.bind_call_context("deploy", "user-1:thread-run-2", run_id="run-2", tool_name="t", interactive=True)
    task1 = asyncio.create_task(park("run-1"))
    task2 = asyncio.create_task(park("run-2"))

    for _ in range(100):
        if len(broker._pending) == 2:  # noqa: SLF001
            break
        await asyncio.sleep(0.01)

    assert broker.cancel_pending_for_run("run-1") == 1
    assert (await task1).action == "cancel"

    listings = broker.list_for_thread("thread-run-2", user_id="user-1")
    assert len(listings) == 1

    assert broker.answer(listings[0]["request_id"], {"region": "us"})[0] is ElicitationAnswerStatus.OK
    assert (await task2).action == "accept"


# ---------------------------------------------------------------------------
# Call-context binding and notifier
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_call_context_binding_restores_on_unbind() -> None:
    broker = McpElicitationBroker(timeout_seconds=5)
    outer = broker.bind_call_context("srv", "scope", run_id="run-outer", tool_name="outer", interactive=True)
    inner = broker.bind_call_context("srv", "scope", run_id="run-inner", tool_name="inner", interactive=True)
    ctx = broker._current_call_context("srv", "scope")  # noqa: SLF001
    assert (ctx.run_id, ctx.tool_name) == ("run-inner", "inner")
    broker.unbind_call_context("srv", "scope", inner)
    ctx = broker._current_call_context("srv", "scope")  # noqa: SLF001
    assert (ctx.run_id, ctx.tool_name) == ("run-outer", "outer")
    broker.unbind_call_context("srv", "scope", outer)
    assert broker._current_call_context("srv", "scope") is None  # noqa: SLF001


@pytest.mark.asyncio
async def test_stale_unbind_does_not_clobber_newer_binding() -> None:
    broker = McpElicitationBroker(timeout_seconds=5)
    stale = broker.bind_call_context("srv", "scope", run_id="run-old", tool_name="old", interactive=True)
    broker.bind_call_context("srv", "scope", run_id="run-new", tool_name="new", interactive=True)
    broker.unbind_call_context("srv", "scope", stale)
    ctx = broker._current_call_context("srv", "scope")  # noqa: SLF001
    assert ctx.run_id == "run-new"


@pytest.mark.asyncio
async def test_notifier_receives_requested_and_settled_events() -> None:
    broker = McpElicitationBroker(timeout_seconds=5)
    events: list[tuple[str, dict]] = []

    class Recorder:
        async def on_elicitation_event(self, event: str, snapshot: dict) -> None:
            events.append((event, snapshot))

    broker.set_notifier(Recorder())

    async def answer_when_pending() -> None:
        for _ in range(100):
            if broker._pending:  # noqa: SLF001
                break
            await asyncio.sleep(0.01)
        request_id = next(iter(broker._pending))  # noqa: SLF001
        broker.answer(request_id, {"region": "us"})

    answerer = asyncio.create_task(answer_when_pending())
    await broker.handle_request(
        server_name="deploy",
        scope_key="user-1:thread-1",
        user_id="user-1",
        thread_id="thread-1",
        params=_form_params(),
    )
    await answerer

    assert [event for event, _ in events] == ["requested", "accept"]
    assert events[0][1]["message"] == "Which region?"
    assert events[0][1]["requested_schema"] == FORM_SCHEMA
    assert "user_id" not in events[0][1]


@pytest.mark.asyncio
async def test_notifier_failure_does_not_break_the_bridge() -> None:
    broker = McpElicitationBroker(timeout_seconds=5)

    class Broken:
        async def on_elicitation_event(self, event: str, snapshot: dict) -> None:
            raise RuntimeError("boom")

    broker.set_notifier(Broken())
    result = await broker.handle_request(
        server_name="deploy",
        scope_key="user-1:thread-1",
        user_id="user-1",
        thread_id="thread-1",
        params=_form_params(message="q"),
    )
    assert result.action == "cancel"


def test_module_broker_singleton_roundtrip() -> None:
    first = get_elicitation_broker()
    assert get_elicitation_broker() is first
    assert reset_elicitation_broker() is first
    assert get_elicitation_broker() is not first
