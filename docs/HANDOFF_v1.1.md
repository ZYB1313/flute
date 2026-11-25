# HANDOFF — v1.1 八项缺陷修复与体验迭代

完成时间：2026-11-22（本地开发栈）
基线：v1.0.0 收尾（git `48f717f`）之上迭代。本文记录本轮全部改动、根因与验证方式。

---

## 1. 八项修复逐条说明

### ① 导入知识库后首页书籍按钮显示 0 条目

**根因**：首页读的是 `Space.node_count` 冗余列，而导入管线从不回填它（只有演示种子脚本写过），
所以任何真实导入的书都显示 0。

**修复**（双保险）：
- `services/content.py::spaces_to_out` 改为**按可见范围实时计数**（一次查询，文件夹不计入，
  软删/未发布由 `apply_node_scope` 排除）。读者看到的数字=自己能打开的条目数，草稿书诚实显示 0。
- `services/node_lifecycle.py::recount_space` 顺带回填 `Space.node_count`；导入结束与整包幂等
  命中时都会调用（`import_service.py`），旧书重传同一 zip 即可自愈计数。

**回归**：`tests/test_import_hierarchy_v1_1.py`（含把冗余列故意清零后端点仍报正确数字的用例）。

### ② 关系图谱不再把标签作为节点

**现状核查**：图谱顶点本来就只来自 `nodes` 表（`build_graph` 排除 folder），标签从未成为顶点；
但每个顶点携带 `tags` 字段，是「标签混进图」的诱因。

**修复**：`GraphNode.tags` 字段与聚合里的标签回填查询一并移除（后端 schema/service + 前端
types/夹具）。标签的唯一展示处仍是标签云（B5）。

**回归**：`tests/test_graph_book_picker_v1_1.py::test_graph_vertices_carry_no_tags`。

### ③ 图谱页书籍下拉 + 单书知识清单

- 后端 `GET /graph?space=<slug>`：复用 `scoped_graph` 的双闸收窄（读者与管理员都被约束），
  不可见 slug 一律 404。
- 前端 `GraphView.vue`：头部新增书籍下拉（全部书籍/各书）；选书后按书取图，并可展开
  「知识清单」面板（该书全部非文件夹节点，内滚，点击按所选书 slug 打开文档）。
- 单击图谱节点打开笔记时优先用所选书 slug，修复跨书跳转用错 slug。

**回归**：后端 4 条（含管理员也被收窄、未知 slug 404）；前端
`reader-interaction.spec.ts` 新增 2 条（按书取图、清单展开与跳转）。

### ④ 费曼模式写入「我的学习」看板 + 收尾清单「本章无薄弱点」假象

**根因（确定性缺陷→概率性表象）**：费曼端点复用**对话**组装器，C5 预算 400 token 小于费曼
system 提示本身（约 1300 token），`remaining=max(0,400-fixed)` 恒为 0 —— 历史、资料、画像全被
裁光。收尾轮模型看不到任何作答证据，只能概率性输出 `{"weaknesses":[]}`。落库链路本身是通的
（P2-2 已实现），所以看板「看不到费曼」其实是空清单造成的。

**修复**：
- `rag_context.py` 新增 `assemble_feynman_messages`：独立预算
  （`AI_FEYNMAN_CONTEXT_BUDGET_TOKENS`，默认 2600）+ **历史优先**裁剪 + 窗口覆盖整轮题数。
  对话的 400 预算与裁剪顺序一字未动（C5/门禁三不受影响）。
- 费曼提示词升级 `feynman-1.1.0`：收尾必须逐题核对本轮问答记录；仅全对才允许空清单；
  声明与命题共用薄弱点数据面。版本种子入迁移 **0020**；对照表登记 **N07–N09**。
- 收尾按钮门控（N09）：只在最后一题讲述提交后可点（组件禁用 + store 第二道闸）。
- 看板薄弱点回传 `source`（feynman / quiz_review_queue），前端标注「费曼讲解/命题测验」。
- **迁移修复**：0013 原样导入「活常量」播种，提示词一升级新建库就会撞唯一键。现改为导入
  冻结模块 `feynman_prompt_v1_0_0.py`（哈希与生产库历史行逐字核对一致），0020 再播 1.1 行。

