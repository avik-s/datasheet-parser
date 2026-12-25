import { expect, test } from "@playwright/test";
import { readFile } from "node:fs/promises";
import path from "node:path";

test("a fresh live OpenRouter call verifies at least one scan value beyond local extraction", async ({ page }) => {
  test.skip(process.env.SCHEMATICAI_E2E_REQUIRE_LIVE_VISION !== "1", "Run with the bounded live-provider script.");

  const fixture = path.resolve(__dirname, "../../benchmarks/datasets/scan/mpx5700-page-2-image-only.pdf");
  const fileName = "mpx5700-page-2-image-only-local.pdf";
  await page.goto("/");
  await page.locator('input[type="file"]').setInputFiles({
    name: fileName,
    mimeType: "application/pdf",
    buffer: await readFile(fixture),
  });
  await page.locator("form select").first().selectOption("sensor");
  await page.getByLabel("Extraction mode").selectOption("minimum_cost");
  await page.getByLabel(/Part number/).fill("MPX5700");
  await page.getByRole("button", { name: "Process batch" }).click();
  let job = page.locator(".jobs button").filter({ hasText: fileName }).first();
  await expect(job.getByText("completed", { exact: true })).toBeVisible({ timeout: 150_000 });
  const local = {
    pressureMax: await page.locator(".fields").getByLabel("Pressure range maximum").inputValue(),
    temperatureMin: await page.locator(".fields").getByLabel("Operating temperature minimum").inputValue(),
  };

  const balancedFileName = "mpx5700-page-2-image-only-live-balanced.pdf";
  await page.locator('input[type="file"]').setInputFiles({
    name: balancedFileName,
    mimeType: "application/pdf",
    buffer: await readFile(fixture),
  });
  await page.getByLabel("Extraction mode").selectOption("balanced");
  await page.getByRole("button", { name: "Process batch" }).click();
  job = page.locator(".jobs button").filter({ hasText: balancedFileName }).first();
  await expect(job.getByText("completed", { exact: true })).toBeVisible({ timeout: 150_000 });
  await expect(page.locator(".route-summary")).toContainText(/Vision requests: [1-9]/, { timeout: 60_000 });
  await expect(page.locator(".route-summary")).not.toContainText("Reused:");
  const routeSummary = await page.locator(".route-summary").textContent();
  const expectedModel = process.env.SCHEMATICAI_VISION_MODEL || "google/gemma-4-26b-a4b-it:free";
  if (!routeSummary?.includes(expectedModel)) {
    const warnings = await page.locator(".warning").allTextContents();
    throw new Error(`The live request did not return a model. Warnings: ${warnings.join(" | ")}`);
  }

  const pressure = await page.locator(".fields").getByLabel("Pressure range maximum").inputValue();
  const temperature = await page.locator(".fields").getByLabel("Operating temperature minimum").inputValue();
  const pressureRecovered = pressure === "700000" && local.pressureMax !== "700000";
  const temperatureRecovered = temperature === "-40" && local.temperatureMin !== "-40";
  expect(pressureRecovered || temperatureRecovered,
    `The live provider must add a verified value beyond local mode. Local: ${JSON.stringify(local)}; got pressure=${pressure}, temperature=${temperature}.`)
    .toBeTruthy();
  if (pressure === "700000") {
    await expect(page.locator(".fields").getByRole("button").filter({
      hasText: /Page 1.*0 to 700 kPa/,
    }).first()).toBeVisible();
  }
  if (temperature === "-40") {
    await expect(page.locator(".fields").getByRole("button").filter({
      hasText: /Page 1.*40.*125/,
    }).first()).toBeVisible();
  }
});
