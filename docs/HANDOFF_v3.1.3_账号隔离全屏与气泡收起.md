# HANDOFF — v3.1.3 AI 题严格账号隔离、全屏按钮、计算器入口与气泡收起

完成时间：2026-12-21

## 1. 本阶段做了什么

1. **AI 出题/错题陪写严格账号隔离（追加问题1）**
   - `solve_service.py` 新增单一可见性规则 `solve_problem_account_clause/pure problem_visible_to_user`：`source != 'ai'` 的抽取题照旧按书可见；所有 `source == 'ai'` 行只能由 `created_by == 当前账号` 读取，`created_by IS NULL` 的历史/已删账号无主题不再当作公共题公开。
   - 书内题单、`/solve/recent` 的 problems、attempts、error_items 都加同一过滤；错题队列也过滤。
   - `_load_published_problem` 开题入口加账号校验；`load_owned_attempt` / `load_owned_error_item` 在原有 user 归属之外再校验所挂题目；`_latest_attempt_problem` 对 `/check` 语境同样过滤。他人或无主 AI 题的所有学生入口统一 404（不透露存在）。管理员后台审核面不在学生入口规则内。
   - 不改表/不加迁移/不删除历史数据；之前已存在的越权 attempt/error-item 行仍在库中但被所有学生入口隐藏，之后无主历史 AI 题仅管理员仍可见。
2. **计算器入口按钮竖排重叠（追加问题2）**
   - `ScientificCalculator.vue`：`writing-mode: vertical-rl` 从整个按钮移到一个 `.calc-trigger__label` 文字 span；按钮保持水平书写 + 纵向 flex 居中，图标和「计算器」依次上下，标签 `text-orientation: upright; line-height:1.2`。
3. **顶栏两端全屏按钮（追加问题3）**
   - `AppHeader.vue` 顶栏最左与最右各一个 `header-fullscreen-left/right` 按钮，标准 Fullscreen API + webkit 前缀回退；`fullscreenchange/webkitfullscreenchange` 同步，按 Esc 退出也会恢复。文案、`aria-label`、`title`、`aria-pressed` 在「全屏」/「退出全屏」间同步，两个按钮任一触发都全屏/退出。
   - 全屏申请被浏览器拒绝时不乐观改文案；不支持 API 时按钮禁用并提示。≤1460px 搜索提前收为图标，为1366–1440单行加入两端按钮留宽；≤680px 隐藏两端全屏按钮（手机不在需求范围），触摸/鼠标全宽度原无溢出门禁继续通过。
4. **AI 问答气泡收起/展开（追加问题4）**
   - `AiCapsule.vue` 新增独立 `bubblesCollapsed` 状态；问答已有气泡时输入条内渲染 `capsule-bubbles-toggle`，默认「收起」，点后只隐藏气泡并变「展开」，再点恢复；不调用模式切换、不取消流、不清草稿/消息，chip仍为「问答」，输入仍可用。显式切换模式/切书时复位为展开。≤640px 仅图标但保留 aria-label。

版本：`frontend/package.json`、lock、`backend/app/core/config.py`、`backend/pyproject.toml`、`.env.example` → **3.1.3**；本机 `.env`/`deploy/.env` APP_VERSION 同步（不入库）。无新依赖/无迁移，迁移 head 仍 `0053_project_workspaces`。

## 2. 验收门禁结果

- **前端全量单测**：`npm test -- --reporter=dot` → **1297 passed / 3 skipped**（93 spec 文件，90 passed /3 skipped；238.98s；exit 0）。
- **前端类型检查 + 生产构建**：`npm run build` exit 0；`vue-tsc --noEmit -p tsconfig.app.json` 零错误；`vite build` 3195 modules、18.11s（仅既有 dynamic-import/chunk 提示）。
- **新增真实 Chromium e2e**：`npx playwright test e2e/v313-ui.spec.ts e2e/header-layout.spec.ts --workers=1` → **11 passed（2.1m）**。
  - 全屏：1440×900、1024×768、768×1024 三视口，两端按钮在屏内，点左按钮 → `document.fullscreenElement` 为真、两端都显示「退出全屏」/`aria-pressed=true`，点右按钮 → 退出并恢复「全屏」。
  - 气泡：768、1440、1024 三视口循环收起/展开，气泡消失/恢复、按钮「收起↔展开」、chip 始终「问答」、输入仍启用且草稿保留、历史文本恢复；实测 toggle 在输入条内。
  - 顶栏回归9条：新增两端全屏按钮纳入控件边界检查，1920→768×鼠标/触摸、管理员+长标题+试用+余额、学组宽度/高亮过渡/滚动/reduced-motion 全通过。
