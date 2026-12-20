# HANDOFF — v2.3.0 数学建模 PBL 试点：管理后台、章节回链与整体验收

完成时间：2026-12-19

## 1. 本阶段做了什么

- 新增 `frontend/src/api/adminPbl.ts`：类型化接入现有 `/api/v1/admin/pbl` 全部内容运营端点，无新增后端端点。
- 新增 `/admin/pbl`「PBL 与内容源」：`AdminPblView.vue` 编排 9 个面板/编辑器组件（总览、微项目列表、校样编辑、内容源、AI 草稿、路径、提示词、导入导出、版权投诉）及共享样式 `pbl-admin.css`。后台左侧菜单已加入口。
- 微项目用「结构表单 + 三幕 JSON」编辑，校验与发布闸门仍只在服务端；来源/微项目/路径/AI 草稿/导入均走既有审核流程。退回与投诉推进要求备注，下架/删除/永久移除等二次确认；界面导入必须先干跑再看报告。
- 修复 `backend/app/services/pbl/links.py`：章节公开投影补 `node_id`（UUID 字符串），与学生端 `ChapterLink` 的 `{ slug, nodeId }` 路由一致；内部 `space_id` 仍不下发。
- 真实浏览器发现并修复 `PblMicroView.vue`：完成页知识点 `brief` 与参考说法 `sample` 原为纯文本，会把 `$...$` 原样显示；改用 `AiMarkdown` 渲染，公式正常排版。
- 修复后台窄屏导航 `AdminLayout.vue`：≤900px 改为顶部横向可滚动原生按钮导航，桌面仍用 NMenu；窄屏页头标题不再竖排、邮箱隐藏。
- 新增 `docs/数据接入说明.md`，覆盖内容包字段、各步骤题型、审核/发布 blockers、管理 API、导入导出和排错。
- `frontend/package.json` 与 lock 根版本同步为 `2.3.0`；未引入新依赖。
- 新增前端测试 `admin-pbl-api.spec.ts`、`admin-pbl-v230.spec.ts`，并加强对 `pbl-v230.spec.ts` 的章节 href 与总结公式断言；后端加强 `test_pbl_v230.py` 的章节 `node_id` 集成断言。

## 2. 验收门禁结果

- **前端全量**：84 passed / 3 skipped files（87）；1206 passed / 3 skipped tests（1209），耗时 589.43s（日志 `frontend/test-results/final-frontend.log`）。基线：82 passed / 3 skipped files，1185 passed / 3 skipped tests。
- **生产构建**：`npm run build` 通过（含 `vue-tsc --noEmit -p tsconfig.app.json` + Vite）；`built in 49.49s`。仅既有 UI vendor chunk >500kB 提示，无构建失败。
- **后端定向**：`test_pbl_v230.py -k "weak_knowledge_enters or starter_pack_is_valid or nothing_is_visible_before_review or import_is_itemised_and_round_trips or drafts_are_validated_but_never_stored or prompt_versions_switch_and_roll_back"` → 6 passed, 34 deselected；ruff 改动文件通过。
- **后端全量**：2023 passed, 5 warnings，耗时 1086.09s（0:18:06），`PYTEST_RETURN_CODE=0`、`PROCESS_EXIT=0`（日志 `backend/backups-local/final-backend-exit.log`）。宿主机解释器在打印汇总后的退出阶段发生原生 `0xc0000005`（`python312.dll`），因此用只负责刷新输出并转发 pytest 返回码的包装器重跑确认；此前两次普通全量也都是 2023 passed 后才在退出阶段崩溃。5 条 warning 均是既有异步清理/Pytest 标记提示，没有失败用例。
- **真实浏览器**：`frontend/test-results/e2e_pbl_v230.mjs` → `E2E_RESULT PASS`。独立库 `kbsite_pbl_e2e`（不是生产库），真实 Chromium + 当前 Vite 前端 + 本地 uvicorn 后端；涵盖管理员 UI 登记/通过来源、从模板新建/校验/保存/发布微项目、模板干跑再写入、装载起步包、批量审核；学生 UI 登录，问题库/三幕工作区/总结回看/复习/路径，完成 `risk-flag` 后真实点击“在你的书里：贝叶斯公式”落到含 KaTeX 的章节页；1440 与 390 宽、深浅色，均无页面横向溢出、无 `pageerror`、无 admin PBL 4xx/5xx。截图在 `screenshots/pbl-*.png`（按 .gitignore 不入库）。

## 3. 关键决策与理由

