# HANDOFF — v3.6.0 我的笔记、问答出处、手写多式子、Excel 建库

完成时间：2026-12-24　迁移 head：`0056_notes_and_granularity`　上一轮见 `HANDOFF_v3.5.1_陪写输入区合并.md`

## 1. 客户要求对照

| 要求 | 做法 | 主要文件 |
|---|---|---|
| 化学结构式能识别、不能正确显示 | 原因：KaTeX 不认识 `\ce` 和 `\chemfig`。全站公式改走统一入口，加载 mhchem，`\chemfig` 自绘成 SVG；画不出的显示源码 | `composables/tex.ts`、`chemfig.ts` |
| 一张手写板多个式子 | 按行自动分组并编号，圈一下可改；逐个识别、一行一个进作答框、逐个判定 | `inkGroups.ts`、`InkPad.vue`、`formulaLines.ts`、`judge_step_lines` |
| 识别漏字夹在运算符中间补不进去 | 「补漏字」：每两个符号之间出现空位，点哪补哪；选中符号后也可「在前面补 / 在后面补」；空位还能把一个式子切成两个 | `TapFormulaEditor.vue`、`formulaTree.ts` |
| 问答关联出处笔记 | 回答结束后下发 `sources` 帧，只列回答真正用到的笔记；点开定位并高亮原文 | `rag_retrieval.cite_sources`、`AnswerSources.vue`、`useSourceJump.ts` |
| AI 整理不覆盖原文、自定详略、选中解释 | 结果存 `note_ai_results`，显示在右栏；五档详略；正文或任一条结果都能选中再处理 | `notes.py`、`note_ai_service.py`、`NoteAiPanel.vue` |
| 抽象内容 → 文字解释 → 可交互 HTML | 解释卡片上点「做成互动模块」，确认价格后生成；可插进笔记 | `ai_chart_service.py`（`interactive_html`）、`HtmlModule.vue` |
| Markdown 里插 HTML 模块 | `flute-module` 代码块；也可粘贴自己写的 HTML，不收费 | `NoteModulePanel.vue` |
| 一键关联笔记 | 直接说「讲极限的那篇」，点一下就连；不说也会列出提到了却没连的 | `notes_service.find_link_targets`、`NoteLinkPanel.vue` |
| 自建库支持 Excel、可选颗粒度 | `.xlsx/.xls/.csv` 本地读取，每页重复表头；概览 / 标准 / 精细三档 | `sheet_service.py`、`setup_service.GRANULARITY` |

## 2. 设计要点

- **笔记 = 读者自己的一本私有书**（slug `notes-<用户 id>`），所以图谱、反链、搜索、问答、命题、费曼直接可用，
  权限仍只有 `services/scope.py` 一处。标题在本人笔记内唯一；改名会同步改写别的笔记里的链接。
- 笔记连到自己的笔记用 `[[标题]]`，进图谱；连到其他书用站内链接，点得开但**不进图谱**（沿用 H3：书与书之间不连边）。
- **HTML 只在浏览器沙箱里运行**：`GET /ai/charts/frame` 的响应头是 `sandbox allow-scripts; default-src 'none'`。
  已实测脚本读不到 localStorage、发不出请求。**不要加 `allow-same-origin`**。服务器不执行任何用户代码。
- 多式子判分：符号核对只认「对」，其余交给模型逐个判；有一个错则整步算错，没有模型时保持待确认。
- `file_roles` 以前只放在上传表单里，后端按查询参数读，「习题/题库」标记一直没生效；这次一并修好。

## 3. 需要站长知道 / 决定

1. **互动模块默认 140 Credits**：按现有成本公式，保本加目标毛利约 132。配置键
   `interactive_price_credits`；后台页面还没有输入框（AI 生图价格同样没有），要改需调用 `PUT /admin/config`。
   试用账号与生图共用 3 次额度。
2. **一次写 N 个式子按 N 次手写识别收费**，按钮上会先显示总价；没动过的式子不重复收费。
3. **三档颗粒度同价**。精细档每批资料减半，模型调用约为标准档两倍，建议看几次真实账单再决定是否加价。
4. 整理 / 详略 / 解释目前与问答一样不收 Credits，只计入试用每日次数。

### 站长 2026-12-24 定的三条规则

1. **笔记不允许导出**。去掉了笔记页的「下载 .md」；画线导出略过笔记里的画线；笔记这本书不能导出学习数据。
   后端统一由 `notes_service.forbid_notes_export` 返回 403，新增导出功能时要一并接上。手动选中复制不受限。
2. **笔记里的 AI 计入试用次数**：整理 / 改详略 / 解释 / 生成互动模块都走 `access_service.bump_ai_usage`，
   与问答、命题、费曼合并计数；互动模块另占生图的试用次数。自己粘贴 HTML、关联笔记不调用 AI，不计。
3. **笔记对所有账号开放**，试用账号也能用，不加激活锁；到期账号仍按全站规则锁定。

用例：`test_v360_endpoints.py::test_trial_user_has_notes_ai_counts_and_nothing_exports`。

## 4. 部署须知

- 要重建后端镜像（新依赖 `openpyxl`、`xlrd`）并执行迁移到 `0056`；同步 `APP_VERSION=3.6.0`。

## 5. 验证与未完成

- 后端全量（分 4 份）：2275 passed / 4 failed。其中 1 条是测试替身的参数跟不上新签名，已改并通过；1 条首字超时用例是
  机器繁忙所致，单独跑通过；2 条 `test_v201_backend_fixes`（`enable_thinking`）在上一版代码上同样失败，未处理。
  全量开跑后补的端点用例和按标题检索，已另跑相关文件通过。
- 前端全量：1322 passed / 3 skipped；`vue-tsc` 零错误，生产构建通过。
- 浏览器：新增 `v360-notes`、`v360-ink-multi` 通过；另用真实后端 + 迁移库 + 模拟模型走通笔记、关联、解释、互动模块、问答出处。
  `app.spec.ts` 有 4 条登录用例失败，上一版代码上同样失败，未处理。
- **没有真实密钥，未验证**：SimpleTex 对手写结构式实际返回什么写法（按 `\chemfig`、`\ce`、对齐环境三种处理，
  其他写法会显示源码并可直接改）；真实模型写互动模块的成功率；颗粒度三档的实际篇数差异；真 iPad 手感。
- Excel 里的图表和图片不提取；公式取上次保存的计算结果。
- 笔记暂无文件夹、图片上传和历史版本界面（后端已存版本）；删除后只能在当前页面撤销。

## 6. 比 Obsidian 多做的，以及下一步可选

已做：一句话关联、提到未连的自动列出、AI 结果与原文并排、正文里运行互动模块、问答定位到原文、
回答一键存成带出处的笔记、写完即可出题和费曼讲解。

可选（未做，等客户挑）：
1. 按遗忘规律提醒复习自己的笔记，答错的题直接连回对应笔记；
2. 新写的内容与旧笔记或教材矛盾时提醒；
3. 拍照或手写整页转成笔记；
4. 图谱按掌握程度上色，标出「学过但没写笔记」的空白；
5. 一组笔记自动串成复习提纲或讲解稿。
