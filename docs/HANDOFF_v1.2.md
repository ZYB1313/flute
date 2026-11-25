# HANDOFF — v1.2 图片展示、费曼性格、技能换版与图谱单书

完成时间：2026-11-22（本地开发栈）
基线：v1.1 收尾之上迭代（v1.1 改动尚未提交 git，本轮一并工作区交付）。
站主指令：①知识库含图片，笔记原位展示；②费曼可选 AI 性格（好奇的学生/循循善诱的教师），用新上传 skill 替换原 feynman skill；③用新上传 skill 替换原 tutor skill；④关系图谱仅限一本书，图谱页下拉选书。

---

## 1. 四项需求逐条说明

### ① 笔记图片原位展示（导入入库 + 渲染）

**链路**：导入 → 存储 → 鉴权读取 → markdown 渲染。

- **导入**（`services/import_service.py`）：图片扩展名（png/jpg/jpeg/gif/webp/bmp/avif）建为
  `kind=asset` 节点 + 存储对象（`_import_asset`）。asset 无 `NodeContent`（无可解析正文）、不走
  解析/检索/图谱链路；按 sha256 幂等，重传同图跳过、改图更新。文件夹层级与 md 节点共用
  `_ensure_folder_chain`，图片挂在所在目录节点下。
- **读取**（`api/v1/content.py::space_asset`，`GET /spaces/{slug}/asset?path=`）：用与检索**同一套**
  可见性 scope 鉴权（`apply_node_scope`），不可见资产与不存在一律 404，不能借路径探测私有书。
- **签名 URL（浏览器实测后补的关键修复）**：`<img>` 标签**无法携带 Authorization 头**，仅靠会话鉴权
  的资产端点会 401、图片 naturalWidth=0 永不显示。修法：资产端点支持**双鉴权**——Bearer 头（API/测试）
  或**可重复短期签名**（`key/e/u/s` 查询参数，`services/asset_url.py`，TTL `asset_url_ttl_seconds` 默认 1h，
  **无单次 nonce**，故滚动回看/重渲染可重复加载）。树接口 `GET /spaces/{slug}/tree` 为每个 asset 节点
  下发 `asset_url`（绑定签发用户），渲染组件 `MarkdownRenderer.vue::assetUrl` 优先用它。签名分支仍
  **每次请求重查签发用户的实时可见性 scope**（吊销许可/隐藏节点即时停服），且签名 key 必须等于
  `{space_id}/{path}`，换书/换路径即 404，不能跨书重放。附件下载的单次 nonce 机制（`signed_url_service`）
  不变，两者用途不同。
- **渲染**（`composables/useMarkdown.ts` + `components/doc/MarkdownRenderer.vue`）：
  - 标准 markdown 图片 `![alt](rel.png)`：相对引用按**文档所在目录**解析成 vault 路径，匹配可见
    asset 后回填鉴权 URL；匹配不到则不渲染破图。
  - Obsidian 嵌入 `![[图.png]]`（含 `|说明` / `|300` 尺寸后缀）：新增 markdown-it 规则，发出带
    `data-embed` 的 `<img>`，由渲染组件用当前书 asset 列表填真实 URL。
  - 图片 `loading="lazy"`， sanitise 后才填 src，避免首屏一次性拉全图。

**回归**：后端 `tests/test_assets_v1_2.py`（5 条：导入建 asset、幂等、wikilink 不污染、鉴权读取、
**签名 URL 无头加载/可重复/过期/篡改/跨书防护**）；前端 `note-images.spec.ts`（9 条：相对解析、嵌入、
尺寸后缀、不可见 asset 不渲染、**签名 URL 优先**×2）。

### ② 费曼 AI 性格下拉 + 新 feynman skill 换版

**性格下拉**（站主需求②的「调用前窗口下拉」）：
- 前端 `FeynmanPanel.vue` setup 区新增「AI 性格」下拉（两档：好奇的学生 / 循循善诱的教师），
  `stores/feynman.ts` 增 `persona` 状态（默认 student）+ `setPersona`，开轮/复位时回默认；
  `api/feynman.ts` 请求体带 `persona`，整轮不变。
- 后端 `api/v1/feynman.py` 入参 `persona: Literal["student","teacher"]="student"`，按
  `PERSONA_LABELS` 注入提示词性格段。

