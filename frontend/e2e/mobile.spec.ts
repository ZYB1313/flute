import { expect, test, devices, type Page } from "@playwright/test";

import { DOC_ID, installApiMocks } from "./mocks";

/**
 * K5 移动端门禁（P3-4）—— 在**真实 Chromium** 里量真实盒子。
 *
 * 为什么必须在这一层
 * ----------------
 * 「所有可点选项触控区不小于 44px」是一条**几何**断言。vitest 跑在 happy-dom，
 * 不做布局，getBoundingClientRect 恒为 0 —— 在那里写 `expect(rect.height)
 * .toBeGreaterThanOrEqual(44)` 只会永远失败或被迫改成假断言。所以这条门禁
 * 放在 Playwright：真实 CSS 级联、真实 flex 收缩、真实视口。
 *
 * 与真机的关系
 * ------------
 * 这里用的是 Chromium 的移动设备描述符（真实 UA、真实触摸事件、真实 DPR、
 * isMobile+hasTouch）。它能覆盖「布局与命中区」这一类问题；
 * iOS Safari 的系统长按菜单、安全区实际取值仍需真机确认，
 * 那部分在 docs/真机测试清单.md 里逐条列出，不在这里假装已经验过。
 */

/**
 * 两种代表性机型：iOS 与 Android 各一。
 *
 * 剔除 `defaultBrowserType`：Playwright 不允许在 describe 组里切换浏览器类型
 * （会强制新 worker）。我们只取视口、UA、DPR 与触摸能力，浏览器统一用配置里
 * 的 chromium —— 这也正是本层的能力边界，见文件头说明。
 */
function phoneContext(device: Record<string, unknown>): Record<string, unknown> {
  const { defaultBrowserType: _ignored, ...rest } = device;
  return rest;
}

const PHONES = [
  { name: "iPhone 13", device: phoneContext(devices["iPhone 13"]) },
  { name: "Pixel 7", device: phoneContext(devices["Pixel 7"]) },
] as const;

/**
 * 登录并进入文档页。选择器与 app.spec.ts 保持一致（dev 邮件模式会自动填码）。
 *
 * Args:
 *   page: 目标页。
 *   streams: 注册 SSE 专用路由的回调，在通配拦截**之后**执行。
 *
 * 为什么顺序是这样：Playwright 的路由是**后注册者优先**（已用最小实验证实）。
 * installApiMocks 用 `**\/api/v1/**` 通配拦截一切，所以 SSE 专用路由必须在它
 * 之后注册才能抢到；反过来会被通配吞成 404 —— 表现为「点了开始，面板停在
 * setup，正文永远不出现」。顺序由这里统一保证，不靠各用例自己记。
 */
async function openDoc(page: Page, streams?: () => Promise<void>): Promise<void> {
  await installApiMocks(page);
  if (streams) await streams();
  await page.goto("/login");
  await page.getByPlaceholder("you@example.com").fill("reader@example.com");
  await page.getByRole("button", { name: "获取验证码" }).click();
  await expect(page.getByPlaceholder("6 位数字")).toHaveValue("123456");
  await page.getByRole("button", { name: "登录" }).click();
  await expect(page.getByRole("heading", { name: "知识库" })).toBeVisible({ timeout: 30_000 });
  await page.goto(`/s/demo/n/${DOC_ID}`);
  await expect(page.locator(".prose")).toBeVisible({ timeout: 30_000 });
}

/**
 * 亚像素容差。
 *
 * iPhone 13 的 DPR=3，44px 在设备像素网格上落成 43.99997 —— 这是渲染管线的
 * 舍入，不是控件真的小了 0.00003px。门禁要防的是「42px 这种真的小了」，
 * 不是浮点噪声，所以留 0.05px 容差。
 */
const SUBPIXEL = 0.05;

/**
 * 量一个元素的可点击命中区。
 *
 * 取「自身盒子」与「透明 outline 扩出的热区」的并集：base.css 对复选框与
 * 红点用的是 outline 扩热区（视觉尺寸不变），只量 border-box 会误判为不合格。
 */
async function hitArea(page: Page, selector: string): Promise<{ w: number; h: number }> {
  return page.evaluate((sel) => {
    const el = document.querySelector(sel) as HTMLElement | null;
    if (!el) return { w: 0, h: 0 };
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    const outline = Number.parseFloat(cs.outlineWidth) || 0;
    const isTransparent = cs.outlineColor.includes("rgba(0, 0, 0, 0)");
    const extra = cs.outlineStyle !== "none" && isTransparent ? outline * 2 : 0;
    return { w: r.width + extra, h: r.height + extra };
  }, selector);
}

