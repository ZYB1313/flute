import { expect, test, devices, type Page } from "@playwright/test";

import { DOC_ID, installApiMocks } from "./mocks";

/**
 * v1.6 iOS 实测 —— WebKit（Safari 引擎）+ iPad/iPhone 设备描述符。
 *
 * 与 tablet.spec.ts（Chromium 触摸模拟）互补，这里验 Safari 特有的层：
 * - `-webkit-user-select` / `-webkit-backdrop-filter` / `-webkit-touch-callout`
 *   这些 Safari 只认前缀的属性真实生效；
 * - isMobile:true（iOS 真实布局视口行为）下媒体查询与紧凑模式正确；
 * - 安全区 env(safe-area-inset-*) 不破坏布局；
 * - 选区→调色盘→连续高亮、我的画线可下滑、返回按钮在 Safari 引擎下同样成立。
 *
 * 能力边界：Playwright WebKit 是桌面构建+移动描述符，iOS 系统级长按菜单/
 * 真实橡皮筋仍需物理真机（docs/真机测试清单.md），不在此假装验过。
 *
 * 运行：PW_WEBKIT=1 npx playwright test e2e/ios.spec.ts --project=webkit
 */

const IOS = [
  { name: "iPad gen7 landscape", device: devices["iPad (gen 7) landscape"] },
  { name: "iPhone 13", device: devices["iPhone 13"] },
] as const;

function iosContext(device: Record<string, unknown>): Record<string, unknown> {
  const { defaultBrowserType: _ignored, ...rest } = device;
  return rest; // 保留 isMobile:true —— iOS 真实布局视口行为
}

async function login(
  page: Page,
  overrides: { highlights?: { items: unknown[]; total: number } } = {},
): Promise<void> {
  await installApiMocks(page, [], overrides);
  await page.goto("/login");
  await page.getByPlaceholder("you@example.com").fill("reader@example.com");
  await page.getByRole("button", { name: "获取验证码" }).click();
  await expect(page.getByPlaceholder("6 位数字")).toHaveValue("123456");
  await page.getByRole("button", { name: "登录" }).click();
  await expect(page.getByRole("heading", { name: "知识库" })).toBeVisible({ timeout: 30_000 });
}

for (const { name, device } of IOS) {
  test.describe(`ios ${name}`, () => {
    test.use(iosContext(device as Record<string, unknown>));

    test("Safari 前缀属性：正文可选＋touch-callout 关闭＋阅读区 pinch 规则", async ({ page }) => {
      await login(page);
      await page.goto(`/s/demo/n/${DOC_ID}`);
      await expect(page.locator(".prose")).toBeVisible({ timeout: 30_000 });

      const s = await page.evaluate(() => {
        const prose = document.querySelector(".prose") as HTMLElement;
        const cs = getComputedStyle(prose) as CSSStyleDeclaration & {
          webkitUserSelect?: string;
          webkitTouchCallout?: string;
        };
        let rule = "";
        let coarseFavRule = "";
        const walk = (rules: CSSRuleList): void => {
          for (const r of [...rules]) {
            const t = (r as CSSStyleRule).cssText ?? "";
            if (t.includes("doc-view__scroller") && t.includes("touch-action")) rule = t;
            if (t.includes("data-touch-favourite") && t.includes("user-select")) coarseFavRule = t;
            const inner = (r as CSSMediaRule).cssRules;
            if (inner) walk(inner); // 规则在 @media 内，须递归
          }
        };
        for (const sheet of [...document.styleSheets]) {
          try {
            walk(sheet.cssRules);
          } catch {
            /* cross-origin */
          }
        }
        return {
          userSelect: cs.userSelect,
          webkitUserSelect: cs.webkitUserSelect,
          coarseFavRule,
          rule,
          coarse: matchMedia("(pointer: coarse)").matches,
        };
      });
      expect(s.coarse).toBe(true);
      // Safari 只认 -webkit-user-select；两者至少其一为 text（v1.6 恢复可选）。
      expect([s.userSelect, s.webkitUserSelect]).toContain("text");
      // coarse 下正文可选规则真实生效（旧版 none 是长按画线不可用的根因）。
      expect(s.coarseFavRule).toContain("text");
      // -webkit-touch-callout 被 WebKit 从 cssText 丢弃，无法断言；其源码在
      // base.css（关 iOS 长按气泡），真机菜单行为列真机清单。
      expect(s.rule).toContain("pinch-zoom");
    });

    test("选区→圆形调色盘→绿色连续高亮（Safari 引擎）", async ({ page }) => {
      await login(page);
      await page.goto(`/s/demo/n/${DOC_ID}`);
      await expect(page.locator(".prose")).toBeVisible({ timeout: 30_000 });

      await page.evaluate(() => {
        const p = document.querySelector(".prose p") as HTMLElement;
        const range = document.createRange();
        range.selectNodeContents(p);
        const sel = window.getSelection();
        sel?.removeAllRanges();
        sel?.addRange(range);
        document.dispatchEvent(new Event("selectionchange"));
      });
      const toolbar = page.locator("[data-test='hl-toolbar']");
      await expect(toolbar).toBeVisible({ timeout: 5_000 });
      await expect(toolbar.locator(".hl-toolbar__color")).toHaveCount(6);

      await toolbar.locator("[data-test='hl-color-green']").click();
      await toolbar.locator("[data-test='hl-highlight']").click();
      await expect(page.locator("mark.hl-mark").first()).toBeVisible();
      const cont = await page.evaluate(() => {
        const marks = [...document.querySelectorAll("mark.hl-mark")];
        const p = document.querySelector(".prose p") as HTMLElement;
        return {
          joined: marks.map((m) => m.textContent).join(""),
          full: p.textContent,
          color: marks[0]?.getAttribute("data-color"),
        };
      });
      expect(cont.joined).toBe(cont.full);
      expect(cont.color).toBe("green");
    });

    test("我的画线页可下滑（Safari 引擎）", async ({ page }) => {
      // 30 条经 installApiMocks 覆盖参数注入（单分发器，规避 WebKit 多路由优先级不稳）。
      const items = Array.from({ length: 30 }, (_, i) => ({
        id: `hl-${i}`,
        node_id: DOC_ID,
        space_id: "33333333-3333-3333-3333-333333333333",
        book_slug: "demo",
        book_name: "演示知识库",
        chapter_path: "第一章/极限",
        anchor_text: `画线${i}`,
        context_before: "",
        context_after: "",
        highlighted_text: `画线${i}`,
        annotation: null,
        color: "yellow",
        status: "active",
        created_at: "2026-11-01T00:00:00Z",
      }));
      await login(page, { highlights: { items, total: 30 } });
      await page.goto("/highlights");
      const body = page.locator(".hl-view__body");
      await expect(body).toBeVisible({ timeout: 15_000 });
      await expect(page.locator("[data-test='hl-row']").first()).toBeVisible();
      const before = await body.evaluate((el) => ({ sh: el.scrollHeight, ch: el.clientHeight }));
      expect(before.sh).toBeGreaterThan(before.ch);
      await body.evaluate((el) => {
        el.scrollTop = 200;
      });
      expect(await body.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);
    });

    test("返回按钮可见且导航正确（Safari 引擎）", async ({ page }) => {
      await login(page);
      const back = page.locator("[data-test='header-back']");
      await expect(back).toBeVisible({ timeout: 15_000 });
      await page.goto(`/s/demo/n/${DOC_ID}`);
      await expect(page.locator(".prose")).toBeVisible({ timeout: 30_000 });
      await expect(back).toBeEnabled();
      await back.click();
      await expect(page).toHaveURL(/\/s\/demo$/);
      await back.click();
      await expect(page).toHaveURL(/\/app$/);
    });
  });
}