**新 skill 换版**（`skills/feynman-skill.zip`，23144 字节，sha256 `7936a86e…`，401 行）：
压缩提示词升 `feynman-1.2.0`（3998 字节，D1 门禁 <4000 内），对照表登记 **F63–F74 + 冲突④⑤**：
- F63–F65 两性格行为段（学生：好奇追问、答错切教师讲完交还；教师：复述原话→递进提示→收窄→卡住才完整讲）。
- F66 正确档**随机唱反调**防蒙对；F67 **讲完换角度复测**，不过记「讲后仍未通过」。
- F68 缺事实性前提直接给、不计薄弱点；F69 类比按场景取舍；F70「直接告诉我」记未作答；F71 不奉承。
- **冲突④**：severity 取值域扩为五值（新增「讲后仍未通过」），排序 错误/未作答/讲后仍未通过 > 含糊 > 部分正确。
  D7 四字段 schema 不变，仅取值域扩展（站主授权）。后端校验、前端徽标、看板排序同步。
- **冲突⑤**：收尾 JSON 在 `weaknesses` 外新增并列数组 `passed`（判正确且复测守住的概念名）。
  `passed` 落库为 `entry_type=feynman_pass` 只追加行（迁移 **0021** 扩 CHECK），看板据此翻 🟢 计答对。
  全对轮次也写看板（`weaknesses=[]`、`passed` 列全部概念），前端收尾态展示「已掌握」徽章。

**回归**：`test_stage_p2_2_feynman.py`（五值集合/排序契约更新）、`test_feynman_collab_v1_1.py`
（版本/收尾约束/passed）、前端 `feynman-panel.spec.ts`（性格下拉写回+随请求发出、全对展示）、
`feynman-store.spec.ts`（persona 默认/传递/复位、passed 落地）。

### ③ 新 tutor skill 换版 + 压缩提示词同步

**新 skill**（`skills/tutor-universal-skills.zip`，18899 字节，sha256 `91c1428c…`，390 行）。
按 D2 **先改对照表再改提示词**：`docs/转写对照表_tutor测验.md` 登记 **T42–T47 + 冲突③**，
压缩提示词升 `quiz-2`（迁移 **0022** 播种）：
- T42 正确率公式采纳：**(答对 + 0.5×半对) ÷ 尝试**（`mastery_service`）；半对由
  `severity∈{部分正确,含糊}` 的 weakness 行承载，纯 quiz 数据半对=0 退化为旧公式。
- T43 概念三态：最新一次判定定 🟢(correct)/🟡(half)/🔴(wrong)，与费曼共用同一聚合。
- T45 重点概念 **🔴 优先、🟡 次之**注入（`api/v1/quiz.py::_focus_and_stems` 重写：按最新判定排序、
  已翻 🟢 剔除、概念名带 🔴/🟡 标记）；🟡 题干要求「讲全」（补条件/步骤/边界）。佐证检索剥标记用裸名。
- T46 讲解后重问：命题浮窗无逐题对话通道，其判定精神由费曼复测（F67）承担，命题侧不新增重问轮。
- T47 看板增「半掌握概念数」（🟡）；累计复述轮数=既有 feynman_rounds，命题重算不清零。
- **冲突③**：新版「半掌握清尾」是复述式会话，与 E1/E2「恰好 4 道单选题」硬契约冲突。
  **裁决：坚守 E1/E2，不新增复述式会话类型**；🟡 的「讲全」由专项训练题干设计 + 费曼复述两条既有路径承担。

**回归**：`test_stage_p2_1_quiz.py`（专项重点概念注入、难度别名、零提示门禁全绿）、
`test_stage_p2_2_learning_page.py`（待复习/看板聚合，含半对公式与三态）。

### ④ 关系图谱仅限单书 + 默认选书

v1.1 已建后端 `GET /graph?space=`（双闸隔离）与前端选书下拉。本轮按站主「仅限一本书」收紧前端：
- `GraphView.vue` 下拉**去掉「全部书籍」项**，只列可见书目；`onSpaceChange` 空值忽略（无全站可切回）。
- 初始化即**默认选书**：优先当前阅读的书，否则第一本可见书目；书目异步到达用 immediate watch 等候选定，
  用户手动切书后不覆盖。`load()` 不再无参调用，恒带 space。
- 无可见书目时显示「还没有可见的书籍」空态，而非画空图。
- 后端 `?space=` 隔离与 404 探测防护不变（v1.1 已测）。

**回归**：前端 `reader-interaction.spec.ts` 图谱组改写——默认按当前书取图、无「全部书籍」选项、
空值切换被忽略、无当前书时选第一本。后端 `test_graph_book_picker_v1_1.py` 4 条不变。

---

## 2. 提示词版本与迁移（D1/D2 纪律）

| 提示词 | 版本 | 播种迁移 | 冻结模块 |
|---|---|---|---|
| feynman | 1.0.0 | 0013 | `feynman_prompt_v1_0_0.py`（哈希 `1bb5e52f…`） |
| feynman | 1.1.0 | 0020 | `feynman_prompt_v1_1.py`（哈希 `f1516460…`，本轮新建） |
| feynman | 1.2.0 | 0022 | 活常量（运行时） |
| quiz | 1 | 0013 | `quiz_prompt_v1.py`（哈希 `73af325f…`，本轮新建） |
| quiz | 2 | 0022 | 活常量（运行时） |

