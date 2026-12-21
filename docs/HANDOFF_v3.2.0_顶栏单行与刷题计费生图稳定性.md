# HANDOFF — v3.2.0 顶栏单行、刷题 Credits 计费与 AI 生图稳定性

完成时间：2026-12-21

## 1. 本阶段做了什么

1. **顶栏全屏按钮与退出图标**：`AppHeader.vue` 删除最左全屏按钮，只保留原右侧按钮并移到搜索框左侧；退出全屏改为 24×24 `minimize` 双箭头图标，进入/退出路径不再共用易混的折角。功能仍走标准 Fullscreen API + webkit 回退。
2. **平板顶栏单行**：`681–1360px` 不再让导航换到第二行；导航在剩余宽度内横向滚动，隐藏「了解更多」、Credits 单词和全屏文字标签，保留 logo/返回/试用/余额/头像。`≤680px` 手机仍保留原两行布局，不挤压触控控件。
3. **刷题按题真实扣 Credits**：新增 `backend/app/services/solve/billing.py`。非试用账号每次成功新建一道题：大题陪写 **420 Credits**、改错题 **400 Credits**；试用账号仍各 5 道免费额度，练习模式生成落库即计入额度（无需先开作答），开始同一道已生成题不重复消耗。扣费与出题在同一事务，失败/超时回滚不扣；`corrections/generate` 复用已有错题不扣，AI 兜底命制照常扣。
4. **成本护栏与展示**：`credit_service.rate_table()` / `price_for()` 增加 `solve_practice_generate`、`solve_correction_generate` 两行；订阅页费率表自动展示，流水原因新增中文标签。刷题两页显示与后端同源定价；扣费成功后派发 `flute:credits-changed` 刷新顶栏余额。`trial-quota` / `generate` 响应增加 `pricing` / `credits_charged`。
5. **毛利率**：默认按输入 ¥2/百万 tokens、输出 ¥8/百万 tokens、单次输入/输出各 4096 tokens、2 次逻辑尝试、每次最多 4 个池/兜底调用（8 次封顶）测算，最坏成本 ¥0.32768/道，最低目录单价 ¥0.001495/Credit，40% 毛利保本线 366 Credits。420/400 对应毛利率 **47.81% / 45.20%**；低于保本线时拒绝生成。单价、输入/输出成本和目标毛利可在 `site_config` 覆写；输入/输出上限、尝试次数、池调用次数是共享代码常量，和实际生成循环及护栏同源，输入上限在模型调用前强制校验。
6. **AI 生图少拒绝**：前端入选门槛 70→12 字，无关键词但实质的回答回退概念关系图；后端输入门槛 30→12 字；超长文字自动截断，自动丢弃悬空概念边/孤立节点、补齐对比表缺格；prompt 明确「不要轻易 unsupported」。模型返回 `unsupported` 或严格类型质检失败时，在原有 2 次预算内换用更通用图解（概念图/流程图）重试；最终失败文案统一为可重试提示，仍全额退回 Credits。`mark_chart_ready` 支持记录实际兜底类型。
7. **顺手修复测试基线**：v3.1.3 严格账号隔离后，`test_solve_v212/v213/restart_v220` 的测试种子 AI 题未带 `created_by` 导致 404；本轮仅给测试种子补上 `created_by=user.id`，产品隔离规则未放宽。
8. **版本/文档**：版本升到 **3.2.0**（frontend package/lock、backend pyproject/config、.env.example）；同步《项目概述》《项目交接总纲》。无新迁移、无新端点、无新依赖。
9. **独立审查修复**：`ds-review-loop` 3 轮（fresh DeepSeek reviewer，最终 APPROVE）指出并已修：试用练习生成可绕过额度（含旧数据无 `quota_mode` 的兼容）、成本护栏参数未实际约束调用/输入上限、函数表达式与参数名被误截断、目录不可用时回退单价偏高。

## 2. 验收门禁结果

