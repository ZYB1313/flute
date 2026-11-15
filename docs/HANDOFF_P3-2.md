# HANDOFF — P3-2 画线与批注（I1–I6）
完成时间：2026-11-14

## 1. 本阶段做了什么

- 新增 `backend/app/services/anchor_service.py` —— 锚点纯函数层：归一化、建锚（前后各 50 字）、三段式回找（精确 → 上下文编辑距离消歧 → mismatch）、Markdown 纯文本投影。与前端 `useAnchor.ts` 同口径。
- 新增 `backend/app/services/highlight_service.py` —— 双键读写、chapter_path 固化、状态翻转、**服务端游标流式导出**、批注计数。
- 新增 `backend/app/api/v1/highlights.py` + 挂进 `api/v1/router.py` —— 8 个端点。
- 改 `backend/app/services/import_service.py` —— 文档替换分支后调 `_relocate_highlights`（只升不降，失败不阻断导入）。**刻意不挂在 parse_pipeline**：C2 源码护栏禁止解析/图谱模块引用用户态表。
- 新增前端 `composables/useHighlightLayer.ts`（注入 mark/红点、选区取锚、callout 判定、闪烁 2 秒）、`stores/highlight.ts`（乐观更新+回滚、两级分组、批量勾选）、`api/highlights.ts`、`components/doc/HighlightToolbar.vue`、`views/HighlightsView.vue`。
- 改 `composables/useAnchor.ts`（加 `CONTEXT_CHARS`/`buildAnchorFromText`/上下文消歧，双参调用行为不变）、`api/client.ts`（加 `apiPatch`）、`api/types.ts`、`MarkdownRenderer.vue`（`@rendered` + expose）、`DocView.vue`、`router/index.ts`、`AppHeader.vue`、`styles/base.css`。
- 新增端点：`POST /highlights/spaces/{slug}/nodes/{node_id}`、`GET /highlights`、`GET /highlights/spaces/{slug}/annotation-counts`、`PATCH /highlights/{id}`、`DELETE /highlights/{id}`、`POST /highlights/bulk-delete`、`POST /highlights/resolve`、`GET /highlights/export`。
- **新增表或字段：0**。`highlights` 表与三个索引在 0011 已建齐，本阶段无迁移。

## 2. 验收门禁结果

- 门禁一（改字号/切深浅色/刷新后锚点仍准确）：**PASS** —— `highlight-gates.spec.ts` 6 项；注入产物零内联样式零坐标属性，主题/字号翻转与销毁重建后 HTML 逐字一致。
- 门禁二（改文档后标灰且数据保留）：**PASS** —— 3 项；mismatch 时零注入，锚点/语句/批注/章节四字段一字未动；改回原文自动恢复 active。
- 门禁三（导出四要素齐全 + 峰值 RSS 恒定）：**PASS** —— `EXPORT_RSS rows=20000 chars=2657779 growth_mb=0.03`（单跑）/ `-0.99`（全量跑）。**变异验证**：把游标改成 `.all()` → 该用例立即 FAIL，MD5 还原核对一致。
- 门禁四（越权 403）：**PASS** —— patch/delete/resolve/bulk-delete 四类越权全 403；批量混入他人 id 整批拒绝。**变异验证**：移除 `require_owned_resource` 的 user_id 比对 → 3 条越权用例 FAIL，MD5 还原核对一致。
- 回归：后端 **980 passed**；前端 **297 passed / 23 files**（3 项语料按设计跳过）；`vue-tsc` exit=0；ruff 全绿。
- 语料门禁：`SNAPSHOT files=75 callouts=231 katex=8934 tables=213`、`ANCHOR sampled=269 matched=269 rate=100.00%`、`ANCHOR_NORMALISED checked=30 ok=30`，exit=0 零 unhandled error。

## 3. 已知偏差与未完成

- **改了 F 组语料抽样的取样口径（未放宽阈值）**：`vault-anchor.spec.ts` 原用双参 `resolveAnchor`（无上下文）。升级后同一句在整篇出现多次会按 I2 判 mismatch —— 语料里确有此例（`Z={0,±1,±2,…}.` 在教材中出现 2 次）。旧实现取第一个属于 I2 禁止的「假装在原位」。现改为**按真实画线口径带前后 50 字上下文**，阈值仍是 100%。同时改用夹具既有的 `readCapped`（生产 200KB 截断），消除超长同步渲染导致的 birpc 心跳超时。
- **服务端重定位只升不降**：服务端无 KaTeX，Markdown 投影与前端渲染在公式上口径不同，据此降级会造成大片假标灰。权威判定在前端，服务端只把 mismatch 恢复成 active。`relocate_node_highlights` 返回 `demoted` 恒为 0。
- **重定位钩子挂在 import_service 而非 parse_pipeline**：C2 护栏（`test_stage_p1_1_tables.py`）禁止解析/图谱模块出现 `Highlight`/`highlights` 字样。第一版挂在管道里被该门禁抓红，已改为由导入服务在「文档替换」事件后单向通知。
- **I14 的「触发 search_vector 重建」未做**：属 I7–I19 后台阶段，本阶段不越界。
- **I13 软删未做**：`nodes.deleted_at` 仍不存在，删文档仍是物理删 + CASCADE 带走画线。属下一阶段。
- 故意没做：画线栏虚拟滚动（K5 弱网项，当前 500 条上限内无必要）。

## 4. 环境事实

- 数据库：迁移 head 仍是 **0013_prompt_templates**，本阶段零迁移。
- 一次性 pg=`kbsite-d-pg`@127.0.0.1:55432、redis=`kbsite-d-rd`@56379（均在运行）。
- pytest env：`DATABASE_URL=postgresql+asyncpg://kbsite:kbsite_dev_password@127.0.0.1:55432/postgres`、`POSTGRES_MAINT_DB=postgres`、`REDIS_HOST/PORT`、`APP_ENV=development`、`DEV_MODE=true`、`PYTHONIOENCODING=utf-8`；用 `backend/.venv/Scripts/python.exe -m pytest -p no:randomly`。
- 新增环境变量：**无**。
- 内存实测：导出两万条峰值增长 0.03MB；无常驻内存增量。

## 5. 下一阶段开工前必读

- `docs/MASTER_PROMPT.md` I7–I20、`backend/app/api/v1/admin/`、`backend/app/services/import_service.py`、`version_service.py`、`app/models/ai.py`、`app/services/code_pool_service.py`。
- 卡点：语法探测报告 已确认 / 费曼对照表 已确认 / 本阶段四条门禁 全绿。
- 下一步待办：
  1. I7/I8 中间件级 role 守卫（若尚未有）+ 后台六页。
  2. I13 软删 `nodes.deleted_at` + 恢复后重算，并让画线锚点在软删节点上仍可回找。
  3. I14 替换单文档触发 search_vector 重建（重定位钩子已就位，直接复用）。
  4. `AiPanel.vue` / `QuizModal.vue` 仍未挂进任何页面（跨阶段遗留，非本阶段引入）。

## 6. 本阶段内存与磁盘影响一行结论

零新表零迁移；导出走服务端游标（每批 200 行），两万条峰值 RSS 增长 0.03MB，无常驻内存增量、无临时文件。