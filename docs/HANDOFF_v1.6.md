# HANDOFF v1.6 — 16 项 bug 修复与功能增强

日期：2026-11-28。基线 v1.5（head 0025）。本轮 head **0028_audit_space_credit**。

## 0. 需求 → 落点对照

| # | 需求 | 落点 |
|---|------|------|
| 1 | 命题等待显示「正在命制第 xx 题」；关闭重开同章节同模式不重新命题 | 后端 `api/v1/quiz.py` 逐题发 `question`/`reset` 帧；前端 `stores/quiz.ts` 会话缓存（书+章节+模式）+ `generatedCount`；`QuizModal.vue` 进度文案与「重新命题」 |
| 2 | 命题只针对正文，杜绝水问题 | `quiz_service.py` 提示词规则 6（quiz-3）+ `_WATER_STEM_RE` 机检；`quiz.py _resolve_material` 排除元信息页（`is_meta_page`） |
| 3 | 平板双指缩放、单指长按画线/批注 | `base.css` 触屏恢复 user-select:text；`DocView.vue` scroller `touch-action: pan-x pan-y pinch-zoom`；`HighlightToolbar.vue` selectionchange 浮工具条 |
| 4 | 我的画线页平板可下滑 | `HighlightsView.vue` NSpin 容器/内容层 flex 高度贯通 |
| 5 | 顶栏首页左侧左箭头圆角返回按钮（三端） | `AppHeader.vue` `goBack`（doc→space→home，tag-detail→tags） |
| 6 | 选区弹出圆形调色盘+加批注（动效） | `HighlightToolbar.vue` 六色圆形调色盘 + `hl-pop` 弹出动效；color 贯通前后端（0027 迁移） |
| 7 | 自建库 413 | `middleware/body_limit.py` 白名单加 `/api/v1/self-build`；`deploy/nginx/snippets/kb-site.conf` 加 self-build location（210m/长超时） |
| 8 | 后台过时项审查（爱发电不启用等） | `AdminOrdersView.vue`/`AdminConfigView.vue` 文案改「暂不启用」口径 |
| 9 | 管理员删除知识库 | `admin/spaces.py DELETE /spaces/{id}`（显式级联清理+space_delete 审计，0028）；`AdminBooksView.vue` 二次确认 |
| 10 | 报错展示原因而非仅错误码 | `client.ts friendlyHttpMessage` 人话兜底（aiStream/quiz 同步）；后端 500/数据库异常文案带原因 |
| 11 | 自定义任意用户 Credits；后台侧边栏滚动 | `admin/self_build.py POST /credits/{id}/adjust`（可加可减+credit_adjust 审计）；`credit_service.adjust` 保持余额==流水之和；`AdminUsersView.vue` 弹窗；`AdminLayout.vue` 菜单内滚+窄屏限高 |
| 12 | 问答拒答率过高 | `rag_retrieval.py` 噪声表扩充 + 主检索为空时逐词 OR 二次检索（`_split_runs`/`_query_operands`/`_token_or_search`，阈值不放宽）；`content.py search_nodes`/`isolation.scoped_search` 加性 `tsquery_expr` 参数 |
| 13 | 学习导引/测试题折叠文件夹置顶 | `stores/reader.ts groupStudyFolders`（00-Dashboard/学习地图/看板/错因/易错→学习导引；组卷/自测/试卷→测试题），revealNode 特判 |
| 14 | 平板右侧索引拉出面板 | `DocView.vue` 901–1180px 拉出按钮+虚化遮罩+圆角面板，toc-slide/toc-fade 动画 |
| 15 | 连续荧光笔高亮 | `useHighlightLayer.ts wrapRange` 包裹区间内纯空白文本节点；`base.css` mark 去缝隙+六色 data-color |
| 16 | 购买弹窗删爱发电按钮 | `TopupDialog.vue` 只留在线支付+去支付；`SubscriptionView.vue` 渠道过滤 |

## 1. 迁移

- 0026_quiz_prompt_v3：播 quiz-3（规则 6 正文限定）。quiz-2 原文冻结到 `quiz_prompt_v2.py`，0022 改读它。
- 0027_highlight_color：highlights.color（默认 yellow）。
- 0028_audit_space_credit：audit_logs.action CHECK 扩 space_delete/credit_adjust。
- 升/降演练：0025→0028 在一次性容器 upgrade head 通过。

## 2. 验证基线

