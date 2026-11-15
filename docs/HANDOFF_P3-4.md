# HANDOFF — P3-4 移动端与体验（K1–K5）
完成时间：2026-11-14

## 1. 本阶段做了什么

- 新增 `composables/useViewport.ts` —— 统一断点（compact 900 / narrow 640）与触屏判定。**小屏与触屏是两个独立维度**：触屏笔记本 coarse 但不 compact（仍可划词），窄窗桌面 compact 但不 coarse（单栏但可划词）。改造前全站散着 7 个不同 @media 值且无 JS 侧判定。
- 新增 `components/common/BottomSheet.vue` —— 侧边栏/AI/费曼/命题共用的底部抽屉壳。安全区取 `max(间距, env(...))`；**滚动锁用模块级计数**（写在普通 `<script>` 块，`<script setup>` 顶层变量是每实例的，会让先关的抽屉提前解锁）。
- 新增 `components/ai/AiDock.vue` —— **把 AiPanel 与 QuizModal 首次接进页面**（此前两者只有测试在 mount，真实页面上根本打不开）。宽屏右栏、小屏底部抽屉、命题小屏全屏。
- 新增 `composables/useNetworkQuality.ts` + `useVirtualWindow.ts` —— 弱网判定（onLine/saveData/effectiveType，不编造 RTT）与固定行高窗口化。
- 改 `stores/ai.ts` / `stores/feynman.ts` —— K5 弱网**渲染时机**降级：弱网或本轮发生过连接层失败时，整轮 delta 进缓冲、读完一次性上屏。**A9 未动**：重试仍清空重来，缓冲区一起清。费曼新增 `draft`/`setDraft` 持久化（K1，此前草稿只在组件内存里）。
- 改 `HighlightToolbar.vue` —— 门禁一的三条防误触：多指不触发、位移 >12px 取消、长按后 900ms 内吃掉 contextmenu；链接/按钮/summary 上的长按放行。菜单压制用**定时器标志**而非 `Date.now()`（墙上时钟会跳，且假计时器下不前进）。
- 改 `ReaderLayout.vue`（开关 42→44px）、`AppSidebar.vue`（小屏改底部抽屉）、`DocView.vue`（小屏单栏 + 目录抽屉 + 接 AiDock，移除引用不存在令牌 `--header-h` 的旧右栏）、`HighlightsView.vue`（>150 条切虚拟滚动）、`index.html`（**补 viewport-fit=cover**，否则 env(safe-area-*) 恒为 0）、`base.css`（触屏防选择、滚动锁、44px 基线）。
- **顺带修掉一个真实白屏缺陷**：`QuizModal.vue` 的 `store.mastery?.stats.accuracy` 只护了一层，`stats` 缺失时抛 TypeError，**整个结果页白屏**（用户答完四题却什么都看不到）。已补全可选链；同类隐患 `AdminImportView.vue` 的 `lastReport?.added.length` 一并修。
- 修 `stores/ui.ts` —— 小屏首次进入侧边栏**默认收起**。此前初值只看 localStorage，没存过就是展开；宽屏那是左栏正常，小屏是覆盖抽屉，**一进文档页就被遮罩糊住整屏**。这是 Playwright 在真机尺寸下抓出来的。
- **新增端点 0、新增表 0、新增迁移 0**。

## 2. 验收门禁结果

- 门禁一（真机不误触系统菜单）：**PASS** —— 单元 10 项（多指/位移/抖动/链接/callout/菜单压制）+ E2E 在 iPhone 13 与 Pixel 7 上真实触摸长按，断言收藏成功且 `contextmenu` 未泄漏到 document。
- 门禁二（可点选项触控区 ≥44px）：**PASS** —— **在真实 Chromium 里量真实盒子**（happy-dom 不做布局，在单元层断言尺寸等于自欺）。覆盖坞站三按钮、目录浮标、侧栏开关、抽屉关闭与标签页。亚像素容差 0.05px（DPR=3 下 44px 落成 43.99997）。
- 门禁三（小屏命题与费曼各走完一轮）：**PASS** —— 命题：前置条选型 → 四题逐屏 → 提交 → 四条讲解与结果；费曼：开始 → 第一题 → 写讲解提交 → 第二题，进度 1/6→2/6。两种机型各一遍。
- 回归：前端 **356 passed / 28 files**（3 项语料按设计跳过）、`vue-tsc` exit=0；E2E **39 passed**（既有 14 + 移动端 15 + 故障态 10）。
- 修了两条**既有** E2E 失配（非本阶段引入）：mock 缺 `afdian_entry_visible`（P1-2 新增的第二道开关）、断言仍用旧卡片标题「爱发电售卖」（现为「…（暂不启用）」）。

