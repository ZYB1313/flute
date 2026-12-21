import { expect, test, type Page } from "@playwright/test";

import {
  expectStackedBasicLayout,
  expectStackedScientificLayout,
  expectWideBasicLayout,
  expectWideScientificLayout,
} from "./calculator-layout";
import { installApiMocks } from "./mocks";

/**
 * Issue 4 回归 —— 科学计算器普通模式的真实几何。
 *
 * 组件的 vitest 用 jsdom，不做布局：普通模式把科学键区（DOM 第一个子元素）
 * 放进 1fr 列、把基础键区挤进 0fr 列时，20 个单测照样全绿，所以几何门禁
 * 必须放在 Chromium。此文件跑在默认 chromium project（tablet-fixes.spec.ts
 * 只有 PW_TABLET=1 才启用），覆盖桌面 1440×900、平板横屏 1024×768、平板
 * 竖屏 768×1024 和 <=460px 的手机堆叠布局。
 */

const WIDE_VIEWPORTS = [
  { name: "桌面 1440×900", viewport: { width: 1440, height: 900 } },
  { name: "平板横屏 1024×768", viewport: { width: 1024, height: 768 } },
  { name: "平板竖屏 768×1024", viewport: { width: 768, height: 1024 } },
] as const;

async function signInReader(page: Page): Promise<void> {
  await installApiMocks(page);
  await page.goto("/login");
  await page.getByPlaceholder("you@example.com").fill("reader@example.com");
  await page.getByRole("button", { name: "获取验证码" }).click();
  await expect(page.getByPlaceholder("6 位数字")).toHaveValue("123456");
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await page.waitForURL("**/app", { timeout: 30_000 });
  await expect(page.locator(".app-header")).toBeVisible();
  const skipNickname = page.locator('[data-test="nickname-skip"]');
  if (await skipNickname.isVisible().catch(() => false)) await skipNickname.click();
}

async function openCalculator(page: Page) {
  await page.goto("/app");
  await expect(page.locator(".app-header")).toBeVisible();
  await page.locator('[data-test="calc-trigger"]').click();
  const panel = page.locator('[data-test="scientific-calculator"]');
  await expect(panel).toBeVisible();
  return panel;
}

async function readTriggerLayout(page: Page) {
  return page.evaluate(() => {
    const button = document.querySelector<HTMLElement>('[data-test="calc-trigger"]')!;
    const label = button.querySelector<HTMLElement>(".calc-trigger__label")!;
    const icon = button.querySelector<HTMLElement>(".calc-trigger__icon")!;
    const box = (rect: DOMRect) => ({
      left: rect.left,
      right: rect.right,
      top: rect.top,
      bottom: rect.bottom,
      width: rect.width,
      height: rect.height,
    });
    const range = document.createRange();
    const text = label.firstChild!;
    const glyphs: ReturnType<typeof box>[] = [];
    for (let index = 0; index < (label.textContent ?? "").length; index += 1) {
      range.setStart(text, index);
      range.setEnd(text, index + 1);
      glyphs.push(box(range.getBoundingClientRect()));
    }
    return {
      button: box(button.getBoundingClientRect()),
      label: box(label.getBoundingClientRect()),
      icon: box(icon.getBoundingClientRect()),
      glyphs,
      buttonWriting: getComputedStyle(button).writingMode,
      labelWriting: getComputedStyle(label).writingMode,
      labelText: label.textContent,
    };
  });
}

for (const { name, viewport } of WIDE_VIEWPORTS) {
  test.describe(`${name} · 科学计算器普通模式布局`, () => {
    test.use({ viewport });

    test("展开前的计算器入口：图标与竖排三字各占其位，不重叠不出界", async ({ page }) => {
      await signInReader(page);
      await page.goto("/app");
      const trigger = page.locator('[data-test="calc-trigger"]');
      await expect(trigger).toBeVisible();
      await expect(trigger).toBeInViewport();
      const m = await readTriggerLayout(page);
      expect(m.labelText).toBe("计算器");
      expect(m.buttonWriting).toBe("horizontal-tb");
      expect(m.labelWriting).toBe("vertical-rl");
      expect(m.glyphs.length).toBeGreaterThanOrEqual(3);
      expect(m.icon.bottom).toBeLessThanOrEqual(m.label.top + 0.5);
      for (const g of m.glyphs) {
        expect(g.left).toBeGreaterThanOrEqual(m.button.left - 1);
        expect(g.right).toBeLessThanOrEqual(m.button.right + 1);
        expect(g.top).toBeGreaterThanOrEqual(m.button.top - 1);
        expect(g.bottom).toBeLessThanOrEqual(m.button.bottom + 1);
      }
      for (let i = 0; i < m.glyphs.length; i += 1) {
        for (let j = i + 1; j < m.glyphs.length; j += 1) {
          const a = m.glyphs[i]!;
          const b = m.glyphs[j]!;
          const overlapX = Math.min(a.right, b.right) - Math.max(a.left, b.left);
          const overlapY = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
          // 字形矩形有亚像素舍入（实测相邻仅 0.016px 擦边），超过 0.5px 才算真重叠。
          expect(
            overlapX > 0.5 && overlapY > 0.5,
            `glyphs ${i}/${j} overlap ${overlapX.toFixed(2)}x${overlapY.toFixed(2)}`,
          ).toBe(false);
        }
      }
      expect(m.label.height).toBeGreaterThan(m.label.width);
    });

    test("普通模式键区占满舞台，科学键不占宽，切回普通模式后仍正常", async ({ page }) => {
      await signInReader(page);
      const panel = await openCalculator(page);

      // 初始就是普通模式：修复前这里 stage 是 366px/0px，键区只有 10px 宽。
      await expectWideBasicLayout(panel);

      await panel.locator('[data-test="calc-mode-scientific"]').click();
      await expect(panel.locator('[data-test="calc-scientific-keys"]')).toBeVisible();
      await expectWideScientificLayout(panel);

      // 科学模式 -> 普通模式要等 260ms 的列宽/面板宽度过渡落定后再量。
      await panel.locator('[data-test="calc-mode-basic"]').click();
      await expectWideBasicLayout(panel);
    });
  });
}

test.describe("手机竖屏 390×844 · 科学计算器堆叠布局", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("<=460px 仍是科学键在上、基础键在下的堆叠布局", async ({ page }) => {
    await signInReader(page);
    const panel = await openCalculator(page);

    await expectStackedBasicLayout(panel);

    await panel.locator('[data-test="calc-mode-scientific"]').click();
    await expect(panel.locator('[data-test="calc-scientific-keys"]')).toBeVisible();
    await expectStackedScientificLayout(panel);

    await panel.locator('[data-test="calc-mode-basic"]').click();
    await expectStackedBasicLayout(panel);
  });
});
