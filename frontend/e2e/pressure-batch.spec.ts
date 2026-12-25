import { expect, test } from "@playwright/test";
import { readFile } from "node:fs/promises";
import path from "node:path";

const repositoryRoot = path.resolve(__dirname, "../..");
const source = (name: string) => path.join(repositoryRoot, "benchmarks", "datasets", "source", name);

test("processes and exports a six-document real motor batch without losing jobs", async ({ page }) => {
  const inputs = [
    "maxon-dcx6m.pdf",
    "maxon-dcx12l.pdf",
    "maxon-dcx16s.pdf",
    "maxon-dcx22l.pdf",
    "faulhaber-2232-bx4.pdf",
    "faulhaber-2250-bx4.pdf",
  ];
  const prefix = `pressure-${Date.now()}`;
  const filenames = inputs.map((name, index) => `${prefix}-${index + 1}-${name}`);

  await page.goto("/");
  await page.locator('input[type="file"]').setInputFiles(await Promise.all(inputs.map(async (name, index) => ({
    name: filenames[index],
    mimeType: "application/pdf",
    buffer: await readFile(source(name)),
  }))));
  await page.locator("form select").first().selectOption("motor");
  await page.getByLabel("Extraction mode").selectOption("minimum_cost");

  const started = Date.now();
  await page.getByRole("button", { name: "Process batch" }).click();
  for (const filename of filenames) {
    const job = page.locator(".jobs button").filter({ hasText: filename });
    await expect(job).toBeVisible({ timeout: 30_000 });
    await expect(job).toContainText("completed", { timeout: 180_000 });
  }

  const elapsedSeconds = (Date.now() - started) / 1000;
  const exportLink = page.getByRole("link", { name: "Export completed documents as CSV" });
  await expect(exportLink).toBeVisible();
  const href = await exportLink.getAttribute("href");
  expect(href).toBeTruthy();
  const response = await page.request.get(new URL(href!, page.url()).toString());
  expect(response.ok()).toBeTruthy();
  const csv = await response.text();
  for (const filename of filenames) expect(csv).toContain(filename);
  expect(csv.split("\n").filter(line => filenames.some(filename => line.includes(filename))).length)
    .toBeGreaterThanOrEqual(filenames.length);
  console.log(`PRESSURE_BATCH documents=${filenames.length} seconds=${elapsedSeconds.toFixed(2)} export_rows=${filenames.length}`);
});
