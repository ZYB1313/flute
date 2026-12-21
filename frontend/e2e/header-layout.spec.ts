import { expect, test, type Page } from "@playwright/test";

import { ADMIN_USER, installApiMocks } from "./mocks";

/**
 * v3.1.2 · 顶栏宽度 / 按钮位置 / 动效回归（真实 Chromium + 真实布局）。
 *
 * 覆盖三张问题截图对应的几何：
 *  1. 学组三套按钮叠在一个网格里时，容器宽度曾被最宽的隐藏一套撑住（学组右侧大片空白）。
 *     现在 `.app-header__nav-stack` 的宽度只跟随 `.is-current`，切换时 420ms 缓入缓出。
 *  2. 高亮块曾用 offsetLeft 量位置：切换过渡中 cluster 还带 translateY(3px)，
 *     它会临时成为 offsetParent，offsetLeft 变 0 → 高亮块停在学/阅读处。
 *     现在用 getBoundingClientRect + nav.scrollLeft 量，过渡中/结束后都对齐。
 *  3. 981–1300px 单行放不下试用/余额/管理员徽标，右侧按钮被 #app{overflow:hidden} 裁掉。
 *     现在品牌名可收缩省略、≤1360px 导航独占第二行，全宽度无溢出。
 */

test.describe.configure({ timeout: 180_000 });

const WIDTHS = [1920, 1600, 1440, 1366, 1280, 1180, 1080, 1024, 980, 820, 768] as const;

function ok(data: unknown) {
  return {
    status: 200,
    contentType: "application/json",
    body: JSON.stringify({ code: 0, msg: "ok", data }),
  };
}

const TRIAL_ACCESS = {
  state: "trial",
  trial_end: "2099-01-01T00:00:00Z",
  days_left: 4,
  day_index: 3,
  trial_days: 7,
  ai_used_today: 2,
  ai_limit: 50,
  data_expires_at: null,
  stats: { lines: 0, annotations: 0, ai_asks: 0 },
};

const SHOP_OVERVIEW = {
  wallet: {
    balance: 14870,
    granted_total: 0,
    spent_total: 0,
    month_spent: 0,
    month_cap: 0,
    month_remaining: 0,
    credits_per_page: 1,
    pages_remaining: 14870,
    pages_month_remaining: 0,
  },
  rates: [],
  products: [],
  channels: { afdian: false, manual: false },
  manual: { qr_url: "", payee_name: "", notice: "" },
  notice: "",
  sales_paused: false,
  afdian_home_url: "",
  cancel_quota: {
    limit: 0,
    used: 0,
    remaining: 0,
    week_start: "",
    reset_at: "",
    timezone: "UTC",
  },
};

async function installHeaderMocks(page: Page, admin = false): Promise<void> {
  await installApiMocks(page);
  // installed after the catch-all → these take priority (Playwright routes are LIFO).
  await page.route("**/api/v1/me/access", (route) => route.fulfill(ok(TRIAL_ACCESS)));
  await page.route("**/api/v1/shop/overview", (route) => route.fulfill(ok(SHOP_OVERVIEW)));
  if (admin) {
    const session = {
      access_token: "access-admin",
      refresh_token: "refresh-admin",
      token_type: "bearer",
      expires_in: 900,
      user: ADMIN_USER,
    };
    await page.route("**/api/v1/auth/login", (route) => route.fulfill(ok(session)));
    await page.route("**/api/v1/auth/me", (route) => route.fulfill(ok(ADMIN_USER)));
    await page.route("**/api/v1/auth/refresh", (route) => route.fulfill(ok(session)));
  }
}

async function signIn(page: Page, admin = false): Promise<void> {
  await installHeaderMocks(page, admin);
  await page.goto("/login");
  await page.getByPlaceholder("you@example.com").fill(admin ? "admin@example.com" : "reader@example.com");
  await page.getByRole("button", { name: "获取验证码" }).click();
  await expect(page.getByPlaceholder("6 位数字")).toHaveValue("123456");
  await page.getByRole("button", { name: "登录" }).click();
  await page.waitForURL("**/app", { timeout: 60_000 });
  await expect(page.locator(".app-header")).toBeVisible();
  const skip = page.locator('[data-test="nickname-skip"]');
  if (await skip.isVisible().catch(() => false)) await skip.click();
  // 顶栏最宽的真实状态：试用药丸 + Credits 徽标都在（异步出现，等它们挂上再量）。
  await expect(page.locator('[data-test="trial-pill"]')).toBeVisible();
  await expect(page.locator('[data-test="header-credits"]')).toBeVisible();
}