## 3. 已知偏差与未完成

- **真机清单里 iOS Safari 的系统菜单与安全区实测值仍待人工确认**。E2E 用的是 Chromium 移动仿真（真实 UA/触摸/DPR/视口），能覆盖布局与命中区，但 iOS 原生长按气泡、`env(safe-area-inset-*)` 的实际取值必须在真机上看。清单见 `docs/真机测试清单.md`，**未勾选的项就是没验过的**。
- 虚拟滚动只在**画线栏 >150 条**时启用，且此时切换为扁平行（每行带书名·章节前缀）。两级分组是 I4 硬要求，而分组标题与卡片行高不同，混进固定行高窗口会错位。收藏/标签结果页未接（当前数据量下无必要）。
- 弱网降级是**前端渲染时机**降级，后端三个端点仍只有 SSE（`extra="forbid"`，加 `stream:false` 会被拒）。没有另开非流式端点。
- 单元层两个长按用例改用真实计时器：假计时器推进与长按回调里的 `await` 交错会挂住（实测超时），已确认产品逻辑在真实计时器下正确。整文件超时放宽到 30s。
- 上一阶段遗留仍在：导入仍是请求内同步执行（I10 要求立即返回 task_id）；网关缺 `status_snapshot()`。

## 4. 环境事实

- 迁移 head 仍是 **0014_admin_console_i7_i19**，本阶段零迁移。
- **AI 已真实接入**（本轮用户要求）：两条 GLM 通道的 base_url 与加密 Key 已写入生产库，`scripts/configure_ai_channels.py` 可复跑。并发/RPM/TPM 未改（A4 权威值）。实测两条均 200，网关流式端到端验证正文正确。
- **GLM-4.7-Flash 是推理模型**：先出 reasoning 再出 content，简单题思考约 1000 token。网关不传 max_tokens（不会截断）、流式只取 `content`（思考不混入）。首字延迟明显高于普通问答。
- 新增环境变量：`GLM_47_FLASH_KEY` / `GLM_4_FLASH_KEY`（仅配置脚本读取，不落盘）。
- 截图产物：`docs/screenshots/` 10 张，由 `e2e/failure-states.spec.ts` 生成，可复跑。

## 5. 下一阶段开工前必读

- `docs/MASTER_PROMPT.md` K 组与 J 组、`frontend/e2e/mobile.spec.ts`、`frontend/e2e/sseFixture.ts`。
- **E2E 路由优先级：后注册者优先**（已用最小实验证实）。`installApiMocks` 是通配拦截，SSE 专用路由必须在它**之后**注册，否则被吞成 404。`openDoc(page, streams)` 已封装该顺序。
- **排队态与中断态不能用 `route.fulfill`**：它写完即关连接，排队 UI 只存在一个 microtask；正常 EOF 会被当成「流自然结束」走成功路径。必须用 `sseFixture` 起真实 HTTP 服务，`hold()` 保持打开、`abort()` 真正断 socket。
- 下一步待办：① 真机清单人工过一遍；② 导入改 Celery 派发（上阶段遗留）；③ 网关补 `status_snapshot()`；④ J 组磁盘水位真正驱动动作。

## 6. 本阶段内存与磁盘影响一行结论

零新表零迁移；虚拟滚动使画线栏 DOM 节点数与条数脱钩（>150 条时恒定约 20 行），弱网缓冲每轮多持一份回答文本（轮末即释放），无常驻内存增量。