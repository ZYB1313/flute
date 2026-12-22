# HANDOFF — v3.2.2 发福利、刷题降价与试用额度

完成时间：2026-12-22

> 远端 `main` 在本轮开始前已经包含 `v3.2.0` 与 `v3.2.1`。站主要求推 `3.2.0`，但直接把版本降回 3.2.0 会覆盖既有版本号；本轮按 SemVer 续为 **3.2.2**。迁移 head 仍为 `0053_project_workspaces`。

## 1. 本轮做了什么

1. **大题陪写/改错题降价**：默认 Credits 从 420/400 降到 **120/100**（`solve/billing.py`、`credit_service.py` 同步）。成本护栏改为按专属 deepseek-flash 通道的正常流程「首次生成 + 最多一次修正」共 2 次调用估算，不再按 8 次池故障转移封顶转嫁题价；40% 目标毛利下限保留，低于保本线仍拒绝生成。成本单价仍可由 `solve_input_cost_per_m` / `solve_output_cost_per_m` / `solve_target_margin` 覆写。
2. **后台可改价**：`AdminSolveView.vue` 新增「Credits 定价」区，两项 `NInputNumber` 分别写 `solve_practice_price_credits` / `solve_correction_price_credits`，随原有 `PUT /admin/config` 白名单批量保存。刷题页价格仍来自后端 `trial-quota.pricing`，不另存一份前端配置。
3. **试用期免费题数改 2 道**：`SOLVE_TRIAL_LIMIT = 2`（大题陪写/改错题各 2 道、终身累计），后端 40313 文案、额度条与购买弹窗文案同步；非试用与已激活账号行为不变。
4. **后台「发福利」**：新增 `AdminWelfareView.vue`、路由 `admin-welfare` 与侧栏入口。站长可设开关、标题、说明、按钮文字、每份 Credits（1–1,000,000）、发放对象（全部登录用户/试用/已激活）、领取截止时间（毫秒时间戳，可空）。
5. **用户领取闭环**：
   - 新配置键：`welfare_enabled`、`welfare_campaign_id`、`welfare_title`、`welfare_message`、`welfare_button_text`、`welfare_credits`、`welfare_audience`、`welfare_expires_at`。
   - 新接口：`GET /api/v1/welfare/current`、`POST /api/v1/welfare/claim`。
   - 领取复用 Credits 流水：`reason=welfare_grant`，`ref_key=welfare:{campaign_id}`，同一轮同一账号只发一次；领取前锁账户行防并发双发。没有新建表/迁移。
   - 登录用户打开站点（会话恢复完成且欢迎动画结束后）自动查询；符合条件且未领取则弹窗，点领取后显示到账与余额并派发 `flute:credits-changed`；已领、停用、过期、不符合对象或接口失败均不打扰。管理端「发布新一轮」会生成新 `campaign_id`，让已领过的人也能再领一次（有二次确认）。

## 2. 验证记录（按站主要求只跑定向，不做全量回归）

- 后端定向（Docker 内，临时补 `sympy` 仅用于测试容器）：`test_welfare_campaign.py` **3 passed**；`test_solve_ai_v201.py -k "pricing... or ..."` **6 passed**；`test_solve_trial_quota.py -k ...` **5 passed**。合计 **14 passed**。
- 后端 Ruff：本轮改动的后端源码与测试文件 **All checks passed**。
- 前端定向：`welfare-claim.spec.ts`、`admin-solve.spec.ts`、`solve-store.spec.ts` 通过；首次四文件并行时 `solve-views.spec.ts` 有 2 条 5 秒超时，单独以 20 秒超时复跑这 2 条 **2 passed**（其余同文件用例首轮通过）。
- 前端类型检查/生产构建：`npm run build`（vue-tsc + vite build）**PASS**。
- 未跑后端/前端全量回归、未跑浏览器 e2e、未部署。

## 3. 已知偏差与未完成

- **未部署、未改线上数据**：本次只推 GitHub；部署后需同步部署环境 `APP_VERSION=3.2.2`，并在后台「大题陪写」确认旧环境已有的 420/400 覆盖值（若数据库里已写入旧值，代码默认降价不会自动覆盖，需站长在页面改成 120/100）。
- 成本是配置测算（输入 ¥2 / 输出 ¥8 每百万 token，2 次调用，40% 毛利），不是上游账单；罕见池故障转移超过 2 次时实际成本可能高于护栏估算，后续应按真实通道账单校准 `solve_*_cost_per_m`。
- 福利只发 Credits，不包含激活码/会员天数等其他权益；后台未展示领取人数/明细，需要时可在 Credits 流水按 `reason=welfare_grant` 查询。
- 福利弹窗只对已登录用户显示；未登录访客不弹。用户关闭弹窗后本轮再次刷新页面仍会再弹，直到领取或活动关闭。
- 「发布新一轮」会重置本轮资格并立即开启弹窗；改动 Credits 数量只影响本轮尚未领取的人，已领者金额不追溯。

## 4. 关键文件

- 计费/额度：`backend/app/services/solve/billing.py`、`backend/app/services/credit_service.py`、`backend/app/services/solve_service.py`、`backend/app/api/v1/solve.py`
- 福利：`backend/app/services/welfare_service.py`、`backend/app/api/v1/welfare.py`、`backend/app/api/v1/router.py`、`backend/app/models/site_config.py`
- 后台：`frontend/src/views/admin/AdminWelfareView.vue`、`frontend/src/views/admin/AdminSolveView.vue`、`frontend/src/views/admin/AdminLayout.vue`、`frontend/src/router/index.ts`
- 用户弹窗：`frontend/src/components/common/WelfareClaimDialog.vue`、`frontend/src/api/welfare.ts`、`frontend/src/App.vue`
- 测试：`backend/tests/test_welfare_campaign.py`、`backend/tests/test_solve_ai_v201.py`、`backend/tests/test_solve_trial_quota.py`、`frontend/src/__tests__/welfare-claim.spec.ts`、`frontend/src/__tests__/admin-solve.spec.ts`
