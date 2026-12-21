import { expect, test, type Page } from "@playwright/test";

import { installApiMocks } from "./mocks";

test.describe.configure({ timeout: 180_000 });

/**
 * 第二幕「理思路」多视口布局门禁（问题 5 / 9）。
 *
 * 用真实浏览器量几何：米色画布吃掉剩余高度、左侧备选卡一张一行、右侧思路卡
 * 竖向排开、整条思路在一屏内、连线随尺寸重画。不依赖真实后端或 AI。
 */

const VIEWPORTS = [
  { width: 1440, height: 900 },
  { width: 1280, height: 800 },
  { width: 1024, height: 768 },
  { width: 1080, height: 810 },
  { width: 820, height: 1180 },
  { width: 768, height: 1024 },
] as const;

const ALL_FIVE = ["base", "split", "pool", "ratio", "update"];
const FIRST_FOUR = ["base", "split", "pool", "ratio"];

const CARDS = [
  { id: "base", title: "从整体出发：一万个用户里有多少会违约", detail: "用 2% 换成人数" },
  { id: "split", title: "分别数出两类人里被标红的", detail: "违约者的 90%，正常者的 8%" },
  { id: "pool", title: "把所有标红的人加在一起", detail: "真违约的 + 被误标的" },
  { id: "ratio", title: "真违约的 ÷ 全部标红的", detail: "这才是问题要的概率" },
  { id: "update", title: "再查一次，重新估计", detail: "把刚得到的概率当成新起点" },
  { id: "acc", title: "直接用模型的 90%", detail: "抓得准就够了" },
];

function ok(data: unknown) {
  return {
    status: 200,
    contentType: "application/json",
    body: JSON.stringify({ code: 0, msg: "ok", data }),
  };
}

function pblHead() {
  return {
    code: "risk-flag",
    title: "被标红的人，真的会赖账吗？",
    hook: "模型能抓住 90% 的赖账者，可被它标红的人大多是冤枉的。",
    question: "一个人被标成「高风险」，他真的会违约的概率有多大？",
    scenario_md: "历史上大约 **2%** 的用户会违约。",
    subject: "概率统计",
    dimension_label: "理解",
    difficulty_label: "入门",
    minutes: 20,
    tags: ["贝叶斯"],
    knowledge: [
      {
        name: "贝叶斯公式",
        brief: "由「原因 → 结果」的概率反推「结果 → 原因」。",
      },
    ],
    step_count: 4,
    source: null,
    active: { id: "run-1", act: 2 },
    last_completed: null,
    completed_count: 0,
    related: [],
    copyright_contact: "",
  };
}

function threadRun(placed: string[]) {
  return {
    id: "run-1",
    status: "active",
    act: 2,
    prediction: "会更少",
    self_ratings: {},
    thread: {
      intro: "已知的是「违约的人多半被标红」，要问的是反过来的那句话。",
      cards: CARDS,
      placed,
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
    micro: pblHead(),
    demo: null,
    prices: { step_answer: 0, step_check: 0, hint: 0, coach: 0 },
  };
}

async function signInReader(page: Page): Promise<void> {
  await installApiMocks(page);
  await page.goto("/login");
  for (let attempt = 0; attempt < 2; attempt += 1) {
    if (/^\/app(?:\/|$)/.test(new URL(page.url()).pathname)) break;
    await page.getByPlaceholder("you@example.com").fill("reader@example.com");
    await page.getByRole("button", { name: "获取验证码" }).click();
    await expect(page.getByPlaceholder("6 位数字")).toHaveValue("123456");
    await page.getByRole("button", { name: "登录" }).click();
    try {
      await page.waitForURL("**/app", { timeout: 30_000 });
    } catch (err) {
      if (attempt === 1) throw err;
    }
  }
  await expect(page.locator(".app-header")).toBeVisible();
  const skipNickname = page.locator('[data-test="nickname-skip"]');
  if (await skipNickname.isVisible().catch(() => false)) await skipNickname.click();
}

async function installThreadMocks(
  page: Page,
  state: { run: Record<string, any> },
): Promise<void> {
  await page.route("**/api/v1/pbl/**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname.replace(/^\/api\/v1/, "");
    if (req.method() === "GET" && path === "/pbl/micros/risk-flag") {
      await route.fulfill(ok(pblHead()));
      return;
    }
    if (req.method() === "GET" && path === "/pbl/sessions/run-1") {
      await route.fulfill(ok(state.run));
      return;
    }
    await route.fulfill({
      status: 404,
      contentType: "application/json",
      body: JSON.stringify({ code: 40400, msg: `未预期 PBL 接口 ${req.method()} ${path}` }),
    });
  });
}

type Box = { x: number; y: number; width: number; height: number; right: number; bottom: number };
type CardBox = Box & { test: string; row: string | null; col: string | null };

