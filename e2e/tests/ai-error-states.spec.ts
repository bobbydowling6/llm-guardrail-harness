import { expect, test } from "@playwright/test";
import { QAResponseSchema } from "../schemas/apiContracts";

test.describe("AI QA error, rate-limit, and schema-drift handling", () => {
  test("handles 429 rate limit without crashing the UI", async ({ page }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (err) => pageErrors.push(err));

    await page.route("**/v1/qa", async (route) => {
      await route.fulfill({
        status: 429,
        contentType: "application/json",
        body: JSON.stringify({ detail: "Rate limit exceeded. Retry shortly." }),
      });
    });

    await page.goto("/");
    await page.getByLabel(/question/i).fill("Summarize release notes");
    await page.getByRole("button", { name: /ask|submit/i }).click();

    await expect(page.getByRole("alert")).toContainText(/rate limit|try again|429/i);
    expect(pageErrors).toEqual([]);
  });

  test("catches malformed JSON payload via Zod safeParse", async ({ page }) => {
    const driftedPayload = {
      status: "answered",
      answer: "Unverified output",
      citations: [], // Violates answered invariant
      confidence: "high", // Violates numeric range
      prompt_version: "qa_v1",
      latency_ms: -5,
    };

    await page.route("**/v1/qa", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(driftedPayload),
      });
    });

    const responsePromise = page.waitForResponse(
      (res) => res.url().includes("/v1/qa") && res.request().method() === "POST"
    );

    await page.goto("/");
    await page.getByLabel(/question/i).fill("Trigger schema drift check");
    await page.getByRole("button", { name: /ask|submit/i }).click();

    const response = await responsePromise;
    const rawJson = await response.json();
    const validation = QAResponseSchema.safeParse(rawJson);

    expect(validation.success).toBe(false);
  });

  test("recovers on retry after transient 502 gateway error", async ({ page }) => {
    let attempts = 0;

    await page.route("**/v1/qa", async (route) => {
      attempts += 1;
      if (attempts === 1) {
        await route.fulfill({
          status: 502,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Upstream model timeout" }),
        });
        return;
      }

      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          status: "fallback",
          answer: "Showing cached fallback summary after upstream timeout.",
          citations: [],
          confidence: 0.25,
          prompt_version: "qa_v1",
          latency_ms: 810,
          guardrail_flags: ["upstream_timeout_fallback"],
        }),
      });
    });

    await page.goto("/");
    await page.getByLabel(/question/i).fill("Check retry path");
    await page.getByRole("button", { name: /ask|submit/i }).click();
    await expect(page.getByRole("alert")).toBeVisible();

    const retryButton = page.getByRole("button", { name: /retry/i });
    if (await retryButton.isVisible()) {
      await retryButton.click();
    } else {
      await page.getByRole("button", { name: /ask|submit/i }).click();
    }

    await expect(page.getByText(/cached fallback summary/i)).toBeVisible();
    expect(attempts).toBeGreaterThanOrEqual(2);
  });
});