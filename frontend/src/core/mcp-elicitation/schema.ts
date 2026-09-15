/**
 * Convert the MCP form-mode `requestedSchema` (flat, primitive-only JSON
 * Schema) into the field model the shared form widgets already render
 * (`HumanInputField`), and convert typed form values back into the JSON
 * object the elicitation answer endpoint expects.
 *
 * Only the subset the gateway already validates server-side is mapped;
 * anything outside it degrades to a plain text field rather than an
 * unrenderable card, mirroring how `parseHumanInputRequest` degrades
 * malformed model-authored forms.
 */

import type { HumanInputField, HumanInputFormValue } from "@/core/messages/human-input";

import type { McpElicitationSchema } from "./types";

const JSON_TYPE_TO_FIELD_TYPE: Record<string, HumanInputField["type"]> = {
  string: "text",
  integer: "number",
  number: "number",
  boolean: "checkbox",
};

function isScalar(value: unknown): value is string | number | boolean {
  return (
    typeof value === "string" ||
    typeof value === "number" ||
    typeof value === "boolean"
  );
}

export function elicitationSchemaToFields(
  schema: McpElicitationSchema | Record<string, unknown> | null | undefined,
): HumanInputField[] {
  if (!schema || typeof schema !== "object") {
    return [];
  }
  const properties = (schema as McpElicitationSchema).properties;
  if (!properties || typeof properties !== "object") {
    return [];
  }
  const requiredList = Array.isArray((schema as McpElicitationSchema).required)
    ? ((schema as McpElicitationSchema).required!)
    : [];
  const required = new Set(
    requiredList.filter((name): name is string => typeof name === "string"),
  );

  const fields: HumanInputField[] = [];
  for (const [name, spec] of Object.entries(properties)) {
    if (!spec || typeof spec !== "object") {
      continue;
    }
    const declared = spec.type;
    const enumValues = Array.isArray(spec.enum)
      ? spec.enum.filter(isScalar)
      : undefined;

    let type: HumanInputField["type"];
    let options: HumanInputField["options"] | undefined;
    if (declared === "array" && spec.items?.type === "string") {
      type = "multi_select";
      options = (enumValues ?? []).map((value, index) => ({
        id: `${name}-option-${index + 1}`,
        label: String(value),
        value: String(value),
      }));
    } else if (enumValues && enumValues.length > 0) {
      type = "select";
      options = enumValues.map((value, index) => ({
        id: `${name}-option-${index + 1}`,
        label: String(value),
        value: String(value),
      }));
    } else {
      type = JSON_TYPE_TO_FIELD_TYPE[declared ?? ""] ?? "text";
    }

    fields.push({
      name,
      label:
        typeof spec.title === "string" && spec.title.trim()
          ? spec.title
          : typeof spec.description === "string" && spec.description.trim()
            ? spec.description
            : name,
      type,
      required: required.has(name),
      ...(options && options.length > 0 ? { options } : {}),
    });
  }
  return fields;
}

/**
 * Convert widget form values into the JSON content for the answer endpoint.
 *
 * `number` inputs arrive as strings from the DOM; coerce per field type and
 * collect errors instead of sending garbage the gateway would 422 anyway.
 */
export function formValuesToContent(
  fields: HumanInputField[],
  values: Record<string, HumanInputFormValue>,
): { content: Record<string, string | number | boolean | string[]>; errors: string[] } {
  const content: Record<string, string | number | boolean | string[]> = {};
  const errors: string[] = [];
  for (const field of fields) {
    const value = values[field.name];
    if (value === undefined) {
      continue;
    }
    if (field.type === "number") {
      const numeric = typeof value === "number" ? value : Number(value);
      if (typeof value === "string" && value.trim() === "") {
        continue; // untouched optional field
      }
      if (!Number.isFinite(numeric)) {
        errors.push(field.name);
        continue;
      }
      content[field.name] = numeric;
    } else if (field.type === "checkbox") {
      content[field.name] = Boolean(value);
    } else if (field.type === "multi_select") {
      content[field.name] = Array.isArray(value) ? value : [];
    } else {
      content[field.name] = String(value);
    }
  }
  return { content, errors };
}
