import { expect, test, type Page, type Route } from "@playwright/test";

import { installApiMocks } from "./mocks";

/** v3.2.0 follow-up: chart pages scroll, thumbnails stay compact, and charts stay interactive. */
test.describe.configure({ timeout: 120_000 });

function ok(data: unknown, status = 200) {
  return {
    status,
    contentType: "application/json",
    body: JSON.stringify({ code: 0, msg: "ok", data }),
  };
}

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

function makeChart(index: number) {
  const id = `11111111-1111-4111-8111-${String(index + 1).padStart(12, "0")}`;
  return {
    id,
    kind: "function_plot",
    kind_label: "参数 / 函数图像",
    title: `拖动探针，读取抛物线上的点 ${index + 1}`,
    status: "ready",
    credits_cost: 70,
    created_at: `2026-12-${String((index % 20) + 1).padStart(2, "0")}T08:00:00Z`,
    completed_at: "2026-12-21T08:00:05Z",
    question: "参数 a 对二次函数图像有什么影响？",
    answer_markdown:
      "二次函数 $y=ax^2$ 的图像是抛物线。" +
      "当参数 $a$ 增大时，在相同的 $|x|$ 处，$|y|$ 变得更大，图像开口更窄。".repeat(12) +
      "所以最后一段回答可以把页面撑长。",
    spec: {
      title: `拖动探针，读取抛物线上的点 ${index + 1}`,
      summary: "比较 a=1 与 a=2 时抛物线开口的变化",
      expression: "a*x**2",
      formula: "y = a*x^2",
      x_label: "x",
      y_label: "y",
      x_min: -2,
      x_max: 2,
      y_min: -1,
      y_max: 10,
      parameter: { symbol: "a", min: 1, max: 2, step: 1, default: 1 },
      frames: [
        {
          value: 1,
          segments: [
            [
              [-2, 4],
              [-1, 1],
              [0, 0],
              [1, 1],
              [2, 4],
            ],
          ],
        },
        {
          value: 2,
          segments: [
            [
              [-2, 8],
              [-1, 2],
              [0, 0],
              [1, 2],
              [2, 8],
            ],
          ],
        },
      ],
      marks: [{ x: 1, label: "x=1" }],
    },
  };
}

async function installChartMocks(page: Page, charts: ReturnType<typeof makeChart>[]) {
  const byId = new Map(charts.map((chart) => [chart.id, chart]));
  await page.route("**/api/v1/ai/charts**", async (route: Route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname.replace(/^\/api\/v1/, "");
    if (req.method() === "GET" && path === "/ai/charts/meta") {
      await route.fulfill(
        ok({
          enabled: true,
          price: 70,
          kinds: [
            { value: "concept_map", label: "概念关系图" },
            { value: "comparison_table", label: "对比表" },
            { value: "flowchart", label: "分步流程图" },
            { value: "function_plot", label: "参数 / 函数图像" },
            { value: "geometry", label: "几何探索" },
          ],
        }),
      );
      return;
    }
    if (req.method() === "GET" && path === "/ai/charts") {
      await route.fulfill(ok(charts));
      return;
    }
    const detailMatch = path.match(/^\/ai\/charts\/([^/]+)$/);
    if (req.method() === "GET" && detailMatch) {
      const chart = byId.get(detailMatch[1]!);
      if (chart) {
        await route.fulfill(ok(chart));
        return;
      }
    }
    await route.fallback();
  });
}

test("我的图表总览可上下滚动；缩略图与卡片紧凑为多列网格", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 600 });
  await signInReader(page);
  const charts = Array.from({ length: 9 }, (_, index) => makeChart(index));
  await installChartMocks(page, charts);
  await page.goto("/app/charts");
  await expect(page.locator('[data-test="chart-card"]')).toHaveCount(9);

  const overview = page.locator(".mycharts");
  const scroll = await overview.evaluate((el) => ({
    overflowY: getComputedStyle(el).overflowY,
    scrollHeight: el.scrollHeight,
    clientHeight: el.clientHeight,
  }));
  expect(scroll.overflowY).toBe("auto");
  expect(scroll.scrollHeight).toBeGreaterThan(scroll.clientHeight + 120);
  await overview.hover();
  await page.mouse.wheel(0, 700);
  await expect.poll(() => overview.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);

  const layout = await page.locator('[data-test="chart-card"]').evaluateAll((cards) => {
    const first = cards[0]!.getBoundingClientRect();
    const thumb = cards[0]!.querySelector<HTMLElement>(".chart-card__thumb")!.getBoundingClientRect();
    return {
      cardWidth: first.width,
      thumbHeight: thumb.height,
      columns: cards.filter((card) => Math.abs(card.getBoundingClientRect().top - first.top) < 2)
        .length,
    };
  });
  expect(layout.cardWidth).toBeLessThanOrEqual(360);
  expect(layout.thumbHeight).toBeLessThanOrEqual(142);
  expect(layout.columns).toBeGreaterThanOrEqual(3);
});

test("单图详情可上下滚动、舞台紧凑，函数图探针可点击/拖动读数", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 600 });
  await signInReader(page);
  const chart = makeChart(0);
  await installChartMocks(page, [chart]);
  await page.goto(`/app/charts/${chart.id}`);
  await expect(page.locator(".chart-detail__head h1")).toContainText("拖动探针");
  await expect(page.locator(".chart-detail .fp__svg")).toBeVisible();

  const width = await page
    .locator(".chart-detail__inner")
    .evaluate((el) => el.getBoundingClientRect().width);
  expect(width).toBeLessThanOrEqual(942);
  const stageHeight = await page
    .locator(".chart-detail__stage")
    .evaluate((el) => el.getBoundingClientRect().height);
  expect(stageHeight).toBeLessThan(600);

  const probe = page.locator('[data-test="fp-probe"]');
  const readout = page.locator('[data-test="fp-probe-readout"]');
  await expect(probe).toBeVisible();
  await expect(readout).toContainText("x = 0 · y = 0");
  await probe.fill("1000");
  await expect(readout).toContainText("x = 2 · y = 4");

  // Click the drawn probe dot at x=2. The desktop SVG is letterboxed (wide
  // box, max-height cap), so only a CTM-based mapping keeps the dot under the
  // pointer and still reports x=2 instead of an unrelated x.
  const dot = page.locator('[data-test="fp-probe-dot"]');
  const dotBox = (await dot.boundingBox())!;
  await page.mouse.click(dotBox.x + dotBox.width / 2, dotBox.y + dotBox.height / 2);
  await expect(readout).toContainText("x = 2 · y = 4");

  const detail = page.locator(".chart-detail");
  const scroll = await detail.evaluate((el) => ({
    overflowY: getComputedStyle(el).overflowY,
    scrollHeight: el.scrollHeight,
    clientHeight: el.clientHeight,
  }));
  expect(scroll.overflowY).toBe("auto");
  expect(scroll.scrollHeight).toBeGreaterThan(scroll.clientHeight + 120);
  await page.locator(".chart-detail__answer").hover();
  await page.mouse.wheel(0, 900);
  await expect.poll(() => detail.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);
});
