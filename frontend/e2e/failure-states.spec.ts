import { expect, test, devices, type Page } from "@playwright/test";
import { mkdirSync } from "node:fs";
import { join } from "node:path";

import { DOC_ID, installApiMocks } from "./mocks";
import { startSseFixture, type SseFixture } from "./sseFixture";

/**
 * AI 故障态实拍（交付物：docs/screenshots/）。
 *
 * 这里**不伪造 UI**：跑的是真实 Vite 应用、真实组件、真实 store，只把后端
 * 响应换成各类故障。所以截出来的就是用户在那些情况下真正会看到的画面。
 *
 * 覆盖的情况：
 * 1. 并发超限 → 排队（带近似位次与取消按钮，K2）
 * 2. 上游全部不可用 → 503 人话提示（A11 / K4）
 * 3. 检索为空 → 固定拒答模板（C4，不调上游）
 * 4. 流中途断 → 静默重试后仍失败 → 保留输入 + 点击重试（A9）
 * 5. 弱网 → 一次性渲染（K5）
 * 6. 费曼本轮中断
 * 7. 命题出题失败 → 降级为普通对话（E6）
 * 8. 违规/越权 → 403 人话提示
 */

const OUT_DIR = join(process.cwd(), "..", "docs", "screenshots");

const { defaultBrowserType: _ignored, ...IPHONE } = devices["iPhone 13"];

test.use({ ...IPHONE });

/** 登录并进入文档页，可注入流式路由。 */
async function openDoc(page: Page, streams?: () => Promise<void>): Promise<void> {
  await installApiMocks(page);
  if (streams) await streams();
  await page.goto("/login");
  await page.getByPlaceholder("you@example.com").fill("reader@example.com");
  await page.getByRole("button", { name: "获取验证码" }).click();
  await expect(page.getByPlaceholder("6 位数字")).toHaveValue("123456");
  await page.getByRole("button", { name: "登录" }).click();
  await expect(page.getByRole("heading", { name: "知识库" })).toBeVisible({ timeout: 20_000 });
  await page.goto(`/s/demo/n/${DOC_ID}`);
  await expect(page.locator(".prose")).toBeVisible({ timeout: 20_000 });
}

/** 截图到交付目录。 */
async function shot(page: Page, name: string): Promise<void> {
  mkdirSync(OUT_DIR, { recursive: true });
  await page.screenshot({ path: join(OUT_DIR, `${name}.png`), fullPage: false });
}

/** 打开问答面板并输入问题。 */
async function askSomething(page: Page, text: string): Promise<void> {
  await page.locator("[data-test='dock-chat']").click();
  await expect(page.locator("[data-test='ai-sheet']")).toBeVisible();
  await page.locator(".ai-panel__input textarea").fill(text);
}

/**
 * 把某个 AI 端点接到可控 SSE 服务上。
 *
 * 用 route.continue 改写 URL 而不是 fulfill：fulfill 写完即关连接，
 * 排队态与「流中途断」都要求连接由测试掌控何时写、何时断。
 */
async function wireSse(
  page: Page,
  pattern: string,
  fixture: SseFixture,
): Promise<void> {
  await page.route(pattern, async (route) => {
    await route.continue({ url: `${fixture.origin}/sse` });
  });
}

test("01 并发超限：排队中（近似位次 + 可取消）", async ({ page }) => {
  // 真实排队：连接保持打开、只发了 queued 帧，服务端还没开始出字。
  const fixture = await startSseFixture((h) => {
    h.send({ type: "queued", position: 3 });
    h.hold();
  });
  try {
    await openDoc(page, async () => {
      await wireSse(page, "**/api/v1/ai/spaces/demo/chat", fixture);
    });
    await askSomething(page, "极限的定义是什么？");
    await page.locator(".ai-panel__send").click();
    await expect(page.locator(".ai-panel__queue")).toContainText("前面约 3 个请求", {
      timeout: 20_000,
    });
    await shot(page, "01-并发超限-排队中");
  } finally {
    await fixture.close();
  }
});

