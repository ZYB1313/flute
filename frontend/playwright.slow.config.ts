/**
 * 慢机回归配置（软件 WebGL / 低配开发机）。
 *
 * 为什么需要它：登录页 Lightfall 与阅读页的 WebGL 在软件渲染下会占满 CPU，
 * 多 worker 并行时 Playwright 的「等两帧 rAF 稳定」点击检查会被饿死，表现为
 * 整片用例 30s 超时（真机/GPU 机器无此问题）。这里：
 *   - workers=1：串行跑，互不抢渲染；
 *   - reducedMotion=reduce：Lightfall 命中 prefers-reduced-motion 只渲一帧，
 *     官网首页同理停自转 —— 门禁断言的都是布局/接线/几何，与动画无关。
 *
 * 用法（与基线相同的三套）：
 *   npx playwright test --config=playwright.slow.config.ts --project=chromium
 *   PW_TABLET=1 npx playwright test --config=playwright.slow.config.ts --project=chromium-tablet
 *   PW_WEBKIT=1 npx playwright test --config=playwright.slow.config.ts --project=webkit
 */
import base from "./playwright.config";

export default {
  ...base,
  workers: 1,
  // 慢机 dev server 冷启动按需编译首视 chunk 链可能 >30s（实测），
  // 整体超时放宽；各断言自己的 timeout 不变，门禁语义不削弱。
  timeout: 120_000,
  use: { ...base.use, reducedMotion: "reduce" },
};