import { expect, test, type Page, type Route } from "@playwright/test";

import { installApiMocks } from "./mocks";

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
  await page.getByRole("button", { name: "登录" }).click();
  await page.waitForURL("**/app", { timeout: 30_000 });
  await expect(page.locator(".app-header")).toBeVisible();
  const skip = page.locator('[data-test="nickname-skip"]');
  if (await skip.isVisible().catch(() => false)) await skip.click();
}

async function noHorizontalOverflow(page: Page): Promise<void> {
  await expect
    .poll(() =>
      page.evaluate(
        () =>
          Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) -
          window.innerWidth,
      ),
    )
    .toBeLessThanOrEqual(1);
}

test("v2.4.0 搜索从顶栏塑形到页面上中部，显示历史与猜你想找，不再全屏弹窗", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await signInReader(page);
  await page.evaluate(() =>
    localStorage.setItem("kbsite.search.recent", JSON.stringify(["导数", "贝叶斯公式"])),
  );
  await page.goto(`/s/demo/n/55555555-5555-5555-5555-555555555555`);
  await expect(page.locator('[data-search-trigger]')).toBeVisible();
  await page.route("**/api/v1/search**", async (route: Route) => {
    await new Promise((resolve) => setTimeout(resolve, 220));
    await route.fulfill(
      ok({
        items: [
          {
            id: "55555555-5555-5555-5555-555555555555",
            title: "极限与连续",
            path: "第一章 / 极限",
            snippet: "用 <mark>极限</mark> 描述函数靠近某一点时的趋势。",
            tags: ["数学"],
          },
        ],
        total: 1,
        page: 1,
        size: 20,
        took_ms: 8,
      }),
    );
  });
  const triggerBox = await page.locator("[data-search-trigger]").boundingBox();
  expect(triggerBox).not.toBeNull();
  await page.locator("[data-search-trigger]").click();
  const panel = page.locator(".palette-shell");
  const input = page.locator(".palette__input");
  await expect(panel).toBeVisible();
  await expect(input).toBeFocused();
  await page.waitForTimeout(360);
  const box = await panel.boundingBox();
  expect(box).not.toBeNull();
  expect(box!.width).toBeLessThanOrEqual(680.5);
  expect(box!.height).toBeLessThanOrEqual(522);
  expect(box!.x).toBeGreaterThan(100);
  expect(box!.y).toBeGreaterThan(50);
  expect(box!.y).toBeLessThan(130);
  expect(Math.abs(box!.x + box!.width / 2 - 720)).toBeLessThanOrEqual(1.5);
  await expect(page.locator(".n-modal-mask, .n-modal-body-wrapper")).toHaveCount(0);
  await expect(page.locator(".palette__section")).toContainText("搜索历史");
  await expect(page.locator(".palette__section")).toContainText("贝叶斯公式");

  await input.fill("极限");
  await expect(page.locator(".palette__searching")).toBeVisible();
  await expect(page.locator(".palette__guesses")).toContainText("猜你想找", { timeout: 5000 });
  await expect(page.locator(".palette__guesses")).toContainText("极限与连续");
  await expect(page.locator(".palette__results")).toContainText("共 1 条");
  await page.screenshot({ path: "../screenshots/v240-search.png" });

  await page.keyboard.press("Escape");
  await expect(panel).toBeHidden({ timeout: 3000 });
  await noHorizontalOverflow(page);
});

