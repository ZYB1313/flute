import { expect, test, type Locator, type Page, type Route } from "@playwright/test";

import { expectWideBasicLayout, expectWideScientificLayout } from "./calculator-layout";
import { installApiMocks } from "./mocks";

test.describe.configure({ timeout: 120_000 });

/**
 * 7 项反馈的平板门禁：真实 Chromium + 真实布局，覆盖 768–1080px 横竖屏。
 * 接口用页面级 route mock 固定，避免依赖线上模型或真实内容库。
 */
const TABLETS = [
  { name: "平板竖屏 768", viewport: { width: 768, height: 1024 } },
  { name: "平板竖屏 820", viewport: { width: 820, height: 1180 } },
  { name: "平板横屏 1024", viewport: { width: 1024, height: 768 } },
  { name: "平板横屏 1080", viewport: { width: 1080, height: 810 } },
] as const;

const LANDSCAPE_TABLETS = [
  { name: "横屏 1024×768（试用态）", viewport: { width: 1024, height: 768 } },
  { name: "横屏 1180×820（试用态）", viewport: { width: 1180, height: 820 } },
  { name: "横屏 1194×834（试用态）", viewport: { width: 1194, height: 834 } },
  { name: "横屏 1280×800（试用态）", viewport: { width: 1280, height: 800 } },
  { name: "横屏 1366×1024（试用态）", viewport: { width: 1366, height: 1024 } },
] as const;

function ok(data: unknown, status = 200) {
  return {
    status,
    contentType: "application/json",
    body: JSON.stringify({ code: 0, msg: "ok", data }),
  };
}

async function bodyOf(route: Route): Promise<Record<string, any>> {
  try {
    return (route.request().postDataJSON() as Record<string, any>) ?? {};
  } catch {
    return {};
  }
}

async function submitReaderLogin(page: Page): Promise<void> {
  for (let attempt = 0; attempt < 2; attempt += 1) {
    if (/^\/app(?:\/|$)/.test(new URL(page.url()).pathname)) return;
    await page.getByPlaceholder("you@example.com").fill("reader@example.com");
    await page.getByRole("button", { name: "获取验证码" }).click();
    await expect(page.getByPlaceholder("6 位数字")).toHaveValue("123456");
    await page.getByRole("button", { name: "登录" }).click();
    try {
      // 首次冷启动 Vite 会优化依赖并可能整页刷新，丢失刚填的表单；失败后重试一次。
      await page.waitForURL("**/app", { timeout: 30_000 });
      return;
    } catch (err) {
      if (attempt === 1) throw err;
      await page.waitForLoadState("domcontentloaded");
    }
  }
}

async function signInReader(page: Page): Promise<void> {
  await installApiMocks(page);
  await page.goto("/login");
  await submitReaderLogin(page);
  await expect(page.locator(".app-header")).toBeVisible();
  const skipNickname = page.locator('[data-test="nickname-skip"]');
  if (await skipNickname.isVisible().catch(() => false)) await skipNickname.click();
}

async function signInTrialReader(page: Page): Promise<void> {
  await installApiMocks(page);
  await page.route("**/api/v1/me/access", async (route) => {
    await route.fulfill(
      ok({
        state: "trial",
        trial_end: "2099-01-01T00:00:00Z",
        days_left: 4,
        day_index: 3,
        trial_days: 7,
        ai_used_today: 2,
        ai_limit: 50,
        data_expires_at: null,
        stats: { lines: 0, annotations: 0, ai_asks: 0 },
      }),
    );
  });
  await page.goto("/login");
  await submitReaderLogin(page);
  await expect(page.locator(".app-header")).toBeVisible();
  const skipNickname = page.locator('[data-test="nickname-skip"]');
  if (await skipNickname.isVisible().catch(() => false)) await skipNickname.click();
  await expect(page.locator('[data-test="trial-pill"]')).toBeVisible();
}

async function viewportOf(page: Page) {
  const size = page.viewportSize();
  if (!size) throw new Error("viewport missing");
  return size;
}

async function noPageOverflow(page: Page): Promise<void> {
  await expect
    .poll(async () =>
      page.evaluate(
        () =>
          Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) -
          window.innerWidth,
      ),
    )
    .toBeLessThanOrEqual(1);
}

async function boxInsideViewport(page: Page, locator: Locator) {
  await locator.scrollIntoViewIfNeeded();
  const box = await locator.boundingBox();
  expect(box, "element should have a rendered box").not.toBeNull();
  const vp = await viewportOf(page);
  expect(box!.x).toBeGreaterThanOrEqual(-1.5);
  expect(box!.y).toBeGreaterThanOrEqual(-1.5);
  expect(box!.x + box!.width).toBeLessThanOrEqual(vp.width + 1.5);
  expect(box!.y + box!.height).toBeLessThanOrEqual(vp.height + 1.5);
  return box!;
}

const PBL_SCENARIO =
  "光学测角仪在 $t\\in[0,3]$ 内工作，传感器读数 $u=1-\\cos t$。" +
  "读数很小时，角度反函数和补偿量会变得很敏感。请从定义域开始，逐步求出补偿量的右极限。";