- **后端 Docker 定向**：`tests/test_ai_charts_v240.py tests/test_solve_ai_v201.py tests/test_solve_trial_quota.py tests/test_solve_v212.py tests/test_solve_v213.py tests/test_solve_restart_v220.py` → **84 passed**（97.47s）。
- **后端 Docker 回归**：`tests/test_credits_v1_4.py tests/test_shop_topup_v1_4.py tests/test_shop_afdian_v122.py tests/test_router_assembly.py tests/test_stage_p3_3_admin_gates.py` → **114 passed**（44.20s）。
- **后端其它定向**：前一轮 `test_solve_ai_v201 / trial_quota / channel_v203 / pool_v204 / v211 / v212 / v213 / restart_v220 / v221 / pool_failover_v206 / ai_charts_v240` 合计 165 passed，其 17 个失败已定位为上述历史种子缺 `created_by`；修复后复核 v212/v213/v220 为 22 passed。
- **Ruff**：本轮改动的后端文件 `ruff check --ignore D415,S104` → **All checks passed**。
- **前端全量单测**：`npm test -- --reporter=dot` → **1300 passed / 3 skipped**（93 spec，90 passed / 3 skipped，201.31s，exit 0）。
- **前端类型检查 + 生产构建**：`npm run build` exit 0；`vue-tsc --noEmit -p tsconfig.app.json` 零错误；`vite build` 18.80s（仅既有 dynamic-import / chunk 提示）。
- **真实 Chromium e2e**：`npx playwright test e2e/v313-ui.spec.ts e2e/header-layout.spec.ts --workers=1` → v313 3 passed；header-layout 9 条在首轮合并运行中全部通过（唯一失败为 e2e 自测写法 `button.find`，改成 `button.locator` 后 v313 3/3 通过）。

## 3. 已知偏差与未完成

- **没有部署、没有改线上数据**：只推 GitHub `main`；部署后如需显示 3.2.0，要同步部署环境 `APP_VERSION`。
- **成本是配置测算，不是上游账单**：默认 2/8 元每百万 token 是最坏估算；真实模型单价/池故障转移次数应由运营通过 `solve_*_cost_per_m`、`solve_max_*` 校准。8 次调用/道是极端故障重试上限，正常 1 次成功时毛利远高于 40%。
- **只对「新建一道题」收费**：后续提示、补写、判定反馈、改错阶梯等现有 AI 行为仍免费、未纳入这道题的定价；若要覆盖整条作答生命周期，需要另立定价/限次方案。
- **试用/激活边界**：试用账号仍各 5 道免费，练习模式生成落库即消耗名额，第 6 道仍 40313 走激活弹窗；激活后按题扣 Credits，余额/月上限不足时返回明确错误、不调用模型、不扣款。
- **兜底只换图解形式，不降低事实底线**：几何特殊图形的坐标/真假纠错校验保留；概念图自动丢弃悬空边/孤立点，对比表缺格补「—」，超长文字截断。若两轮仍失败则退款并提示重试。
- **AI 生图成功率仍取决于上游模型**：本轮是代码与提示词层面的降拒率，没有真实付费通道大样本复测；上线后应观察 `AiChart.status/error_text/tokens_used`。
- **v3.1.3 之前的部分旧 solve 测试本身已有环境/种子问题**：未做全仓 2000+ 后端全量；本轮只跑与改动相关的定向门禁。

## 4. 关键文件

- 计费：`backend/app/services/solve/billing.py`、`backend/app/services/credit_service.py`、`backend/app/api/v1/solve.py`、`backend/app/models/site_config.py`
- 生成调用上限：`backend/app/services/solve/ai_problem.py`
- AI 生图：`backend/app/services/ai_chart_service.py`、`backend/app/api/v1/ai_charts.py`、`frontend/src/utils/chartSuggestion.ts`、`frontend/src/components/ai/charts/AiChartLauncher.vue`
- 顶栏：`frontend/src/components/layout/AppHeader.vue`
- 刷题页面与状态：`frontend/src/views/SolveView.vue`、`frontend/src/views/CorrectView.vue`、`frontend/src/stores/solve.ts`、`frontend/src/api/solve.ts`、`frontend/src/components/solve/SolveModeTabs.vue`、`frontend/src/components/solve/SolveQuotaModal.vue`
- 测试：`backend/tests/test_solve_ai_v201.py`、`backend/tests/test_solve_trial_quota.py`、`backend/tests/test_ai_charts_v240.py`、`frontend/src/__tests__/solve-v211.spec.ts`、`frontend/src/__tests__/solve-store.spec.ts`、`frontend/src/__tests__/solve-views.spec.ts`、`frontend/src/__tests__/ai-charts-v240.spec.ts`、`frontend/e2e/v313-ui.spec.ts`、`frontend/e2e/header-layout.spec.ts`

## 5. 下一阶段开工前必读

- 先读 `backend/app/services/solve/billing.py`（定价/护栏/扣费）与 `backend/app/api/v1/solve.py` 的 `generate_problem` / `generate_correction`。
- 调整价格只改 `site_config`：`solve_practice_price_credits=420`、`solve_correction_price_credits=400`；成本参数改 `solve_input_cost_per_m`、`solve_output_cost_per_m`、`solve_target_margin`。若保证毛利，改后看 `billing.generation_pricing` 的 `below_cost`。
- 观察真实成功率/成本后再决定是否把提示/补写等后续 AI 调用纳入收费。
- 部署时同步 `APP_VERSION=3.2.0`；无需迁移数据库。
