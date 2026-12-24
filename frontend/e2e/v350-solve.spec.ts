import { expect, test, type Page } from "@playwright/test";

import { installApiMocks, signInAsReader } from "./v350-helpers";

/** V3.5.0：改错题「选对错行 → 放大 → 点哪改哪」与陪写「说动作，不写式子」。 */

// 关掉登录页 WebGL 动画：无显卡的无头浏览器会被它占满主线程。
test.use({
  viewport: { width: 820, height: 1180 },
  hasTouch: true,
  contextOptions: { reducedMotion: "reduce" },
});

async function pick(page: Page, text: string, nth = 0, within = ""): Promise<void> {
  // 点最里层、文字一致的记号；按屏幕从上到下数（KaTeX 的 DOM 里分母排在分子前）。
  const box = await page.locator(`${within}[data-test="tap-stage"] [data-n]`).evaluateAll(
    (els, [want, index]) => {
      const r = els
        .filter((e) => e.textContent?.trim() === want && !e.querySelector("[data-n]"))
        .map((e) => e.getBoundingClientRect())
        .sort((a, b) => a.top - b.top)[index as number]!;
      return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
    },
    [text, nth] as const,
  );
  await page.touchscreen.tap(box.x, box.y);
}

test("选对错行后放大，点分子只改分子", async ({ page }) => {
  const sent = await installApiMocks(page);
  await signInAsReader(page);
  await page.goto("/app/correct?space=demo&item=e1");

  await page.locator('[data-test="correct-guess-0"]').tap();
  await expect(page.locator('[data-test="tap-stage"]')).toHaveCount(0);
  await page.locator('[data-test="correct-guess-1"]').tap();
  const stage = page.locator('[data-test="correct-zoom-1"] [data-test="tap-stage"]');
  await expect(stage).toBeVisible();
  await expect(page.locator('[data-test="correct-submit"]')).toBeDisabled();
  await page.waitForTimeout(400);
  await page.screenshot({ path: "../screenshots/v350-correct-zoom.png" });

  await pick(page, "x");
  await expect(page.locator('[data-test="tap-label"]')).toContainText("分子");
  await expect(page.locator('[data-test="tap-input"]')).toHaveValue("x+1");
  await page.locator('[data-test="tap-input"]').fill("x-1");
  await page.screenshot({ path: "../screenshots/v350-correct-numerator.png" });
  await page.locator('[data-test="tap-done"]').tap();
  await page.locator('[data-test="correct-submit"]').tap();
  await expect(page.locator('[data-test="correct-verdict"]')).toHaveText("正确");
  expect(sent.step3).toEqual(["y=\\frac{x-1}{2x+3}"]);

  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  expect(overflow).toBeLessThanOrEqual(0);
});

test("点指数、运算符与中文口述都只动那一处", async ({ page }) => {
  await installApiMocks(page, "\\int_{0}^{1}x^{2}\\,\\mathrm{d}x-\\sqrt{x+1}");
  await signInAsReader(page);
  await page.goto("/app/correct?space=demo&item=e1");
  await page.locator('[data-test="correct-guess-1"]').tap();
  const label = page.locator('[data-test="tap-label"]');
  const source = page.locator('[data-test="solve-latex-input"]');

  await pick(page, "1", 0);
  await expect(label).toContainText("上限");
  await page.locator('[data-test="tap-input"]').fill("π/2");
  await expect(source).toHaveValue(
    /^\\int_\{0\}\^\{\\frac\{\\pi ?\}\{2\}\}x\^\{2\}\\,\\mathrm\{d\}x-\\sqrt\{x\+1\}$/,
  );
  await page.locator('[data-test="tap-done"]').tap();

  await pick(page, "−", 0);
  await page.locator('[data-test="tap-choice-+"]').tap();
  await expect(source).toHaveValue(/x\+\\sqrt\{x\+1\}$/);
  await page.locator('[data-test="tap-done"]').tap();
  await page.locator('[data-test="tap-undo"]').tap();
  await expect(source).toHaveValue(/x-\\sqrt\{x\+1\}$/);
});