type Box = { left: number; right: number; top: number; bottom: number; width: number; height: number };
type ControlBox = Box & { sel: string };
type ActionKid = Box & { text: string; cls: string };
type NavItemBox = Box & { text: string };
type HeaderMetrics = {
  vw: number;
  clientW: number;
  scrollW: number;
  docScrollW: number;
  controls: ControlBox[];
  actionKids: ActionKid[];
  navItems: NavItemBox[];
};

async function headerMetrics(page: Page): Promise<HeaderMetrics> {
  return page.evaluate(() => {
    const header = document.querySelector<HTMLElement>(".app-header")!;
    const box = (el: Element) => {
      const r = el.getBoundingClientRect();
      return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height };
    };
    const controls = [
      '[data-test="header-fullscreen-left"]',
      ".app-header__brand",
      ".app-header__back",
      ".app-header__nav",
      ".app-header__search",
      ".app-header__actions",
      '[data-test="header-fullscreen-right"]',
    ]
      .map((sel) => {
        const el = header.querySelector<HTMLElement>(sel);
        return el ? { sel, ...box(el) } : null;
      })
      .filter((v): v is NonNullable<typeof v> => v !== null);
    const shown = (el: HTMLElement) => {
      const s = getComputedStyle(el);
      return s.display !== "none" && s.visibility !== "hidden" && el.getClientRects().length > 0;
    };
    const actionKids = [...header.querySelectorAll<HTMLElement>(".app-header__actions > *")]
      .filter(shown)
      .map((el) => ({
        cls: typeof el.className === "string" ? el.className : "",
        text: (el.textContent ?? "").trim().slice(0, 16),
        ...box(el),
      }));
    const navItems = [...header.querySelectorAll<HTMLElement>(".app-header__nav-item")]
      .filter((el) => getComputedStyle(el).visibility !== "hidden")
      .map((el) => ({ text: (el.textContent ?? "").trim(), ...box(el) }));
    return {
      vw: window.innerWidth,
      clientW: header.clientWidth,
      scrollW: header.scrollWidth,
      docScrollW: document.documentElement.scrollWidth,
      controls,
      actionKids,
      navItems,
    };
  });
}

function expectNoHeaderOverflow(m: HeaderMetrics, width: number): void {
  expect(m.vw, `viewport width at ${width}`).toBe(width);
  expect(m.scrollW, `header scrollWidth at ${width}`).toBeLessThanOrEqual(m.clientW + 1);
  expect(m.docScrollW, `document scrollWidth at ${width}`).toBeLessThanOrEqual(m.vw + 1);
  for (const c of m.controls) {
    expect(c.left, `${c.sel} left at ${width}`).toBeGreaterThanOrEqual(-1);
    expect(c.right, `${c.sel} right at ${width}`).toBeLessThanOrEqual(m.vw + 1);
  }
  for (const k of m.actionKids) {
    expect(k.left, `action "${k.text}" left at ${width}`).toBeGreaterThanOrEqual(-1);
    expect(k.right, `action "${k.text}" right at ${width}`).toBeLessThanOrEqual(m.vw + 1);
  }
  for (const n of m.navItems) {
    expect(n.left, `nav "${n.text}" left at ${width}`).toBeGreaterThanOrEqual(-1);
    expect(n.right, `nav "${n.text}" right at ${width}`).toBeLessThanOrEqual(m.vw + 1);
  }
}