**本轮修复的播种漂移隐患**：0020 原样导入活常量，费曼升 1.2.0 后新建库会把 1.2 文本播成 1.1.0
（实测新库 1.1.0 哈希 `7afa2300…` ≠ 生产 `f1516460…`）。与 1.1 修 0013 同款处置：从生产库导出
真实 1.1.0 原文冻结（哈希逐字核对一致，3995 字节），0020 改读冻结模块。0013 的 quiz 播种 likewise
改读冻结 `quiz_prompt_v1.py`。0022 播 feynman-1.2.0 + quiz-2 两行，版本标签用字面量。

**迁移演练**：一次性库 `alembic upgrade head` 全链 0001→0022 通过；五行提示词哈希逐版本与生产/活常量核对全 OK。
`learning_entries.entry_type` CHECK 扩 `feynman_pass`（0021，DROP+ADD，超集不改写存量）。
`severity` 是纯 VARCHAR（服务层校验），第五值「讲后仍未通过」无需迁移。

---

## 3. 掌握度聚合的共用数据面（费曼 ↔ 命题）

`mastery_service.compute_mastery` 现消费三类判定行，按「最新一次事件定状态」聚合：
- `quiz`（payload.is_correct）→ correct/wrong；
- `feynman_pass` → correct（翻 🟢 计答对）；
- `weakness`（severity∈{部分正确,含糊}）→ half（🟡），其余 → wrong（🔴）。

每概念维护 attempts/correct/half 三计数 + last_outcome；状态 🟢/🟡/🔴 由 last_outcome 定。
**同刻并列**（now() 单事务恒定）处理次序 weakness→pass→quiz + `>=`，让 quiz 答对压过同时刻 weakness，
与旧口径一致。正确率 = (correct + 0.5×half)/attempts。复习队列含 🔴+🟡（🔴 优先排序）。
看板统计增 `half_concept_count`；前端统计卡增「半掌握」、概念状态类型增 `half`。

---

## 4. 验证数字（本轮实测）

- 后端全量：**1204 passed**（含迁移库测试；一次性库，不触碰业务数据）。
  - 期间发现并修复一个**与本轮代码无关的偶发测试缺陷**：`test_import_zip.py::_make_zip` 用
    `writestr(name, str)` 会嵌入当前墙钟时间（2 秒 DOS 精度），跨 2 秒边界构建的「同一归档」字节不同，
    I11 整包幂等断言偶发失败。固定 `ZipInfo.date_time` 后 29 条导入测试稳定全绿。
- 前端全量：**406 passed / 3 skipped**（39 文件）；typecheck exit 0；build exit 0。
- ruff：本轮全部改动后端文件 All checks passed（config.py 的 S104 为既有项，非本轮引入）。
- 提示词门禁：feynman-1.2.0 = 3998 字节 < 4000；五行播种哈希逐版本核对一致。
- 图片：后端 5 + 前端 9 测试绿。
- **浏览器实测（生产栈 :80，dev 服务器代理）**：
  - 图谱：默认选中当前书「数学分析知识库」，下拉仅「数学分析知识库 / v11验证书」、无「全部书籍」，
    切书图谱刷新 —— 通过。
  - 费曼性格下拉：两档「好奇的学生 / 循循善诱的教师」，默认好奇的学生 —— 通过。
  - 图片：导入含图 zip 建 asset+folder+md；签名 URL 无头 GET 200/image/png、可重复；笔记两处引用
    （标准 markdown + Obsidian 嵌入）均 naturalWidth=120/naturalHeight=80 成功解码 —— 通过。

---

## 5. 部署与遗留

- 版本号 1.2.0：`config.py` / `frontend/package.json` / `.env` / `deploy/.env` / `.env.example`。
- 部署链路（沿用 v1.1）：pg_dump 备份（`backups-local/kbsite-pre-v12-20261122-231510.dump`）→
  恢复演练 8 表行 parity 全 OK → compose build app+frontend → `run --rm app migrate`（0020→0022）→
  up -d app worker beat frontend。图片签名 URL 修复后**二次重建并重启** app/frontend（无新迁移）。
  生产 /health 返回 version 1.2.0、database/redis ok。
- **遗留**：v1.1 + v1.2 改动均**未提交 git**（基线 `48f717f`）。开发库测试残留（v11check 等）见 v1.1 文档。
- 对照表：费曼 F01–F74（冲突①–⑤）、tutor T01–T47（冲突①–③）均已登记裁决；D4 保护项无一进「被删除」列。