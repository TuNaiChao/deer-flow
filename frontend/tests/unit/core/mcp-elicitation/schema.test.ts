import { describe, expect, it } from "@rstest/core";

import {
  elicitationSchemaToFields,
  formValuesToContent,
} from "@/core/mcp-elicitation/schema";

describe("elicitationSchemaToFields", () => {
  it("maps the flat primitive subset onto form field types", () => {
    const fields = elicitationSchemaToFields({
      type: "object",
      properties: {
        region: { type: "string", enum: ["us", "eu"], title: "Region" },
        replicas: { type: "integer" },
        ratio: { type: "number" },
        confirmed: { type: "boolean" },
        tags: { type: "array", items: { type: "string" } },
        note: { type: "string" },
      },
      required: ["region", "replicas"],
    });

    expect(fields).toEqual([
      { name: "region", label: "Region", type: "select", required: true, options: [
        { id: "region-option-1", label: "us", value: "us" },
        { id: "region-option-2", label: "eu", value: "eu" },
      ] },
      { name: "replicas", label: "replicas", type: "number", required: true },
      { name: "ratio", label: "ratio", type: "number", required: false },
      { name: "confirmed", label: "confirmed", type: "checkbox", required: false },
      { name: "tags", label: "tags", type: "multi_select", required: false },
      { name: "note", label: "note", type: "text", required: false },
    ]);
  });

  it("falls back to description labels then names, and text for unknown types", () => {
    const fields = elicitationSchemaToFields({
      properties: {
        nested: { type: "object", description: "anything nested" },
      },
    });
    expect(fields[0]?.type).toBe("text");
    expect(fields[0]?.label).toBe("anything nested");
  });

  it("returns empty for schemas without properties", () => {
    expect(elicitationSchemaToFields(null)).toEqual([]);
    expect(elicitationSchemaToFields({})).toEqual([]);
    expect(elicitationSchemaToFields({ type: "object" })).toEqual([]);
  });

  it("treats an enum array without a declared type as a select", () => {
    const fields = elicitationSchemaToFields({
      properties: { plan: { enum: ["basic", "pro"] } },
    });
    expect(fields[0]?.type).toBe("select");
    expect(fields[0]?.options?.map((option) => option.value)).toEqual(["basic", "pro"]);
  });
});

describe("formValuesToContent", () => {
  const fields = elicitationSchemaToFields({
    properties: {
      replicas: { type: "integer" },
      confirmed: { type: "boolean" },
      tags: { type: "array", items: { type: "string" } },
      note: { type: "string" },
    },
  });

  it("coerces DOM strings to numbers and keeps booleans and arrays typed", () => {
    const { content, errors } = formValuesToContent(fields, {
      replicas: "3",
      confirmed: true,
      tags: ["a", "b"],
      note: "hello",
    });
    expect(errors).toEqual([]);
    expect(content).toEqual({
      replicas: 3,
      confirmed: true,
      tags: ["a", "b"],
      note: "hello",
    });
  });

  it("flags non-numeric number inputs instead of sending NaN", () => {
    const { content, errors } = formValuesToContent(fields, {
      replicas: "abc",
    });
    expect(errors).toEqual(["replicas"]);
    expect(content).toEqual({});
  });

  it("skips untouched optional number fields", () => {
    const { content, errors } = formValuesToContent(fields, {
      note: "hi",
    });
    expect(errors).toEqual([]);
    expect(content).toEqual({ note: "hi" });
  });
});