function pblHead(act: number) {
  return {
    code: "demo",
    title: "测角仪补偿",
    hook: "读数很小时，补偿量会怎样？",
    question: "测角仪读数反函数补偿量的右极限",
    scenario_md: PBL_SCENARIO,
    subject: "高等数学",
    dimension: "model",
    dimension_label: "模型构建",
    difficulty: "standard",
    difficulty_label: "标准",
    lang: "zh",
    minutes: 20,
    tags: [],
    knowledge: [{ name: "反函数", brief: "单调函数才有反函数" }],
    source: null,
    active: { id: "run-1", act },
    last_completed: null,
    completed_count: 0,
    related: [],
    copyright_contact: "",
  };
}

const S1_LONG_PROMPT = Array.from(
  { length: 14 },
  (_, index) =>
    `第 ${index + 1} 段：先写出已知条件，确认余弦函数在区间内单调，再把读数关系变形。不要急着求极限，先保证定义域和反函数存在。`,
).join("\n\n");

function step1() {
  return {
    id: "s1",
    kind: "numeric",
    title: "第一步：确定定义域",
    prompt_md: S1_LONG_PROMPT,
    block_title: "先判断反函数存在",
    hint_levels: 4,
    fields: [{ id: "e", label: "区间上限", unit: "" }],
    locked: false,
    status: "open",
    attempts: 0,
    answer: null,
    hints: [],
    can_defer: false,
    success_md: "",
    answer_viewed: false,
    answer_md: "",
  };
}

function step2Open() {
  return {
    id: "s2",
    kind: "numeric",
    title: "第二步：写出补偿量",
    prompt_md: "把 $g(u)$ 与 $\\sin g(u)$ 代入补偿量，写出下一步要计算的式子。",
    block_title: "代入补偿量",
    hint_levels: 4,
    fields: [{ id: "e2", label: "系数", unit: "" }],
    locked: false,
    status: "open",
    attempts: 0,
    answer: null,
    hints: [],
    can_defer: false,
    success_md: "",
    answer_viewed: false,
    answer_md: "",
  };
}

function answerRun() {
  return {
    id: "run-1",
    status: "active",
    act: 3,
    prediction: "读数越小时补偿量会越来越大",
    self_ratings: {},
    thread: {
      intro: "把已知条件和关键变形排成一条能走通的思路。",
      cards: [],
      placed: [],
      excluded: [],
      pinned: [],
      checks: 0,
      passed: true,
      whys: [],
    },
    steps: [
      step1(),
      { id: "s2", title: "第二步：写出补偿量", block_title: "", locked: true },
      { id: "s3", title: "第三步：求右极限", block_title: "", locked: true },
    ],
    ready_to_deliver: false,
    delivery_prompt: "说说你是怎样得到这个结果的。",
    delivery: "",
    delivery_tier: null,
    help_count: 0,
    demo_ready: false,
    demo_after: 3,
    coach_log: [],
    completed_at: null,
    micro: pblHead(3),
    demo: null,
    prices: { step_answer: 2, step_check: 0, hint: 0, coach: 0 },
  };
}

function threadRun() {
  const titles = [
    "确认参数范围",
    "写出读数关系",
    "检查单调性",
    "判断反函数存在",
    "写出反函数记号",
    "定义补偿量",
    "代入反函数",
    "整理半角公式",
    "检查零读数极限",
    "判断右极限存在",
    "寻找等价变形",
    "核对符号方向",
    "连接前后步骤",
    "写出最后结论",
  ];
  return {
    id: "run-1",
    status: "active",
    act: 2,
    prediction: "读数越小时补偿量会越来越大",
    self_ratings: {},
    thread: {
      intro: "把下面这些卡片排成一条从条件走向结论的路线；用不上的卡先放到一边。",
      cards: titles.map((title, index) => ({
        id: `c${index + 1}`,
        title,
        detail:
          "这一张讲清一个必要环节：先把条件翻译成数学对象，再衔接前后卡片。" +
          "拖动卡片到页面边缘时，页面应当自动滚动，方便接近远处的落点。".repeat(2),
      })),
      placed: [],
      excluded: [],
      pinned: [],
      checks: 0,
      passed: false,
      whys: [],
    },
    steps: [],
    ready_to_deliver: false,
    delivery_prompt: "说说你是怎样得到这个结果的。",
    delivery: "",
    delivery_tier: null,
    help_count: 0,
    demo_ready: false,
    demo_after: 3,
    coach_log: [],
    completed_at: null,
    micro: pblHead(2),
    demo: null,
    prices: { step_answer: 2, step_check: 0, hint: 0, coach: 0 },
  };
}