**回归**：`tests/test_feynman_collab_v1_1.py` 6 条（收尾保留整轮证据、超预算丢最旧、对话形状
不变、提示词新约束、来源回传、weakness 行可供重考）；前端 feynman-panel/store 门控用例。

### ⑤ 刷新页面就登出 + 登录期限 30 天

**根因（两层）**：
1. Cookie `Secure` 按 `APP_ENV==production` 推断。站点未装 TLS 走 HTTP 时浏览器**拒收**
   Secure cookie → 刷新后无刷新凭据 → 登出。
2. 前端把「刷新请求没得到结论」（超时/5xx/429）与「服务端拒绝会话」混为一谈，一律清登录态。

**修复**：
- `config.py::cookie_secure_for(forwarded_proto)`：按 nginx 转发的 `X-Forwarded-Proto` 判定，
  https 才加 Secure；显式 `SESSION_COOKIE_SECURE` 仍可覆盖。设置/删除 Cookie 同源判定。
- 前端 `client.ts`：刷新结果三态（ok/failed/transient）；瞬时失败不清会话，boot 探测重试一次；
  专用 `TransientRefreshError` 让 boot 区分「未判定」与「明确拒绝」。
- 登录期限：`refresh_token_ttl_days` 默认 **30**，三份 .env 同步。会话行、刷新 JWT、Cookie
  Max-Age 全部同源派生，无需迁移；存量会话下次刷新即轮转到新期限。

**回归**：`test_hybrid_session_cookies.py`（Secure 随协议双向 + 显式覆盖）、
`session-refresh.spec.ts` 3 条（真实拦截器链路）。

### ⑥ 书籍导入按文件夹生成章节目录

**根因**：导入只处理文件条目，文件夹被扁平化忽略，`parent_id` 从不赋值。

**修复**：`import_service.py::_ensure_folder_chain` —— 压缩包内每个文件夹逐级建 FOLDER 节点
（path=目录前缀，标题=文件夹名），文件挂到最深文件夹；嵌套目录逐层建链。
- 文件夹是结构不是条目：不进导入报告、不计首页条目数、无正文行。
- 已导入旧书重传：逐文件 sha 跳过**不妨碍**层级修复（parent 指针照常补齐）。
- 文件夹路径与既有文档路径冲突时安全退回根级，不覆盖不报错。
- 路径保持原样（不剥公共前缀）：path 是增量对比键，改写会导致整书重复导入。

**回归**：`test_import_hierarchy_v1_1.py` 7 条（层级、嵌套、旧书自愈、冲突、端点连线）。

### ⑦ 登录页激活码查询下拉默认收起

- `LoginView.vue`：`lookupOpen` 初值 true→false。
- `CodeFloatingWidget.vue`：`lookupCollapsed` 初值按当前路由判定 + watch 加 immediate，
  首屏直接落在登录页也收起（原来 watch 无 immediate，首屏恒展开）。

**回归**：`login-email-empty.spec.ts` 新增 2 条；`code-widget.spec.ts` 既有用例保持绿。

### ⑧ 「我的学习」看板不可下滑

**根因**：`.learning` 单层承担排版，按内容长高，超出被 `reader-layout__main` 的
`overflow:hidden` 裁掉，全链无滚动容器。

**修复**：双层结构（与 HomeView 同款）——外层 `.learning` 全高内滚，内层 `.learning__inner`
居中排版。

**回归**：`learning-view.spec.ts` 结构用例；真实浏览器验证见 §3。

---

## 2. 版本号

`app_version` / 前端 package / 三份 .env 的 `APP_VERSION` 统一 **1.1.0**。

## 3. 验证方式（复现命令）