- 后端：1358 passed + 3 环境受限（test_router_assembly share / test_task_engine_loop，需默认库名 kbsite）；在测试容器建 kbsite 库并 upgrade head 后补跑 55 passed → 合计 1361 全过。
- 前端：466 passed / 3 skipped（45 文件）；typecheck/build 绿。
- 静态：本轮触碰文件 ruff 全过、mypy 零新增；既有 mypy 债 33 处均在未触碰文件。
- 变异测试：RAG 二次检索置空→门禁用例红（检测力确认）；命题逐题帧/水问题/删书/调整均有正反对照。
- 浏览器实测：登录→首页返回按钮置灰→进书→返回回首页（URL 验证）；目录抽屉正常。
- 平板真浏览器实测（`e2e/tablet.spec.ts`，Playwright，iPad gen7 横屏 1080×810 / Galaxy Tab S9 横屏 1024×640，hasTouch+coarse）：**10/10 过**——拉出按钮→虚化圆角面板→点项/点遮罩收回；触屏正文 user-select:text；选区浮出六色圆形调色盘、点绿高亮连续覆盖整段（data-color=green、border-radius 0）；我的画线页 30 条可下滑；返回按钮三端可见且导航正确。
- 平板实测顺带修了两个真机级缺陷：① 工具条 `@touchstart.stop` 会取消触屏后续 click（点色无效）→ 移除；② 触屏点按钮 touchend 清选区后防抖重评把锚点覆盖成 null → 工具条在显时保留 pending/lastAnchor 兜底。
- 模拟陷阱（已写入 spec 注释）：isMobile 的布局视口放大让 1080 视口 innerWidth=1244 导致 901–1180 媒体查询不命中；Chromium 移动模拟把 computed touch-action 强报 manipulation → 该条断言改查样式表规则。
- **iOS 实测（WebKit/Safari 引擎，`e2e/ios.spec.ts`，iPad gen7 横屏 + iPhone 13，isMobile:true）：9/9 过**——`-webkit-user-select:text` 生效、coarse 正文可选规则在位、pinch 规则在位；选区→六色圆形调色盘→绿色连续高亮；我的画线可下滑；返回按钮导航；iPad 拉出面板＋`-webkit-backdrop-filter` 虚化。WebKit 陷阱：cssText 丢弃 `-webkit-touch-callout`（无法断言，源码在 base.css，真机菜单列真机清单）；多路由优先级不稳 → 列表 mock 走 installApiMocks 覆盖参数单分发器。
- e2e 基线：默认 chromium 39 过（testIgnore 排除 tablet/ios 专项）；`PW_TABLET=1 npx playwright test --project=chromium-tablet` 10 过；`PW_WEBKIT=1 npx playwright test --project=webkit` 9 过（需先 `npx playwright install webkit`）。
- 同步了 v1.6/1.1 遗留旧 e2e 断言：爱发电「赞助」文案、查找面板默认收起需先展开、placeholder「赞助时填写的邮箱」、长按整段收藏改答案框（mock 文档补答案 callout）、403 用例改选区+高亮触发。

## 3. 部署（2026-11-29 已执行）

- 顺序：pg_dump 备份（backups 卷 kbsite-pre-v16-20261129-194631.dump）→ scratch 还原逐表 COUNT 对账全一致 → builder prune 清 3.5G → 重建 app/frontend 镜像 → 一次性容器 migrate 0025→0028 → up -d 重建容器 → restart nginx。
- **⚠️ Docker Desktop 系统代理（ViewTurbo 127.0.0.1:15732）上游坏时 BuildKit 构建 apt 大文件 EOF**；build-arg 清代理无效（daemon 级注入）。解法：`DOCKER_BUILDKIT=0 HTTP_PROXY= HTTPS_PROXY= http_proxy= https_proxy= NO_PROXY="*" docker compose build`（传统 builder 用 daemon 环境，可清空直连）。
- 核验：alembic_version=0028；nodes82/node_contents63/users7/spaces4 与备份一致；highlights.color 列在；quiz-1/2/3 三版在；/health ok；nginx 含 self-build location；前端 bundle hash 与本地 dist 一致；运行栈内 quiz-version=3。
- 冒烟：读者 token 建 green 画线回显 color=green 后删条清理；adjust 端点对读者 403 人话（守卫正常）；smtp 已还原。
- 完整栈不挂载 app/：后端改动需重建镜像；nginx 配置为卷挂载，改后 restart 即可。

## 4. 遗留

- 平板 iOS Safari 系统长按菜单/安全区实际取值仍需物理真机确认（Chromium 触摸模拟覆盖布局/命中/手势接线，见 docs/真机测试清单.md）。
- 既有 mypy 债 33 处未动（用户未授权修）。