async function installPblMocks(page: Page) {
  const state = {
    phase: "answer" as "answer" | "thread",
    run: answerRun() as Record<string, any>,
    answerCalls: 0,
    checkCalls: 0,
  };
  await page.route("**/api/v1/pbl/**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname.replace(/^\/api\/v1/, "");
    const method = req.method();
    const body = await bodyOf(route);
    if (method === "GET" && path === "/pbl/micros/demo") {
      await route.fulfill(ok(pblHead(Number(state.run.act))));
      return;
    }
    if (method === "GET" && path === "/pbl/sessions/run-1") {
      await route.fulfill(ok(state.run));
      return;
    }
    if (method === "POST" && path === "/pbl/sessions/run-1/steps/s1/answer") {
      state.answerCalls += 1;
      const steps = state.run.steps as Record<string, any>[];
      const target = steps.find((item) => item.id === "s1");
      if (target && !target.locked) {
        target.answer_viewed = true;
        target.answer_md = "**参考答案**\n\n- 区间上限：$t=3$\n- 读数关系：$u=1-\\cos t$";
      }
      await route.fulfill(
        ok({
          answer_md: target?.answer_md ?? "**参考答案**\n\n- 区间上限：$t=3$",
          credits: state.answerCalls === 1 ? 2 : 0,
          session: structuredClone(state.run),
        }),
      );
      return;
    }
    if (method === "POST" && path === "/pbl/sessions/run-1/steps/s1/check") {
      state.checkCalls += 1;
      const steps = state.run.steps as Record<string, any>[];
      const first = steps.find((item) => item.id === "s1");
      if (first) {
        first.status = "done";
        first.answer = body.answer ?? null;
        first.success_md = "定义域判断正确，继续写出补偿量。";
      }
      const second = steps.find((item) => item.id === "s2");
      if (second) Object.assign(second, step2Open());
      await route.fulfill(
        ok({
          verdict: "correct",
          passed: true,
          ask: "",
          wrong: [],
          tier: "",
          success_md: "定义域判断正确，继续写出补偿量。",
          can_defer: false,
          session: structuredClone(state.run),
        }),
      );
      return;
    }
    await route.fulfill({
      status: 404,
      contentType: "application/json",
      body: JSON.stringify({ code: 40400, msg: `未预期 PBL 接口 ${method} ${path}` }),
    });
  });
  return state;
}

const ADMIN_CHANNELS = [
  {
    id: "pbl-channel-a",
    name: "PBL 专用通道",
    provider: "test",
    model: "pbl-model-a",
    key_mask: "sk-****a",
    key_configured: true,
    weight: 10,
    tier: "paid",
    upstream_max_concurrency: 4,
    upstream_max_rpm: 120,
    upstream_max_tpm: 100000,
    health_score: 100,
    cooldown_until: null,
    success_count: 10,
    fail_count: 0,
    enabled: true,
    auto_disabled_reason: null,
    created_at: null,
  },
  {
    id: "pbl-channel-b",
    name: "备用免费通道",
    provider: "test",
    model: "pbl-model-b",
    key_mask: "sk-****b",
    key_configured: true,
    weight: 5,
    tier: "free",
    upstream_max_concurrency: 2,
    upstream_max_rpm: 60,
    upstream_max_tpm: 50000,
    health_score: 100,
    cooldown_until: null,
    success_count: 3,
    fail_count: 0,
    enabled: true,
    auto_disabled_reason: null,
    created_at: null,
  },
];

async function installAdminSettingsMocks(page: Page) {
  const items: { key: string; value: unknown }[] = [
    { key: "pbl_enabled", value: true },
    { key: "pbl_trial_enabled", value: true },
    { key: "pbl_ai_channel_id", value: "pbl-channel-a" },
    {
      key: "pbl_credit_prices",
      value: { step_answer: 2, step_check: 0, hint: 0, l4_demo: 3, path_review: 12, card_draft: 8 },
    },
    {
      key: "pbl_access_rules",
      value: { hint: { trial_allowed: true, trial_limit: -1 } },
    },
  ];
  let lastPut: Record<string, any> | null = null;
  await installApiMocks(page);
  await page.route("**/api/v1/admin/config", async (route) => {
    if (route.request().method() === "GET") {
      await route.fulfill(ok({ items: structuredClone(items), notice_board: {} }));
      return;
    }
    if (route.request().method() === "PUT") {
      const body = await bodyOf(route);
      const values = (body.values ?? {}) as Record<string, any>;
      lastPut = values;
      for (const [key, value] of Object.entries(values)) {
        const existing = items.find((item) => item.key === key);
        if (existing) existing.value = structuredClone(value);
        else items.push({ key, value: structuredClone(value) });
      }
      await route.fulfill(ok({ written: Object.keys(body.values ?? {}), public: {} }));
      return;
    }
    await route.fallback();
  });
  await page.route("**/api/v1/admin/channels", async (route) => {
    await route.fulfill(ok({ items: structuredClone(ADMIN_CHANNELS) }));
  });
  await page.route("**/api/v1/admin/pbl/meta", async (route) => {
    await route.fulfill(
      ok({
        format: "flute-pbl/1",
        subjects: [],
        dimensions: [],
        difficulties: [],
        langs: [],
        step_kinds: [],
        source_kinds: [],
        counts: { draft: 0, pending: 0, published: 0, archived: 0 },
        sources_pending: 0,
        cases_open: 0,
      }),
    );
  });
  await page.route("**/api/v1/admin/pbl/stats", async (route) => {
    await route.fulfill(
      ok({
        days: 30,
        learners: 0,
        funnel: [],
        metrics: [],
        thread: { first_pass: null, avg_checks: null },
        helps: [],
        credits: { demo: 0, demo_free: 0, review: 0 },
        micros: [],
        cases: [],
      }),
    );
  });
  return { getLastPut: () => lastPut };
}

