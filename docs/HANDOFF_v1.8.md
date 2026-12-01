# HANDOFF v1.8 — 四项修复（导出授权 / 章节弹窗与开始按钮 / 动效 / 自建库排查）＋标签词云

日期：2026-12-01。基线 v1.7（head 0029）。**本轮无数据库迁移**，head 仍为 `0029_prompt_weights`。

## 0. 需求 → 落点对照

| # | 需求（截图） | 落点 |
|---|------|------|
| 1 | 图4：下载画线/批注提示「无法下载 - 需要授权」 | 根因：`<a download>` 带不了 Authorization 头，导出端点只认 Bearer → 401。修法复用附件签名模式：`signed_url_service` 新增 `export_resource_key/issue_export_url/verify_export_url`（HMAC 绑定**路由+完整查询串**、单次 nonce）；`POST /highlights/export/sign` 与 `POST /learning/spaces/{slug}/export/sign`（Bearer 签发）；两个 GET 导出改双鉴权（Bearer 或签名，签名路径重跑可见性校验）。前端 `api/highlights.ts`、`api/feynman.ts` 的 `exportUrl` 改 `signedExportUrl`（async），`HighlightsView.onExport` / `LearningView.onExport` 先签发再 `<a download>`。**学习记录导出同病同修** |
| 2a | 图5：章节选择框太小；「一键全选正文」表述不准；满 20 章后无法换选 | `ChapterMultiSelect.vue` 重写为「触发器 + 页面中部弹窗」：Teleport body、fixed 遮罩居中、`chapter-dialog-pop` 放大入场（scale 0.92→1，260ms 标准贝塞尔，reduced-motion 降级）；按钮文案改「一键选择」；满 20 章后**未选章节 disabled+灰化**（`--off` 类），已选仍可取消腾位换选（去掉静默 slice 截断）；弹窗内同样提供一键选择/清空/完成 |
| 2b | 图5：选完章节找不到「开始」按钮 | 根因：`.feynman__setup` 无内滚，外层 `AiDock__pane` 是 `overflow:hidden`，按钮排末尾被硬裁。修法：setup 区 `flex:1; min-height:0; overflow-y:auto`，`.feynman__start` 与 `.quiz-modal__primary` 改 `position:sticky; bottom:0` 吸底常显 |
| 2c | 图5：边栏展开生硬、发送消息缺动效 | `AppSidebar`：`display:none` 硬切改宽度连续过渡（280ms，收起用 `--w-sidebar-collapsed` 令牌；子项保持原宽防逐帧换行）；`AiDock` 右栏加 `<Transition name="dock-rail">` 滑入滑出；`AiPanel` 消息列表改 `<TransitionGroup name="ai-msg">` 进入/离开动效；`FeynmanPanel` 本轮提问块进入动画。全部带 `prefers-reduced-motion` 降级；触屏 44px 触控区保持 |
| 3 | 图6：自建库「解析服务暂时出错」 | 排查结论见 §4。代码侧增强：`mineru_client.PARSE_ERRORS` 新增 `internal_error`（平台内部异常，不再冒充上游故障）；任务兜底崩溃改用它；`_fail/_mark_aborted` 的 `error_detail` 前置**失败阶段**（`_STAGE_LABELS`，与前端 STAGE_LABELS 同口径），用户与运维能直接看到死在哪一步 |
| 4 | 「标签」栏改词云、保留可点击性 | `TagsView.vue`：分组卡片改单一云面（`data-test="tag-cloud"`，居中混排、基线对齐）；热度五档映射字号 13–28px / 字重 450–720 / 色档 `data-level`（color-mix 冷→热）；确定性哈希微旋转 ±2° 与打散顺序；每个词仍是真 `<button>`（focus-visible 描边、悬停放大 1.07、title 含篇数），点击跳 tag-detail 不变 |

## 1. 迁移

无。未新增表/列/枚举成员；`internal_error` 是服务层错误码（`parse_jobs.error_code` 为 VARCHAR 无 CHECK），不需要迁移。

## 2. 验证基线（本轮实测）

