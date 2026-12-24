import { expect, test, type Page } from "@playwright/test";

import { installApiMocks, signInAsReader } from "./v350-helpers";

/** 一块板上写几个式子：自动分行、圈选改分法、漏字补上、逐个判定。 */
test.use({
  viewport: { width: 1366, height: 900 },
  hasTouch: false,
  contextOptions: { reducedMotion: "reduce" },
});

async function stroke(page: Page, from: [number, number], to: [number, number]): Promise<void> {
  const box = (await page.locator('[data-test="ink-canvas"]').boundingBox())!;
  await page.mouse.move(box.x + from[0], box.y + from[1]);
  await page.mouse.down();
  await page.mouse.move(box.x + to[0], box.y + to[1], { steps: 8 });
  await page.mouse.up();
}

test("两行式子分开识别、补漏字、分开判定；圈选可以重新分组", async ({ page }) => {
  await installApiMocks(page);
  const submitted: Record<string, unknown>[] = [];
  await page.route("**/api/v1/solve/attempts/*/steps", async (route) => {
    submitted.push(route.request().postDataJSON() as Record<string, unknown>);
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        code: 0,
        msg: "ok",
        data: { ordinal: 1, verdict: "incorrect", feedback_md: "看看第二个式子。", part_verdicts: ["correct", "incorrect"] },
      }),
    });
  });
  await signInAsReader(page);
  await page.goto("/app/solve");
  await page.locator('[data-test="solve-generate"]').click();
  await page.locator('[data-test="solve-pick-demo"]').click();
  await page.locator('[data-test="solve-ink-toggle"]').click();
  await page.locator('[data-test="ink-canvas"]').scrollIntoViewIfNeeded();

  await stroke(page, [60, 30], [90, 70]);
  await stroke(page, [110, 32], [140, 68]);
  await stroke(page, [60, 150], [90, 190]);
  const run = page.locator('[data-test="ink-run"]');
  await expect(run).toContainText("2 个式子 · 90 Credits");
  await page.locator(".ink").screenshot({ path: "../screenshots/v360-ink-groups.png" });

  // 圈住第一行右边那一笔，它就单独成一个式子；再按行自动分回去。
  await page.locator('[data-test="ink-group"]').click();
  await stroke(page, [105, 25], [145, 75]);
  await page.locator('[data-test="ink-group"]').click();
  await expect(run).toContainText("3 个式子");
  await page.locator('[data-test="ink-group-auto"]').click();
  await expect(run).toContainText("2 个式子");

  await run.click();
  const reads = page.locator('[data-test="ink-read"]');
  await expect(reads).toHaveCount(2);
  // 识别漏了 x 和 + 之间的内容：点空位补上。
  await reads.first().locator('[data-test="tap-gaps"]').click();
  await reads.first().locator('[data-g="1"]').click();
  await reads.first().locator('[data-test="tap-input"]').fill("^2");
  await page.locator(".ink").screenshot({ path: "../screenshots/v360-ink-gap.png" });
  await page.locator('[data-test="ink-use"]').click();
  await expect(page.locator('[data-test="solve-latex-input"]').first()).toHaveValue("x^2+7\nx+7");

  await page.locator('[data-test="solve-submit-1"]').click();
  const lines = page.locator('[data-test="solve-lines"] li');
  await expect(lines.nth(0)).toContainText("正确");
  await expect(lines.nth(1)).toContainText("有错");
  expect(submitted[0]).toMatchObject({ ordinal: 1, parts: ["x^2+7", "x+7"] });
  await page.locator('[data-test="solve-composer-1"]').screenshot({ path: "../screenshots/v360-lines.png" });
});