test("02 并发超限：算不出位次时只显示正在排队", async ({ page }) => {
  const fixture = await startSseFixture((h) => {
    h.send({ type: "queued", position: null });
    h.hold();
  });
  try {
    await openDoc(page, async () => {
      await wireSse(page, "**/api/v1/ai/spaces/demo/chat", fixture);
    });
    await askSomething(page, "导数怎么求？");
    await page.locator(".ai-panel__send").click();
    await expect(page.locator(".ai-panel__queue")).toContainText("正在排队", { timeout: 20_000 });
    await shot(page, "02-并发超限-正在排队");
  } finally {
    await fixture.close();
  }
});

test("03 上游全部不可用：503 人话提示", async ({ page }) => {
  await openDoc(page, async () => {
    await page.route("**/api/v1/ai/spaces/demo/chat", async (route) => {
      await route.fulfill({
        status: 503,
        contentType: "application/json",
        body: JSON.stringify({
          code: 50300,
          msg: "AI 服务暂时不可用，请稍后重试",
          trace_id: "shot-503",
        }),
      });
    });
  });
  await askSomething(page, "极限的定义是什么？");
  await page.locator(".ai-panel__send").click();
  await expect(page.locator(".ai-panel")).toContainText("AI 服务暂时不可用", { timeout: 15_000 });
  await shot(page, "03-上游不可用-服务暂时不可用");
});

test("04 检索为空：固定拒答模板", async ({ page }) => {
  await openDoc(page, async () => {
    await page.route("**/api/v1/ai/spaces/demo/chat", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "text/event-stream; charset=utf-8",
        body:
          'data: {"type":"delta","text":"本书未收录相关内容，无法回答"}\n\n' +
          'data: {"type":"done"}\n\n',
      });
    });
  });
  await askSomething(page, "量子色动力学里的渐近自由是什么？");
  await page.locator(".ai-panel__send").click();
  await expect(page.locator(".ai-panel")).toContainText("本书未收录相关内容", { timeout: 15_000 });
  await shot(page, "04-检索为空-拒答模板");
});

test("05 流中断：重试后仍失败，保留输入可重试", async ({ page }) => {
  // 必须**真正断开 socket**：route.fulfill 是正常 EOF，前端会当成
  // 「流自然结束」走成功路径，根本进不了中断态。两次尝试都断，
  // 触发 A9 的「静默重试一次后转终态」。
  const fixture = await startSseFixture((h) => {
    h.send({ type: "delta", text: "极限是指" });
    setTimeout(() => h.abort(), 150);
  });
  try {
    await openDoc(page, async () => {
      await wireSse(page, "**/api/v1/ai/spaces/demo/chat", fixture);
    });
    await askSomething(page, "极限的定义是什么？");
    await page.locator(".ai-panel__send").click();
    await expect(page.locator(".ai-panel__error")).toContainText("回答中断", { timeout: 25_000 });
    // A9：恰好两次（首发 + 静默重试 1 次），不多不少。
    expect(fixture.attempts()).toBe(2);
    await shot(page, "05-流中断-保留输入可重试");
  } finally {
    await fixture.close();
  }
});

test("06 弱网：整段一次性渲染", async ({ page }) => {
  await openDoc(page, async () => {
    await page.route("**/api/v1/ai/spaces/demo/chat", async (route) => {
      const text = "极限描述的是当自变量无限趋近某一点时，函数值所逼近的那个确定数值。";
      const frames = [...text].map((ch) => `data: ${JSON.stringify({ type: "delta", text: ch })}\n\n`);
      await route.fulfill({
        status: 200,
        contentType: "text/event-stream; charset=utf-8",
        body: frames.join("") + 'data: {"type":"done"}\n\n',
      });
    });
  });
  // 让浏览器自报 2g，触发 K5 的缓冲渲染分支。
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "connection", {
      value: { effectiveType: "2g", saveData: false },
      configurable: true,
    });
  });
  await page.reload();
  await expect(page.locator(".prose")).toBeVisible({ timeout: 20_000 });
  await askSomething(page, "极限的定义是什么？");
  await page.locator(".ai-panel__send").click();
  await expect(page.locator(".ai-panel")).toContainText("无限趋近", { timeout: 20_000 });
  await shot(page, "06-弱网-一次性渲染");
});