async function measure(page: Page) {
  await page.evaluate(() => document.fonts.ready);
  return page.evaluate(() => {
    const rect = (el: Element): Box => {
      const r = el.getBoundingClientRect();
      return { x: r.x, y: r.y, width: r.width, height: r.height, right: r.right, bottom: r.bottom };
    };
    const micro = document.querySelector<HTMLElement>(".micro")!;
    const canvas = document.querySelector<HTMLElement>(".canvas")!;
    const line = document.querySelector<HTMLElement>(".canvas__line")!;
    const tray = document.querySelector<HTMLElement>(".canvas__tray")!;
    const aside = document.querySelector<HTMLElement>(".canvas__aside");
    const check = document.querySelector<HTMLElement>('[data-test="pbl-check-thread"]')!;
    const flow = document.querySelector<HTMLElement>('[data-test="pbl-thread-line"]')!;
    const card = (el: HTMLElement): CardBox => ({
      ...rect(el),
      test: el.getAttribute("data-test") ?? "",
      row: el.closest(".canvas__step")?.getAttribute("data-row") ?? null,
      col: el.closest(".canvas__step")?.getAttribute("data-col") ?? null,
    });
    const placed = Array.from(
      document.querySelectorAll<HTMLElement>('[data-test^="pbl-placed-"]'),
    ).map(card);
    const trayCards = Array.from(
      document.querySelectorAll<HTMLElement>('[data-test^="pbl-tray-"]'),
    ).map(card);
    const textEls = Array.from(
      document.querySelectorAll<HTMLElement>(".canvas__text strong, .canvas__text small"),
    );
    const linkDs = Array.from(document.querySelectorAll(".canvas__link")).map(
      (el) => el.getAttribute("d") ?? "",
    );
    const microRect = rect(micro);
    return {
      viewport: { width: window.innerWidth, height: window.innerHeight },
      micro: {
        clientWidth: micro.clientWidth,
        clientHeight: micro.clientHeight,
        scrollWidth: micro.scrollWidth,
        scrollHeight: micro.scrollHeight,
        scrollTop: micro.scrollTop,
        rect: microRect,
      },
      canvas: rect(canvas),
      line: rect(line),
      tray: rect(tray),
      aside: aside ? rect(aside) : null,
      check: rect(check),
      placed,
      trayCards,
      linkDs,
      rail: canvas.classList.contains("canvas--rail"),
      flexGrow: getComputedStyle(canvas).flexGrow,
      trayColumnCount: getComputedStyle(tray).gridTemplateColumns.split(" ").filter(Boolean).length,
      flowColumnCount: getComputedStyle(flow).gridTemplateColumns.split(" ").filter(Boolean).length,
      clippedText: textEls
        .filter((el) => el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1)
        .map((el) => el.textContent),
      text: textEls.map((el) => el.textContent),
      docScrollWidth: document.documentElement.scrollWidth,
      docScrollHeight: document.documentElement.scrollHeight,
    };
  });
}

function expectVerticalGeometry(m: Awaited<ReturnType<typeof measure>>, label: string) {
  expect(m.rail, `${label}: canvas--rail`).toBe(true);
  expect(m.tray.right, `${label}: 备选卡在左栏`).toBeLessThan(m.line.x + 1);
  expect(m.trayColumnCount, `${label}: 备选卡单列`).toBe(1);
  expect(m.flowColumnCount, `${label}: 思路线单列`).toBe(1);
  expect(m.placed.length, `${label}: 已放置卡数量`).toBeGreaterThan(0);
  for (let i = 0; i < m.placed.length; i += 1) {
    expect(m.placed[i].col, `${label}: 第 ${i + 1} 张在第 1 列`).toBe("0");
    expect(m.placed[i].row, `${label}: 第 ${i + 1} 张的 data-row`).toBe(String(i));
    expect(m.placed[i].x, `${label}: 第 ${i + 1} 张左边对齐`).toBeCloseTo(m.placed[0].x, 0);
    if (i > 0) {
      expect(m.placed[i].y, `${label}: 第 ${i + 1} 张在上一张下方`).toBeGreaterThan(
        m.placed[i - 1].bottom - 1,
      );
    }
  }
  expect(m.linkDs.length, `${label}: 相邻卡连线数量`).toBe(m.placed.length - 1);
  expect(m.linkDs.every((d) => d.length > 0), `${label}: 连线路径已量出`).toBe(true);
  expect(m.clippedText, `${label}: 卡片文字不得截断`).toEqual([]);
  expect(m.text, `${label}: 全文仍在 DOM`).toContain(CARDS[0].title);
  expect(m.text, `${label}: 全文仍在 DOM`).toContain(CARDS[0].detail);
  for (let i = 1; i < m.trayCards.length; i += 1) {
    expect(m.trayCards[i].x, `${label}: 备选卡左边对齐`).toBeCloseTo(m.trayCards[0].x, 0);
    expect(m.trayCards[i].y, `${label}: 备选卡一张一行`).toBeGreaterThan(
      m.trayCards[i - 1].bottom - 1,
    );
  }
  // 无横向溢出；米色画布是主区里吃剩余高度的 flex 子项，按钮紧跟在画布下。
  expect(m.micro.scrollWidth, `${label}: .micro 无横向溢出`).toBeLessThanOrEqual(
    m.micro.clientWidth + 1,
  );
  expect(m.docScrollWidth, `${label}: 页面无横向溢出`).toBeLessThanOrEqual(m.viewport.width + 1);
  expect(m.flexGrow, `${label}: 画布 flex-grow`).toBe("1");
  expect(m.canvas.right, `${label}: 画布不出视口`).toBeLessThanOrEqual(m.viewport.width + 1);
  expect(m.check.bottom, `${label}: 检查按钮在屏内`).toBeLessThanOrEqual(m.viewport.height + 1);
  expect(m.micro.rect.bottom - m.check.bottom, `${label}: 按钮下方只有微内边距`).toBeLessThan(24);
}

