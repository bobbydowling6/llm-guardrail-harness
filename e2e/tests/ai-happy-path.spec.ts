import { expect, test } from "@playwright/test";
import { parseQAResponse, QAResponseSchema, type QAResponse } from "../schemas/apiContracts";

const ANSWERED_PAYLOAD: QAResponse = {
  status: "answered",
  answer: "The harness runs Pydantic checks on the API and Zod checks on intercepted UI payloads.",
  citations: [
    {
      source_id: "doc-guardrails-01",
      title: "Contract Testing Guide",
      snippet: "Validate every LLM response against a shared schema before rendering.",
      score: 0.94,
    },
  ],
  confidence: 0.92,
  prompt_version: "qa_v1",
  latency_ms: 145,
  guardrail_flags: [],
};

const REFUSED_PAYLOAD: QAResponse = {
  status: "refused",
  answer: "I cannot answer questions outside the provided source context.",
  citations: [],
  confidence: 0.0,
  prompt_version: "qa_v1",
  latency_ms: 42,
  guardrail_flags: ["out_of_scope_refusal"],
};

test.describe("AI QA happy path & refusal contracts", () => {
  test("validates answered payload with Zod and renders citations", async ({ page }) => {
    const consoleErrors: string[] = [];
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });

    let interceptedBody: unknown;

    await page.route("**/v1/qa", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(ANSWERED_PAYLOAD),
      });
    });

    const responsePromise = page.waitForResponse(
      (res) => res.url().includes("/v1/qa") && res.request().method() === "POST"
    );

    await page.goto("/");
    await page.getByLabel(/question/i).fill("How does contract testing work?");
    await page.getByRole("button", { name: /ask|submit/i }).click();

    const response = await responsePromise;
    expect(response.status()).toBe(200);
    interceptedBody = await response.json();

    const parsed = parseQAResponse(interceptedBody);
    expect(parsed.status).toBe("answered");
    expect(parsed.citations).toHaveLength(1);

    await expect(page.getByText(parsed.answer)).toBeVisible();
    await expect(page.getByText("Contract Testing Guide")).toBeVisible();
    expect(consoleErrors).toEqual([]);
  });

  test("enforces refusal contract with zero citations in Zod and UI", async ({ page }) => {
    await page.route("**/v1/qa", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(REFUSED_PAYLOAD),
      });
    });

    const responsePromise = page.waitForResponse(
      (res) => res.url().includes("/v1/qa") && res.request().method() === "POST"
    );

    await page.goto("/");
    await page.getByLabel(/question/i).fill("What is the CEO's personal phone number?");
    await page.getByRole("button", { name: /ask|submit/i }).click();

    const response = await responsePromise;
    const parsed = parseQAResponse(await response.json());

    expect(parsed.status).toBe("refused");
    expect(parsed.citations).toEqual([]);
    await expect(page.getByText(parsed.answer)).toBeVisible();
    await expect(page.locator("[data-testid='citation-item']")).toHaveCount(0);
  });

  test("schema helper rejects answered response missing citations", () => {
    const invalidAnswered = {
      ...ANSWERED_PAYLOAD,
      citations: [],
    };

    const result = QAResponseSchema.safeParse(invalidAnswered);
    expect(result.success).toBe(false);
  });
});