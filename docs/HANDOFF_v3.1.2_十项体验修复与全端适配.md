# HANDOFF — v3.1.2 十项体验修复与电脑/平板适配

完成时间：2026-12-21

## 1. 本阶段做了什么

1. **顶栏宽度/高亮/溢出（问题 1）**：学组三套内容不再被隐藏的最宽一套撑开，容器宽度只跟随当前 cluster，切换时同步收放；高亮块改用 `getBoundingClientRect + nav.scrollLeft` 测量，修复过渡中 `offsetLeft=0` 导致高亮停在「学/阅读」处；品牌名可收缩省略，换行阈值调到 1360，试用/余额/管理员/长标题在 1920→768 与 320 均不挤出视口。
2. **顶栏非线性动效（问题 2）**：新增 `--ease-nav: cubic-bezier(0.65,0,0.35,1)`、`--t-nav: 420ms …`；高亮块、学组宽度、按钮/抽屉/菜单使用中速缓入缓出；`prefers-reduced-motion` 对当前/非当前 cluster、菜单、hover 全部取消过渡和延迟。
3. **计算器普通模式（问题 4）**：普通模式网格列改为 `minmax(0,0fr) minmax(0,1fr)`，DOM 第一子科学键区收为 0 宽，基础键区填满面板；科学模式、≤460px 堆叠和模式过渡保持不变。
4. **刷题近 48 小时（问题 3）**：`GET /solve/recent` 的 problems 区在 `ORDER/LIMIT` 前按数据库时钟过滤 `created_at >= now() - interval '48 hours'`；书内列表、开题、attempts/error_items 不受限。前端标题/说明/空态写明 48 小时，`recentError` 时不误报暂无。
5. **项目模式思路面板（问题 5、9）**：第二幕新增 `micro--thread`；米色画布 flex-grow 吃满剩余高度；`ThreadCanvas` 新增 `mode="column"`，右栏思路卡纵向排开、编号/连线重画；容器 ≥640px 时画布内两栏：左侧备选卡与「用不上」单列、右侧「我的思路」；标题/步骤/工具条/来源压缩，卡片文字不截断，`.micro` 仍是唯一滚动器以保留长列表拖动自动滚动。第三幕回看仍用原蛇形布局。
6. **模式选择层（问题 7）**：抽屉与胶囊条同属输入条锚点 `.ai-capsule__composer`（`position:relative`，位于气泡历史之后），`bottom:calc(100% + var(--sp-2))` 始终在输入条上方 8px；展开完整面板时同时收起抽屉。另修复 ≤900px 文档目录浮标遮住胶囊发送按钮：目录入口抬到胶囊上方。
7. **自己的项目 AI 助手滚动（问题 10）**：卡点线程移除 `overscroll-behavior:contain`（改 `overscroll-behavior-y:auto`），滚到边界可链到外层 `.project__rail`（rail 自身仍 contain）；发送、流式 delta、结束换「收进画板」按钮、切换卡点后按贴底状态跟随，用户上翻时暂停自动贴底。
8. **AI 生图前确认（问题 6）**：新增 `proposeChart()` 从问题+回答自动选一类并给出类型、思路理由；入口不再提供五类选择菜单，点击只开确认卡，明确展示「将生成什么、按什么思路、价格、试用剩余」；确认才调用生成。流式中的回答不出入口；取消/Escape/外部点击不触发生成。
9. **AI 生图试用 3 次（问题 6）**：`GET /ai/charts/meta` 增加 `trial: {limit,used,remaining} | null`；试用态按账号从试用起始累计 `generating/ready`，默认 3 次，可在 `site_config.ai_chart_trial_limit` 调；钱包 `FOR UPDATE` 锁内校验防并发超发；失败退款行不计次；超限返回 403 `AI_CHART_TRIAL_LIMIT=40315`，不扣 Credits。前端显示「试用体验剩余 x/3 次」、0 次禁用确认并提示激活；生成结束强制刷新元数据。3 次仍按现有 Credits 计费，也仍计入原每日 AI 动作上限；没有改成免费。
10. **AI 生图稳定性（问题 8）**：生图调用优先 `deepseek-flash`（真实通道探针验证过的模型；网关仍保留默认降级）；几何断言只读 polygon 自身 label/detail，不再把步骤里提到「正方形/矩形」的普通三角形误判（错误特殊图形坐标仍拒绝）；function_plot 自然步长如 0..1/0.1 自动等距抽稀到 ≤9 档并保留两端/default，不再因 10+ 档直接失败；各类型 prompt 写明实际字数/数量/范围/引用上限；重试反馈 160→400 字、上一版 1200→1600 tokens，预算不足时自动去掉重复引用；上游流中途 ERROR 在剩余尝试次数内重试；退款提示不再重复。
11. **测试基建**：Playwright `outputDir` 移到 `frontend/.playwright/test-results` 并在 Vite watcher 忽略，避免测试结果写入 `frontend/test-results` 被 dev server 误判为源码修改而整页热更新（曾打断几何采样/路由）。

