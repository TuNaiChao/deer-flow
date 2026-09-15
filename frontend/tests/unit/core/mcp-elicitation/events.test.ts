import { describe, expect, it } from "@rstest/core";

import { mcpElicitationEventToUpdate } from "@/core/mcp-elicitation/events";

const snapshot = {
  request_id: "mcpel_1",
  server_name: "deploy",
  thread_id: "thread-1",
  run_id: "run-1",
  tool_name: "deploy",
  mode: "form",
  message: "Which region?",
  requested_schema: { type: "object", properties: {} },
  created_at: "2026-09-14T00:00:00+00:00",
  expires_at: "2026-09-14T00:05:00+00:00",
};

describe("mcpElicitationEventToUpdate", () => {
  it("maps a requested event to a pending entry", () => {
    const update = mcpElicitationEventToUpdate({
      type: "mcp_elicitation",
      phase: "requested",
      ...snapshot,
    });
    expect(update).toEqual({
      kind: "requested",
      entry: { request: snapshot, phase: "pending" },
    });
  });

  it("maps every settled phase to a removal keyed by request id", () => {
    for (const phase of ["accept", "decline", "cancel", "expired"]) {
      expect(
        mcpElicitationEventToUpdate({
          type: "mcp_elicitation",
          phase,
          request_id: "mcpel_1",
        }),
      ).toEqual({ kind: "settled", requestId: "mcpel_1", phase });
    }
  });

  it("ignores other custom events (task_*, llm_retry, unknown)", () => {
    expect(mcpElicitationEventToUpdate({ type: "task_started", task_id: "t" })).toBeNull();
    expect(mcpElicitationEventToUpdate({ type: "llm_retry" })).toBeNull();
    expect(mcpElicitationEventToUpdate({ type: "mcp_elicitation" })).toBeNull();
    expect(mcpElicitationEventToUpdate("custom")).toBeNull();
  });

  it("rejects malformed requested payloads", () => {
    expect(
      mcpElicitationEventToUpdate({ type: "mcp_elicitation", phase: "requested" }),
    ).toBeNull();
    expect(
      mcpElicitationEventToUpdate({
        type: "mcp_elicitation",
        phase: "requested",
        request_id: "mcpel_1",
        message: 42,
      }),
    ).toBeNull();
  });
});
