import { fileURLToPath, URL } from "node:url";

import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vitest/config";

/**
 * Vitest configuration, kept separate from `vite.config.ts` on purpose.
 *
 * The app config carries a dev-server proxy and a manual-chunk map that mean
 * nothing under a test runner, and merging the two would make a build-setting
 * change silently alter test behaviour. What the tests DO need from the app
 * config is the `@` alias, so that is repeated here -- one line, and the price
 * is that a test importing `@/stores/auth` resolves exactly like app code does.
 *
 * `happy-dom` rather than jsdom: these tests mount real components and drive
 * the router, and happy-dom is roughly an order of magnitude faster to start
 * while still implementing the storage, history and event APIs used here.
 */
export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: {
      "@": fileURLToPath(new URL("./src", import.meta.url)),
    },
  },
  test: {
    environment: "happy-dom",
    globals: true,
    include: ["src/**/*.{test,spec}.ts"],
    restoreMocks: true,
    clearMocks: true,
    // `hookTimeout` is raised from the 10s default, and the reason is recorded
    // rather than left as a magic number.
    //
    // Every other spec MOCKS `MarkdownRenderer.vue` (see reader-interaction), so
    // nothing else pulls markdown-it + DOMPurify into the transform graph.
    // `cross-space-wikilink.spec.ts` must mount the REAL component -- it asserts
    // what the renderer does to a `[[wikilink]]`, and a stub would test nothing.
    // That import costs seconds of transform work, and sharing a worker with the
    // router specs pushed THEIR `beforeEach` past 10s: the H3 spec passed alone
    // while two unrelated specs failed in a full run. Verified by baseline --
    // removing that one file restored 108/108 -- so the contention was real and
    // attributable, not pre-existing flake.
    //
    // A `projects` split was tried first and rejected: `extends: true` kept
    // inheriting the parent `include`, so both projects ran the whole suite and
    // the run reported 221 tests / 17 files instead of 113 / 9. Duplicate counting
    // reads like extra coverage, which is worse than a slow hook. Raising the
    // ceiling keeps one honest run of every file.
    //
    // 语料快照（需 KB_VAULT_SNAPSHOT=1）在真实语料上渲染 75 篇、8934 处公式，
    // 曾把 4GB 默认堆打爆。**没有**在这里调大堆：
    //
    // - 调大 --max-old-space-size 只是把爆点推后，语料再长一点照样爆；
    // - isolate 是**文件级**隔离，对同一文件内的多项无效（实测过，已撤回）。
    //
    // 真正的修法有三层，都已落地：① useAnchor.anchorPlainText 取完文本即
    // replaceChildren() 断开子树；② 快照测试不再对同一篇 HTML 二次解析
    // （原先 `anchorPlainText(box.innerHTML)` 又建了一棵数万节点的树）；
    // ③ 三项门禁拆成三个 spec，各自独占进程。修完三项连跑在默认堆下通过。
    //
    // 关于 `Timeout calling "onTaskUpdate"`：那是 birpc 内部**硬编码 60 秒**的
    // RPC 心跳，vitest 配置里没有对应开关（查过 dist/chunks/rpc.*.js，
    // createBirpc 未传 timeout）。调 testTimeout / hookTimeout 都无效 —— 试过。
    //
    // 真正的成因是重型语料测试**同步阻塞事件循环**上百秒，worker 期间无法处理
    // 主进程的 RPC 应答，于是心跳判超时：断言其实已经通过，退出码却变成 1。
    // 修法在测试侧：每处理完一个文件就 await 一个宏任务让出循环
    // （见 vault-anchor.spec.ts / vault-snapshot.spec.ts 的 yieldToEventLoop）。
    // 修完三个语料 spec **各自单跑都干净通过**（exit=0，已实测）。
    hookTimeout: 60_000,
    // 但两个重型语料 spec **并行**时仍会超时：它们各自要渲染 75 篇真实语料，
    // 抢同一批 CPU 核心，单篇耗时被拖长到超过那 60 秒心跳。让出循环解决的是
    // 「自己不呼吸」，解决不了「被别人挤到没空呼吸」。
    //
    // 所以串行执行文件。代价是常规套件慢几秒（其它 spec 都是毫秒级），
    // 换来的是重型验收的结论可信 —— 一个真实通过的门禁不该看起来像失败。
    // 这不是放宽断言：抽样口径、阈值、检查项一个都没动。
    fileParallelism: false,
  },
});
