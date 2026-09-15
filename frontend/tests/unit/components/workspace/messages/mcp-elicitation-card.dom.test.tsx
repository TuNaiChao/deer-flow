import { afterEach, describe, expect, it, rs } from "@rstest/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { McpElicitationCard } from "@/components/workspace/messages/mcp-elicitation-card";
import { I18nContext } from "@/core/i18n/context";
import { enUS } from "@/core/i18n/locales/en-US";
import type { McpElicitationEntry } from "@/core/mcp-elicitation/types";

const answerMock = rs.fn();
const declineMock = rs.fn();
rs.mock("@/core/mcp-elicitation/api", () => ({
  answerElicitation: (...args: unknown[]) => answerMock(...(args as [string, string, Record<string, unknown>])),
  declineElicitation: (...args: unknown[]) => declineMock(...(args as [string, string])),
}));

const entry: McpElicitationEntry = {
  request: {
    request_id: "mcpel_1",
    server_name: "deploy",
    thread_id: "thread-1",
    run_id: "run-1",
    tool_name: "deploy",
    mode: "form",
    message: "Which region should the service deploy to?",
    requested_schema: {
      type: "object",
      properties: {
        region: { type: "string", title: "Region" },
        replicas: { type: "integer" },
      },
      required: ["region"],
    },
    created_at: "2026-09-14T00:00:00+00:00",
    expires_at: "2026-09-14T00:05:00+00:00",
  },
  phase: "pending",
};

function renderCard(onSettled: (requestId: string) => void = () => undefined) {
  return render(
    <I18nContext.Provider
      value={{ locale: "en-US", setLocale: () => undefined, t: enUS }}
    >
      <McpElicitationCard
        entry={entry}
        threadId="thread-1"
        onSettled={onSettled}
      />
    </I18nContext.Provider>,
  );
}

afterEach(cleanup);
afterEach(() => {
  answerMock.mockReset();
  declineMock.mockReset();
});

describe("McpElicitationCard (DOM)", () => {
  it("renders the server/tool attribution and schema-derived fields", () => {
    renderCard();
    expect(
      screen.getByText("Which region should the service deploy to?"),
    ).toBeTruthy();
    expect(screen.getByText("deploy · deploy")).toBeTruthy();
    expect(screen.getByLabelText(/Region/)).toBeTruthy();
    expect(screen.getByLabelText(/replicas/)).toBeTruthy();
  });

  it("blocks submit while a required field is empty", () => {
    const onSettled = rs.fn();
    renderCard(onSettled);

    fireEvent.click(screen.getByRole("button", { name: /Submit/ }));
    expect(screen.getByRole("alert").textContent).toContain("required fields");
    expect(answerMock).not.toHaveBeenCalled();
    expect(onSettled).not.toHaveBeenCalled();

    // Filling the required field clears the invalid state and the alert.
    fireEvent.change(screen.getByLabelText(/Region/), { target: { value: "eu" } });
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("submits converted content and settles the card on acceptance", async () => {
    answerMock.mockResolvedValue({ kind: "accepted" });
    const onSettled = rs.fn();
    renderCard(onSettled);

    fireEvent.change(screen.getByLabelText(/Region/), { target: { value: "eu" } });
    fireEvent.change(screen.getByLabelText(/replicas/), { target: { value: "3" } });
    fireEvent.click(screen.getByRole("button", { name: /Submit/ }));

    await rs.waitFor(() => expect(onSettled).toHaveBeenCalledWith("mcpel_1"));
    expect(answerMock).toHaveBeenCalledWith("thread-1", "mcpel_1", {
      region: "eu",
      replicas: 3,
    });
  });

  it("keeps the card interactive when the server rejects invalid content", async () => {
    answerMock.mockResolvedValue({
      kind: "invalid",
      errors: ["field 'region' must be one of the declared enum values"],
    });
    const onSettled = rs.fn();
    renderCard(onSettled);

    fireEvent.change(screen.getByLabelText(/Region/), { target: { value: "us" } });
    fireEvent.click(screen.getByRole("button", { name: /Submit/ }));

    await rs.waitFor(() =>
      expect(screen.getByRole("alert").textContent).toContain("enum"),
    );
    expect(onSettled).not.toHaveBeenCalled();
    const submitButton = screen.getByRole("button", { name: /Submit/ });
    expect(submitButton.hasAttribute("disabled")).toBe(false);
  });

  it("declines out-of-band when the user refuses", async () => {
    declineMock.mockResolvedValue(undefined);
    const onSettled = rs.fn();
    renderCard(onSettled);

    fireEvent.click(screen.getByRole("button", { name: "Decline" }));
    await rs.waitFor(() => expect(onSettled).toHaveBeenCalledWith("mcpel_1"));
    expect(declineMock).toHaveBeenCalledWith("thread-1", "mcpel_1");
    expect(answerMock).not.toHaveBeenCalled();
  });
});