function expectFits(m: Awaited<ReturnType<typeof measure>>, label: string) {
  expect(m.micro.scrollTop, `${label}: 初始未滚动`).toBe(0);
  expect(m.micro.scrollHeight, `${label}: 整条思路一屏可见，.micro 不滚动`).toBeLessThanOrEqual(
    m.micro.clientHeight + 1,
  );
  expect(m.micro.rect.height, `${label}: .micro 吃满主区`).toBeGreaterThan(m.viewport.height - 160);
  expect(m.canvas.height, `${label}: 米色画布占主区高度大头`).toBeGreaterThan(
    m.micro.clientHeight * 0.55,
  );
}

test("五个视口：左备选 / 右竖排 / 画布吃满高度 / 整条思路一屏", async ({ page }) => {
  await signInReader(page);
  const state = { run: threadRun(ALL_FIVE) };
  await installThreadMocks(page, state);

  const rows: string[] = [];
  for (const vp of VIEWPORTS) {
    await test.step(`${vp.width}×${vp.height}`, async () => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.goto("/app/project/m/risk-flag");
      await expect(page.locator(".canvas--rail")).toBeVisible({ timeout: 20_000 });
      await expect(page.locator('[data-test="pbl-placed-update"]')).toBeVisible();
      const label = `${vp.width}×${vp.height}`;
      const m = await measure(page);
      expectVerticalGeometry(m, label);
      expectFits(m, label);
      expect(m.placed.length, `${label}: 5 张思路卡`).toBe(5);
      expect(m.trayCards.length, `${label}: 1 张备选卡`).toBe(1);
      rows.push(
        `${label}: canvas=${Math.round(m.canvas.height)}×${Math.round(m.canvas.width)} ` +
          `micro=${m.micro.clientHeight}/${m.micro.scrollHeight} ` +
          `checkBottom=${Math.round(m.check.bottom)}`,
      );
      await page.screenshot({ path: `../screenshots/pbl-thread-${vp.width}x${vp.height}.png` });
    });
  }
  console.log(rows.join("\n"));
});

test("Fig6 的四张思路卡：左栏两张备选卡一张一行，同样一屏", async ({ page }) => {
  await signInReader(page);
  const state = { run: threadRun(FIRST_FOUR) };
  await installThreadMocks(page, state);
  for (const vp of [
    { width: 1440, height: 900 },
    { width: 1024, height: 768 },
    { width: 768, height: 1024 },
  ]) {
    await test.step(`${vp.width}×${vp.height}`, async () => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.goto("/app/project/m/risk-flag");
      await expect(page.locator(".canvas--rail")).toBeVisible({ timeout: 20_000 });
      const label = `${vp.width}×${vp.height} (4 placed)`;
      const m = await measure(page);
      expectVerticalGeometry(m, label);
      expectFits(m, label);
      expect(m.placed.length, `${label}: 4 张思路卡`).toBe(4);
      expect(m.trayCards.length, `${label}: 2 张备选卡`).toBe(2);
      // 备选卡同一 x、上下排开（不是并排的两列）。
      expect(m.trayCards[1].x).toBeCloseTo(m.trayCards[0].x, 0);
      expect(m.trayCards[1].y).toBeGreaterThanOrEqual(m.trayCards[0].bottom - 1);
    });
  }
});

test("不刷新页面切换横竖屏：重排为竖排并重画连线，仍一屏", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await signInReader(page);
  const state = { run: threadRun(ALL_FIVE) };
  await installThreadMocks(page, state);
  await page.goto("/app/project/m/risk-flag");
  await expect(page.locator(".canvas--rail")).toBeVisible({ timeout: 20_000 });
  await expect(page.locator('[data-test="pbl-placed-update"]')).toBeVisible();
  const landscape = await measure(page);
  expectVerticalGeometry(landscape, "1024×768");
  expectFits(landscape, "1024×768");

  await page.setViewportSize({ width: 768, height: 1024 });
  await expect
    .poll(async () => (await measure(page)).canvas.width, { timeout: 5_000 })
    .toBeLessThan(760);
  await expect
    .poll(async () => (await measure(page)).linkDs[0], { timeout: 5_000 })
    .not.toBe(landscape.linkDs[0]);
  const portrait = await measure(page);
  expectVerticalGeometry(portrait, "1024×768 → 768×1024");
  expectFits(portrait, "1024×768 → 768×1024");
  expect(portrait.placed.length).toBe(5);
  await page.screenshot({ path: "../screenshots/pbl-thread-orientation-768x1024.png" });
});