- 后端：**1405 passed / 2 skipped**（容器内全量 1368 + 补齐仓库脚本/部署文件后复跑环境类 37；15 项环境类失败补文件后全过，属容器布局限制非回归，与 v1.4 记录同因）。新增 `tests/test_export_signed_v18.py` 8 项（签发+无头下载、裸连 401、查询绑定、单次 nonce、学习导出、internal_error、阶段记录、崩溃兜底）。
- 前端：**499 passed / 3 skipped**（49 文件，含新增 `v18-ui.spec.ts` 12 项）；typecheck / build 绿。
- e2e（慢机串行配置 `playwright.slow.config.ts`）：chromium **43**、chromium-tablet **16**、webkit **9** 全绿。tablet 综合测试用例已适配弹窗交互（开弹窗→一键选择→完成）。
  - ⚠️ 三项目**并行**跑会饿死慢机 rAF 稳定性检查（16 项假失败）；必须按慢机配置逐项目串行。
- 静态：touched 文件 ruff 全过；mypy --strict 全量 33 错与基线（HEAD 版本对照）**逐条一致，零新增**（既有债未动）。
- 变异测试：① 崩溃分类改回 upstream_error → 崩溃用例红；② 签名去掉查询绑定 → 查询绑定用例红；③ 章节灰化 disabled 置 false → 灰化用例红。还原后 md5 与容器内一致、全绿。
- 运行栈实测（nginx:80）：裸 GET 导出 401 → 签发 200 → **无头**下载 200（text/plain + attachment）→ 重放 403；学习导出无头下载 200（3671B JSON）；造临时画线后导出 139B 含语句+批注（验后自删）。mail_backend 临时 dev 取码、验后已还原 smtp。

## 3. 部署（2026-12-01 已执行）

顺序：pg_dump 备份 `kbsite-pre-v18-20261201.dump`（backups 卷）→ 还原到一次性库 scratch_v18 **逐表精确 COUNT 对账 37 表一致**（⚠️ 不能用 `pg_stat_user_tables.n_live_tup` 对账：新还原库统计为 0，会假报全表差异）→ 重建 app/frontend（DOCKER_BUILDKIT=0 清代理）→ `up -d app worker worker-selfbuild beat frontend`（无迁移步骤）→ `docker restart kbsite-nginx` 刷上游缓存。
核验：/health 200、/ 与 /app 200、alembic_version=0029、worker-selfbuild 队列=selfbuild、新签发端点装配（未登录 401 而非 404）。

## 4. 自建库排查结论（图6）

- **本地运行栈没有该失败记录**：parse_jobs 仅 1 条 11-24 的 success；图6「人教版物理」失败发生在**部署服务器**，本地无法直接取其 error_code/worker 日志。
- **凭据实测全部正常**：3 把 MinerU token（同组 owner-acct）`file-urls/batch` 均返回预签名 URL；建库 key（site_config.selfbuild_api_key，qwen3.8-flash）非流式调用正常返回。⚠️ 三把 token 的 `expires_at` 均为 NULL——到期预警（admin/self_build 的 expired/expires_soon）对它们**永不生效**，建议站主在后台补填到期日（MinerU token 14~90 天会过期）。
- **端到端复现成功**：2 页小 PDF 走真实管线 splitting→parsing→merging→building→importing→success，生成 6 篇笔记私有书 `my-af21e54a06bd`（验证产物，站主可删），计费 2 页。管线代码无缺陷。
- 因此图6 的「解析服务暂时出错」最可能是**服务器侧上游瞬时故障/网络/旧镜像**（该文案有 5 条触发路径，含任务崩溃兜底）。本轮已把崩溃兜底与上游故障分开、并在失败详情里带上阶段；**服务器更新到本轮代码后重试**，若再失败，失败卡会直接显示阶段与真实分类，按 `docs/自建库操作指南.md` 的排查序（error_code → parts_json → worker-selfbuild 日志 crashed/failed）定位。
- 服务器更新命令沿用 `docs/上线与运维手册.md` 的保留数据更新专节（重建 app/frontend + restart nginx；本轮无迁移）。

## 5. 遗留 / 注意

- 既有 mypy 债 33 处未动（用户未授权修）；`docs/screenshots/*.png` 的工作区改动是本轮之前就存在的，未触碰。
- 一次性库 `scratch_v18`（kbsite-v17-pg 容器内）为备份对账产物，站主可删。
- 导出签名 TTL 沿用 `SIGNED_URL_TTL_SECONDS`（300s）+ 单次 nonce；Redis 不可用时 nonce 降级放行（与附件同口径，签名仍防伪造）。
- 章节弹窗 z-index 400 与 InviteDialog 同层；命题浮窗 z-60，弹窗在其上，符合「选择章节时盖住命题面板」的预期。
- 词云色档用 `color-mix`（Safari 16.2+/Chrome 111+ 支持）；更老浏览器回退为按钮基础色，可点击性不受影响。