test("说动作：同一个框里连着说两步，结果直接进框并注明核对", async ({ page }) => {
  const sent = await installApiMocks(page);
  await signInAsReader(page);
  await page.goto("/app/solve");
  await page.locator('[data-test="solve-generate"]').click();
  await page.locator('[data-test="solve-pick-demo"]').click();
  const box = page.locator('[data-test="solve-composer-1"]');
  const input = box.locator('[data-test="solve-latex-input"]');
  await expect(input).toBeVisible();
  // 没动笔时只有一个框和必要的工具，「写成式子」等用得上才出现。
  await expect(box.locator('[data-test="move-run"]')).toHaveCount(0);
  await expect(box.locator('[data-test="solve-undo"]')).toHaveCount(0);
  await box.screenshot({ path: "../screenshots/v351-composer-empty.png" });

  await input.fill("求积分");
  await page.screenshot({ path: "../screenshots/v351-composer-words.png" });
  await box.locator('[data-test="move-run"]').tap();
  await box.getByRole("button", { name: "令 u=1-x^2" }).tap();
  await expect(box.locator('[data-test="move-check"]')).toContainText("机器已核对");
  await expect(box.locator('[data-test="tap-stage"]')).toBeVisible();
  await box.screenshot({ path: "../screenshots/v351-composer-written.png" });
  await input.fill("交换上下限");
  await box.locator('[data-test="move-run"]').tap();
  await expect(input).toHaveValue("\\frac{1}{2}\\int_{0}^{1}\\sqrt{u}\\,\\mathrm{d}u");
  // 第二个动作接着第一个动作的结果做。
  expect(sent.moves.map((m) => m.base_latex)).toEqual([
    "\\int_{0}^{1}x\\sqrt{1-x^{2}}\\,\\mathrm{d}x",
    "\\int_{0}^{1}x\\sqrt{1-x^{2}}\\,\\mathrm{d}x",
    "-\\frac{1}{2}\\int_{1}^{0}\\sqrt{u}\\,\\mathrm{d}u",
  ]);
  // 代笔可以撤销。
  await box.locator('[data-test="solve-undo"]').tap();
  await expect(input).toHaveValue("交换上下限");
});

/** 用合成指针事件写字：Playwright 不能模拟手写笔，这里只验证笔/手掌的区分逻辑。 */
async function write(page: Page, type: "pen" | "touch", id: number): Promise<void> {
  await page.locator('[data-test="ink-canvas"]').evaluate(
    (el, [pointerType, pointerId]) => {
      const box = el.getBoundingClientRect();
      const fire = (name: string, x: number, y: number) =>
        el.dispatchEvent(
          new PointerEvent(name, {
            pointerType: pointerType as string,
            pointerId: pointerId as number,
            clientX: box.x + x,
            clientY: box.y + y,
            bubbles: true,
            cancelable: true,
          }),
        );
      (el as HTMLElement).setPointerCapture = () => undefined;
      fire("pointerdown", 40, 60);
      for (let i = 1; i <= 10; i += 1) fire("pointermove", 40 + i * 12, 60 + (i % 3) * 14);
      fire("pointerup", 170, 80);
    },
    [type, id] as const,
  );
}

test("手写替换分子：点按钮才识别收费，认错处可点选修改，手掌不留痕迹", async ({ page }) => {
  const sent = await installApiMocks(page);
  await signInAsReader(page);
  await page.goto("/app/correct?space=demo&item=e1");
  await page.locator('[data-test="correct-guess-1"]').tap();
  await pick(page, "x");
  await page.locator('[data-test="tap-ink"]').tap();
  await write(page, "pen", 1);
  // 收费功能：停笔不自动识别，点了才识别。
  await page.waitForTimeout(600);
  expect(sent.inks).toHaveLength(0);
  await expect(page.locator('[data-test="ink-price"]')).toContainText("试用还可用 3 次");
  await page.locator('[data-test="ink-run"]').tap();
  const result = page.locator('[data-test="ink-result"]');
  await expect(result.locator('[data-test="tap-stage"]')).toBeVisible();
  await expect(page.locator('[data-test="ink-price"]')).toContainText("试用还可用 2 次");
  expect(sent.inks).toHaveLength(1);
  expect(sent.inks[0]).toMatch(/^data:image\/png;base64,/);

  // 见过笔之后，手掌（touch）不再产生笔画，结果不会变成「笔迹改过了」。
  await write(page, "touch", 2);
  await expect(result).not.toContainText("笔迹改过了");

  // 认错的 +7 直接点着改，不再识别、不再收费。
  await pick(page, "7", 0, '[data-test="ink-result"] ');
  await result.locator('[data-test="tap-input"]').fill("1");
  await pick(page, "+", 0, '[data-test="ink-result"] ');
  await result.locator('[data-test="tap-choice--"]').tap();
  expect(sent.inks).toHaveLength(1);
  await page.screenshot({ path: "../screenshots/v350-ink.png" });

  await page.locator('[data-test="ink-use"]').tap();
  await expect(page.locator('[data-test="solve-latex-input"]')).toHaveValue("y=\\frac{x-1}{2x+3}");
});