for (const touch of [false, true] as const) {
  test.describe(`顶栏布局 · ${touch ? "触摸" : "鼠标"}`, () => {
    test.use({ hasTouch: touch, isMobile: false });

    test("1920→768 全宽度：试用+余额常驻时无溢出，长站点标题也不挤出控件", async ({ page }) => {
      await signIn(page);

      for (const width of WIDTHS) {
        await page.setViewportSize({ width, height: 900 });
        await page.waitForTimeout(60);
        expectNoHeaderOverflow(await headerMetrics(page), width);
      }

      // 真实部署可配 VITE_APP_TITLE（品牌名最长 16rem）。直接改 DOM 文字走同一条
      // 布局路径；flex:0 1 auto + min-width:0 应把标题压成省略号，而不是撑破顶栏。
      await page.evaluate(() => {
        const title = document.querySelector<HTMLElement>(".app-header__title");
        if (title) title.textContent = "数学建模与人工智能陪练知识库工作台";
      });
      for (const width of WIDTHS) {
        await page.setViewportSize({ width, height: 900 });
        await page.waitForTimeout(60);
        expectNoHeaderOverflow(await headerMetrics(page), width);
      }
    });

    test("管理员徽标 + 长标题 + 试用 + 余额同时在顶栏也不溢出", async ({ page }) => {
      await signIn(page, true);
      await expect(page.locator(".app-header__actions")).toContainText("管理员");
      await expect(page.locator('[data-test="trial-pill"]')).toBeVisible();
      await expect(page.locator('[data-test="header-credits"]')).toBeVisible();
      await page.evaluate(() => {
        const title = document.querySelector<HTMLElement>(".app-header__title");
        if (title) title.textContent = "数学建模与人工智能陪练知识库工作台";
      });
      for (const width of WIDTHS) {
        await page.setViewportSize({ width, height: 900 });
        await page.waitForTimeout(60);
        expectNoHeaderOverflow(await headerMetrics(page), width);
      }
    });
  });
}

