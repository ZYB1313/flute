import { expect, test, type Page } from "@playwright/test";

import { DOC_ID, installApiMocks } from "./mocks";

/**
 * v1.6 需求3/4/5/14 平板门禁 —— 真实 Chromium + 平板设备描述符。
 *
 * 覆盖 vitest（happy-dom 不做布局）够不到的几何/手势层：
 * - 901–1180px 缝隙区间的右侧索引拉出按钮、虚化遮罩、圆角面板与收回；
 * - 触屏正文可选（长按划词的前提）与阅读区 touch-action 放行 pinch；
 * - 选区后调色盘/批注工具条真实浮出；
 * - 我的画线页在平板视口可下滑（NSpin 高度链修复）；
 * - 顶栏返回按钮三端可见且导航正确。
 *
 * 能力边界：Chromium 触摸模拟不产生 iOS 系统长按菜单/原生双指缩放合成，
 * 那部分仍列在 docs/真机测试清单.md，不在这里假装验过。
 */

/**
 * 平板上下文：真实 CSS 视口 + hasTouch（coarse pointer），**不**启用 isMobile。
 *
 * 两个已知模拟陷阱（实测证实）：
 * - isMobile 的「布局视口放大」让 1080 视口下 innerWidth=1244，901–1180 媒体
 *   查询反而不命中；真实平板横屏 CSS 视口就等于设备视口。
 * - Chromium 移动模拟会把 computed touch-action 强报为 manipulation，掩盖真实
 *   规则；所以 touch-action 一条改为断言样式表规则存在（真机以规则为准）。
 */
const TABLETS = [
  { name: "iPad landscape", viewport: { width: 1080, height: 810 } },
  { name: "Galaxy Tab S9 landscape", viewport: { width: 1024, height: 640 } },
] as const;

function tabletContext(viewport: { width: number; height: number }): Record<string, unknown> {
  return { viewport, hasTouch: true, isMobile: false };
}

async function login(page: Page, mocksInstalled = false): Promise<void> {
  if (!mocksInstalled) await installApiMocks(page);
  await page.goto("/login");
  await page.getByPlaceholder("you@example.com").fill("reader@example.com");
  await page.getByRole("button", { name: "获取验证码" }).click();
  await expect(page.getByPlaceholder("6 位数字")).toHaveValue("123456");
  await page.getByRole("button", { name: "登录" }).click();
  await expect(page.getByRole("heading", { name: "知识库" })).toBeVisible({ timeout: 30_000 });
  const skipNickname = page.locator('[data-test="nickname-skip"]');
  if (await skipNickname.isVisible().catch(() => false)) await skipNickname.click();
}

