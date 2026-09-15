"use client";

import { CircleAlertIcon, Loader2Icon, ServerCogIcon } from "lucide-react";
import { useId, useMemo, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useI18n } from "@/core/i18n/hooks";
import {
  answerElicitation,
  declineElicitation,
} from "@/core/mcp-elicitation/api";
import { elicitationSchemaToFields, formValuesToContent } from "@/core/mcp-elicitation/schema";
import type { McpElicitationEntry } from "@/core/mcp-elicitation/types";
import {
  buildInitialHumanInputFormValues,
  readHumanInputFormValue,
  type HumanInputFormValue,
} from "@/core/messages/human-input";

import { findMissingRequiredFields, FormFieldInput } from "./human-input-card";

/**
 * One pending mid-tool MCP elicitation. Unlike the ask_clarification card
 * (which ends the turn and waits for the next user message), the run is still
 * alive while this card is visible — answers POST out-of-band and the parked
 * tool resumes server-side.
 */
export function McpElicitationCard({
  entry,
  threadId,
  onSettled,
}: {
  entry: McpElicitationEntry;
  threadId: string;
  onSettled: (requestId: string) => void;
}) {
  const { t } = useI18n();
  const { request, phase } = entry;
  const fields = useMemo(
    () => elicitationSchemaToFields(request.requested_schema),
    [request.requested_schema],
  );
  const [formValues, setFormValues] = useState<Record<string, HumanInputFormValue>>(() =>
    buildInitialHumanInputFormValues(fields),
  );
  const [invalidFieldNames, setInvalidFieldNames] = useState<Set<string>>(() => new Set());
  const [error, setError] = useState("");
  const [busy, setBusy] = useState<"answer" | "decline" | null>(null);
  const titleId = useId();
  const formFieldIdBase = useId();
  const formErrorId = `${formFieldIdBase}-error`;
  const disabled = phase !== "pending" || busy !== null;

  const handleValueChange = (name: string, value: HumanInputFormValue) => {
    const remaining = new Set(invalidFieldNames);
    remaining.delete(name);
    setInvalidFieldNames(remaining);
    if (remaining.size === 0) {
      setError("");
    }
    setFormValues((previous) => ({ ...previous, [name]: value }));
  };

  const handleSubmit = (event: { preventDefault(): void }) => {
    event.preventDefault();
    if (disabled) {
      return;
    }
    const missing = findMissingRequiredFields(fields, formValues);
    if (missing.length > 0) {
      setInvalidFieldNames(new Set(missing.map((field) => field.name)));
      setError(t.mcpElicitation.requiredError);
      return;
    }
    const { content, errors: numericErrors } = formValuesToContent(fields, formValues);
    if (numericErrors.length > 0) {
      setInvalidFieldNames(new Set(numericErrors));
      setError(t.mcpElicitation.numberError);
      return;
    }
    setBusy("answer");
    setError("");
    answerElicitation(threadId, request.request_id, content)
      .then((result) => {
        if (result.kind === "accepted") {
          onSettled(request.request_id);
          return;
        }
        setBusy(null);
        setError(
          result.errors.length > 0
            ? result.errors.join("; ")
            : t.mcpElicitation.invalidAnswer,
        );
      })
      .catch(() => {
        setBusy(null);
        setError(t.mcpElicitation.invalidAnswer);
      });
  };

  const handleDecline = () => {
    if (disabled) {
      return;
    }
    setBusy("decline");
    declineElicitation(threadId, request.request_id)
      .then(() => onSettled(request.request_id))
      .catch(() => setBusy(null));
  };

  return (
    <section
      aria-labelledby={titleId}
      className="border-border bg-card/70 text-card-foreground rounded-lg border p-4 shadow-xs"
      data-testid="mcp-elicitation-card"
    >
      <div className="flex items-start gap-3">
        <div className="bg-primary/10 text-primary mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-md">
          <ServerCogIcon className="size-4" />
        </div>
        <div className="min-w-0 flex-1 space-y-3">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div className="min-w-0 space-y-1">
              <h2 id={titleId} className="text-sm leading-5 font-medium">
                {t.mcpElicitation.title}
              </h2>
              <p className="text-muted-foreground text-xs">
                {request.tool_name
                  ? `${request.server_name} · ${request.tool_name}`
                  : request.server_name}
              </p>
            </div>
            {busy ? (
              <Badge className="h-6 gap-1.5 rounded-md px-2" variant="secondary">
                <Loader2Icon className="size-3 animate-spin" />
                {busy === "answer"
                  ? t.mcpElicitation.submitting
                  : t.mcpElicitation.declining}
              </Badge>
            ) : null}
          </div>

          <p className="text-sm leading-6">{request.message}</p>

          {fields.length > 0 ? (
            <form className="space-y-3" onSubmit={handleSubmit}>
              {fields.map((field) => {
                const controlId = `${formFieldIdBase}-${field.name}`;
                const labelId = `${controlId}-label`;
                const errorId = `${controlId}-error`;
                const invalid = invalidFieldNames.has(field.name);
                return (
                  <div key={field.name} className="space-y-1.5">
                    <label
                      className="text-foreground text-sm leading-5 font-medium"
                      htmlFor={controlId}
                      id={labelId}
                    >
                      {field.label}
                      {field.required ? (
                        <span aria-hidden className="text-destructive">
                          {" *"}
                        </span>
                      ) : null}
                    </label>
                    <FormFieldInput
                      controlId={controlId}
                      disabled={disabled}
                      errorId={errorId}
                      field={field}
                      invalid={invalid}
                      labelId={labelId}
                      onChange={(value) => handleValueChange(field.name, value)}
                      selectPlaceholder={t.humanInput.selectPlaceholder}
                      value={readHumanInputFormValue(formValues, field.name)}
                    />
                  </div>
                );
              })}
              <div className="flex min-h-9 flex-wrap items-center justify-between gap-2">
                {error ? (
                  <p
                    className="text-destructive text-sm"
                    id={formErrorId}
                    role="alert"
                  >
                    <CircleAlertIcon
                      aria-hidden
                      className="mr-1 inline size-3.5 align-[-2px]"
                    />
                    {error}
                  </p>
                ) : (
                  <span />
                )}
                <div className="flex gap-2">
                  <Button
                    disabled={disabled}
                    onClick={handleDecline}
                    type="button"
                    variant="ghost"
                  >
                    {t.mcpElicitation.decline}
                  </Button>
                  <Button disabled={disabled} type="submit" variant="secondary">
                    {busy === "answer" ? (
                      <Loader2Icon className="size-4 animate-spin" />
                    ) : null}
                    {t.mcpElicitation.submit}
                  </Button>
                </div>
              </div>
            </form>
          ) : (
            <div className="flex min-h-9 items-center justify-end gap-2">
              <Button
                disabled={disabled}
                onClick={handleDecline}
                type="button"
                variant="ghost"
              >
                {t.mcpElicitation.decline}
              </Button>
              <Button
                disabled={disabled}
                onClick={handleSubmit}
                type="button"
                variant="secondary"
              >
                {busy === "answer" ? (
                  <Loader2Icon className="size-4 animate-spin" />
                ) : null}
                {t.mcpElicitation.submit}
              </Button>
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
