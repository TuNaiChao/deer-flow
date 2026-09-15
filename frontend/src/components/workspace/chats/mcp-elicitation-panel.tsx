"use client";

import { useEffect, useMemo } from "react";

import { McpElicitationCard } from "@/components/workspace/messages/mcp-elicitation-card";
import {
  listPendingElicitations,
} from "@/core/mcp-elicitation/api";
import { useMcpElicitationsContext } from "@/core/mcp-elicitation/context";
import type { McpElicitationEntry } from "@/core/mcp-elicitation/types";
import { cn } from "@/lib/utils";

/**
 * Pending MCP elicitations for the active thread, rendered above the input
 * box while the owning run is still streaming. The run stays alive while a
 * tool call is parked, so these cards are interactive exactly when
 * `thread.isLoading` is true — do not gate them on it.
 *
 * Two channels feed the entries: live `mcp_elicitation` custom SSE events,
 * and — while a run is active — a 2s poll of the thread-scoped list endpoint.
 * The poll is the safety net: a missed custom frame (proxies, replays,
 * worker hiccups) must never leave a parked request without a card. Both
 * channels merge; the fetched snapshot never clobbers entries that are mid
 * submit/decline locally.
 */
export function McpElicitationPanel({
  threadId,
  active = false,
  className,
}: {
  threadId: string;
  active?: boolean;
  className?: string;
}) {
  const { entries, mergeEntries, removeEntry } = useMcpElicitationsContext();

  useEffect(() => {
    if (!threadId) {
      return;
    }
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const refresh = () => {
      void (async () => {
        try {
          const pending = await listPendingElicitations(threadId);
          if (cancelled) {
            return;
          }
          const restored: Record<string, McpElicitationEntry> = {};
          for (const request of pending) {
            if (request.thread_id === threadId) {
              restored[request.request_id] = { request, phase: "pending" };
            }
          }
          // Merge, don't replace: a snapshot taken before an in-flight
          // answer resolved must not resurrect it as a fresh pending card.
          mergeEntries(restored, threadId);
        } catch {
          // A failed refresh (auth, offline) must not clear live state.
        }
        if (!cancelled && active) {
          timer = setTimeout(refresh, 2_000);
        }
      })();
    };

    refresh();
    return () => {
      cancelled = true;
      if (timer !== undefined) {
        clearTimeout(timer);
      }
    };
  }, [threadId, active, mergeEntries]);

  const visible = useMemo(
    () =>
      Object.values(entries).filter(
        (entry) => entry.request.thread_id === threadId,
      ),
    [entries, threadId],
  );

  if (visible.length === 0) {
    return null;
  }

  return (
    <div
      className={cn("relative z-10 mb-3 space-y-2", className)}
      data-testid="mcp-elicitation-panel"
    >
      {visible.map((entry) => (
        <McpElicitationCard
          entry={entry}
          key={entry.request.request_id}
          onSettled={removeEntry}
          threadId={threadId}
        />
      ))}
    </div>
  );
}
