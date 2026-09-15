/**
 * Map `mcp_elicitation` custom stream events to state updates, mirroring
 * `taskEventToSubtaskUpdate` in core/tasks/lifecycle.ts: validate and narrow
 * the raw custom event once, so the stream hook stays a thin dispatcher.
 *
 * Wire contract (pinned by a backend test): the Gateway publishes these under
 * the protocol's `custom` SSE event name with payload
 * `{type: "mcp_elicitation", phase: "requested"|"accept"|"decline"|"cancel"|"expired",
 *   ...snapshot}` — a bespoke SSE event name would be dropped by the JS SDK's
 * stream manager.
 */

import type { McpElicitationEntry, McpElicitationRequest } from "./types";

export type McpElicitationEventUpdate =
  | { kind: "requested"; entry: McpElicitationEntry }
  | { kind: "settled"; requestId: string; phase: string };

const SETTLED_PHASES = new Set(["accept", "decline", "cancel", "expired"]);

function parseRequest(value: Record<string, unknown>): McpElicitationRequest | null {
  if (typeof value.request_id !== "string" || !value.request_id) {
    return null;
  }
  if (typeof value.message !== "string") {
    return null;
  }
  return {
    request_id: value.request_id,
    server_name: typeof value.server_name === "string" ? value.server_name : "",
    thread_id: typeof value.thread_id === "string" ? value.thread_id : "",
    run_id: typeof value.run_id === "string" ? value.run_id : null,
    tool_name: typeof value.tool_name === "string" ? value.tool_name : null,
    mode: "form",
    message: value.message,
    requested_schema:
      value.requested_schema && typeof value.requested_schema === "object"
        ? (value.requested_schema as McpElicitationRequest["requested_schema"])
        : {},
    created_at: typeof value.created_at === "string" ? value.created_at : "",
    expires_at: typeof value.expires_at === "string" ? value.expires_at : "",
  };
}

export function mcpElicitationEventToUpdate(
  event: unknown,
): McpElicitationEventUpdate | null {
  if (typeof event !== "object" || event === null) {
    return null;
  }
  const raw = event as Record<string, unknown>;
  if (raw.type !== "mcp_elicitation") {
    return null;
  }
  const phase = raw.phase;
  if (typeof phase !== "string") {
    return null;
  }
  if (phase === "requested") {
    const request = parseRequest(raw);
    if (request === null) {
      return null;
    }
    return { kind: "requested", entry: { request, phase: "pending" } };
  }
  if (SETTLED_PHASES.has(phase)) {
    if (typeof raw.request_id !== "string" || !raw.request_id) {
      return null;
    }
    return { kind: "settled", requestId: raw.request_id, phase };
  }
  return null;
}
