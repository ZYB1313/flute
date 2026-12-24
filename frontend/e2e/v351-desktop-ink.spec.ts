import { expect, test } from "@playwright/test";

import { installApiMocks, signInAsReader } from "./v350-helpers";

/** 大题陪写在没有触屏的电脑上也提供手写板，用鼠标书写。 */
test.use({
  viewport: { width: 1366, height: 860 },
  hasTouch: false,
  contextOptions: { reducedMotion: "reduce" },
});

test("电脑端：题前说明收费，鼠标手写后识别并填入", async ({ page }) => {
  const sent = await installApiMocks(page);
  await signInAsReader(page);
  await page.goto("/app/solve");
  expect(await page.evaluate(() => matchMedia("(any-pointer: coarse)").matches)).toBe(false);
  await page.locator('[data-test="solve-generate"]').click();
  await page.locator('[data-test="solve-pick-demo"]').click();
  await expect(page.locator('[data-test="ink-note"]')).toContainText("45 Credits");

  await page.locator('[data-test="solve-ink-toggle"]').click();
  const canvas = page.locator('[data-test="ink-canvas"]');
  await canvas.scrollIntoViewIfNeeded();
  const box = (await canvas.boundingBox())!;
  await page.mouse.move(box.x + 60, box.y + 60);
  await page.mouse.down();
  await page.mouse.move(box.x + 120, box.y + 130, { steps: 8 });
  await page.mouse.up();
  await page.locator('[data-test="ink-run"]').click();
  await expect(page.locator('[data-test="ink-result"] [data-test="tap-stage"]')).toBeVisible();
  expect(sent.inks).toHaveLength(1);
  await page.locator('[data-test="ink-use"]').click();
  await expect(page.locator('[data-test="solve-latex-input"]').first()).toHaveValue("x+7");
});
