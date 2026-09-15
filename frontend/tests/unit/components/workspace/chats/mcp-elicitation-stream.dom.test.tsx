import { useStream } from "@langchain/langgraph-sdk/react";
import { afterEach, describe, expect, it, rs } from "@rstest/core";
import { cleanup, render, screen } from "@testing-library/react";
import { useEffect, useRef } from "react";

import { McpElicitationCard } from "@/components/workspace/messages/mcp-elicitation-card";
import { I18nContext } from "@/core/i18n/context";
import { enUS } from "@/core/i18n/locales/en-US";
import {
  answerElicitation,
  declineElicitation,
} from "@/core/mcp-elicitation/api";
import {
  McpElicitationsProvider,
  useApplyMcpElicitationEvent,
  useMcpElicitationsContext,
} from "@/core/mcp-elicitation/context";
import { mcpElicitationEventToUpdate, type McpElicitationEventUpdate } from "@/core/mcp-elicitation/events";

// Any internal resolution of the real API client must not reach the network
// from a unit test (a stray 404 leaks as an unhandled rejection into the
// shared dom environment and fails unrelated files).
rs.doMock("@/core/api", () => ({ getAPIClient: () => fakeClient() }));

const answerMock = rs.fn().mockResolvedValue({ kind: "accepted" });
const declineMock = rs.fn().mockResolvedValue(undefined);
rs.mock("@/core/mcp-elicitation/api", () => ({
  answerElicitation: (...args: unknown[]) =>
    answerMock(...(args as [string, string, Record<string, unknown>])),
  declineElicitation: (...args: unknown[]) =>
    declineMock(...(args as [string, string])),
}));

/**
 * Full wiring harness: the real `useStream` hook (the LGP variant deer-flow
 * uses) driven by a fake client whose `runs.stream` yields already-decoded
 * SSE frames — exactly what the SDK decoder produces — dispatched through the
 * same onCustomEvent branch hooks.ts installs, into the real provider and
 * card. If the card renders here, the React wiring is sound and any browser
 * failure lives in the transport layer, not in our code.
 */

const frames: Array<{ event: string; data: unknown }> = [];

function fakeClient() {
  return {
    threads: {
      getState: async () => ({ values: {} }),
      getHistory: async () => [],
      create: async () => ({ thread_id: "thread-1" }),
    },
    runs: {
      stream: async function* () {
        for (const frame of frames) {
          yield frame as never;
        }
      },
      cancel: async () => undefined,
      joinStream: async function* () {
        yield { event: "end", data: null } as never;
      },
    },
  } as never;
}

function useStreamProbe(
  apply: (u: McpElicitationEventUpdate) => void,
) {
  const stream = useStream({
    client: fakeClient(),
    assistantId: "lead_agent",
    threadId: "thread-1",
    reconnectOnMount: false,
    onCustomEvent(event: unknown) {
      const update = mcpElicitationEventToUpdate(event);
      if (update) {
        apply(update);
      }
    },
  });
  // A run only starts when submit() is called (the InputBox does this in the
  // app); kick one off on mount so the fake stream is consumed.
  const started = useRef(false);
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    void stream.submit(
      { messages: [{ role: "user", content: "Deploy the service please." }] },
      { streamResumable: false },
    );
  }, [stream]);
}

function WiringProbe({ threadId }: { threadId: string }) {
  const apply = useApplyMcpElicitationEvent();
  useStreamProbe(apply);
  const { entries } = useMcpElicitationsContext();
  return (
    <div>
      {Object.values(entries)
        .filter((e) => e.request.thread_id === threadId)
        .map((e) => (
          <McpElicitationCard
            entry={e}
            key={e.request.request_id}
            onSettled={() => undefined}
            threadId={threadId}
          />
        ))}
    </div>
  );
}

describe("useStream → onCustomEvent → elicitation card wiring", () => {
  afterEach(cleanup);
  afterEach(() => {
    frames.length = 0;
    answerMock.mockReset();
    declineMock.mockReset();
  });

  it("renders the card from a real custom event dispatch", async () => {
    frames.push(
      { event: "metadata", data: { run_id: "run-1", thread_id: "thread-1" } },
      {
        event: "custom",
        data: {
          type: "mcp_elicitation",
          phase: "requested",
          request_id: "mcpel_w1",
          server_name: "eliciter",
          thread_id: "thread-1",
          run_id: "run-1",
          tool_name: "deploy",
          mode: "form",
          message: "Which region?",
          requested_schema: {
            type: "object",
            properties: { region: { type: "string", title: "Region" } },
            required: ["region"],
          },
          created_at: "",
          expires_at: "",
        },
      },
    );

    const { container } = render(
      <I18nContext.Provider
        value={{ locale: "en-US", setLocale: () => undefined, t: enUS }}
      >
        <McpElicitationsProvider>
          <WiringProbe threadId="thread-1" />
        </McpElicitationsProvider>
      </I18nContext.Provider>,
    );

    await rs.waitFor(() => {
      expect(
        container.querySelector('[data-testid="mcp-elicitation-card"]'),
      ).not.toBeNull();
    });
    expect(screen.getByText("Which region?")).toBeTruthy();
    expect(screen.getByText("eliciter · deploy")).toBeTruthy();
  });
});
