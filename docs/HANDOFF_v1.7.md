# HANDOFF v1.7 — 六项迭代（首页箭头 / 高亮连续 / 批注药丸 / AI 渲染 / skill 权重 / 综合测试）

日期：2026-11-30。基线 v1.6 + 官网首页（head 0028）。本轮 head **0029_prompt_weights**。

## 0. 需求 → 落点对照

| # | 需求 | 落点 |
|---|------|------|
| 1 | 三端首页底部动态下滑箭头，点击到下一节 | `frontend/public/home/index.template.html`：`.scroll-cue` 锚 `#why`，bounce 动效、`prefers-reduced-motion` 停动画、过首屏隐藏；重跑 `prepare-home.mjs`；`e2e/home.spec.ts` 三档 |
| 2 | 高亮划线割裂不连续 | `useHighlightLayer.ts`：`walkText` 公式原子段（`.katex/.katex-html/.math-pending` 不下钻）、`wrapRange` 整包单 mark；`useAnchor.ts` 块级口径对齐；`MarkdownRenderer` `math-hydrated` 事件 → `DocView` rAF 重画；`base.css` 统一 1.45em 色带 |
| 3 | 平板/电脑点击高亮弹批注药丸 | 新 `AnnotationPopover.vue` + `usePopoverPlace.ts`（下方→上方→侧隙、四边 clamp、内滚）；`HighlightToolbar` mark 分支（`isNarrow` 手机保持现状）；复用 `saveAnnotation`（PATCH 已存在，零后端改动） |
| 4 | markdown/数学显示问题 | 新 `useAiMarkdown.ts`（~100ms trailing 节流）+ `AiMarkdown.vue`；`AiPanel`/`FeynmanPanel`/`QuizModal` 改 v-html（DOMPurify）；E3 防泄漏门禁保持 |
| 5 | skill 受全量学习记录深刻影响 | 新 `mastery_weights.py`：全量行→权重（错误频次×severity×14 天半衰衰减）、过关门（>=2 变换形式且>=80% 才降权）、擅长 0.15 偶尔巩固；命题/费曼注入【量化权重】块；费曼画像保底 80；提示词升 feynman-1.3.0/quiz-4（冻结旧版 + 0029 播新） |
| 6 | 综合测试模式（多选正文/一键全选） | 后端 `mode`+`chapters` schema（>=2、<=20、去重保序）；逐章解析保底；题带 chapter、覆盖>=min(4,N) 校验；按题章节落库；费曼跨章联系指令 + 逐章检索合并；前端 `ChapterMultiSelect.vue`（一键全选正文，`utils/metaPage.ts` 镜像后端口径）、模式切换强调色、结果章节色签、缓存键含排序章节 |

## 1. 迁移

- 0029_prompt_weights：播 feynman-1.3.0 / quiz-4。旧版冻结到 `feynman_prompt_v1_2.py` / `quiz_prompt_v3.py`，0022/0026 改读冻结模块（历史行不漂移）。
- 升/降演练：0028→0029→0028→0029 在一次性容器通过；8 版提示词齐。

## 2. 验证基线（本轮实测）

- 后端：**1377 passed**（宿主机 + 一次性容器 55432/56379，kbsite 库补跑环境项）。
- 前端：**487 passed / 3 skipped**（48 文件）；typecheck/build 绿。
- e2e：chromium **43**、chromium-tablet **16**、webkit **9**（含 home 箭头 4、批注药丸 2、综合测试 2 新增）。
- 静态：touched 文件 ruff 全过；mypy 零新增（4 既有错在未触碰文件）。
- 变异测试：高亮原子段改回逐字→3 新用例红；过关门/权重恒等→权重用例红。

## 3. 部署（2026-11-30 已执行）

- 顺序：pg_dump 备份（backups 卷 kbsite-pre-v17-20261130.dump）→ scratch 两遍还原逐表对账（37 表/82 节点一致）→ 重建 app/frontend（DOCKER_BUILDKIT=0 清代理）→ 一次性容器 migrate 0028→0029 → up -d → restart nginx。
- 核验：alembic_version=0029；/health 200；quiz/feynman 路由挂载；nodes 82 不变；首页含 scroll-cue。

## 4. 遗留 / 注意

- 综合测试每章保底语义为「该章必须有正文」（空即拒答），token 下限由均分截断保证；短正文不会误拒。
- 费曼提示词字节数贴近 4000 门禁（3998），再增内容须先压缩。
- 批注药丸手机窄屏（<=640）保持现状（红点预览），平板/电脑启用。
- 既有 mypy 债 4 处未动（用户未授权修）。
