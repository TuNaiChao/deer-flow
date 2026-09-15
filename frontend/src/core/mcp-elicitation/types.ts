/**
 * Types for mid-tool MCP elicitation requests surfaced on the chat page.
 *
 * Mirrors the Gateway's pending-elicitation snapshot (backend
 * `deerflow.mcp.elicitation.ElicitationSnapshot.to_dict` minus user-scoped
 * fields the UI never needs).
 */

export interface McpElicitationRequest {
  request_id: string;
  server_name: string;
  thread_id: string;
  run_id: string | null;
  tool_name: string | null;
  mode: "form";
  message: string;
  requested_schema: McpElicitationSchema | Record<string, unknown>;
  created_at: string;
  expires_at: string;
}

/** Flat, primitive-only JSON Schema subset the MCP form mode permits. */
export interface McpElicitationSchema {
  type?: string;
  properties?: Record<
    string,
    {
      type?: string;
      title?: string;
      description?: string;
      enum?: Array<string | number | boolean>;
      items?: { type?: string };
    }
  >;
  required?: string[];
}

export type McpElicitationPhase = "pending" | "submitting" | "declining";

export interface McpElicitationEntry {
  request: McpElicitationRequest;
  phase: McpElicitationPhase;
}