async function signInAdmin(page: Page): Promise<void> {
  await page.goto("/admin/login");
  await page.getByPlaceholder("admin@example.com").fill("admin@example.com");
  await page.getByPlaceholder("管理员密码").fill("admin-secret");
  await page.getByRole("button", { name: "登录" }).click();
  await page.waitForURL("**/admin/config", { timeout: 60_000 });
}

async function installSolveMocks(page: Page): Promise<void> {
  const quota = { trial: false, limit: 5, practice_used: 0, correction_used: 0 };
  await page.route("**/api/v1/solve/**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname.replace(/^\/api\/v1/, "");
    const method = req.method();
    if (method === "GET" && path === "/solve/trial-quota") {
      await route.fulfill(ok(quota));
      return;
    }
    if (method === "GET" && path === "/solve/recent") {
      await route.fulfill(ok({ problems: [], attempts: [], error_items: [] }));
      return;
    }
    if (method === "POST" && path === "/solve/spaces/demo/generate") {
      await route.fulfill(
        ok({
          problem_id: "generated-1",
          title: "测角仪读数反函数补偿量的右极限",
          statement_md:
            "某光学测角仪在 $t\\in[0,3]$ 内工作，读数 $u=1-\\cos t$。求补偿量 $C(u)$ 在 $u\\to0^+$ 时的右极限。",
          opening_md:
            "先判断反函数的存在性：因为 $3$ 小于圆周率，余弦函数在 $[0,3]$ 上单调，因此反函数存在。",
          steps: [
            { ordinal: 1, kind: "key", step_md: "写出补偿量化为 $t$ 的式子" },
            { ordinal: 2, kind: "routine", step_md: "用半角公式整理" },
            { ordinal: 3, kind: "key", step_md: "代入等价无穷小求极限" },
          ],
          quota,
        }),
      );
      return;
    }
    if (method === "POST" && path === "/solve/spaces/demo/attempts") {
      await route.fulfill(ok({ attempt_id: "attempt-1", resumed: false }));
      return;
    }
    await route.fulfill({
      status: 404,
      contentType: "application/json",
      body: JSON.stringify({ code: 40400, msg: `未预期 Solve 接口 ${method} ${path}` }),
    });
  });
}