test("v2.4.0 待支付 Credits 订单可在二次确认后取消，说明每周次数与已付款风险", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await signInReader(page);
  let used = 1;
  let status = "pending";
  let cancelCalls = 0;
  const quota = () => ({
    limit: 3,
    used,
    remaining: Math.max(0, 3 - used),
    week_start: "2026-12-14",
    reset_at: "2026-12-21T00:00:00+08:00",
    timezone: "Asia/Shanghai",
  });
  const order = () => ({
    out_trade_no: "CR20261220TEST",
    status,
    credits: 5000,
    channel: "manual",
    amount: "9.90",
    product_id: "credits_5000",
    created_at: "2026-12-20T08:00:00Z",
    paid_at: null,
    cancelled_at: status === "cancelled" ? "2026-12-20T08:05:00Z" : null,
    expires_at: "2026-12-21T08:00:00Z",
    can_cancel: status === "pending",
  });
  await page.route("**/api/v1/shop/**", async (route: Route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname.replace(/^\/api\/v1/, "");
    if (req.method() === "GET" && path === "/shop/overview") {
      await route.fulfill(
        ok({
          wallet: {
            balance: 14870,
            granted_total: 15000,
            spent_total: 130,
            month_spent: 130,
            month_cap: 5000,
            month_remaining: 4870,
            credits_per_page: 10,
            pages_remaining: 1487,
            pages_month_remaining: 487,
          },
          rates: [],
          products: [],
          channels: { afdian: false, manual: true },
          manual: { qr_url: "", payee_name: "", notice: "" },
          notice: "",
          sales_paused: false,
          afdian_home_url: "",
          cancel_quota: quota(),
        }),
      );
      return;
    }
    if (req.method() === "GET" && path === "/shop/my-orders") {
      await route.fulfill(ok([order()]));
      return;
    }
    if (req.method() === "GET" && path === "/shop/transactions") {
      await route.fulfill(ok([]));
      return;
    }
    if (req.method() === "GET" && path.endsWith("/cancel-preview")) {
      await route.fulfill(
        ok({
          out_trade_no: "CR20261220TEST",
          status,
          channel: "manual",
          credits: 5000,
          amount: "9.90",
          title: "加量包 Ⅰ",
          can_cancel: status === "pending",
          already_cancelled: status === "cancelled",
          blocked_reason: null,
          will_consume_quota: status === "pending",
          requires_manual_review: true,
          cancel_quota: quota(),
        }),
      );
      return;
    }
    if (req.method() === "POST" && path.endsWith("/cancel")) {
      cancelCalls += 1;
      used += 1;
      status = "cancelled";
      await route.fulfill(
        ok({
          out_trade_no: "CR20261220TEST",
          status: "cancelled",
          cancelled_at: "2026-12-20T08:05:00Z",
          already_cancelled: false,
          cancel_quota: quota(),
        }),
      );
      return;
    }
    await route.fallback();
  });

  await page.goto("/subscription");
  await expect(page.locator('[data-test="topup-orders"]')).toContainText("待付款");
  await expect(page.locator('[data-test="topup-order-cancel"]')).toBeVisible();
  await page.locator('[data-test="topup-order-cancel"]').click();
  const dialog = page.locator('[data-test="cancel-order-dialog"]');
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText("本周还能取消 2 次");
  await expect(dialog).toContainText("每周最多 3 次，本周已成功取消 1 次");
  await expect(dialog).toContainText("这次确认后还剩 1 次");
  await expect(dialog).toContainText("每周一 00:00 恢复额度");
  await expect(dialog).toContainText("取消不会自动退款或入账");
  const confirm = page.locator('[data-test="cancel-order-confirm"]');
  await expect(confirm).toBeEnabled();
  await page.screenshot({ path: "../screenshots/v240-cancel-order.png" });
  await confirm.click();
  await expect(dialog).toBeHidden({ timeout: 5000 });
  expect(cancelCalls).toBe(1);
  await expect(page.locator('[data-test="topup-orders"]')).toContainText("已取消");
  await expect(page.locator('[data-test="topup-order-cancel"]')).toHaveCount(0);
  await noHorizontalOverflow(page);
});

test("v2.4.0 我的图表列表、缩略图、AI 文字绑定与交互详情在平板竖屏可用", async ({
  page,
}) => {
  await page.setViewportSize({ width: 768, height: 1024 });
  await signInReader(page);
  const chart = {
    id: "11111111-1111-4111-8111-111111111111",
    kind: "function_plot",
    kind_label: "参数 / 函数图像",
    title: "拖动参数，看抛物线怎么变",
    status: "ready",
    credits_cost: 70,
    created_at: "2026-12-20T08:00:00Z",
    completed_at: "2026-12-20T08:00:05Z",
    question: "参数 a 对二次函数图像有什么影响？",
    answer_markdown:
      "二次函数 $y=ax^2$ 的图像是抛物线。" +
      "当参数 $a$ 增大时，在相同的 $|x|$ 处，$|y|$ 变得更大。".repeat(8) +
      "所以开口更窄。",
    spec: {
      title: "拖动参数，看抛物线怎么变",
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
        { value: 1, segments: [[[-2, 4], [-1, 1], [0, 0], [1, 1], [2, 4]]] },
        { value: 2, segments: [[[-2, 8], [-1, 2], [0, 0], [1, 2], [2, 8]]] },
      ],
      marks: [{ x: 1, label: "x=1" }],
    },
  };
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
      await route.fulfill(ok([chart]));
      return;
    }
    if (req.method() === "GET" && path === `/ai/charts/${chart.id}`) {
      await route.fulfill(ok(chart));
      return;
    }
    await route.fallback();
  });

  await page.goto("/app/charts");
  await expect(page.getByRole("heading", { name: "我的图表", exact: true })).toBeVisible();
  await expect(page.locator('[data-test="chart-card"]')).toHaveCount(1);
  const card = page.locator('[data-test="chart-card"]');
  await expect(card).toContainText("拖动参数，看抛物线怎么变");
  await expect(card).toContainText("参数 / 函数图像");
  await expect(card).toContainText("生成这张图时的 AI 回答");
  await expect(card.locator("svg.fp__svg").first()).toBeVisible();
  await expect(card.locator(".chart-card__reply")).not.toContainText("所以开口更窄");
  await page.screenshot({ path: "../screenshots/v240-my-charts.png" });
  await card.getByRole("button", { name: "展开完整回答" }).click();
  await expect(card.locator(".chart-card__reply")).toContainText("所以开口更窄");
  await card.locator(".chart-card__title").click();
  await expect(page).toHaveURL(/\/app\/charts\/11111111/);
  await expect(page.locator(".chart-detail__head h1")).toHaveText("拖动参数，看抛物线怎么变");
  await expect(page.locator(".chart-detail .fp__svg")).toBeVisible();
  const detailChart = page.locator(".chart-detail");
  const range = detailChart.locator(".fp__range");
  await expect(range).toHaveValue("0");
  await range.fill("1");
  await expect(detailChart.locator(".fp__num")).toHaveText("2");
  await detailChart.locator(".fp__reset").click();
  await expect(detailChart.locator(".fp__num")).toHaveText("1");
  await expect(detailChart.locator(".chart-detail__answer")).toContainText("所以开口更窄");
  await page.screenshot({ path: "../screenshots/v240-chart-detail.png" });
  await noHorizontalOverflow(page);
});
