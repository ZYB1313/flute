# HANDOFF — P3-3 管理员后台（I7–I19）
完成时间：2026-11-14

## 1. 本阶段做了什么

- 新增迁移 `0014_admin_console_i7_i19.py` —— 四件事：`nodes.deleted_at` + 部分索引 `ix_nodes_live`（I13）；`upload_batches.status` 加 `queued`/`partial_success`（I12）；`upload_batches.archive_sha256` + 索引（I11）；`audit_logs.action` 加 11 个后台动作（I19）。**旧枚举值保留**，API 出口映射成 I12 名称，历史行仍可读。
- 新增 `services/node_lifecycle.py` —— 软删/恢复子树（幂等、保留原删除时刻）、按书重算 `Tag.node_count` 与 `Node.backlink_count` 并返回实时数。
- 新增 `api/v1/admin/channels.py` —— I16 三件事（加通道/改 Key/启停）+ 只读用量表。**白名单序列化 `_channel_out`，无 base_url、无密文**。
- 新增 `api/v1/admin/system_status.py` —— I18 纯数字：磁盘三线/内存两线及已触发动作、AI 计数、告警历史。无阈值编辑入口。
- 改 `admin/spaces.py` —— 列表补 I9 五列统计；新增建书（重名/同 slug **提交前拒绝**）、详情、管理端文件树（含软删）、标签增删改。
- 改 `admin/nodes.py` —— 删除改软删 + 重算；新增 `/restore`；列表含软删行并回 `deleted_at`。
- 改 `admin/imports.py` —— 整包幂等短路返回「已导入，无变更」；新增 `/progress`（四段）、`/failures`（含可复制整段文本 + 失败阶段）、`/retry`（断点续跑）、`/cleanup-temp`（走 Celery）、`/replace/{node_id}`（覆盖+存版本+重解析+重定位）。
- 改 `admin/activation_codes.py` —— 新增批次生成（B2 四旋钮全开，明文只返回一次）、批次列表、码明细。
- 改 `services/import_service.py`（整包 sha256 幂等）、`code_pool_service.py`（`batch_prefix` 参数）、`version_service.py`（**MAX_VERSIONS 10→3**）、`maintenance_tasks.py`（修剪默认 3 + 新增 `cleanup_import_temp`）、`models/site_config.py`（**`ai_base_url` 纳入 SECRET_KEYS**）。
- 改 `services/scope.py` —— `_visibility_clauses` 加 `deleted_at IS NULL`，**在 admin bypass 之前**，所以后台自己的检索/图谱/AI 取正文也排除软删。
- 新增前端 7 个页面 + `api/adminConsole.ts` / `adminConsoleTypes.ts`（显式白名单类型，无 base_url/Key）；`adminClient.ts` 加 `adminDelete`/`adminPatch`；路由 7 条 + 侧栏 6 项；`AdminConfigView.vue` 的 `ai_base_url` 由 text 改 secret。

## 2. 验收门禁结果

- 门禁一（抓包与 DOM 内无 Key 与 base_url）：**PASS** —— 后端 3 项查响应体全文（含密文）；前端 4 项真实 mount 扫 DOM 文本+全部属性+input.value。**变异验证**：给 `_channel_out` 加回 `base_url` → 后端 2 条立即 FAIL，MD5 还原核对一致。前端另有「后端多吐敏感字段也不渲染」用例。
- 门禁二（改 Key 免重启生效）：**PASS** —— 用改 Key **之前**造好的 loader，改完直接再调，拿到新 Key、旧 Key 消失；全程无 create_app/无清缓存。审计只记操作不记 Key。
- 门禁三（同 sha256 二次上传秒回「已导入，无变更」）：**PASS** —— 返回原批次 id、`unchanged=true`，节点数与版本数均不变（证明没重跑管道）；另有「不同包正常导入」正对照。
- 门禁四（删除触发该书图谱与标签重算，另一本书不受影响）：**PASS** —— A 书数学标签 2→1、图谱节点减少，B 书快照逐项相等。**变异验证**：移除 `deleted_at IS NULL` → 3 条软删用例 FAIL，MD5 还原核对一致。
- 门禁五（后台读不到用户私有学习数据）：**PASS** —— 造另一账号的画线/批注/薄弱概念，扫 16 个后台端点（实扫 ≥10 才断言，防空跑），三个密串零命中；普通用户 token 请求 4 个后台端点全 403。
- 抓包检查结论一行：**通道列表/详情/AI 状态/站点配置四类响应体与渲染后 DOM 中，明文 Key、Key 密文、base_url 与上游主机名均零命中；Key 仅以 `sk-****abcd` 形式出现。**
- 回归：后端 **993 passed**；前端 **306 passed / 24 files**（3 项语料按设计跳过）；`vue-tsc` exit=0；新增代码 ruff 全绿；迁移一致性护栏 3 passed。

