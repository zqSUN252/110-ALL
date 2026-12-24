import { test, expect } from "@playwright/test";

test("tracking validates the phone suffix and clears outdated results", async ({ page }) => {
  const requests: Record<string, string>[] = [];
  await page.route("**/api/tracking/query", async route => {
    requests.push(route.request().postDataJSON());
    await route.fulfill({ json: { receipt: "SYNTHETIC-RESULT" } });
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await page.locator('a[href="#tracking"]').click();
  const reference = page.getByLabel("收据号 / 快递单号", { exact: true });
  const digits = page.getByLabel("客户电话后四位", { exact: true });
  const submit = page.getByRole("button", { name: "查询", exact: true });
  await reference.fill("   ");
  await digits.fill("0001");
  await expect(submit).toBeDisabled();
  await reference.fill(" TRACK-EXAMPLE ");
  await digits.fill("00a1");
  await expect(submit).toBeDisabled();
  await digits.fill("００１２");
  await expect(digits).toHaveValue("0012");
  expect(requests).toHaveLength(0);
  await digits.press("Enter");
  const result = page.getByText("SYNTHETIC-RESULT", { exact: true });
  await expect(result).toBeVisible();
  expect(requests[0]).toMatchObject({ reference: "TRACK-EXAMPLE", last4: "0012" });
  await reference.fill("CHANGED");
  await expect(result).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});