// iPad 横屏独有：拉出面板＋-webkit-backdrop-filter 虚化。
test.describe("ios iPad landscape 拉出面板", () => {
  const { defaultBrowserType: _b, ...ipad } = devices["iPad (gen 7) landscape"];
  test.use(ipad);

  test("拉出按钮→虚化圆角面板→收回（Safari 引擎）", async ({ page }) => {
    await login(page);
    await page.goto(`/s/demo/n/${DOC_ID}`);
    await expect(page.locator(".prose")).toBeVisible({ timeout: 15_000 });

    const pull = page.locator("[data-test='toc-pull']");
    await expect(pull).toBeVisible();
    await pull.click();
    const panel = page.locator("[data-test='toc-panel']");
    const overlay = page.locator("[data-test='toc-overlay']");
    await expect(panel).toBeVisible();
    await expect(overlay).toBeVisible();
    // 轮询等 settled 几何（reduced-motion 下过渡瞬时，固定 sleep 会 flaky）。
    await expect
      .poll(
        () =>
          page.evaluate(() => {
            const p = document.querySelector("[data-test='toc-panel']") as HTMLElement;
            return window.innerWidth - p.getBoundingClientRect().right;
          }),
        { timeout: 5_000 },
      )
      .toBeGreaterThanOrEqual(0);

    const geo = await page.evaluate(() => {
      const p = document.querySelector("[data-test='toc-panel']") as HTMLElement;
      const o = document.querySelector("[data-test='toc-overlay']") as HTMLElement;
      const cs = getComputedStyle(o) as CSSStyleDeclaration & { webkitBackdropFilter?: string };
      const pr = p.getBoundingClientRect();
      return {
        radius: parseFloat(getComputedStyle(p).borderRadius),
        blur: cs.backdropFilter || cs.webkitBackdropFilter || "",
        rightGap: window.innerWidth - pr.right,
      };
    });
    expect(geo.radius).toBeGreaterThanOrEqual(12);
    expect(geo.blur).toContain("blur"); // Safari 走 -webkit-backdrop-filter
    expect(geo.rightGap).toBeGreaterThanOrEqual(0);

    await overlay.click({ position: { x: 10, y: 10 } });
    await expect(panel).toBeHidden();
  });
});