test("07 费曼本轮中断", async ({ page }) => {
  // 同上：必须真正断连，正常 EOF 会被当成本轮正常结束。
  const fixture = await startSseFixture((h) => {
    h.send({ type: "delta", text: "第一题" });
    setTimeout(() => h.abort(), 150);
  });
  try {
    await openDoc(page, async () => {
      await wireSse(page, "**/api/v1/ai/spaces/demo/feynman/turn", fixture);
    });
    await page.locator("[data-test='dock-feynman']").click();
    await page.locator(".feynman__start").click();
    await expect(page.locator(".feynman__error")).toBeVisible({ timeout: 25_000 });
    await shot(page, "07-费曼-本轮中断");
  } finally {
    await fixture.close();
  }
});

test("08 命题出题失败：降级为普通对话", async ({ page }) => {
  await openDoc(page, async () => {
    await page.route("**/api/v1/ai/spaces/demo/quiz", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "text/event-stream; charset=utf-8",
        body:
          'data: {"type":"degraded","notice":"本次出题没有成功，已改为普通讲解","text":"这一章讲的是极限的基本概念。"}\n\n' +
          'data: {"type":"done"}\n\n',
      });
    });
  });
  await page.locator("[data-test='dock-quiz']").click();
  await page.locator(".quiz-modal__choice").first().click();
  await page.locator(".quiz-modal__primary").click();
  await expect(page.locator(".quiz-modal__notice")).toBeVisible({ timeout: 20_000 });
  await shot(page, "08-命题失败-降级普通对话");
});

test("09 违规越权：403 人话提示", async ({ page }) => {
  await openDoc(page, async () => {
    await page.route("**/api/v1/highlights/spaces/demo/nodes/**", async (route) => {
      await route.fulfill({
        status: 403,
        contentType: "application/json",
        body: JSON.stringify({ code: 40300, msg: "没有访问该数据的权限", trace_id: "shot-403" }),
      });
    });
  });
  // 长按收藏触发一次被拒的写入。
  const para = page.locator(".prose p").first();
  await para.scrollIntoViewIfNeeded();
  await page.evaluate(() => {
    document.querySelector(".prose p")?.scrollIntoView({ block: "center" });
  });
  await page.waitForTimeout(300);
  const box = await para.boundingBox();
  await page.evaluate(
    async ({ px, py }) => {
      const t = document.elementFromPoint(px, py) as HTMLElement;
      const mk = (type: string) => {
        const touch = new Touch({ identifier: 1, target: t, clientX: px, clientY: py });
        return new TouchEvent(type, {
          bubbles: true,
          cancelable: true,
          touches: type === "touchend" ? [] : [touch],
          changedTouches: [touch],
        });
      };
      t.dispatchEvent(mk("touchstart"));
      await new Promise((r) => setTimeout(r, 750));
      t.dispatchEvent(mk("touchend"));
    },
    { px: box!.x + box!.width / 2, py: box!.y + 15 },
  );
  await expect(page.locator(".n-message")).toContainText("权限", { timeout: 15_000 });
  await shot(page, "09-越权-没有访问权限");
});

test("10 正常回答（对照）", async ({ page }) => {
  await openDoc(page, async () => {
    await page.route("**/api/v1/ai/spaces/demo/chat", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "text/event-stream; charset=utf-8",
        body:
          'data: {"type":"delta","text":"极限描述的是当项数无限增大时，数列趋近的那个确定值。"}\n\n' +
          'data: {"type":"done"}\n\n',
      });
    });
  });
  await askSomething(page, "极限的定义是什么？");
  await page.locator(".ai-panel__send").click();
  await expect(page.locator(".ai-panel")).toContainText("确定值", { timeout: 15_000 });
  await shot(page, "10-正常回答-对照");
});