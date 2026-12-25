import { expect, test, type Page } from "@playwright/test";
import path from "node:path";

const repositoryRoot = path.resolve(__dirname, "../..");
const realData = (name: string) => path.join(
  repositoryRoot,
  "benchmarks",
  "datasets",
  name === "mpx5700-page-2-image-only.pdf" ? "scan" : "source",
  name,
);

async function uploadAndWait(
  page: Page,
  filename: string,
  templateName: "motor" | "actuator" | "sensor",
  part: string,
  mode = "minimum_cost",
  sourcePath = realData(filename),
) {
  await page.goto("/");
  await page.locator('input[type="file"]').setInputFiles(sourcePath);
  await page.locator("form select").first().selectOption(templateName);
  await page.getByLabel("Extraction mode").selectOption(mode);
  if (part) await page.locator("form").getByLabel(/Part number/).fill(part);
  await page.getByRole("button", { name: "Process batch" }).click();

  await expect(page.getByRole("heading", { name: filename, exact: true })).toBeVisible();
  const job = page.locator(".jobs button").filter({ hasText: filename });
  await expect(job.getByText("completed", { exact: true })).toBeVisible({ timeout: 150_000 });
  await expect(page.locator('img[alt="Document page 1"]')).toBeVisible();
  await expect.poll(() => page.locator('img[alt="Document page 1"]')
    .evaluate((image: HTMLImageElement) => image.naturalWidth)).toBeGreaterThan(0);
}

test("reviews motor, actuator, and sensor manufacturer PDFs in the browser", async ({ page }) => {
  await uploadAndWait(
    page,
    "motor.pdf",
    "motor",
    "",
    "minimum_cost",
    path.join(repositoryRoot, "examples", "demo", "motor.pdf"),
  );
  await expect(page.locator(".fields").getByLabel("Rated voltage")).toHaveValue("24");
  await expect(page.locator(".fields").getByLabel("Rated current")).toHaveValue("2");
  await page.setViewportSize({ width: 1440, height: 1200 });
  await page.screenshot({
    path: path.join(repositoryRoot, "docs", "images", "datasheet-parser-review.png"),
  });

  await uploadAndWait(page, "maxon-dcx6m.pdf", "motor", "");
  await expect(page.getByText(/Choose an exact model/)).toBeVisible();
  await expect(page.locator(".fields").getByLabel("Rated current")).toHaveValue("");
  const windingSelector = page.getByLabel("Detected part or winding");
  await windingSelector.selectOption("DCX 6 M winding 1.5 V");
  await page.getByRole("button", { name: "Reprocess for this part" }).click();
  let maxonJob = page.locator(".jobs button").filter({ hasText: "maxon-dcx6m.pdf" });
  await expect(maxonJob.getByText("completed", { exact: true })).toBeVisible({ timeout: 150_000 });
  await expect.poll(async () => Number(await page.locator(".fields").getByLabel("Rated current").inputValue()))
    .toBeCloseTo(0.425, 6);
  await expect.poll(async () => Number(await page.locator(".fields").getByLabel("Rated torque").inputValue()))
    .toBeCloseTo(0.000309, 9);
  await expect.poll(async () => Number(await page.locator(".fields").getByLabel("Rated speed").inputValue()))
    .toBe(4950);
  await expect(page.locator(".fields").getByRole("button").filter({
    hasText: "DCX 6 M winding 1.5 V",
  }).first()).toBeVisible();

  await windingSelector.selectOption("DCX 6 M winding 6 V");
  await page.getByRole("button", { name: "Reprocess for this part" }).click();
  maxonJob = page.locator(".jobs button").filter({ hasText: "maxon-dcx6m.pdf" });
  await expect(maxonJob.getByText("completed", { exact: true })).toBeVisible({ timeout: 150_000 });
  await expect.poll(async () => Number(await page.locator(".fields").getByLabel("Rated current").inputValue()))
    .toBeCloseTo(0.111, 6);
  await expect.poll(async () => Number(await page.locator(".fields").getByLabel("Rated torque").inputValue()))
    .toBeCloseTo(0.000325, 9);
  await expect.poll(async () => Number(await page.locator(".fields").getByLabel("Rated speed").inputValue()))
    .toBe(5690);

  await uploadAndWait(page, "faulhaber-2250-bx4.pdf", "motor", "2250S024BX4");
  await expect(page.locator(".route-summary")).toContainText("Vision requests: 0");
  await expect(page.locator(".fields").getByLabel("Rated voltage")).toHaveValue("24");
  await expect(page.locator(".fields").getByLabel("Rated current")).toHaveValue("0.85");
  await expect(page.locator(".fields").getByRole("button").filter({
    hasText: "2250S024BX4",
  }).first()).toBeVisible();

  await uploadAndWait(page, "faulhaber-2342-cr.pdf", "motor", "024 CR");
  await expect(page.locator(".route-summary")).toContainText("Vision requests: 0");
  await expect(page.getByText(/could not be tied to the variant table columns/)).toBeVisible();
  await expect(page.getByText(/Page 1 of 2/)).toBeVisible();

  // The short suffix is visible, but automation requires the full bound model.
  await expect(page.locator(".fields").getByLabel("Rated voltage")).toHaveValue("");
  await page.locator(".fields").getByLabel("Rated voltage").fill("24");
  const saveButton = page.getByRole("button", { name: "Save corrections" });
  await expect(saveButton).toBeEnabled();
  await saveButton.click();
  await expect(page.getByLabel("Revision")).toHaveValue("2");

  const jsonHref = await page.getByRole("link", { name: "Latest JSON" }).getAttribute("href");
  expect(jsonHref).toBeTruthy();
  const jsonResponse = await page.request.get(new URL(jsonHref!, page.url()).toString());
  expect(jsonResponse.ok()).toBeTruthy();
  const exported = await jsonResponse.json();
  expect(exported.revision).toBe(2);
  expect(exported.fields.rated_voltage.value).toBe(24);
  expect(exported.fields.rated_voltage.reviewed).toBe(true);

  const csvHref = await page.getByRole("link", { name: "Latest CSV" }).getAttribute("href");
  expect(csvHref).toBeTruthy();
  const csvResponse = await page.request.get(new URL(csvHref!, page.url()).toString());
  expect(csvResponse.ok()).toBeTruthy();
  expect(await csvResponse.text()).toContain("rated_voltage");

  await uploadAndWait(page, "actuonix-l12.pdf", "actuator", "L12");
  await expect(page.getByText(/variant table columns/)).toBeVisible();
  await expect(page.locator(".fields").getByLabel("Operating temperature minimum")).toHaveValue("-10");

  await uploadAndWait(page, "bosch-bmp390.pdf", "sensor", "BMP390");
  await expect(page.locator(".route-summary")).toContainText("Vision requests: 0");
  await expect(page.getByText(/Page 1 of 59/)).toBeVisible();
  await expect(page.getByText(/Extraction covered the first 30 of 59 pages/)).toBeVisible();
  await expect(page.locator(".fields").getByLabel("Operating temperature minimum")).toHaveValue("-40");
  await expect(page.locator(".fields").getByLabel("Pressure range maximum")).toHaveValue("125000");

});