- **计算器真实几何**：`npx playwright test --config=playwright.slow.config.ts e2e/calculator-layout.spec.ts --workers=1` → **7 passed（35.9s）**。新增3条在1440×900、1024×768、768×1024：按钮 writing-mode=horizontal-tb、标签 vertical-rl；每个汉字独立 client rect 均在按钮内、相邻无 >0.5px 实际重叠（实测仅 0.016px 亚像素擦边），图标在文字上方；旧4条普通/科学切换几何继续通过。
- **旧 e2e 回归**：`e2e/v240.spec.ts e2e/v250.spec.ts --workers=1` → **5 passed（1.1m）**；`PW_TABLET=1 npx playwright test e2e/tablet-fixes.spec.ts --project=chromium-tablet --grep "顶栏|计算器" --workers=1`（正常动效配置）→ **14 passed（2.9m）**。慢机 reduced-motion 配置不适用于「宽度 transitionrun>0」这条旧顶栏断言（reduced-motion 本应无过渡），故该专项用正常动效配置跑；计算器7条用 slow 配置稳定通过。
- **后端 Docker 内定向**（`/opt/venv/bin/python` + 临时 `pip install --target /tmp/pydeps sympy`）：`tests/test_solve_v211.py tests/test_ai_charts_v240.py tests/test_projects_v250.py tests/test_router_assembly.py -q --deselect tests/test_solve_v211.py::test_symbolic_zero_root_and_huge_power_degrade` → **106 passed, 1 deselected（44.59s）**。其中 `test_solve_v211.py` 单独 **14 passed /1 deselected（18.55s）**。
  - 新增两条双账号回归：① owner/other 在同一本书，owner 的 AI 题与无主历史 AI 题都不进 other 题单/最近；owner 只看到自己的 AI + 抽取题，并仍可开自己的题；② other 对 owner AI/无主题开题均404，预置的越权 attempt/error-item 在 hint/reveal/step1/step2、错题队列、最近作答/错题全部隐藏或404，`/check` 不调用模型；数据库未新增 attempt。
  - 既有 `test_symbolic_zero_root_and_huge_power_degrade` 仍是 Docker SymPy 环境差异（`uncertain != correct`），本轮未改符号模块，保持 deselect。其它 solve 旧文件未全部重跑；已定向跑 `test_solve_core_v2.py -k foreign` →2 passed，`test_solve_ai_v201.py` 到第9条仍是同类 SymPy 环境失败，非隔离断言。
- **Ruff**：改动后端文件 `ruff check --ignore D415,S104` 全通过（D415/S104 是未改动的既有行）。

## 3. 已知偏差与未完成

- **严格隔离口径**：历史 `created_by=NULL` 的 AI 题从此对所有学生隐藏（包括原命制账号已注销的情形）；不做自动认领、不物理删除。若需恢复可人工核对后回填 created_by；抽取题（`source!='ai'`）不受影响。
- **全屏能力取决于浏览器**：标准/`webkitRequestFullscreen` 可用才启用；微信内置浏览器、部分 WebView/受限 iframe 可能禁用全屏按钮并提示「当前浏览器不支持全屏」。手机≤680px 隐藏该按钮。
- **气泡收起仅限问答模式**：费曼模式不显示该按钮也不受影响；收起期间用户仍可继续发问题，气泡保持收起直到手动展开（有意行为）。切换模式/切书重新展开。
- **未部署、未操作线上数据**：本轮仅提交推送 GitHub main；部署后如要站点实际版本显示 3.1.3，需同步部署环境 `APP_VERSION`。

## 4. 关键文件

- 隔离：`backend/app/services/solve_service.py`、`backend/app/api/v1/solve.py`、`backend/app/models/solve.py`、`backend/app/services/solve/ai_problem.py`、`backend/tests/test_solve_v211.py`、`backend/tests/test_solve_ai_v201.py`
- 计算器：`frontend/src/components/common/ScientificCalculator.vue`、`frontend/e2e/calculator-layout.spec.ts`
- 全屏/气泡：`frontend/src/components/layout/AppHeader.vue`、`frontend/src/components/ai/AiCapsule.vue`、`frontend/src/__tests__/solve-v211.spec.ts`、`frontend/src/__tests__/ai-capsule.spec.ts`、`frontend/e2e/v313-ui.spec.ts`、`frontend/e2e/header-layout.spec.ts`
- 版本：`frontend/package.json`、`frontend/package-lock.json`、`backend/app/core/config.py`、`backend/pyproject.toml`、`.env.example`