for (const { name, viewport } of TABLETS) {
  test.describe(`${name} · 7 项反馈验收`, () => {
    test.use({ viewport, hasTouch: true, isMobile: false });

    test("顶栏折叠渐隐伸缩、返回恢复、计算器拖动/模式/主题且无截断", async ({ page }) => {
      await signInReader(page);
      await noPageOverflow(page);
      const vp = await viewportOf(page);
      const header = page.locator(".app-header");
      const headerBox = await boxInsideViewport(page, header);
      expect(headerBox.x + headerBox.width).toBeLessThanOrEqual(vp.width + 1.5);
      expect(
        await header.evaluate((el) => el.scrollWidth <= el.clientWidth + 1),
        "header should not clip its own children",
      ).toBe(true);
      const nav = page.locator(".app-header__nav");
      expect(await nav.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
      for (const item of await page.locator(".app-header__nav-item:visible").all()) {
        await boxInsideViewport(page, item);
      }
      await boxInsideViewport(page, page.locator(".app-header__actions"));
      await expect(page.locator('[data-test="header-nav-read"]')).toHaveText("阅读");
      await expect(page.locator('[data-test="header-nav-read"]')).toBeVisible();
      await expect(page.locator('[data-test="header-nav-learn"]')).toHaveText("学习");
      await expect(page.locator('[data-test="header-nav-graph-tags"]')).toHaveText("图谱和标签");

      await page.evaluate(() => {
        const el = document.querySelector(".app-header__nav-stack")!;
        (window as any).__stackWidthTransitionRuns = 0;
        el.addEventListener("transitionrun", (event) => {
          if ((event as TransitionEvent).propertyName === "width") {
            (window as any).__stackWidthTransitionRuns += 1;
          }
        });
      });
      const learnStack = page.locator(".app-header__nav-stack");
      const foldedWidth = (await learnStack.boundingBox())!.width;
      const foldedClusterWidth = (await page.locator(".app-header__nav-cluster.is-current").boundingBox())!
        .width;
      expect(Math.abs(foldedWidth - foldedClusterWidth)).toBeLessThanOrEqual(1.5);
      await page.locator('[data-test="header-nav-learn"]').click();
      await expect(page).toHaveURL(/\/learning$/);
      await expect(page.locator('[data-test="header-nav-starred"]')).toBeVisible();
      await expect(page.locator('[data-test="header-nav-read"]')).toBeVisible();
      await expect(page.locator('[data-test="header-nav-highlights"]')).toBeVisible();
      // v3.1.2：学组容器宽度只跟随当前那套按钮（量 rect，不再被隐藏的最宽一套撑住）。
      // 切换时宽度以 420ms 缓入缓出过渡，所以最终宽度应等于展开后的 cluster 宽。
      await expect
        .poll(async () => {
          const stackBox = await learnStack.boundingBox();
          const curBox = await page.locator(".app-header__nav-cluster.is-current").boundingBox();
          return stackBox && curBox ? Math.abs(stackBox.width - curBox.width) : 99;
        })
        .toBeLessThanOrEqual(1.5);
      await expect
        .poll(async () => (await learnStack.boundingBox())!.width)
        .toBeGreaterThan(foldedWidth + 20);
      expect(
        await page.evaluate(() => (window as any).__stackWidthTransitionRuns),
      ).toBeGreaterThan(0);
      await expect(page.locator(".app-header__nav-cluster.is-current")).toHaveCount(1);
      await noPageOverflow(page);

      await page.locator('[data-test="header-nav-starred"]').click();
      await expect(page).toHaveURL(/\/starred$/);
      await expect(page.locator('[data-test="header-nav-highlights"]')).toBeVisible();
      await page.locator('[data-test="header-back"]').click();
      await expect(page).toHaveURL(/\/learning$/);
      await expect(page.locator('[data-test="header-nav-starred"]')).toBeVisible();
      // 展开「学习」后，始终保留的「阅读」按钮应能直接回到首页知识库阅读界面。
      await page.locator('[data-test="header-nav-read"]').click();
      await expect(page).toHaveURL(/\/app$/);
      await expect(page.locator('[data-test="header-nav-learn"]')).toHaveText("学习");
      await expect(page.locator('[data-test="header-nav-graph-tags"]')).toHaveText("图谱和标签");
      await expect(page.locator(".nav-swap-leave-active")).toHaveCount(0);
      await expect
        .poll(async () => Math.abs((await learnStack.boundingBox())!.width - foldedWidth))
        .toBeLessThanOrEqual(1.5);

      await page.goto("/app");
      await expect(page.locator(".app-header")).toBeVisible();
      const trigger = page.locator('[data-test="calc-trigger"]');
      await boxInsideViewport(page, trigger);
      await trigger.click();
      const panel = page.locator('[data-test="scientific-calculator"]');
      await expect(panel).toBeVisible();
      const initial = await boxInsideViewport(page, panel);
      // Issue 4：普通模式必须是基础键占满舞台，科学键区（DOM 第一子元素）
      // 收成 0 宽的第一列——修复前它占着 366px，键区被挤到 10px 宽并溢出面板。
      await expectWideBasicLayout(panel);
      const head = panel.locator(".pbl-float__head");
      const headBox = (await head.boundingBox())!;
      await page.mouse.move(headBox.x + 36, headBox.y + 22);
      await page.mouse.down();
      await page.mouse.move(headBox.x - 86, headBox.y + 42, { steps: 8 });
      await page.mouse.up();
      await expect
        .poll(async () => (await panel.boundingBox())?.x ?? 9999)
        .toBeLessThan(initial.x - 40);
      await boxInsideViewport(page, panel);

      await panel.locator('[data-test="calc-mode-scientific"]').click();
      await expect(panel.locator('[data-test="calc-scientific-keys"]')).toBeVisible();
      await expectWideScientificLayout(panel);
      for (const label of ["sin", "3", "0", ")", "="]) {
        await panel.locator(`[data-key="${label}"]`).click();
      }
      await expect(panel.locator('[data-test="calc-result"]')).toHaveText("0.5");

      const beforeTheme = await page.locator("html").getAttribute("data-theme");
      const beforeBg = await panel.evaluate((el) => getComputedStyle(el).backgroundColor);
      await page.locator(".app-header__icon-btn").first().click();
      await expect
        .poll(() => page.locator("html").getAttribute("data-theme"))
        .not.toBe(beforeTheme);
      // 主题切换使用 520ms 的 View Transition 铺开动画；等它结束再核对与截图。
      await page.waitForTimeout(700);
      const afterBg = await panel.evaluate((el) => getComputedStyle(el).backgroundColor);
      expect(afterBg).not.toBe(beforeBg);
      await expect(panel.locator('[data-test="calc-result"]')).toHaveText("0.5");
      if (viewport.width === 768 || viewport.width === 1024) {
        await page.screenshot({ path: `../screenshots/tablet-fixes-${viewport.width}-calculator.png` });
      }
      // 科学模式看完了再切回普通模式：等过渡落定后几何必须恢复（不是只在首次打开时对）。
      await panel.locator('[data-test="calc-mode-basic"]').click();
      await expectWideBasicLayout(panel);
      await boxInsideViewport(page, panel);
      await panel.locator('[data-test="scientific-calculator-close"]').click();
      await expect(panel).toBeHidden();
      await noPageOverflow(page);
    });

    test("PBL 悬浮面板可拖可折叠、看答案二次确认、下一输入框滚动与拖边滚动", async ({ page }) => {
      await signInReader(page);
      const state = await installPblMocks(page);
      await page.goto("/app/project/m/demo");
      await expect(page.locator(".micro__main")).toBeVisible({ timeout: 20_000 });
      await noPageOverflow(page);
      const vp = await viewportOf(page);
      const mainBox = await page.locator(".micro__main").boundingBox();
      expect(mainBox!.width).toBeGreaterThan(vp.width * 0.86);
      await expect(page.locator(".micro__rail")).toHaveCount(0);

      const scenarioButton = page.locator('[data-test="pbl-open-scenario"]');
      await scenarioButton.click();
      const scenario = page.locator('[data-test="pbl-floating-scenario"]');
      await expect(scenario).toBeVisible();
      const scenarioBefore = await boxInsideViewport(page, scenario);
      expect(
        await scenario.locator(".pbl-float__body").evaluate((el) => el.scrollHeight <= el.clientHeight + 1),
      ).toBe(true);
      const panelHead = (await scenario.locator(".pbl-float__head").boundingBox())!;
      await page.mouse.move(panelHead.x + 36, panelHead.y + 20);
      await page.mouse.down();
      await page.mouse.move(panelHead.x - 76, panelHead.y + 44, { steps: 8 });
      await page.mouse.up();
      await expect
        .poll(async () => (await scenario.boundingBox())?.x ?? 9999)
        .toBeLessThan(scenarioBefore.x - 40);
      const moved = await boxInsideViewport(page, scenario);
      const heightBefore = moved.height;
      await scenario.locator('[data-test="pbl-floating-scenario-collapse"]').click();
      await expect
        .poll(async () => (await scenario.boundingBox())?.height ?? heightBefore)
        .toBeLessThan(heightBefore - 30);
      await scenario.locator('[data-test="pbl-floating-scenario-collapse"]').click();
      await expect
        .poll(async () => (await scenario.boundingBox())?.height ?? 0)
        .toBeGreaterThanOrEqual(heightBefore - 1);
      if (viewport.width === 768 || viewport.width === 1024) {
        await page.screenshot({ path: `../screenshots/tablet-fixes-${viewport.width}-pbl-panel.png` });
      }
      await scenario.locator('[data-test="pbl-floating-scenario-close"]').click();
      await expect(scenario).toBeHidden();

      await page.locator('[data-test="pbl-open-coach"]').click();
      const coach = page.locator('[data-test="pbl-floating-coach"]');
      await expect(coach).toBeVisible();
      await boxInsideViewport(page, coach);
      await expect(coach.locator('[data-test="pbl-coach-input"]')).toBeVisible();
      await coach.locator('[data-test="pbl-floating-coach-close"]').click();

      const answerButton = page.locator('[data-test="pbl-answer-s1"]');
      await answerButton.click();
      await expect(page.locator('[data-test="pbl-answer-confirm-s1"]')).toBeVisible();
      expect(state.answerCalls).toBe(0);
      await page.locator('[data-test="pbl-answer-cancel-s1"]').click();
      await expect(page.locator('[data-test="pbl-answer-confirm-s1"]')).toBeHidden();
      expect(state.answerCalls).toBe(0);
      await answerButton.click();
      await expect(page.locator('[data-test="pbl-answer-confirm-s1"]')).toContainText("2 Credits");
      await page.locator('[data-test="pbl-answer-confirm-btn-s1"]').click();
      await expect(page.locator('[data-test="pbl-answer-md-s1"]')).toContainText("区间上限");
      expect(state.answerCalls).toBe(1);
      await expect(page.locator('[data-test="pbl-answer-s2"]')).toHaveCount(0);

      await page.locator('[data-test="pbl-field-e"]').fill("3");
      await page.locator('[data-test="pbl-check-step"]').click();
      const nextInput = page.locator('[data-step="s2"] [data-test="pbl-field-e2"]');
      await expect(nextInput).toBeVisible();
      expect(state.checkCalls).toBe(1);
      await expect
        .poll(async () => {
          const box = await nextInput.boundingBox();
          return box ? Math.abs(box.y + box.height / 2 - vp.height / 2) : 9999;
        })
        .toBeLessThan(vp.height * 0.35);
      await noPageOverflow(page);

      // 第二阶段：切到「理思路」，在真实滚动容器中把卡片拖到页面下边缘。
      state.phase = "thread";
      state.run = threadRun();
      await page.reload();
      await expect(page.locator(".canvas")).toBeVisible({ timeout: 20_000 });
      await noPageOverflow(page);
      const scroller = page.locator(".micro");
      await scroller.evaluate((el) => {
        el.scrollTop = 0;
      });
      const scrollMetrics = await scroller.evaluate((el) => ({
        height: el.clientHeight,
        content: el.scrollHeight,
      }));
      expect(scrollMetrics.content).toBeGreaterThan(scrollMetrics.height + 80);
      await page.evaluate(() => {
        const card = document.querySelector('[data-test="pbl-tray-c1"]');
        if (!card) throw new Error("tray card missing");
        const dt = new DataTransfer();
        card.dispatchEvent(
          new DragEvent("dragstart", {
            bubbles: true,
            cancelable: true,
            clientY: window.innerHeight - 8,
            dataTransfer: dt,
          }),
        );
        window.dispatchEvent(
          new DragEvent("dragover", {
            bubbles: true,
            cancelable: true,
            clientY: window.innerHeight - 8,
            dataTransfer: dt,
          }),
        );
      });
      await expect
        .poll(() => scroller.evaluate((el) => el.scrollTop), { timeout: 4_000 })
        .toBeGreaterThan(40);
      await page.evaluate(() => {
        document
          .querySelector('[data-test="pbl-tray-c1"]')
          ?.dispatchEvent(new DragEvent("dragend", { bubbles: true }));
      });
      await noPageOverflow(page);
    });

    test("管理员设置通道、逐项计费与试用权限，保存立即回填且无截断", async ({ page }) => {
      const mocks = await installAdminSettingsMocks(page);
      await signInAdmin(page);
      await page.goto("/admin/pbl");
      await expect(page.locator('[data-test="pbl-tab-settings"]')).toBeVisible({ timeout: 20_000 });
      await page.locator('[data-test="pbl-tab-settings"]').click();
      const settings = page.locator('[data-test="pbl-settings"]');
      await expect(settings).toBeVisible();
      await expect(page.locator('[data-test="pbl-settings-channel"]')).toHaveValue("pbl-channel-a");
      await noPageOverflow(page);
      const wrap = page.locator(".pblx-settings-table-wrap");
      expect(await wrap.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);

      await page.locator('[data-test="pbl-settings-channel"]').selectOption("pbl-channel-b");
      await page.locator('[data-test="pbl-settings-price-step_answer"]').fill("6");
      await page.locator('[data-test="pbl-settings-allowed-coach"]').uncheck();
      await page.locator('[data-test="pbl-settings-limit-coach"]').fill("4");
      await page.locator('[data-test="pbl-settings-trial-enabled"]').uncheck();
      const saveResponse = page.waitForResponse(
        (res) => res.url().endsWith("/api/v1/admin/config") && res.request().method() === "PUT",
      );
      await page.locator('[data-test="pbl-settings-save"]').click();
      await saveResponse;
      await expect(page.locator('[data-test="pbl-settings-saved"]')).toBeVisible();
      const sent = mocks.getLastPut();
      expect(sent?.pbl_ai_channel_id).toBe("pbl-channel-b");
      expect(sent?.pbl_trial_enabled).toBe(false);
      expect(sent?.pbl_credit_prices?.step_answer).toBe(6);
      expect(sent?.pbl_access_rules?.coach).toEqual({ trial_allowed: false, trial_limit: 4 });
      await expect(page.locator('[data-test="pbl-settings-channel"]')).toHaveValue("pbl-channel-b");
      await expect(page.locator('[data-test="pbl-settings-price-step_answer"]')).toHaveValue("6");
      await expect(page.locator('[data-test="pbl-settings-allowed-coach"]')).not.toBeChecked();
      await expect(page.locator('[data-test="pbl-settings-limit-coach"]')).toHaveValue("4");
      await page.locator('[data-test="pbl-settings-price-path_review"]').scrollIntoViewIfNeeded();
      await boxInsideViewport(page, page.locator('[data-test="pbl-settings-price-path_review"]'));
      await noPageOverflow(page);
      if (viewport.width === 768 || viewport.width === 1024) {
        await page.screenshot({ path: `../screenshots/tablet-fixes-${viewport.width}-admin-settings.png` });
      }
    });

    test("大题陪写：题干 → 开头引导 → 关键步，并告知一个关键步只写一个式子或一句话", async ({
      page,
    }) => {
      await signInReader(page);
      await installSolveMocks(page);
      await page.goto("/app/solve");
      await expect(page.locator('[data-test="solve-generate"]')).toBeVisible({ timeout: 20_000 });
      await page.locator('[data-test="solve-generate"]').click();
      await page.locator('[data-test="solve-pick-demo"]').click();
      const panel = page.locator('[data-test="solve-panel"]');
      await expect(panel).toBeVisible({ timeout: 20_000 });
      const order = await page.evaluate(() => {
        const statement = document.querySelector('[data-test="solve-statement"]');
        const opening = document.querySelector('[data-test="solve-opening"]');
        const steps = document.querySelector('[data-test="solve-steps"]');
        if (!statement || !opening || !steps) return { ok: false, why: "missing nodes" };
        return {
          ok:
            Boolean(
              statement.compareDocumentPosition(opening) & Node.DOCUMENT_POSITION_FOLLOWING,
            ) &&
            Boolean(opening.compareDocumentPosition(steps) & Node.DOCUMENT_POSITION_FOLLOWING),
          why: "order",
        };
      });
      expect(order).toEqual({ ok: true, why: "order" });
      await expect(page.locator('[data-test="solve-mode-card"]')).toContainText(
        "每个关键步骤只写一个式子或一句话",
      );
      await expect(page.locator('[data-test="solve-opening"]')).toContainText("先判断反函数的存在性");
      await boxInsideViewport(page, page.locator('[data-test="solve-opening"]'));
      await noPageOverflow(page);
      const content = panel.locator(".solve-panel__content");
      expect(await content.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
      if (viewport.width === 768 || viewport.width === 1024) {
        await page.screenshot({ path: `../screenshots/tablet-fixes-${viewport.width}-solve-opening.png` });
      }
    });
  });
}

for (const { name, viewport } of LANDSCAPE_TABLETS) {
  test.describe(`${name} · 横屏顶栏适配`, () => {
    test.use({ viewport, hasTouch: true, isMobile: false });

    test("阅读原按钮与合并按钮并存，试用倒计时下所有入口完整可见", async ({ page }) => {
      await signInTrialReader(page);
      await noPageOverflow(page);
      const vp = await viewportOf(page);
      const header = page.locator(".app-header");
      await boxInsideViewport(page, header);
      expect(await header.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
      const nav = page.locator(".app-header__nav");
      expect(await nav.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);

      const home = page.locator('[data-test="header-nav-read"]');
      await expect(home).toBeVisible();
      await expect(home).toHaveText("阅读");
      await expect(home).toHaveAttribute("data-active", "true");
      await expect(page.locator('[data-test="header-nav-learn"]')).toHaveText("学习");
      await expect(page.locator('[data-test="header-nav-graph-tags"]')).toHaveText("图谱和标签");
      await expect(page.locator('[data-test="trial-pill"]')).toBeVisible();
      for (const item of await page.locator(".app-header__nav-item").all()) {
        await boxInsideViewport(page, item);
      }
      await boxInsideViewport(page, page.locator(".app-header__actions"));

      await page.locator('[data-test="header-nav-learn"]').click();
      await expect(page).toHaveURL(/\/learning$/);
      await expect(page.locator('[data-test="header-nav-read"]')).toBeVisible();
      await expect(page.locator('[data-test="header-nav-starred"]')).toBeVisible();
      await expect(page.locator('[data-test="header-nav-highlights"]')).toBeVisible();
      await expect(page.locator(".nav-swap-leave-active")).toHaveCount(0);
      await noPageOverflow(page);
      await page.locator('[data-test="header-nav-read"]').click();
      await expect(page).toHaveURL(/\/app$/);
      await expect(page.locator('[data-test="header-nav-read"]')).toHaveAttribute("data-active", "true");
      await expect(page.locator('[data-test="header-nav-learn"]')).toBeVisible();
      await expect(page.locator(".nav-swap-leave-active")).toHaveCount(0);
      await expect(page.locator('[data-test="home-hero"]')).toBeVisible();
      await page.waitForTimeout(500);
      await page.screenshot({ path: `../screenshots/tablet-landscape-${vp.width}-nav.png` });
    });

    test("横屏内容区：PBL 悬浮面板、管理员设置与大题陪写均无截断", async ({ page }) => {
      await signInReader(page);
      const state = await installPblMocks(page);
      await page.goto("/app/project/m/demo");
      await expect(page.locator(".micro__main")).toBeVisible({ timeout: 20_000 });
      const vp = await viewportOf(page);
      const mainBox = await page.locator(".micro__main").boundingBox();
      // 第三幕的阅读列有意封顶 60rem（pbl-v230.spec.ts 同款契约），宽于
      // 1170px 的横屏里它不应无限拉长；未封顶时仍须占满 82% 视口。
      expect(mainBox!.width).toBeGreaterThan(Math.min(vp.width * 0.82, 960) - 2);
      expect(mainBox!.width).toBeLessThanOrEqual(962);
      await noPageOverflow(page);
      await page.locator('[data-test="pbl-open-scenario"]').click();
      const scenario = page.locator('[data-test="pbl-floating-scenario"]');
      await expect(scenario).toBeVisible();
      await boxInsideViewport(page, scenario);
      await scenario.locator('[data-test="pbl-floating-scenario-close"]').click();
      expect(state.answerCalls).toBe(0);

      await installAdminSettingsMocks(page);
      await signInAdmin(page);
      await page.goto("/admin/pbl");
      await expect(page.locator('[data-test="pbl-tab-settings"]')).toBeVisible({ timeout: 20_000 });
      await page.locator('[data-test="pbl-tab-settings"]').click();
      await expect(page.locator('[data-test="pbl-settings"]')).toBeVisible();
      await noPageOverflow(page);
      expect(
        await page
          .locator(".pblx-settings-table-wrap")
          .evaluate((el) => el.scrollWidth <= el.clientWidth + 1),
      ).toBe(true);

      await installSolveMocks(page);
      await page.goto("/app/solve");
      await expect(page.locator('[data-test="solve-generate"]')).toBeVisible({ timeout: 20_000 });
      await page.locator('[data-test="solve-generate"]').click();
      await page.locator('[data-test="solve-pick-demo"]').click();
      const solvePanel = page.locator('[data-test="solve-panel"]');
      await expect(solvePanel).toBeVisible({ timeout: 20_000 });
      await expect(solvePanel.locator('[data-test="solve-mode-card"]')).toContainText(
        "每个关键步骤只写一个式子或一句话",
      );
      await noPageOverflow(page);
      expect(
        await solvePanel
          .locator(".solve-panel__content")
          .evaluate((el) => el.scrollWidth <= el.clientWidth + 1),
      ).toBe(true);
    });
  });
}
