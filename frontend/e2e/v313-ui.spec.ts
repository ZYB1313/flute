import { expect, test, type Page, type Route } from "@playwright/test";

import { DOC_ID, installApiMocks } from "./mocks";

/** v3.1.3：顶栏双端全屏/退出全屏、问答气泡收起/展开不切模式。 */
test.describe.configure({ timeout: 120_000 });

async function signInReader(page: Page): Promise<void> {
  await installApiMocks(page);
  await page.goto("/login");
  await page.getByPlaceholder("you@example.com").fill("reader@example.com");
  await page.getByRole("button", { name: "获取验证码" }).click();
  await expect(page.getByPlaceholder("6 位数字")).toHaveValue("123456");
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await page.waitForURL("**/app", { timeout: 30_000 });
  await expect(page.locator(".app-header")).toBeVisible();
  const skip = page.locator('[data-test="nickname-skip"]');
  if (await skip.isVisible().catch(() => false)) await skip.click();
}

test("顶栏两端全屏按钮：桌面/平板横竖屏进入后都显示退出全屏，再点可退出", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await signInReader(page);
  const left = page.locator('[data-test="header-fullscreen-left"]');
  const right = page.locator('[data-test="header-fullscreen-right"]');

  for (const viewport of [
    { width: 1440, height: 900 },
    { width: 1024, height: 768 },
    { width: 768, height: 1024 },
  ]) {
    const label = `@${viewport.width}x${viewport.height}`;
    await page.setViewportSize(viewport);
    await expect(left, label).toBeVisible();
    await expect(right, label).toBeVisible();
    await expect(left, label).toHaveText("全屏");
    await expect(right, label).toHaveText("全屏");
    for (const button of [left, right]) {
      const box = await button.boundingBox();
      expect(box, label).not.toBeNull();
      expect(box!.x, label).toBeGreaterThanOrEqual(0);
      expect(box!.x + box!.width, label).toBeLessThanOrEqual(viewport.width + 1);
    }

    await left.click();
    await expect.poll(() => page.evaluate(() => Boolean(document.fullscreenElement))).toBe(true);
    await expect(left).toHaveText("退出全屏");
    await expect(right).toHaveText("退出全屏");
    await expect(left).toHaveAttribute("aria-pressed", "true");
    await expect(right).toHaveAttribute("aria-pressed", "true");

    await right.click();
    await expect.poll(() => page.evaluate(() => Boolean(document.fullscreenElement))).toBe(false);
    await expect(left).toHaveText("全屏");
    await expect(right).toHaveText("全屏");
    await expect(left).toHaveAttribute("aria-pressed", "false");
  }
});

async function chatBubbleGeometry(page: Page) {
  return page.evaluate(() => {
    const bubble = document.querySelector<HTMLElement>('[data-test="capsule-bubbles"]');
    const bar = document.querySelector<HTMLElement>('[data-test="capsule-bar"]')!;
    const toggle = document.querySelector<HTMLElement>('[data-test="capsule-bubbles-toggle"]')!;
    const rect = (el: Element) => {
      const r = el.getBoundingClientRect();
      return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height };
    };
    return {
      bubble: bubble ? rect(bubble) : null,
      bar: rect(bar),
      toggle: rect(toggle),
      toggleInsideBar:
        toggle.getBoundingClientRect().left >= bar.getBoundingClientRect().left &&
        toggle.getBoundingClientRect().right <= bar.getBoundingClientRect().right,
    };
  });
}

test("问答气泡在输入条内收起/展开：不切换模式、不丢草稿和历史", async ({ page }) => {
  await page.setViewportSize({ width: 768, height: 1024 });
  await signInReader(page);
  await page.route("**/api/v1/ai/spaces/demo/chat", async (route: Route) => {
    const text = "导数描述瞬时变化率：先看极限定义，再检查复合函数的内外层。".repeat(2);
    await route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: `data: ${JSON.stringify({ type: "delta", text })}\n\ndata: ${JSON.stringify({ type: "done" })}\n\n`,
    });
  });
  await page.goto(`/s/demo/n/${DOC_ID}`);
  await expect(page.locator('[data-test="ai-capsule"]')).toBeVisible({ timeout: 30_000 });
  await page.locator('[data-test="capsule-bar"]').click();
  await page.locator('[data-test="capsule-mode-chat"]').click();
  await page.locator('[data-test="capsule-input"]').fill("导数是什么？");
  await page.locator('[data-test="capsule-send"]').click();
  await expect(page.locator('[data-test="capsule-bubble-assistant"]')).toBeVisible();

  const toggle = page.locator('[data-test="capsule-bubbles-toggle"]');
  const chip = page.locator('[data-test="capsule-chip"]');
  const input = page.locator('[data-test="capsule-input"]');
  await expect(toggle).toBeVisible();
  await expect(toggle).toHaveText("收起");
  await expect(chip).toContainText("问答");
  await input.fill("还没发送的草稿");

  for (const viewport of [
    { width: 768, height: 1024 },
    { width: 1440, height: 900 },
    { width: 1024, height: 768 },
  ]) {
    const label = `@${viewport.width}x${viewport.height}`;
    await page.setViewportSize(viewport);
    await expect(toggle, label).toBeVisible();
    await expect(toggle, label).toHaveText("收起");
    const openGeometry = await chatBubbleGeometry(page);
    expect(openGeometry.bubble, label).not.toBeNull();
    expect(openGeometry.toggleInsideBar, label).toBe(true);
    expect(openGeometry.toggle.bottom, label).toBeLessThanOrEqual(openGeometry.bar.bottom + 1);

    await toggle.click();
    await expect(page.locator('[data-test="capsule-bubbles"]'), label).toHaveCount(0);
    await expect(toggle, label).toHaveText("展开");
    await expect(toggle, label).toHaveAttribute("aria-expanded", "false");
    await expect(chip, label).toContainText("问答");
    await expect(input, label).toBeEnabled();
    await expect(input, label).toHaveValue("还没发送的草稿");

    await toggle.click();
    await expect(page.locator('[data-test="capsule-bubbles"]'), label).toBeVisible();
    await expect(page.locator('[data-test="capsule-bubbles"]'), label).toContainText("导数描述瞬时变化率");
    await expect(toggle, label).toHaveText("收起");
    await expect(chip, label).toContainText("问答");
    await expect(input, label).toHaveValue("还没发送的草稿");
  }
});