for (const { name, viewport } of TABLETS) {
  test.describe(`tablet ${name}`, () => {
    test.use(tabletContext(viewport));

    test("需求14：右侧拉出按钮→虚化圆角面板→收回", async ({ page }) => {
      await login(page);
      await page.goto(`/s/demo/n/${DOC_ID}`);
      await expect(page.locator(".prose")).toBeVisible({ timeout: 30_000 });

      const pull = page.locator("[data-test='toc-pull']");
      await expect(pull).toBeVisible();
      // 桌面右栏在此区间必须隐藏（缝隙区间的根因）。
      await expect(page.locator(".doc-view__toc")).toBeHidden();

      await pull.click();
      const panel = page.locator("[data-test='toc-panel']");
      const overlay = page.locator("[data-test='toc-overlay']");
      await expect(panel).toBeVisible();
      await expect(overlay).toBeVisible();
      // 拉出过渡 0.28s；轮询等 settled 几何，抗时序 flaky。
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
        const pr = p.getBoundingClientRect();
        return {
          radius: getComputedStyle(p).borderRadius,
          blur:
            getComputedStyle(o).backdropFilter ||
            getComputedStyle(o).webkitBackdropFilter,
          width: pr.width,
        };
      });
      expect(parseFloat(geo.radius)).toBeGreaterThanOrEqual(12); // 圆角矩形
      expect(geo.blur).toContain("blur"); // 背景虚化
      expect(geo.width).toBeGreaterThan(200);

      // 点面板内目录项：跳转且收回。
      await panel.locator("[data-test='toc-panel-item']").first().click();
      await expect(panel).toBeHidden();
      await expect(overlay).toBeHidden();

      // 再拉出→点遮罩收回。
      await pull.click();
      await expect(panel).toBeVisible();
      await overlay.click({ position: { x: 10, y: 10 } });
      await expect(panel).toBeHidden();
    });

    test("需求3：触屏正文可选＋阅读区放行双指缩放", async ({ page }) => {
      await login(page);
      await page.goto(`/s/demo/n/${DOC_ID}`);
      await expect(page.locator(".prose")).toBeVisible({ timeout: 30_000 });

      const styles = await page.evaluate(() => {
        const prose = document.querySelector(".prose") as HTMLElement;
        // Chromium 移动模拟会把 computed touch-action 强报 manipulation，
        // 真实规则以样式表为准（真机按规则生效）。
        let rule = "";
        for (const sheet of [...document.styleSheets]) {
          try {
            for (const r of [...sheet.cssRules]) {
              const t = (r as CSSStyleRule).cssText ?? "";
              if (t.includes("doc-view__scroller") && t.includes("touch-action")) rule = t;
            }
          } catch {
            /* cross-origin */
          }
        }
        return {
          select: getComputedStyle(prose).userSelect || getComputedStyle(prose).webkitUserSelect,
          rule,
          coarse: matchMedia("(pointer: coarse)").matches,
        };
      });
      expect(styles.coarse).toBe(true);
      expect(styles.select).toBe("text"); // 旧版 none 是长按画线不可用的根因
      expect(styles.rule).toContain("pinch-zoom");
    });

    test("需求6/15：选区浮出调色盘工具条，高亮连续覆盖", async ({ page }) => {
      await login(page);
      await page.goto(`/s/demo/n/${DOC_ID}`);
      await expect(page.locator(".prose")).toBeVisible({ timeout: 30_000 });

      // 真实选区：选中第一段正文（跨多字符）。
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
      // 圆形调色盘六色 + 高亮 + 加批注。
      await expect(toolbar.locator(".hl-toolbar__color")).toHaveCount(6);
      const round = await page.evaluate(() => {
        const c = document.querySelector(".hl-toolbar__color") as HTMLElement;
        return getComputedStyle(c).borderRadius;
      });
      expect(round).toBe("50%");
      await expect(toolbar.locator("[data-test='hl-annotate']")).toBeVisible();

      // 选绿色后高亮：mark 连续覆盖整段（含字符间空白）。
      await toolbar.locator("[data-test='hl-color-green']").click();
      await toolbar.locator("[data-test='hl-highlight']").click();
      await expect(page.locator("mark.hl-mark").first()).toBeVisible();
      // 等乐观项换成真实 id 且连续覆盖整段（抗时序 flaky）。
      await expect
        .poll(
          () =>
            page.evaluate(() => {
              const marks = [...document.querySelectorAll("mark.hl-mark")];
              const p = document.querySelector(".prose p") as HTMLElement;
              return (
                marks.map((m) => m.textContent).join("") === p.textContent &&
                marks[0]?.getAttribute("data-color") === "green"
              );
            }),
          { timeout: 5_000 },
        )
        .toBe(true);
      const radius = await page.evaluate(
        () => getComputedStyle(document.querySelector("mark.hl-mark") as HTMLElement).borderRadius,
      );
      expect(radius).toBe("0px"); // 去圆角缝隙
    });

    test("v1.7 需求2：含公式段落高亮连续覆盖，公式整包单个 mark", async ({ page }) => {
      await login(page);
      await page.goto(`/s/demo/n/${DOC_ID}`);
      await expect(page.locator(".prose")).toBeVisible({ timeout: 30_000 });

      // 选中含两个公式的段落（真实 KaTeX 渲染后的 DOM）。
      await page.evaluate(() => {
        const p = [...document.querySelectorAll(".prose p")].find((el) =>
          (el.textContent ?? "").startsWith("设"),
        ) as HTMLElement;
        const range = document.createRange();
        range.selectNodeContents(p);
        const sel = window.getSelection();
        sel?.removeAllRanges();
        sel?.addRange(range);
        document.dispatchEvent(new Event("selectionchange"));
      });
      const toolbar = page.locator("[data-test='hl-toolbar']");
      await expect(toolbar).toBeVisible({ timeout: 5_000 });
      await toolbar.locator("[data-test='hl-highlight']").click();
      await expect(page.locator("mark.hl-mark").first()).toBeVisible();

      await expect
        .poll(
          () =>
            page.evaluate(() => {
              const p = [...document.querySelectorAll(".prose p")].find((el) =>
                (el.textContent ?? "").startsWith("设"),
              ) as HTMLElement;
              const marks = [...p.querySelectorAll("mark.hl-mark")];
              const kates = [...p.querySelectorAll(".katex")];
              return (
                marks.map((m) => m.textContent).join("") === p.textContent &&
                kates.length === 2 &&
                kates.every(
                  (k) =>
                    k.parentElement?.matches("mark.hl-mark") &&
                    k.querySelectorAll("mark").length === 0,
                )
              );
            }),
          { timeout: 5_000 },
        )
        .toBe(true);

      // 色带统一高度：文本 mark 与公式 mark 的背景带尺寸一致（割裂修复的几何证据）。
      const sizes = await page.evaluate(() => {
        const p = [...document.querySelectorAll(".prose p")].find((el) =>
          (el.textContent ?? "").startsWith("设"),
        ) as HTMLElement;
        return [...p.querySelectorAll("mark.hl-mark")].map(
          (m) => getComputedStyle(m).backgroundSize,
        );
      });
      expect(new Set(sizes).size).toBe(1);
    });

    test("v1.7 需求3：点击高亮弹批注药丸，新建→修改→红点，浮层不越界", async ({ page }) => {
      await login(page);
      await page.goto(`/s/demo/n/${DOC_ID}`);
      await expect(page.locator(".prose")).toBeVisible({ timeout: 30_000 });

      // 先建一条无批注高亮。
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
      await toolbar.locator("[data-test='hl-highlight']").click();
      const mark = page.locator("mark.hl-mark").first();
      await expect(mark).toBeVisible();

      // 点击高亮本体 → 药丸浮出（无批注 → 加批注）。
      await mark.click({ force: true });
      const popover = page.locator("[data-test='annotation-popover']");
      await expect(popover).toBeVisible({ timeout: 5_000 });
      await expect(popover).toContainText("加批注");
      // 与选区工具条互斥。
      await expect(toolbar).toBeHidden();

      // 浮层不跑出屏幕。
      const box = await popover.boundingBox();
      const vp = page.viewportSize()!;
      expect(box).not.toBeNull();
      expect(box!.x).toBeGreaterThanOrEqual(0);
      expect(box!.y).toBeGreaterThanOrEqual(0);
      expect(box!.x + box!.width).toBeLessThanOrEqual(vp.width);
      expect(box!.y + box!.height).toBeLessThanOrEqual(vp.height);

      // 新建批注保存 → 关闭 + 红点出现。
      await popover.locator("[data-test='annotation-input']").fill("第一版批注");
      await popover.locator("[data-test='annotation-save']").click();
      await expect(popover).toBeHidden();
      await expect(page.locator(".hl-dot")).toHaveCount(1);

      // 再点 → 修改批注（回填现有内容）。
      await mark.click({ force: true });
      await expect(popover).toBeVisible();
      await expect(popover).toContainText("修改批注");
      await expect(popover.locator("[data-test='annotation-input']")).toHaveValue("第一版批注");
      await popover.locator("[data-test='annotation-input']").fill("第二版批注");
      await popover.locator("[data-test='annotation-save']").click();
      await expect(popover).toBeHidden();
      const preview = await page.locator(".hl-dot").getAttribute("data-preview");
      expect(preview).toContain("第二版批注");
    });

    test("v1.7 需求6：综合测试多选/全选正文/逐题色签", async ({ page }) => {
      await login(page);
      // 专用 quiz SSE：4 题带 chapter（后注册优先于通配 mock）。
      await page.route("**/api/v1/ai/spaces/demo/quiz", async (route) => {
        const questions = [1, 2, 3, 4].map((i) => ({
          stem: `第 ${i} 题跨章要素？`,
          options: [`甲${i}`, `乙${i}`, `丙${i}`, `丁${i}`],
          correct_index: i % 4,
          explain: "跨章联系。",
          concept_name: `概念${i}`,
          difficulty: "medium",
          chapter: i % 2 === 1 ? "极限" : "导数",
        }));
        const frames = questions
          .map((q, i) => `data: ${JSON.stringify({ type: "question", index: i + 1, question: q })}\n\n`)
          .join("");
        await route.fulfill({
          status: 200,
          contentType: "text/event-stream",
          body: frames + `data: ${JSON.stringify({ type: "questions", questions })}\n\n` + `data: {"type":"done"}\n\n`,
        });
      });
      await page.goto(`/s/demo/n/${DOC_ID}`);
      await expect(page.locator(".prose")).toBeVisible({ timeout: 30_000 });

      await page.locator("[data-test='dock-quiz']").click();
      const modal = page.locator(".quiz-modal");
      await expect(modal).toBeVisible();
      await modal.locator("[data-test='quiz-mode-comp']").click();
      const multi = modal.locator("[data-test='chapter-multi']");
      await expect(multi).toBeVisible();
      // v1.8：章节选择改为页面中部弹窗；一键选择两个正文章节（极限/导数）。
      await multi.locator("[data-test='chapter-multi-open']").click();
      const dialog = page.locator("[data-test='chapter-dialog']");
      await expect(dialog).toBeVisible();
      await dialog.locator("[data-test='chapter-select-all']").click();
      await expect(dialog.locator("input[type='checkbox']:checked")).toHaveCount(2);
      await dialog.locator(".chapter-dialog__done").click();
      await expect(dialog).toBeHidden();

      await modal.locator(".quiz-modal__choice").first().click();
      await modal.locator(".quiz-modal__primary").click();
      await expect(modal.locator(".quiz-modal__option").first()).toBeVisible({ timeout: 10_000 });

      // 作答 4 题 → 提交 → 结果按章色签。
      for (let i = 0; i < 4; i += 1) {
        await modal.locator(".quiz-modal__option").first().click();
        const nextBtn = modal.locator(".quiz-modal__navbtn", { hasText: "下一题" });
        if (await nextBtn.count()) await nextBtn.click();
      }
      await modal.locator(".quiz-modal__primary", { hasText: "提交批改" }).click();
      await expect(modal.locator(".quiz-modal__chapter-tag").first()).toBeVisible();
      const tags = await modal.locator(".quiz-modal__chapter-tag").allTextContents();
      expect(new Set(tags)).toEqual(new Set(["极限", "导数"]));
    });

    test("需求4：我的画线页平板可下滑", async ({ page }) => {
      // 30 条画线撑出滚动高度。路由须在通配拦截之后注册才抢得到（实测优先级）。
      await installApiMocks(page);
      await page.route("**/api/v1/highlights", async (route) => {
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
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ code: 0, msg: "ok", data: { items, total: 30 } }),
        });
      });
      await login(page, true);
      await page.goto("/highlights");
      const body = page.locator(".hl-view__body");
      await expect(body).toBeVisible({ timeout: 15_000 });
      await expect(page.locator("[data-test='hl-row']").first()).toBeVisible();

      const before = await body.evaluate((el) => ({
        sh: el.scrollHeight,
        ch: el.clientHeight,
        top: el.scrollTop,
      }));
      expect(before.sh).toBeGreaterThan(before.ch); // 高度链贯通才有可滚内容
      await body.evaluate((el) => {
        el.scrollTop = 200;
      });
      const after = await body.evaluate((el) => el.scrollTop);
      expect(after).toBeGreaterThan(0); // 真的能下滑
    });

    test("1.2.1 任务七：AI 右栏加宽且笔记主体不被遮挡", async ({ page }) => {
      await login(page);
      await page.goto(`/s/demo/n/${DOC_ID}`);
      await expect(page.locator(".prose")).toBeVisible({ timeout: 30_000 });

      await page.locator("[data-test='dock-chat']").click();
      const rail = page.locator("[data-test='ai-rail']");
      await expect(rail).toBeVisible();

      // 加宽：右栏宽度 > 旧 420px（1080/1024 视口下 clamp 落 42vw≈453/430）。
      // 让位：笔记卡片右缘 ≤ 右栏左缘（主区 padding-right 生效），轮询抗过渡时序。
      await expect
        .poll(
          () =>
            page.evaluate(() => {
              const r = document.querySelector("[data-test='ai-rail']") as HTMLElement;
              const a = document.querySelector(".doc-view__article") as HTMLElement;
              return r.getBoundingClientRect().left - a.getBoundingClientRect().right;
            }),
          { timeout: 5_000 },
        )
        .toBeGreaterThanOrEqual(-1);
      const width = await rail.evaluate((el) => el.getBoundingClientRect().width);
      expect(width).toBeGreaterThan(420);

      // 收起后主区恢复全宽（让位可逆）。
      await page.locator("[data-test='dock-rail-close']").click();
      await expect(rail).toBeHidden();
      await expect
        .poll(
          () =>
            page.evaluate(() => {
              const main = document.querySelector(".reader-layout__main") as HTMLElement;
              return parseFloat(getComputedStyle(main).paddingRight);
            }),
          { timeout: 5_000 },
        )
        .toBeLessThan(1);
    });

    test("需求5：顶栏返回按钮可见且文档→书→首页", async ({ page }) => {
      await login(page);
      const back = page.locator("[data-test='header-back']");
      await expect(back).toBeVisible({ timeout: 15_000 });
      await expect(back).toBeDisabled(); // 首页置灰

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
