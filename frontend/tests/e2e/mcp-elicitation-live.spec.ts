import { expect, test } from "@playwright/test";

/**
 * Full-stack elicitation round trip against the live local stack:
 * real Gateway (auth-disabled) + real stdio eliciting MCP server + scripted
 * OpenAI-compatible stub model. Requires the smoke environment from
 * my-docs/mcp-elicitation-smoke (configs injected, mock model on :18100,
 * gateway on :8001, frontend dev server on :3000).
 *
 * Run: PLAYWRIGHT_SKIP_WEB_SERVER=1 pnpm exec playwright test mcp-elicitation-live
 */

// Skipped unless the live smoke stack is explicitly provided (CI runs the
// mocked e2e suite without the gateway/mock-model/eliciter services).
const liveStack = process.env.MCP_ELICITATION_LIVE_E2E === "1";

test.skip(!liveStack, "requires the live smoke stack (my-docs/mcp-elicitation-smoke)");

test.setTimeout(90_000);

test("elicitation form card appears mid-run and the answer resumes the tool", async ({ page }) => {
  await page.goto("/workspace/chats/new");

  const composer = page.getByRole("textbox").first();
  await composer.waitFor({ state: "visible", timeout: 30_000 });
  await composer.fill("Deploy the service please.");
  await composer.press("Enter");

  // The card renders above the input box while the run is still live.
  const card = page.getByTestId("mcp-elicitation-card");
  await card.waitFor({ state: "visible", timeout: 60_000 });

  await expect(card).toContainText("Which region should the service deploy to?");
  await expect(card).toContainText("eliciter · deploy");

  // requestedSchema: region enum [us, eu], required → select field.
  const region = card.getByRole("combobox", { name: /region/i });
  await region.click();
  await page.getByRole("option", { name: "eu" }).click();

  await card.getByRole("button", { name: /submit/i }).click();

  // The parked tool resumes and the run finishes with the answered value.
  const assistantAnswer = page.getByText(/deployed:eu/i);
  await expect(assistantAnswer).toBeVisible({ timeout: 60_000 });

  // The card disappears once the elicitation settles.
  await expect(card).toHaveCount(0);

  await page.screenshot({ path: "tests/e2e/__screenshots__/mcp-elicitation-live.png", fullPage: true });
});
