# HANDOFF — v3.2.1 图表页滚动、紧凑卡片与交互增强

完成时间：2026-12-21

## 1. 本阶段做了什么

1. **恢复纵向滚动**：`MyChartsView.vue` 的 `.mycharts` 与 `ChartDetailView.vue` 的 `.chart-detail` 原来只有 `min-height:100%`，在 `ReaderLayout` 的 `overflow:hidden` 主区内没有自己的滚动容器，内容被裁掉。两页改为 `height:100%; min-height:0; overflow-y:auto; overscroll-behavior:contain`，主区仍由视图自己滚动，不改全局外壳。
2. **缩小总览卡片与缩略图**：网格从 `minmax(420px,1fr)` 缩到 `minmax(300px,1fr)`（1024px 宽可三列）；卡片圆角/内边距/标题字号收紧；缩略图高度 `196px → 140px`（手机 136px）；回答预览 210→120 字，卡片不再铺满两列大面积。
3. **缩小单图详情舞台**：详情内容宽度 `1080px → 940px`，舞台/回答卡内边距、圆角、标题字号、阴影均收紧；函数图/几何图舞台内 SVG 高度上限 360px、概念图 300px，避免一张图占满一屏。
4. **函数图新增通用 x 探针**：即使没有参数滑块，函数图也有可点击/拖动 SVG 或滑杆的 `x 探针`（`data-test="fp-probe"`），读出最接近的采样点 `x = … · y = …`；参数滑块与原有帧缓存保留，探针随参数帧切换更新。指针坐标走 SVG CTM 逆变换（带留白回退），桌面宽舞台下点击位置与探针点严格对应。
5. **其余类型交互钉住**：概念图点节点看说明/关系、流程图点步骤/上下步、几何图点图元/探索步骤均已有交互；本轮补 `data-test` 标记，并新增 4 条真实组件交互回归。
6. **版本/文档**：版本升到 **3.2.1**（frontend package/lock、backend pyproject/config、.env.example）；新增本 HANDOFF，并同步《项目概述》《项目交接总纲》。无新依赖、无新迁移、无新端点。

## 2. 验收门禁结果

- **前端全量单测**：`npm test -- --reporter=dot` → **1304 passed / 3 skipped**（94 spec 文件，91 passed / 3 skipped，205.26s，exit 0）。
- **新增交互测试**：`src/__tests__/ai-chart-interactions.spec.ts` → 4 passed（概念图、流程图、函数图无参数探针、几何图）；图表相关旧测 `ai-charts-v240.spec.ts` + 新测共 20 passed。
- **类型检查 + 生产构建**：`npm run build` exit 0；`vue-tsc --noEmit -p tsconfig.app.json` 零错误；`vite build` 15.27s（仅既有 dynamic-import/chunk 提示）。
- **真实 Chromium e2e**：`npx playwright test e2e/v320-charts.spec.ts --workers=1` → **2 passed**：①总览 9 张卡片可滚轮滚动、卡片宽 ≤360、缩略图高 ≤142、首行 ≥3 列；②详情页可滚轮滚动、内容宽 ≤942、舞台高 <600，探针滑杆与 SVG 点击都能改变读数。同轮 `e2e/v240.spec.ts` **3 passed**。
- **后端**：本轮未改后端逻辑；沿用 v3.2.0 的 Docker 定向 84 passed + 114 passed、Ruff 通过。
- **独立审查**：`ds-review-loop` 2 轮（fresh DeepSeek reviewer）→ **APPROVE**；修正了桌面 SVG 留白下指针映射、1024px 下带滚动条时三列网格宽度余量和未使用方向键处理。

## 3. 已知偏差与未完成

- **滚动策略是页面自持**：`ReaderLayout` 的主区故意 `overflow:hidden` 把确定高度交给子视图；以后新增独立页面必须自己写 `height:100%; overflow-y:auto`，否则会出现同样的不可滚动问题。
- **对比表未新增交互**：用户明确“对比表除外”，保持原有只读缩略图与详情列高亮即可。
- **函数探针取最近采样点**：后端只保存 61 点采样帧，读数显示离目标 x 最近的采样点值，不是重新做符号求值；对学习观察足够，但不等同任意精度计算器。
- **没有部署**：仅提交推 GitHub `main`；部署后如需显示 3.2.1，需同步部署环境 `APP_VERSION`。

## 4. 关键文件

- 滚动/尺寸：`frontend/src/views/MyChartsView.vue`、`frontend/src/views/ChartDetailView.vue`
- 交互：`frontend/src/components/ai/charts/FunctionPlotChart.vue`、`ConceptMapChart.vue`、`FlowchartChart.vue`、`GeometryChart.vue`
- 测试：`frontend/src/__tests__/ai-chart-interactions.spec.ts`、`frontend/e2e/v320-charts.spec.ts`
- 版本：`frontend/package.json`、`frontend/package-lock.json`、`backend/pyproject.toml`、`backend/app/core/config.py`、`.env.example`

## 5. 下一阶段开工前必读

- 先读 `frontend/src/views/ReaderLayout.vue` 的主区滚动约定与 `ChartDetailView.vue` 的 `.chart-detail` 样式。
- 新增图表类型时：详情视图必须提供至少一个真实可操作控件（不含 mini 缩略图），并补一条组件交互断言。
- 当前探针实现只在 `FunctionPlotChart.vue` 前端本地状态内，不上传、不扣费、不改变已存 spec。