无新增数据库迁移，迁移 head 仍 `0053_project_workspaces`；无新增 npm/Python 依赖。

## 2. 验收门禁结果

- **前端类型检查 + 生产构建**：`npm run build` exit 0；`vue-tsc --noEmit -p tsconfig.app.json` 零错误；`vite build` 3195 modules、16.81s、成功（仅既有 dynamic-import/chunk-size 警告）。
- **前端全量单测**：`npm test -- --reporter=dot` → **1295 passed / 3 skipped**，93 spec 文件 90 passed /3 skipped，523.38s，exit 0。
- **新增真实 Chromium 回归**：`npx playwright test e2e/header-layout.spec.ts e2e/calculator-layout.spec.ts e2e/pbl-thread-layout.spec.ts e2e/v312-ui-fixes.spec.ts --workers=1` → **18 passed**（2.8m）。
  - 顶栏：9 条通过，覆盖 1920/1600/1440/1366/1280/1180/1080/1024/980/820/768 × 鼠标/触摸、管理员+长标题、宽度收放/高亮对齐/滚动/非线性/降 reduced；另 320 横向滚动对齐通过。
  - 计算器：桌面 1440×900、平板横屏 1024×768、平板竖屏 768×1024、手机 390×844 共 4 条：基础键均 ≥44×44、在面板内、pad 占满 stage、隐藏科学栏 0 宽、无横向溢出、往返科学模式后恢复。
  - 思路面板：1440×900、1280×800、1024×768、1080×810、820×1180、768×1024 六个视口 + Fig6 四张卡 + 横竖屏无刷新切换共 3 条。五张卡时 `.micro` client/scroll：1440 812/812、1280 676/676、1024 644/644、1080 686/686、820 1056/1056、768 900/900；左栏备选单列、右栏思路全纵排、连线 n−1、文字无截断。
  - 抽屉/滚动：模式层在 1440×960、1280×800、1024×768、1180×820、768×1024、820×1180 与输入条间隙 8px、左右对齐、无气泡/满气泡都成立；卡点教练 5 轮后贴底误差≤2px，32 次滚轮后链到 rail，覆盖 1440×960、1024×768、768×1024。
- **既有 e2e 回归**：`e2e/v240.spec.ts e2e/v250.spec.ts` → **5 passed**（搜索、订单取消、图表详情、项目同步、冲突选择）。
- **平板专项**：`PW_TABLET=1 npx playwright test e2e/tablet-fixes.spec.ts --project=chromium-tablet --grep "顶栏|计算器"` → 10 passed；4 条旧「横屏内容区」因断言 `>1180×0.82` 与有意的 60rem 阅读列上限矛盾失败，已把断言改为 `>min(82% 视口, 960)` 且 `≤962`（`pbl-v230.spec.ts` 同时锁定 60rem）。改后 5 条内容区：4 passed，1 条 1194×834 首轮瞬时找不到 `solve-generate`，**单独重跑 passed**。最终定向 14 条均有通过证据。
- **后端定向（Docker 网络内 `/opt/venv/bin/python`，临时 `pip install --target /tmp/pydeps sympy`）**：`tests/test_solve_v211.py tests/test_ai_charts_v240.py tests/test_projects_v250.py tests/test_router_assembly.py -q --deselect tests/test_solve_v211.py::test_symbolic_zero_root_and_huge_power_degrade` → **104 passed, 1 deselected**（34.20s）；其中 `test_ai_charts_v240.py` 单独 **22 passed**。
  - Docker 镜像/python 环境 `sympy` 版本导致既有 `test_symbolic_zero_root_and_huge_power_degrade` 断言 `uncertain != correct`，该测试与符号计算模块本轮零改动；宿主直连 `postgres` 不可解析、连容器 IP 遇 WinError121，是环境限制。