## 3. 已知偏差与未完成

- **导入仍是请求内同步执行**，`/progress` 的四段由批次状态推导，不是真实分段回调。I10 要求「提交 zip 后立即返回 task_id」——本阶段**未改成 Celery 派发**（既有 `run_zip_import` 任务已存在但 API 未接）。影响：大包上传时 HTTP 会阻塞。`/progress` 与轮询前端已就位，接线只需把 `upload_zip` 改成派发 + 返回 batch_id。
- **`/retry` 是「重新排队 + 提示再次上传」**，不是服务端自动重放：J6 不留压缩包，服务端没有字节可重放。断点续跑靠逐文件 sha256 跳过已成功项（已有测试覆盖两层幂等）。
- **`cleanup-temp` 依赖 Celery broker**；broker 不可用时如实返回「队列不可用」，**不**退化到请求线程里跑（I12 明确禁止）。
- **I18 的内存数字在非 Linux 上为 null**，前端显示「未采集」。生产是 Linux，`/proc/meminfo` 可读；开发机不编造数字。
- **I18 的 AI 计数依赖网关 `status_snapshot()`**，该方法若不存在则相应字段为 null 并记 warning，页面其余数字照常显示。
- 改了两条既有测试的契约（**未放宽断言**）：`test_admin_audit_coverage` 的删除动作改 `NODE_SOFT_DELETE`；`test_import_skips_unchanged_files` 扩成**两层幂等**（整包 + 逐文件），覆盖面增加。
- 故意没做：I20 的「后台永不显示用户私有数据」是纪律，已由门禁五守住；未做用量趋势图与权限矩阵（L 组禁止）。

## 4. 环境事实

- 数据库：迁移 head = **0014_admin_console_i7_i19**。新增 1 列（nodes）+ 1 列（upload_batches）+ 2 索引，无新表。
- 一次性 pg=`kbsite-d-pg`@127.0.0.1:55432、redis=`kbsite-d-rd`@56379。
- pytest env 同上一阶段；本阶段门禁测试**必须用迁移库夹具**（`tests/_migrated_db.py`），因为全文检索依赖 0002 的 `kb_bigram_tokenize`；夹具还需 monkeypatch `get_session_factory` 并 `reset_gateway()`，否则网关连默认库导致 `/admin/ai/status` 500。
- 新增环境变量：**无**。
- 版本保留数：写路径与夜间修剪任务**都是 3**。

## 5. 下一阶段开工前必读

- `docs/MASTER_PROMPT.md` I10/I12/J 组、`app/tasks/import_tasks.py`（`run_zip_import` 已存在）、`app/api/v1/admin/imports.py`、`app/services/scope.py`。
- 卡点：本阶段五条门禁 全绿；语法探测报告与费曼对照表 已确认。
- 下一步待办：
  1. 把 `upload_zip` 改成 Celery 派发 + 立即返回 batch_id，让四段进度成为真实分段（本阶段最大偏差）。
  2. 网关补 `status_snapshot()`，让 I18 的在途/队列/熔断数成为实数。
  3. J 组：磁盘水位真正驱动「停备份/停上传」的动作（当前只报告是否触发）。
  4. `AiPanel.vue` / `QuizModal.vue` 仍未挂进任何页面（跨阶段遗留）。

## 6. 本阶段内存与磁盘影响一行结论

零新表；新增 2 列 2 索引（nodes 部分索引只覆盖存活行），版本保留 10→3 使 node_versions 磁盘占用降约 70%；后台无常驻内存增量，审计与用量导出仍为流式。