- **不复制校验器**：后台表单只负责编辑，保存/发布规则统一走服务端。三幕题型分支多，用可读 JSON 编辑器而不是九套易漂移的题型表单；校验按钮即时给精确路径，示例模板与 AI 草稿可回填。
- **发布仍是人的动作**：批量导入、来源通过、微项目发布都是显式步骤；已发布内容被导入改动或不再满足条件会回 `pending`，界面没有绕过闸门。
- **AI 只是草稿**：调用结果只在内存，打开校样编辑器后点保存才入库；`structuredClone` 不能克隆 Vue 响应式 Proxy，因此用 JSON 深拷贝隔离草稿。
- **章节链接只多给路由所需 id**：`public_chapters` 暴露 `node_id`，不暴露 `space_id`；管理员或越权不可见节点仍不进入结果。
- **移动端后台采用原生横向导航**：沿用全站 token；比强行横排 NMenu 更可控、可键盘操作；侧栏内容很多时首屏不再被菜单占掉。
- **验收数据库隔离**：重置/种子脚本与 E2E 脚本只在 `backend/backups-local/` 与 `frontend/test-results/`（均 gitignore）；用专用 `kbsite_pbl_e2e` 库及测试 Redis 56379，不写生产数据，不调用真实 AI 上游。

## 4. 已知偏差、风险与未完成

- **AI 拆解真实上游未跑**：后端脚本化 Gateway 单测与前端交互联调通过，但本轮浏览器验收没有配置真实模型通道调用 `POST /admin/pbl/drafts`；上线前需在已配通道的预发/生产用小样例验证。AI 不替代人工审核。
- **三幕编辑体验是 JSON 而非逐题型可视化**：功能完整、服务端校验有错误定位，但非技术运营需要先参照《数据接入说明》和示例模板；后续可逐步加 choice/numeric 等结构化子表单。
- **旧后端全量日志的失败**：接手前 `backend/pytest_full.log` 为 `1 failed, 1912 passed`，失败在 `test_self_build_worker_engine_v125.py::test_pool_keys_allow_empty_main_key`（fake 缺 `retry_after_sink`）。本轮最终全量未复现该失败，以 §2 的退出码与汇总为准。
- **宿主机后端测试退出阶段异常**：两轮普通全量（含按红线 `import pymupdf`）都在 pytest 打印 `2023 passed` 之后、解释器关闭时由 `python312.dll` 触发 `0xc0000005` 并让进程退出码变为 `-1073741819`。最终用只做 `flush + os._exit(pytest 返回码)` 的包装器复核，整轮退出码为 0，pytest 返回码也是 0；它不改任何断言或结果，只绕开原生析构。测试汇总本身无失败；这个现象是当前 Windows 宿主机运行时/依赖退出问题，建议后续在 Linux 测试容器复核，CI 不要只看尾行。
- **接手时本机 Docker 状态**：`kbsite-app`、`kbsite-nginx` 已在 Restarting（早于本轮改动）；本轮未动部署脚本/生产容器，也未把改动部署上线。上线仍需按现有发布流程构建、迁移、重启并检查容器健康。
- 截图与验收脚本是本地过程证据，按现有 `.gitignore` 不入库；如需 CI 化，可后续把 E2E 变成受控 fixture 测试并纳入流水线。

## 5. 环境事实与下一阶段开工前必读

- 迁移 head：`0051_quiz5_pbl_prompts`；本轮无新表/新迁移/新端点。数据库测试容器 `kbsite-v17-pg@55432` / `kbsite-v17-rd@56379`，E2E 曾用本机 `8010` 后端与 `5173` Vite（已停止，专用 e2e 库/临时脚本可清理）。
- 后端约束：`PYTHONPATH=` 置空、预导入 `pymupdf`、`DATABASE_URL` 指向测试容器；本机还观察到汇总后的原生退出码异常（见 §4），需用显式返回码包装器复核，不能只看尾行汇总。前端 typecheck 必须 `-p tsconfig.app.json`。带表单的 vitest 新测试用 `// @vitest-environment jsdom`，不要回 happy-dom。
- 先读：`docs/数据接入说明.md`、`backend/app/api/v1/admin/pbl.py`、`backend/app/services/pbl/schema.py`、`frontend/src/api/adminPbl.ts`、`frontend/src/views/admin/AdminPblView.vue`、`frontend/src/components/admin/pbl/*`。
- 推荐下一步（按优先级）：① 按发布流程部署本轮到预发并用真实管理员/学生小走一遍；② 配真实 AI 通道验收草稿工作台与提示词新版本；③ 根据运营反馈补题型表单/草稿体验；④ 把 E2E 与视觉回归稳定纳入受控环境。
- 本轮资源影响：不新增依赖、队列或常驻进程；仅前端新增 admin 异步分包（`AdminPblView` 约 94kB / gzip 28.5kB），后端改动为 DTO 字段与测试。

## 6. 原始终端证据位置（本地、gitignore）

- `frontend/test-results/e2e_pbl_v230.mjs`、`final-frontend.log`、`final-build.log`
- `backend/backups-local/final-backend-exit.log`、`final-backend-pymupdf-passed-teardown-crash.log`、`PBL_V230_PLAN.md`、`PBL_V230_LEDGER.tsv`、`e2e_reset_db_v230.py`、`e2e_seed_v230.py`
- `screenshots/pbl-e2e-result.log`、`screenshots/pbl-admin-*.png`、`screenshots/pbl-student-*.png`（最终轮）