test.describe("顶栏几何与动效", () => {
  test("学组容器宽度只跟随当前按钮（无死空白），切换时 420ms 缓入缓出", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await signIn(page);

    const stack = page.locator(".app-header__nav-stack");
    const currentCluster = page.locator(".app-header__nav-cluster.is-current");

    const checkHug = async () => {
      const s = (await stack.boundingBox())!.width;
      const c = (await currentCluster.boundingBox())!.width;
      return Math.abs(s - c);
    };

    // 首页折叠态：旧实现 stack 被最宽的「我的学习」一套撑到 ~272px（折叠内容只有 ~147px）。
    await expect.poll(checkHug).toBeLessThanOrEqual(1.5);
    const foldedWidth = (await stack.boundingBox())!.width;

    const stackMotion = await stack.evaluate((el) => {
      const s = getComputedStyle(el);
      return { property: s.transitionProperty, duration: s.transitionDuration, timing: s.transitionTimingFunction };
    });
    expect(stackMotion.property).toContain("width");
    expect(parseFloat(stackMotion.duration)).toBeGreaterThanOrEqual(0.26);
    expect(parseFloat(stackMotion.duration)).toBeLessThanOrEqual(0.45);
    expect(stackMotion.timing).toContain("cubic-bezier(0.65, 0, 0.35, 1)");

    // 逐帧采宽度，证明是渐变而不是瞬切。
    const samplesPromise = page.evaluate(
      () =>
        new Promise<number[]>((resolve) => {
          const el = document.querySelector<HTMLElement>(".app-header__nav-stack")!;
          const out: number[] = [];
          const t0 = performance.now();
          const tick = () => {
            out.push(el.getBoundingClientRect().width);
            if (performance.now() - t0 < 900) requestAnimationFrame(tick);
            else resolve(out);
          };
          requestAnimationFrame(tick);
        }),
    );
    await page.locator('[data-test="header-nav-learn"]').click();
    await expect(page).toHaveURL(/\/learning$/);
    const widths = await samplesPromise;
    const from = Math.min(...widths);
    const to = widths[widths.length - 1]!;
    expect(to - from).toBeGreaterThan(20);
    const midway = widths.filter((w) => w > from + 5 && w < to - 5).length;
    expect(midway, "width should be sampled mid-transition (animated, not a snap)").toBeGreaterThan(3);

    await expect.poll(checkHug).toBeLessThanOrEqual(1.5);
    const expandedWidth = (await stack.boundingBox())!.width;
    expect(expandedWidth).toBeGreaterThan(foldedWidth + 20);

    // 相邻的「练」组紧挨学组（间隔只有 nav 的 4px gap），学组内没有额外空位。
    const gapAfterLearn = await page.evaluate(() => {
      const groups = [...document.querySelectorAll<HTMLElement>(".app-header__nav > .app-header__nav-group")];
      return groups[1]!.getBoundingClientRect().left - groups[0]!.getBoundingClientRect().right;
    });
    expect(gapAfterLearn).toBeGreaterThanOrEqual(0);
    expect(gapAfterLearn).toBeLessThanOrEqual(6);

    // 收起回首页：宽度要回到折叠态，且仍是「当前 cluster 有多宽，容器就多宽」。
    await page.locator('[data-test="header-nav-read"]').click();
    await expect(page).toHaveURL(/\/app$/);
    await expect.poll(async () => (await stack.boundingBox())!.width).toBeLessThanOrEqual(foldedWidth + 1.5);
    await expect.poll(checkHug).toBeLessThanOrEqual(1.5);

    // 图谱态：当前是第三套（更窄），同样要贴合。
    await page.locator('[data-test="header-nav-graph-tags"]').click();
    await expect(page).toHaveURL(/\/graph$/);
    await expect.poll(checkHug).toBeLessThanOrEqual(1.5);
    const graphWidth = (await stack.boundingBox())!.width;
    expect(graphWidth).toBeLessThan(expandedWidth - 20);
  });

  test("高亮块在 cluster 的 transform 过渡中按 rect 测量：过渡中目标即正确，结束后对齐", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await signIn(page);

    type Frame = {
      t: number;
      tf: string;
      targetX: number | null;
      targetW: number | null;
      activeText: string;
      activeX: number;
      activeW: number;
      glideX: number;
      glideW: number;
    };

    const readInitialTarget = () =>
      page.evaluate(() => {
        const glide = document.querySelector<HTMLElement>(".app-header__nav-glide")!;
        const m = glide.style.transform.match(/translateX\(([-\d.]+)px\)/);
        return m ? parseFloat(m[1]!) : null;
      });

    const sample = (ms: number) =>
      page.evaluate(
        (duration) =>
          new Promise<Frame[]>((resolve) => {
            const nav = document.querySelector<HTMLElement>(".app-header__nav")!;
            const glide = nav.querySelector<HTMLElement>(".app-header__nav-glide")!;
            const out: Frame[] = [];
            const t0 = performance.now();
            const tick = () => {
              const cur = nav.querySelector<HTMLElement>(".app-header__nav-cluster.is-current");
              const active = nav.querySelector<HTMLElement>("[data-active='true']");
              if (cur && active) {
                const navRect = nav.getBoundingClientRect();
                const ar = active.getBoundingClientRect();
                const gr = glide.getBoundingClientRect();
                const m = glide.style.transform.match(/translateX\(([-\d.]+)px\)/);
                out.push({
                  t: +(performance.now() - t0).toFixed(1),
                  tf: getComputedStyle(cur).transform,
                  targetX: m ? parseFloat(m[1]!) : null,
                  targetW: Number.parseFloat(glide.style.width) || null,
                  activeText: (active.textContent ?? "").trim(),
                  activeX: ar.left - navRect.left + nav.scrollLeft,
                  activeW: ar.width,
                  glideX: gr.left - navRect.left + nav.scrollLeft,
                  glideW: gr.width,
                });
              }
              if (performance.now() - t0 < duration) requestAnimationFrame(tick);
              else resolve(out);
            };
            requestAnimationFrame(tick);
          }),
        ms,
      );

    const alignAll = (frames: Frame[], expectedText: string, initialTarget: number, label: string) => {
      const mine = frames.filter((f) => f.activeText === expectedText);
      expect(mine.length, `${label}: frames with active ${expectedText}`).toBeGreaterThan(0);
      // 过渡期间（cluster transform 还带着 translateY）就有帧带着新目标值。
      const changed = mine.filter(
        (f) => f.targetX !== null && Math.abs(f.targetX - initialTarget) > 0.5,
      );
      expect(changed.length, `${label}: target was updated`).toBeGreaterThan(0);
      const during = changed.filter((f) => f.tf !== "none");
      expect(
        during.length,
        `${label}: measured target already settled while the cluster transform transition was still running`,
      ).toBeGreaterThan(0);
      for (const f of changed) {
        expect(Math.abs(f.targetX! - f.activeX), `${label}: target x`).toBeLessThanOrEqual(1.5);
        expect(Math.abs(f.targetW! - f.activeW), `${label}: target width`).toBeLessThanOrEqual(1.5);
      }
      const last = mine[mine.length - 1]!;
      expect(Math.abs(last.glideX - last.activeX), `${label}: final glide x`).toBeLessThanOrEqual(1.5);
      expect(Math.abs(last.glideW - last.activeW), `${label}: final glide width`).toBeLessThanOrEqual(1.5);
    };

    // 图3：首页点「学习」→ 当前按钮「我的学习」，旧实现量到 offsetLeft=0，停在学/阅读处。
    let initial = (await readInitialTarget())!;
    let samples = sample(1100);
    await page.locator('[data-test="header-nav-learn"]').click();
    await expect(page).toHaveURL(/\/learning$/);
    alignAll(await samples, "我的学习", initial, "首页→我的学习");

    // 回首页再走图2：点「图谱和标签」→ 当前按钮「图谱」。
    await page.locator('[data-test="header-nav-read"]').click();
    await expect(page).toHaveURL(/\/app$/);
    await page.waitForTimeout(700);
    initial = (await readInitialTarget())!;
    samples = sample(1100);
    await page.locator('[data-test="header-nav-graph-tags"]').click();
    await expect(page).toHaveURL(/\/graph$/);
    alignAll(await samples, "图谱", initial, "首页→图谱");
  });

  test("窄屏 nav 横向滚动后，scrollLeft 计入 rect 坐标，高亮块仍对齐", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await signIn(page);
    await page.setViewportSize({ width: 320, height: 700 });
    await page.waitForTimeout(120);

    // 320px 下导航独占第二行且可横向滚动（余量必须真实大于 0 才能测 scrollLeft）。
    await expect
      .poll(() =>
        page.evaluate(() => {
          const nav = document.querySelector<HTMLElement>(".app-header__nav")!;
          return nav.scrollWidth - nav.clientWidth;
        }),
      )
      .toBeGreaterThan(40);

    await page.evaluate(() => {
      document.querySelector<HTMLElement>(".app-header__nav")!.scrollLeft = 80;
    });
    await page.waitForTimeout(80);
    // 用 DOM click 而不是 locator.click()：后者会把目标滚进视口，scrollLeft 就归零了。
    await page.evaluate(() => {
      document.querySelector<HTMLElement>('[data-test="header-nav-project"]')!.click();
    });
    await expect(page).toHaveURL(/\/app\/project$/);
    await page.waitForTimeout(900);

    const m = await page.evaluate(() => {
      const nav = document.querySelector<HTMLElement>(".app-header__nav")!;
      const active = nav.querySelector<HTMLElement>("[data-active='true']")!;
      const glide = nav.querySelector<HTMLElement>(".app-header__nav-glide")!;
      const navRect = nav.getBoundingClientRect();
      const ar = active.getBoundingClientRect();
      const gr = glide.getBoundingClientRect();
      const parsed = glide.style.transform.match(/translateX\(([-\d.]+)px\)/);
      return {
        scrollLeft: nav.scrollLeft,
        activeText: (active.textContent ?? "").trim(),
        contentX: ar.left - navRect.left + nav.scrollLeft,
        activeWidth: ar.width,
        targetX: parsed ? parseFloat(parsed[1]!) : null,
        targetW: Number.parseFloat(glide.style.width) || null,
        glideX: gr.left - navRect.left + nav.scrollLeft,
        glideW: gr.width,
      };
    });
    expect(m.scrollLeft, "nav must actually be scrolled").toBeGreaterThan(20);
    expect(m.activeText).toBe("项目");
    expect(Math.abs(m.targetX! - m.contentX)).toBeLessThanOrEqual(1.5);
    expect(Math.abs(m.glideX - m.contentX)).toBeLessThanOrEqual(1.5);
    expect(Math.abs(m.glideW - m.activeWidth)).toBeLessThanOrEqual(1.5);
    expect(Math.abs(m.targetW! - m.activeWidth)).toBeLessThanOrEqual(1.5);
  });

  test("正常动效：高亮块/学组的过渡是中速非线性，不是 150–250ms 的快曲线", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await signIn(page);

    const motion = await page.evaluate(() => {
      const read = (sel: string) => {
        const el = document.querySelector<HTMLElement>(sel)!;
        const s = getComputedStyle(el);
        return {
          duration: s.transitionDuration,
          delay: s.transitionDelay,
          timing: s.transitionTimingFunction,
          property: s.transitionProperty,
        };
      };
      return {
        glide: read(".app-header__nav-glide"),
        current: read(".app-header__nav-cluster--stack.is-current"),
        hidden: read(".app-header__nav-cluster--stack:not(.is-current)"),
        menu: read(".app-header__menu"),
      };
    });

    const firstDur = (s: string) => parseFloat(s.split(",")[0]!);
    expect(firstDur(motion.glide.duration)).toBeGreaterThanOrEqual(0.3);
    expect(firstDur(motion.glide.duration)).toBeLessThanOrEqual(0.45);
    expect(motion.glide.timing.split(",")[0]).toContain("cubic-bezier");
    expect(motion.glide.timing.split(",")[0]).not.toBe("ease");
    expect(motion.glide.timing.split(",")[0]).not.toBe("linear");

    const curDur = motion.current.duration.split(",").map((v) => parseFloat(v));
    expect(Math.max(...curDur)).toBeGreaterThanOrEqual(0.3);
    expect(Math.max(...curDur)).toBeLessThanOrEqual(0.45);
    expect(motion.current.timing).toContain("cubic-bezier");
    expect(motion.current.delay.split(",").some((v) => parseFloat(v) > 0)).toBe(true);

    expect(firstDur(motion.hidden.duration)).toBeGreaterThanOrEqual(0.15);
    expect(Math.max(...motion.hidden.duration.split(",").map((v) => parseFloat(v)))).toBeGreaterThanOrEqual(0.25);
  });
});