- **Ruff**：改动 Python 文件 `ruff check --ignore D415,S104` 全通过（D415/S104 是本次未动的既有行）。未做全仓格式化，避免无关大 diff。
- **已知无关失败**：`e2e/mobile.spec.ts` 本轮跑出 4 passed /11 failed（同批 v240/v250 的 5 条通过另计）；iPhone 登录被既有赞助查询浮标遮挡，Pixel 若干旧测试找已不存在的 `dock-chat/dock-quiz/dock-feynman`（v1.6 旧结构），与本次改动无关；手机不在用户要求的电脑/平板工作范围。

## 3. 已知偏差与未完成

- **48h 口径**：以现有 `SolveProblem.created_at`（`timestamptz`）为准；没有新增 `published_at`。因此审核后延迟发布、但创建超过 48h 的提取题不会回到「最近新出」，书内列表/开练仍可访问。若产品要严格按「审核发布时间」，应另立迁移增加 `published_at`。
- **AI 生图自动推断**：是现有上下文的确定性规则（新增具体理由与打分），不是额外模型调用，因此零延迟零费用、可单测；极端混合语境仍可能不如人工/LLM 判断。未新增「plan」付费调用。
- **生图稳定性未做真实付费通道大样本复测**：本轮修的是日志/代码证实的根因（几何叙述误触、自然参数档位、提示契约、传输重试、已验证模型优先）并有单测；线上真实成功率需发布后继续观察（建议看 `AiChart.status/error_text/tokens_used`）。未提高 `max_output_tokens=1600`/默认价格/尝试次数上限，复杂勾股拼接图仍可能被严格校验拒绝并全额退款。
- **试用 3 次是次数上限，不是免费额度**：仍扣 Credits、仍计原每日 AI 动作上限；失败退款不计入 3 次，但失败尝试本身照旧消耗了上游成本与每日调用计数。
- **顶栏 1361–1366 边界附近**：≤1360 使用两行（导航独占第二行），1366 以上单行；这是为容纳试用/余额/管理员状态的有意响应式行为，页面高度由 flex 自适应。
- **旧文档基线**：`docs/项目概述.md`/`项目交接总纲.md` 只更新当前版本/测试基线摘要，旧章节中 v2.5.0 历史叙述保留为沿革；英文 master handoff 仍为旧版历史材料。
- **未部署**：本轮只提交推送 GitHub main，不操作线上服务器/数据库；无迁移。部署后如需实际 APP_VERSION=3.1.2，应同步部署环境 `APP_VERSION`；本机 `.env`/`deploy/.env` 已本地同步（均不入库）。

## 4. 关键文件

- 顶栏：`frontend/src/components/layout/AppHeader.vue`、`src/styles/tokens.css`、`e2e/header-layout.spec.ts`
- 计算器：`frontend/src/components/common/ScientificCalculator.vue`、`e2e/calculator-layout*.ts`
- 刷题：`backend/app/api/v1/solve.py`、`tests/test_solve_v211.py`、`frontend/src/views/SolveView.vue`、`src/api/solve.ts`
- 思路面板：`frontend/src/views/PblMicroView.vue`、`src/components/pbl/ThreadCanvas.vue`、`e2e/pbl-thread-layout.spec.ts`
- 抽屉/滚动：`frontend/src/components/ai/AiCapsule.vue`、`src/components/project/ProjectCoachPanel.vue`、`src/views/DocView.vue`、`e2e/v312-ui-fixes.spec.ts`
- 图表：`frontend/src/components/ai/charts/AiChartLauncher.vue`、`src/utils/chartSuggestion.ts`、`src/stores/charts.ts`、`src/api/charts.ts`；`backend/app/services/ai_chart_service.py`、`api/v1/ai_charts.py`、`core/errors.py`、`models/site_config.py`、`tests/test_ai_charts_v240.py`
- 版本：`frontend/package.json`、`package-lock.json`、`backend/app/core/config.py`、`pyproject.toml`、`.env.example`
- 测试基建：`frontend/playwright.config.ts`、`vite.config.ts`

## 5. 环境事实

- 版本 **3.1.2**（package/lock、后端默认、pyproject、env example；本机 env 已同步）；迁移 head 不变。
- 测试产出目录改为 `frontend/.playwright/test-results`（已 gitignore）。
- 新截图在 `screenshots/pbl-thread-*.png`、`screenshots/tablet-landscape-*-nav.png`（gitignore，不属于仓库提交）。