for (const { name, device } of PHONES) {
  test.describe(`${name} · K5 门禁`, () => {
    test.use({ ...device });

    test("门禁二：文档页所有可点控件触控区不小于 44px", async ({ page }) => {
      await openDoc(page);

      // 页面自身的可点元素（不含第三方组件内部实现细节）。
      const selectors = [
        "[data-test='dock-chat']",
        "[data-test='dock-feynman']",
        "[data-test='dock-quiz']",
        "[data-test='toc-fab']",
        ".reader-layout__drawer-toggle",
      ];

      const offenders: string[] = [];
      for (const sel of selectors) {
        const count = await page.locator(sel).count();
        if (count === 0) continue; // 该机型下不出现的控件跳过
        const { w, h } = await hitArea(page, sel);
        if (h < 44 - SUBPIXEL || w < 44 - SUBPIXEL) {
          offenders.push(`${sel} = ${w.toFixed(2)}×${h.toFixed(2)}`);
        }
      }
      expect(offenders, `触控区不足 44px：\n${offenders.join("\n")}`).toEqual([]);
    });

    test("门禁二：抽屉内关闭按钮与标签页也满足 44px", async ({ page }) => {
      await openDoc(page);
      await page.locator("[data-test='dock-chat']").click();
      await expect(page.locator("[data-test='ai-sheet']")).toBeVisible();

      for (const sel of ["[data-test='sheet-close']", "[data-test='dock-tab-feynman']"]) {
        const { w, h } = await hitArea(page, sel);
        expect(h, `${sel} 高度不足`).toBeGreaterThanOrEqual(44 - SUBPIXEL);
        expect(w, `${sel} 宽度不足`).toBeGreaterThanOrEqual(44 - SUBPIXEL);
      }
    });

    test("门禁三：小屏命题浮窗为全屏抽屉且能完整走一轮", async ({ page }) => {
      await openDoc(page, async () => {
        // 出题走 SSE。端点是 /ai/spaces/{slug}/quiz（与问答、费曼同在 AI 面下），
        // 不是 /quiz/spaces/... —— 写错路径会让拦截落空、请求打到 404。
        await page.route("**/api/v1/ai/spaces/demo/quiz", async (route) => {
          const questions = Array.from({ length: 4 }, (_, i) => ({
            stem: `第 ${i + 1} 题：极限的定义是什么？`,
            options: ["选项甲", "选项乙", "选项丙", "选项丁"],
            correct_index: i % 4,
            explain: "讲解文本：极限描述无限趋近的行为。",
            concept_name: "极限",
            difficulty: "easy",
          }));
          const frame = `data: ${JSON.stringify({ type: "questions", questions })}\n\n`;
          await route.fulfill({
            status: 200,
            contentType: "text/event-stream; charset=utf-8",
            body: frame + 'data: {"type":"done"}\n\n',
          });
        });
        await page.route("**/api/v1/learning/spaces/demo/quiz/submit", async (route) => {
          await route.fulfill({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify({ code: 0, msg: "ok", data: { entry_ids: [], mastery: {} } }),
          });
        });
      });
      await page.locator("[data-test='dock-quiz']").click();

      const sheet = page.locator("[data-test='quiz-sheet']");
      await expect(sheet).toBeVisible();
      // 全屏：抽屉高度应约等于视口高度（允许安全区误差）。
      const box = await sheet.boundingBox();
      const viewport = page.viewportSize();
      expect(box).not.toBeNull();
      expect(viewport).not.toBeNull();
      expect(box!.height).toBeGreaterThan(viewport!.height * 0.9);

      // 前置条（D3）：必须先选会话类型，「开始出题」才可用。
      await page.locator(".quiz-modal__choice").first().click();
      await expect(page.locator(".quiz-modal__choice--active")).toHaveCount(1);
      await page.locator(".quiz-modal__primary").click();
      await expect(page.locator(".quiz-modal__progress")).toHaveText("第 1/4 题", {
        timeout: 20_000,
      });

      // 四题逐屏作答：每题选第一项，前三题点「下一题」，最后一题提交。
      for (let i = 0; i < 4; i += 1) {
        await page.locator(".quiz-modal__option").first().click();
        if (i < 3) {
          await page.locator(".quiz-modal__navbtn", { hasText: "下一题" }).click();
          await expect(page.locator(".quiz-modal__progress")).toHaveText(`第 ${i + 2}/4 题`);
        }
      }

      await page.locator(".quiz-modal__primary", { hasText: "提交批改" }).click();
      await expect(page.locator(".quiz-modal__explain").first()).toBeVisible({ timeout: 20_000 });
      // 防泄题（E3）：提交后才出现讲解，且四题都有结果。
      expect(await page.locator(".quiz-modal__result").count()).toBe(4);
    });

    test("门禁三：小屏费曼面板能完整走一轮", async ({ page }) => {
      let turn = 0;
      await openDoc(page, async () => {
        await page.route("**/api/v1/ai/spaces/demo/feynman/turn", async (route) => {
          turn += 1;
          const text = turn === 1 ? "第一题：请讲讲什么是极限？" : "第二题：那收敛呢？";
          await route.fulfill({
            status: 200,
            contentType: "text/event-stream; charset=utf-8",
            body:
              `data: ${JSON.stringify({ type: "delta", text })}\n\n` +
              'data: {"type":"done"}\n\n',
          });
        });
      });
      await page.locator("[data-test='dock-feynman']").click();
      const sheet = page.locator("[data-test='ai-sheet']");
      await expect(sheet).toBeVisible();

      // 用组件自己的类名而不是按钮文案：抽屉标题里也有「费曼」字样，
      // 按文案匹配会点到容器上的其它元素。
      await page.locator(".feynman__start").click();
      await expect(page.locator(".feynman__turn")).toContainText("第一题", { timeout: 20_000 });
      await expect(page.locator(".feynman__progress")).toHaveText("第 1/6 题");

      // 写讲解并提交 → 进入第二题
      await page.locator(".feynman__input textarea").fill("极限就是无限趋近某个值。");
      await page.locator(".feynman__submit").click();
      await expect(page.locator(".feynman__turn")).toContainText("第二题", { timeout: 20_000 });
      await expect(page.locator(".feynman__progress")).toHaveText("第 2/6 题");
    });

    test("门禁一：长按整段收藏成功，且不弹出系统菜单", async ({ page }) => {
      await openDoc(page);

      // 记录是否有未被阻止的 contextmenu 冒到 document。
      await page.evaluate(() => {
        (window as unknown as { __menuLeaked: boolean }).__menuLeaked = false;
        document.addEventListener("contextmenu", (e) => {
          if (!e.defaultPrevented) {
            (window as unknown as { __menuLeaked: boolean }).__menuLeaked = true;
          }
        });
      });

      // v1.6：正文长按改原生划词+工具条；整段收藏保留在答案类 callout（I3 例外）。
      // 答案框默认折叠，先展开再长按。
      await page.locator('.callout[data-callout-type="answer"] summary').first().click();
      const para = page.locator('.callout[data-callout-type="answer"] p').first();
      // 先滚到视口中部再取坐标，避免落点在浮标上。
      await para.scrollIntoViewIfNeeded();
      await page.evaluate(() => {
        document
          .querySelector('.callout[data-callout-type="answer"] p')
          ?.scrollIntoView({ block: "center" });
      });
      await page.waitForTimeout(300);
      const box = await para.boundingBox();
      expect(box).not.toBeNull();
      const x = box!.x + box!.width / 2;
      const y = box!.y + Math.min(20, box!.height / 2);

      // 真实触摸长按：touchstart → 保持 750ms → touchend。
      await page.evaluate(
        async ({ px, py }) => {
          const target = document.elementFromPoint(px, py) as HTMLElement;
          const mk = (type: string) => {
            const touch = new Touch({
              identifier: 1,
              target,
              clientX: px,
              clientY: py,
            });
            return new TouchEvent(type, {
              bubbles: true,
              cancelable: true,
              touches: type === "touchend" ? [] : [touch],
              changedTouches: [touch],
            });
          };
          target.dispatchEvent(mk("touchstart"));
          await new Promise((r) => setTimeout(r, 750));
          target.dispatchEvent(mk("touchend"));
          target.dispatchEvent(
            new MouseEvent("contextmenu", { bubbles: true, cancelable: true }),
          );
        },
        { px: x, py: y },
      );

      await expect(page.getByText("已收藏该段")).toBeVisible({ timeout: 5000 });
      const leaked = await page.evaluate(
        () => (window as unknown as { __menuLeaked: boolean }).__menuLeaked,
      );
      expect(leaked, "长按后系统菜单事件未被阻止").toBe(false);
    });

    test("小屏正文单栏：目录不占横向空间，改由抽屉承载", async ({ page }) => {
      await openDoc(page);
      // 宽屏目录在小屏必须不可见（正文独占全宽）。
      await expect(page.locator(".doc-view__toc")).toBeHidden();

      await page.locator("[data-test='toc-fab']").click();
      await expect(page.locator("[data-test='toc-sheet']")).toBeVisible();
      const items = page.locator("[data-test='toc-sheet-item']");
      expect(await items.count()).toBeGreaterThan(0);

      // 点章节后抽屉关闭并跳转。
      await items.first().click();
      await expect(page.locator("[data-test='toc-sheet']")).toBeHidden();
    });

    test("抽屉打开时背景锁滚动，关闭后恢复", async ({ page }) => {
      await openDoc(page);
      await page.locator("[data-test='dock-chat']").click();
      await expect(page.locator("[data-test='ai-sheet']")).toBeVisible();
      expect(await page.evaluate(() => document.body.classList.contains("sheet-open"))).toBe(true);

      await page.locator("[data-test='sheet-close']").click();
      await expect(page.locator("[data-test='ai-sheet']")).toBeHidden();
      expect(await page.evaluate(() => document.body.classList.contains("sheet-open"))).toBe(false);
    });
  });
}

test.describe("窄窗桌面（compact 但非触屏）", () => {
  test.use({ viewport: { width: 820, height: 900 } });

  test("布局变单栏，但划词高亮仍然可用（两个维度不互相冒充）", async ({ page }) => {
    await openDoc(page);
    await expect(page.locator(".doc-view__toc")).toBeHidden();

    // 非触屏：正文不应被标记为禁止选择。
    const userSelect = await page.evaluate(() => {
      const el = document.querySelector(".prose") as HTMLElement;
      return getComputedStyle(el).userSelect;
    });
    expect(userSelect).not.toBe("none");
  });
});