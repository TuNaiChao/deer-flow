/**
 * REST client for pending MCP elicitations on a thread. The run stays alive
 * while a tool call is parked; answers are submitted out-of-band here rather
 * than as a new user message.
 */

import { fetch } from "../api/fetcher";
import { getBackendBaseURL } from "../config";

import type { McpElicitationRequest } from "./types";

function base(threadId: string): string {
  return `${getBackendBaseURL()}/api/threads/${encodeURIComponent(
    threadId,
  )}/mcp-elicitations`;
}

export async function listPendingElicitations(
  threadId: string,
): Promise<McpElicitationRequest[]> {
  const res = await fetch(base(threadId));
  if (!res.ok) {
    throw new Error(`Failed to list MCP elicitations: ${res.status}`);
  }
  return (await res.json()) as McpElicitationRequest[];
}

export type AnswerElicitationResult =
  | { kind: "accepted" }
  | { kind: "invalid"; errors: string[] };

export async function answerElicitation(
  threadId: string,
  requestId: string,
  content: Record<string, string | number | boolean | string[]>,
): Promise<AnswerElicitationResult> {
  const res = await fetch(`${base(threadId)}/${encodeURIComponent(requestId)}/answer`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content }),
  });
  if (res.ok) {
    return { kind: "accepted" };
  }
  if (res.status === 422) {
    const body = (await res.json().catch(() => null)) as {
      detail?: { errors?: string[] };
    } | null;
    return { kind: "invalid", errors: body?.detail?.errors ?? [] };
  }
  // 404 (already settled elsewhere / gone) and 409 (settled) both mean the
  // card should close; anything else surfaces as a rejection the card shows.
  return Promise.reject(new Error(`Answer failed: ${res.status}`));
}

export async function declineElicitation(
  threadId: string,
  requestId: string,
): Promise<void> {
  const res = await fetch(`${base(threadId)}/${encodeURIComponent(requestId)}/decline`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  if (!res.ok && res.status !== 404 && res.status !== 409) {
    throw new Error(`Decline failed: ${res.status}`);
  }
}
