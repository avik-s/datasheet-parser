import { expect, test } from "@playwright/test";
import { readFile } from "node:fs/promises";
import path from "node:path";

test("the real app accepts a source-verified image-only vision recovery", async ({ page }) => {
  const fixture = path.resolve(__dirname, "../../benchmarks/datasets/scan/mpx5700-page-2-image-only.pdf");
  await page.goto("/");
  await page.locator('input[type="file"]').setInputFiles(fixture);
  await page.locator("form select").first().selectOption("sensor");
  await page.getByLabel("Extraction mode").selectOption("minimum_cost");
  await page.locator("form").getByLabel(/Part number/).fill("MPX5700");
  await page.getByRole("button", { name: "Process batch" }).click();

  const fileName = "mpx5700-page-2-image-only.pdf";
  await expect(page.getByRole("heading", { name: fileName, exact: true })).toBeVisible();
  let job = page.locator(".jobs button").filter({ hasText: fileName }).first();
  await expect(job.getByText("completed", { exact: true })).toBeVisible({ timeout: 150_000 });
  await expect(page.locator(".fields").getByLabel("Operating temperature minimum")).toHaveValue("");

  const balancedFileName = "mpx5700-page-2-image-only-balanced.pdf";
  await page.locator('input[type="file"]').setInputFiles({
    name: balancedFileName,
    mimeType: "application/pdf",
    buffer: await readFile(fixture),
  });
  await page.getByLabel("Extraction mode").selectOption("balanced");
  await page.getByRole("button", { name: "Process batch" }).click();
  await expect(page.getByRole("heading", { name: balancedFileName, exact: true })).toBeVisible();
  job = page.locator(".jobs button").filter({ hasText: balancedFileName }).first();
  await expect(job.getByText("completed", { exact: true })).toBeVisible({ timeout: 150_000 });
  await expect(page.locator(".route-summary")).toContainText("Vision requests: 1");
  await expect(page.locator(".route-summary")).toContainText("openrouter/free");
  await expect(page.locator(".route-summary")).not.toContainText("Reused:");

  const temperature = page.locator(".fields").getByLabel("Operating temperature minimum");
  await expect(temperature).toHaveValue("-40");
  await expect(page.locator(".fields").getByRole("button").filter({
    hasText: /Page 1.*Operating Temperature Ta.*40.*125/,
  }).first()).toBeVisible();
});