```powershell
# 后端（测试容器 kbsite-d-pg@55432 / kbsite-d-rd@56379 必须先起着）
cd C:\kb-site\backend
$env:DATABASE_URL="postgresql+asyncpg://kbsite:kbsite_dev_password@127.0.0.1:55432/postgres"
$env:POSTGRES_MAINT_DB="postgres"; $env:REDIS_HOST="127.0.0.1"; $env:REDIS_PORT="56379"
$env:APP_ENV="development"; $env:DEV_MODE="true"; $env:PYTHONIOENCODING="utf-8"
.\.venv\Scripts\python.exe -m pytest -q --no-header -p no:randomly

# 前端
cd C:\kb-site\frontend
npm run typecheck; npx vitest run; npm run build
```

新增测试文件：
- `backend/tests/test_import_hierarchy_v1_1.py`（7）
- `backend/tests/test_graph_book_picker_v1_1.py`（4，真实迁移库）
- `backend/tests/test_feynman_collab_v1_1.py`（6）
- `frontend/src/__tests__/session-refresh.spec.ts`（3）
- 既有文件内新增：reader-interaction 2、feynman-panel 2、learning-view 2、login-email-empty 2

## 4. 部署注意

- **必须重建后端镜像**（完整栈不挂载代码）并 `alembic upgrade head` 到 **0020**。
- 前端镜像同样重建（图谱下拉、看板滚动、登录页收起都在前端）。
- 存量会话仍按旧 7 天到期，用户下次刷新/登录即进入 30 天窗口；无需数据迁移。
- 旧书想要章节目录与正确条目数：重传同一 zip 即可（幂等命中也会重算计数；逐文件跳过仍会
  补齐文件夹层级）。
- `AI_FEYNMAN_CONTEXT_BUDGET_TOKENS` 新环境变量（默认 2600，范围 800–8000），线上可按通道
  上下文余量调整。

## 5. 已知边界

- 费曼收尾清单质量仍依赖模型遵循提示词；本轮把「证据被裁光」这一确定性根因修掉，并加了
  逐题核对约束与末题门控，但模型输出无法在代码层强制非空（全对时空清单是合法结果）。
- 图谱「标签节点」在代码层从未存在；若用户在某本书里看到疑似标签的节点，那是与标签同名的
  真实文档（数据问题），不是聚合逻辑。

## 6. 本轮实测结果（2026-11-22，本地完整栈）

| 验证 | 结果 |
|---|---|
| 后端全量 pytest | **1199 passed**（宿主机 + 测试容器 55432/56379） |
| 前端全量 vitest | **390 passed / 3 skipped（38 文件）** |
| typecheck / build | 均 exit 0 |
| 升级前备份 | pg_dump -Fc → 还原到一次性库逐表对账 15 张表行数全一致（备份在 `backups-local/`，已 gitignore） |
| 迁移 | 一次性容器 `run --rm app migrate` 升到 0020，既有表行数零变化 |
| 登录 Cookie | HTTP 部署下不再带 Secure；Max-Age=2592000（30 天）；刷新轮换正常 |
| 浏览器实测 | 刷新后保持登录；首页新书显示「47 个条目」；书籍页按文件夹分 9 组；图谱下拉选书后 8 节点无标签、知识清单 8 条可内滚；学习看板可滚到底（scrollTop 0→441）；登录页查询面板默认收起 |
| 费曼真实上游实测 | 3 题（故意含糊/错误作答）→ 收尾清单生成 3 条薄弱点（错误/未作答/部分正确），落库 1 快照+3 weakness，看板 feynman_rounds=1、薄弱点带 source=feynman、复习队列含该概念 |

**验证遗留物（站主可自行删除）**：
- 账号 `v11check@example.com`（读者）、`v11admin@example.com`（管理员，口令 `V11-Check-9834-xK`）
- 书籍 `v11-check`（微积分上 47 篇 + 10 文件夹）及其导入批次
- 费曼实测记录 round `v11-live-2`（v11check 名下）
- 验证期间 `site_config.mail_backend` 曾临时切 dev，**已恢复 smtp**

**本地开发提示**：完整栈 API 只经 nginx:80，vite 代理默认指向 8000 不通；
`VITE_PROXY_TARGET=http://127.0.0.1:80 npm run dev` 即可（配置已支持该环境变量）。
