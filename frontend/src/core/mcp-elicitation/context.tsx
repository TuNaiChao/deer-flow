/**
 * Shared state for pending MCP elicitations, mirroring the SubtasksProvider
 * pattern: the stream hook writes event updates in, the chat panel reads
 * entries out. API calls (answer/decline/restore) live in the panel, which
 * knows the active threadId.
 */

import {
  createContext,
  useCallback,
  useContext,
  useRef,
  useState,
  type ReactNode,
} from "react";

import type { McpElicitationEventUpdate } from "./events";
import type { McpElicitationEntry } from "./types";

export interface McpElicitationsContextValue {
  entries: Record<string, McpElicitationEntry>;
  // Always mirrors the latest `entries` (updated during render) so async
  // stream callbacks merge into current state, not a stale closure snapshot.
  entriesRef: React.RefObject<Record<string, McpElicitationEntry>>;
  applyEventUpdate: (update: McpElicitationEventUpdate) => void;
  setEntryPhase: (
    requestId: string,
    phase: McpElicitationEntry["phase"],
  ) => void;
  removeEntry: (requestId: string) => void;
  mergeEntries: (
    fetched: Record<string, McpElicitationEntry>,
    threadId: string,
  ) => void;
}

export const McpElicitationsContext =
  createContext<McpElicitationsContextValue>({
    entries: {},
    entriesRef: { current: {} },
    // Match the SubtaskContext default: real consumers render inside the
    // provider, so these no-op defaults only matter for stray renders.
    applyEventUpdate: () => undefined,
    setEntryPhase: () => undefined,
    removeEntry: () => undefined,
    mergeEntries: () => undefined,
  });

export function McpElicitationsProvider({ children }: { children: ReactNode }) {
  const [entries, setEntries] = useState<Record<string, McpElicitationEntry>>({});
  const entriesRef = useRef(entries);
  entriesRef.current = entries;

  const applyEventUpdate = useCallback(
    (update: McpElicitationEventUpdate) => {
      const current = entriesRef.current;
      if (update.kind === "requested") {
        // Upsert: a replayed "requested" for a request we're already
        // submitting to must not clobber the submitting phase.
        const existing = current[update.entry.request.request_id];
        if (existing && existing.phase !== "pending") {
          return;
        }
        setEntries({
          ...current,
          [update.entry.request.request_id]: update.entry,
        });
        return;
      }
      if (Object.prototype.hasOwnProperty.call(current, update.requestId)) {
        const next = { ...current };
        delete next[update.requestId];
        setEntries(next);
      }
    },
    [],
  );

  const setEntryPhase = useCallback(
    (requestId: string, phase: McpElicitationEntry["phase"]) => {
      const current = entriesRef.current;
      const entry = current[requestId];
      if (!entry) {
        return;
      }
      setEntries({ ...current, [requestId]: { ...entry, phase } });
    },
    [],
  );

  const removeEntry = useCallback((requestId: string) => {
    const current = entriesRef.current;
    if (!Object.prototype.hasOwnProperty.call(current, requestId)) {
      return;
    }
    const next = { ...current };
    delete next[requestId];
    setEntries(next);
  }, []);

  const mergeEntries = useCallback(
    (fetched: Record<string, McpElicitationEntry>, threadId: string) => {
      setEntries((current) => {
        const next: Record<string, McpElicitationEntry> = {};
        // The fetched snapshot is authoritative for pending requests, but it
        // lags answers submitted from this client: keep local entries that
        // are mid submit/decline so the card does not flash back to a fresh
        // pending state. Entries for other threads are dropped — the panel
        // only ever merges for the thread it is showing.
        for (const [id, entry] of Object.entries(current)) {
          if (entry.request.thread_id !== threadId) {
            continue;
          }
          if (entry.phase !== "pending" && !fetched[id]) {
            next[id] = entry;
          }
        }
        for (const [id, entry] of Object.entries(fetched)) {
          const existing = current[id];
          next[id] =
            existing && existing.phase !== "pending" ? existing : entry;
        }
        return next;
      });
    },
    [],
  );

  return (
    <McpElicitationsContext.Provider
      value={{
        entries,
        entriesRef,
        applyEventUpdate,
        setEntryPhase,
        removeEntry,
        mergeEntries,
      }}
    >
      {children}
    </McpElicitationsContext.Provider>
  );
}

export function useMcpElicitationsContext() {
  return useContext(McpElicitationsContext);
}

/** Write handle for the stream hook (mirrors useUpdateSubtask). */
export function useApplyMcpElicitationEvent() {
  return useContext(McpElicitationsContext).applyEventUpdate;
}
