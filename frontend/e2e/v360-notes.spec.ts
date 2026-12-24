import { expect, test } from "@playwright/test";

import { installApiMocks, signInAsReader } from "./v350-helpers";

/** 我的笔记：自动保存、一键关联、AI 结果不动原文、互动模块在沙箱里运行。 */
test.use({ viewport: { width: 1440, height: 900 }, contextOptions: { reducedMotion: "reduce" } });

const ID = "77777777-7777-7777-7777-777777777777";
const LIMIT = "88888888-8888-8888-8888-888888888888";
const CHART = "99999999-9999-9999-9999-999999999999";

test("写、关联、解释、插入互动模块，原文只由用户改", async ({ page }) => {
  await installApiMocks(page);
  let body = "导数由极限定义。它刻画变化率。";
  let version = 1;
  const saves: string[] = [];
  const detail = () => ({
    id: ID, slug: "notes-x", title: "导数", body, body_sha256: `v${version}`, updated_at: null,
    links: body.includes("[[极限]]") ? [{ title: "极限", node_id: LIMIT }] : [], backlinks: [], ai_results: [],
  });
  const row = (id: string, title: string) => ({ id, title, excerpt: "", word_count: 1, backlink_count: 0, updated_at: null });
  await page.route("**/api/v1/notes**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname.replace(/^\/api\/v1\/notes/, "");
    const reply = (data: unknown) =>
      route.fulfill({ contentType: "application/json", body: JSON.stringify({ code: 0, msg: "ok", data }) });
    if (path === "") return reply({ slug: "notes-x", notes: [row(ID, "导数"), row(LIMIT, "极限")] });
    if (path.endsWith("/link-targets")) {
      return reply([{ node_id: LIMIT, title: "极限", slug: "notes-x", space_name: "我的笔记", own: true, reason: "正文里提到了", markup: "[[极限]]" }]);
    }
    if (path.endsWith("/ai")) {
      const sent = req.postDataJSON() as { action: string; level: number; text: string };
      const result = { id: "r1", action: sent.action, action_label: "解释", level: sent.level, level_label: "详细", source_text: sent.text, content: "变化有多快。", sources: [], created_at: null };
      const frames = [{ type: "delta", text: "变化" }, { type: "saved", result }, { type: "done" }];
      return route.fulfill({ contentType: "text/event-stream", body: frames.map((f) => `data: ${JSON.stringify(f)}\n\n`).join("") });
    }
    if (req.method() === "PUT") {
      const sent = req.postDataJSON() as { body: string; base_sha256: string };
      expect(sent.base_sha256).toBe(`v${version}`);
      body = sent.body;
      version += 1;
      saves.push(body);
    }
    return reply(detail());
  });
  const chart = {
    id: CHART, kind: "interactive_html", kind_label: "可交互模块", title: "斜率", status: "ready", credits_cost: 140,
    created_at: null, completed_at: null, question: "", answer_markdown: "", spec: { title: "斜率", html: "<b id=ok>能动</b>" },
  };
  await page.route("**/api/v1/ai/charts**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/frame")) {
      return route.fulfill({
        contentType: "text/html",
        headers: { "Content-Security-Policy": "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'" },
        body: '<script>addEventListener("message",function(e){document.open();document.write(e.data.fluteHtml);document.close()});parent.postMessage({fluteModule:"ready"},"*")</script>',
      });
    }
    if (route.request().method() === "POST") {
      return route.fulfill({ contentType: "text/event-stream", body: `data: ${JSON.stringify({ type: "done", chart })}\n\n` });
    }
    const data = path.endsWith("/meta")
      ? { enabled: true, price: 70, kinds: [], trial: null, interactive: { enabled: true, price: 140 } }
      : path.endsWith("/charts") ? [chart] : chart;
    return route.fulfill({ contentType: "application/json", body: JSON.stringify({ code: 0, msg: "ok", data }) });
  });

  await signInAsReader(page);
  await page.goto(`/app/notes/${ID}`);
  const area = page.locator('[data-test="note-body"]');
  await expect(area).toHaveValue("导数由极限定义。它刻画变化率。");

  await page.locator('[data-test="note-tab-links"]').click();
  await page.locator('[data-test="note-link-item"]').getByRole("button", { name: "关联" }).click();
  await expect(area).toHaveValue("导数由[[极限]]定义。它刻画变化率。");
  await expect.poll(() => saves.length).toBe(1);

  await page.getByRole("tab", { name: "AI" }).click();
  await area.evaluate((el: HTMLTextAreaElement) => {
    const at = el.value.indexOf("变化率");
    el.setSelectionRange(at, at + 3);
    el.dispatchEvent(new Event("select"));
  });
  await page.locator('[data-test="note-ai-level"]').fill("4");
  await page.locator('[data-test="note-ai-explain"]').click();
  await expect(page.locator('[data-test="note-ai-result"]')).toContainText("变化有多快");
  await expect(area).toHaveValue("导数由[[极限]]定义。它刻画变化率。");

  // 先看清价格，确认后才生成。
  await page.locator('[data-test="note-ai-interactive"]').click();
  await expect(page.locator(".nai__confirm")).toContainText("140 Credits");
  await page.locator('[data-test="note-ai-interactive-ok"]').click();
  const frame = page.locator(".nai__made iframe");
  await expect(frame).toHaveAttribute("sandbox", "allow-scripts");
  await expect(page.frameLocator(".nai__made iframe").locator("#ok")).toHaveText("能动");
  await page.locator('[data-test="note-module-insert"]').click();
  await expect(area).toHaveValue(new RegExp(`flute-module\\n${CHART} 斜率`));
  await page.locator('[data-test="note-module"]').getByRole("button", { name: "运行" }).click();
  await expect(page.frameLocator(".note-preview iframe").locator("#ok")).toHaveText("能动");
  await expect.poll(() => saves.length).toBe(2);
});