test.describe("顶栏动效 · prefers-reduced-motion", () => {
  test.use({ reducedMotion: "reduce" });

  test("当前/非当前 cluster、菜单、学组宽度、hover 全部零过渡零延迟，高亮块立即对齐", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await signIn(page);

    const styles = await page.evaluate(() => {
      const read = (sel: string) => {
        const el = document.querySelector<HTMLElement>(sel)!;
        const s = getComputedStyle(el);
        return {
          duration: s.transitionDuration,
          delay: s.transitionDelay,
          transform: s.transform,
        };
      };
      return {
        glide: read(".app-header__nav-glide"),
        current: read(".app-header__nav-cluster--stack.is-current"),
        hidden: read(".app-header__nav-cluster--stack:not(.is-current)"),
        stack: read(".app-header__nav-stack"),
        menu: read(".app-header__menu"),
        more: read(".app-header__more"),
        icon: read(".app-header__icon-btn"),
        credits: read(".app-header__credits"),
      };
    });

    for (const [name, s] of Object.entries(styles)) {
      for (const d of s.duration.split(",")) {
        expect(parseFloat(d), `${name} transition-duration`).toBe(0);
      }
      for (const d of s.delay.split(",")) {
        expect(parseFloat(d), `${name} transition-delay`).toBe(0);
      }
    }
    // 旧的 reduce 写法只改 duration 且被 .is-current 的简写按优先级盖住（仍是 150/180ms）。
    expect(styles.current.duration).toBe("0s");
    expect(styles.menu.duration).toBe("0s");
    expect(styles.hidden.transform).toBe("none");
    expect(styles.menu.transform).toBe("none");

    // hover 位移在 reduced-motion 下被关掉。
    await page.locator(".app-header__more").hover();
    await expect
      .poll(() => page.locator(".app-header__more").evaluate((el) => getComputedStyle(el).transform))
      .toBe("none");
    await page.locator(".app-header__icon-btn").first().hover();
    await expect
      .poll(() =>
        page.locator(".app-header__icon-btn").first().evaluate((el) => getComputedStyle(el).transform),
      )
      .toBe("none");

    // 点按缩放仍在源码里的 :active 规则中（solve-v211 契约），但 reduced-motion 下不缩放。
    const item = page.locator('[data-test="header-nav-read"]');
    const box = (await item.boundingBox())!;
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    expect(await item.evaluate((el) => getComputedStyle(el).transform)).toBe("none");
    await page.mouse.up();

    // 切换 route 后没有过渡：高亮块直接落到新按钮上，学组宽度也直接贴合当前 cluster。
    await page.locator('[data-test="header-nav-learn"]').click();
    await expect(page).toHaveURL(/\/learning$/);
    await page.waitForTimeout(150);
    const geom = await page.evaluate(() => {
      const nav = document.querySelector<HTMLElement>(".app-header__nav")!;
      const active = nav.querySelector<HTMLElement>("[data-active='true']")!;
      const glide = nav.querySelector<HTMLElement>(".app-header__nav-glide")!;
      const stack = nav.querySelector<HTMLElement>(".app-header__nav-stack")!;
      const cur = nav.querySelector<HTMLElement>(".app-header__nav-cluster.is-current")!;
      const ar = active.getBoundingClientRect();
      const gr = glide.getBoundingClientRect();
      return {
        activeText: (active.textContent ?? "").trim(),
        dx: Math.abs(gr.left - ar.left),
        dw: Math.abs(gr.width - ar.width),
        stack: stack.getBoundingClientRect().width,
        cluster: cur.getBoundingClientRect().width,
      };
    });
    expect(geom.activeText).toBe("我的学习");
    expect(geom.dx).toBeLessThanOrEqual(1.5);
    expect(geom.dw).toBeLessThanOrEqual(1.5);
    expect(Math.abs(geom.stack - geom.cluster)).toBeLessThanOrEqual(1.5);
  });
});
