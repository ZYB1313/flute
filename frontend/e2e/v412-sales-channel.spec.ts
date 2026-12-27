import { expect, test } from "@playwright/test";

import { installApiMocks } from "./mocks";

/** v4.1.2：后台切到收款码后，赞助页与须知弹窗不再出现爱发电字句。 */
for (const manual of [false, true]) {
  test(`赞助页：${manual ? "收款码" : "爱发电"}渠道`, async ({ page }, info) => {
    await installApiMocks(page);
    if (manual) {
      await page.route("**/api/v1/site/config", async (route) => {
        await route.fulfill({
          json: {
            code: 0,
            message: "ok",
            data: { site_name: "测试知识库", afdian_enabled: false, manual_pay_enabled: true },
          },
        });
      });
    }
    await page.goto("/purchase");
    if (manual) {
      await expect(page.getByPlaceholder("邮箱验证码")).toBeVisible();
      await expect(page.getByText(/扫码付款的不需要激活码/)).toBeVisible();
      await expect(page.locator("body")).not.toContainText("爱发电");
      await page.goto("/privacy");
      await expect(page.getByRole("heading", { name: "隐私政策" })).toBeVisible();
      await expect(page.locator("body")).not.toContainText("爱发电");
      await page.goto("/purchase");
      await expect(page.getByPlaceholder("邮箱验证码")).toBeVisible();
    } else {
      await expect(page.locator("[data-test='purchase-afdian']")).toBeVisible();
      await expect(page.locator("body")).toContainText("爱发电");
    }
    await page.screenshot({ path: info.outputPath("purchase.png") });
  });
}
