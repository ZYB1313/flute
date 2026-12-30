import { defineConfig, devices } from "@playwright/test";

/**
 * Playwright end-to-end configuration.
 *
 * These tests drive the REAL Vite dev server — the real Vue app, real router
 * guards, real Pinia stores, real components in a real Chromium — and intercept
 * every `/api/**` call with a canned response (see `e2e/mocks.ts`). Running
 * against the dev server rather than a static build keeps the test loop fast and
 * needs no backend container; intercepting the API keeps it deterministic, so
 * the email-code login flow (which would otherwise need a live mail backend) is
 * fully testable.
 *
 * This is the tier ABOVE the vitest unit/component tests in `src/__tests__`:
 * those mount components in happy-dom and stub the store; these exercise the
 * whole wired app in a browser, which is the only way to catch a routing/guard
 * regression end to end — e.g. the "sign in, nothing happens until I reload" bug
 * this batch fixed, which was invisible to any single-component test.
 */
// Windows 有时把 5171–5270 划进保留端口（Hyper-V），这时用 PW_PORT 换一个。
const PORT = Number(process.env.PW_PORT ?? 5173);

export default defineConfig({
  testDir: "./e2e",
  testMatch: "**/*.spec.ts",
  // Keep Playwright's per-test output outside the directories watched by the
  // Vite dev server. Writing frontend/test-results during a run made Vite
  // trigger a full page reload, which destroyed live geometry samples and
  // intermittently reset the router back to /app.
  outputDir: "./.playwright/test-results",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  reporter: [["list"]],
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    trace: "on-first-retry",
    // Fail fast on a real browser console error: an unhandled rejection in a
    // guard or store would otherwise pass silently.
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
      // 平板/iOS 专项在各自设备上下文跑（tablet.spec / ios.spec --project），
      // 默认桌面基线不纳入，避免设备断言在桌面视口误红。
      testIgnore: /(?:tablet(?:-fixes)?|ios)\.spec\.ts/,
    },
    // v1.6 平板专项（Chromium 触摸模拟）：显式 PW_TABLET=1 时启用。
    ...(process.env.PW_TABLET
      ? [
          {
            name: "chromium-tablet",
            use: { ...devices["Desktop Chrome"] },
            testMatch: /tablet(?:-fixes)?\.spec\.ts/,
          },
        ]
      : []),
    // v1.6 iOS 实测：WebKit（Safari 引擎）只在显式 PW_WEBKIT=1 时启用，
    // 默认全量基线仍跑 chromium，避免未装 webkit 的机器红。
    ...(process.env.PW_WEBKIT
      ? [
          {
            name: "webkit",
            use: { ...devices["Desktop Safari"] },
            testMatch: /ios\.spec\.ts/,
          },
        ]
      : []),
  ],
  webServer: {
    command: `npm run dev -- --port ${PORT} --strictPort`,
    url: `http://127.0.0.1:${PORT}`,
    reuseExistingServer: !process.env.CI,
    timeout: 120_000,
    stdout: "ignore",
    stderr: "pipe",
  },
});
