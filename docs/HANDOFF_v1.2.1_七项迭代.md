# HANDOFF v1.2.1（七项迭代）— 爱发电试用购买 / 习题章节拦截 / 费曼防漂移与双档 / PPT 建库 / 边栏保留与加宽

> 需求来源：`Flute_1.2.1_开发任务卡.txt` 与 `Flute_1.2.1_优化后提示词.txt`（站主提供）。
> 冲突裁决：以 `docs/项目概述.md`、`docs/项目交接总纲.md` 与各轮 HANDOFF 为准。
> 全局约束：**平板端 + 电脑端同步适配**，交互逻辑一致，无错位/遮挡/功能缺失。
>
> 版本：**1.2.1**（`config.app_version` / `frontend/package.json` / 三份 .env）。
> 迁移 head：**0032_feynman_scope_v121**（上一轮为 0031）。
> 提示词版本：**feynman-1.5.0**（上一轮 1.4.0，已冻结）。
>
> **与既有 `HANDOFF_v1.2.md` 不是同一轮**：那份是 1.2 版四项需求；本文是 1.2.1 任务卡的七项。
> 仓库另有提交 `a60db24`（提交信息写作 "v1.2.1"，内容是注册 Tab/词云/费曼语气等八项），
> 与本文七项无重叠，两者并存不冲突。

---

## 一、七项需求与落地结论

| # | 任务 | 优先级 | 结论 | 核心落点 |
|---|---|---|---|---|
| 1 | 试用期购买改走爱发电 | P0 | ✅ 已实现 | `PurchaseFlow.vue` 新增 `forceAfdian` + 站内赞助取码步骤 |
| 2 | 命题/费曼禁选习题章节 | P0 | ✅ 已实现 | 前后端同口径 `is_exercise_page` + 端点 400/40001 拦截 |
| 3 | 费曼 Skill 防漂移（约3轮重读，可调） | P1 | ✅ 已实现 | 提示词章节硬边界 + 周期校准块 + 每轮重申章节 |
| 4 | 费曼双档引导，默认备考复习 | P0 | ✅ 已实现 | `guide` 字段 + 档位段常量 + 面板切换与逐字小字说明 |
| 5 | 自建库解析 .ppt/.pptx | P1 | ✅ .pptx 已实现；.ppt 明确拒绝并引导另存 | 本地 python-pptx 抽取，复用既有建库/入库/检索链路 |
| 6 | 费曼边栏关闭保留最近一轮抽屉 | P1 | ✅ 已实现 | store `lastRound` 单槽快照 + 面板 `<details>` 抽屉 |
| 7 | 边栏加宽 + 问答多轮保留 | P1 | ✅ 已实现 | `--w-ai-rail` 令牌 + 主区让位 + 问答历史按书持久化 |

### 关键实现取舍（含与提示词假设的偏差）

**任务1：不是「改配置」而是「加入口强制」**
仓库里 `PurchaseFlow` 原本已有 `afdianMode = afdian_enabled && !hupijiao_enabled`——
也就是说只要后台关掉虎皮椒，登录页购买早就自动走爱发电。但任务卡要的是
**试用期入口无论如何都走爱发电**（虎皮椒可能仍对登录页开着）。所以新增 `forceAfdian` prop，
由三个试用入口（`TrialExpiredModal` / `TrialPill` / `SelfBuildLockedView`）传入；
登录页与独立购买页 `PurchaseView` 的既有行为**逐字未动**。

原爱发电分支只是 `window.open(主页)` 然后关窗，用户付完钱拿不到码（`@acquired` 只有
虎皮椒轮询会触发）。本轮补了站内「赞助 → 凭邮箱查码 → 一键激活」步骤，走的是
登录页浮窗同一个接口 `POST /site/my-codes`（每 IP 每分钟 5 次限流，手动点按不会触顶），
命中即发 `acquired` → 试用入口 `auth.redeemCode` → `access.onActivated()` 闭环。
渠道未开启时给配置提示，**不静默换渠道下单**。

**任务2：判定用命名启发式，不是类型字段**
`NodeKind` 只有 `md/base/folder/asset`，frontmatter 无 `chapter_type/doc_type`——
**不存在可用的习题类型字段**。真实语料（`vaultexample/微积分上.zip` 实测清单）的习题形态是
每章一份 `NN-章名练习.md`（如 `05-不定积分/05-不定积分练习.md`）。
⚠️ **数字前缀不是习题特征**：`concepts/05-不定积分.md` 是正文。所以判据只认
`练习|习题|practice`（标题或路径），与既有 `is_meta_page` **分开**（习题是正文的一种，
只是不可命题/讲解；看板不是习题）。

三道闸：① 前端列表（费曼单章下拉灰化+标注「习题章节，不可讲解」；多选 `bodyChapters` 直接排除）；
② 前端 store 开轮前拦（自定义输入绕过下拉时）；③ **后端端点在任何检索/通道动作之前抛 400/40001**。
另把习题片段从命题直查、检索兜底、费曼综合与单章检索里一并过滤。

**任务3：服务端本就每轮全量注入 system，「重读」= 周期性重申**
A10 是一轮一 SSE、服务端无会话态，所以不存在「隔几轮去读一次文件」这回事。
防漂移做了三件事：① 提示词【资料】块加**章节硬边界**（禁越界它章、用户扯远一句话拉回）；
② 每 N 轮把 `RECALIBRATION_BLOCK` 拼在 **system 末尾**（靠近生成端，长对话注意力不漂离早段规则），
N = `AI_FEYNMAN_RECALIBRATE_EVERY_TURNS`，默认 3、范围 1–10；
③ **后续轮指令也重申章节**——此前章节名只出现在首轮指令里，而首轮会被历史优先裁剪整轮丢掉，
这正是越界提问的根因之一。

**任务4：档位段独立常量，不并入基础提示词**
4000 字节门禁只钉 `FEYNMAN_SYSTEM_PROMPT`，1.4.0 已 3953 字节几乎无余量。
所以档位段 `GUIDE_BLOCKS` 与校准块 `RECALIBRATION_BLOCK` 都是**独立常量、组装时拼入 system**，
不占基础常量的字节额度，也不进 `prompt_templates`（版本化对象是基础提示词）。
`guide` 默认 `exam`（备考复习），旧客户端不传该字段即落默认档。
UI 小字说明是需求**逐字文案**，测试钉死。

**任务5：走本地 python-pptx，不走 MinerU；.ppt 明确拒绝**
MinerU 客户端/分片/存储全按 PDF 硬编码，仓库内**零** pptx 支持记载——赌未验证的上游能力
不可接受。`.pptx` 本质是 XML+媒体 zip，python-pptx 可直出「每页标题→标题层级、文本框→正文/表格、
图片→assets」的 markdown，**恰好是建库步骤已消费的形态**，跳过上排队与上游额度。
产物形状与 `merge_mineru_zips` 同构（含图片按内容哈希去重、`repeat/width/height/context_hint/referenced`），
所以 chunk → build → pack → `import_zip` → `search_vector` 全链路**零改动**。
⚠️ **老二进制 `.ppt` python-pptx 读不了**，仓内也无 LibreOffice（2GB 机器不该为此引入）。
按「明确拒绝 + 引导另存为 .pptx」实现，前后端同文案。**这是与提示词「支持 .ppt/.pptx」的
唯一偏差，已在验收清单里显式列出。**

计费：幻灯片数复用页数机制（`count_slides` → `check_quota` → `commit_pages`，1 页=10 Credits），
`ref_key=job:{id}:part:0` 幂等，重试不重扣；本地抽取无 MinerU 分片，`part_count=1`。

**任务6：单槽快照，不是历史档案**
`close()` 在 `clearRound()` **之前**存快照，且只在有实质内容时存（空轮不留空壳）。
`open()` 不清快照（重开可见），`start()` 开新轮即清（抽屉语义是「上一轮」），`reset()` 清。
抽屉用原生 `<details>/<summary>`——与站内 callout 同一模式，键盘可达、零 JS。
最后一条助手正文可能尚未进 history（等待讲述时关闭），面板对此有兜底渲染。

**任务7：加宽必须配让位，否则只是更宽地遮挡**
原右栏 `width:min(420px,100vw)` 是**纯 overlay，正文完全不让位**——1080 平板上已盖住正文右侧约 300px。
所以加宽（`--w-ai-rail: clamp(420px,42vw,560px)`）与让位（主区 `padding-right` 同值 + 300ms 过渡）
一起做，旗标走 `ui.aiRailOpen`（AiDock 写、ReaderLayout 读，沿用 `navDirection` 的兄弟组件通路）。
≤900px 走底部抽屉，旗标恒 false（抽屉天然全宽，无让位语义）。

问答历史此前只在 Pinia 内存（同书关闭重开本就不丢，丢的是刷新/切书）。本轮加
`kbsite.ai.history.<slug>` 按书持久化（上限 60 条、过滤空占位、读写失败静默降级）。
⚠️ **`reset()` 默认只清内存**：`setSpace/setMode` 内部也调 reset，若连持久化一起清，
切书瞬间就把旧书历史删了（切回无法恢复）。显式「新对话」传 `reset(true)` 才清本书持久化。
`setSpace` 里**先 reset 再换 slug**，顺序颠倒会把旧书历史写进新书的键。

---

## 二、变更文件清单

### 后端
| 路径 | 说明 |
|---|---|
| `backend/alembic/versions/0032_feynman_scope_v121.py` | **新迁移**：播 feynman-1.5.0（版本字面量，幂等 keyed on name+version） |
| `backend/alembic/versions/0031_feynman_persona_tone.py` | 改读冻结模块 `feynman_prompt_v1_4`（冻结纪律） |
| `backend/app/services/feynman_prompt_v1_4.py` | **新增冻结模块**：1.4.0 原文，SHA-256 `6106bccf…48f3f` 逐字核对 |
| `backend/app/services/feynman_service.py` | 提示词升 1.5.0（章节硬边界，等价压缩后 **3977 字节**）；新增 `GUIDE_VALUES/LABELS/BLOCKS`、`RECALIBRATION_BLOCK` |
| `backend/app/api/v1/feynman.py` | `guide` 字段（默认 exam）；习题拦截；检索补 meta/exercise 过滤；后续轮重申章节；档位段与周期校准拼入 system |
| `backend/app/services/quiz_service.py` | 新增 `is_exercise_page`（与前端同口径）并导出 |
| `backend/app/api/v1/quiz.py` | 习题拦截（400/40001，先于检索与通道）；直查/兜底/概念佐证排除习题 |
| `backend/app/core/config.py` | 新增 `ai_feynman_recalibrate_every_turns`（默认3，1–10）；版本 1.2.1 |
| `backend/app/services/self_build_service.py` | 新增 `count_slides`、`pptx_to_markdown`（本地抽取，产物与 MinerU 合并同构） |
| `backend/app/api/v1/self_build.py` | 放行 .pptx、.ppt 专属拒绝文案；页数取幻灯片数；storage key/content_type 按扩展名 |
| `backend/app/tasks/self_build_tasks.py` | `_run` 按扩展名分支：pptx 本地抽取 → 同一建库/入库链路；私有库描述按来源格式 |
| `backend/app/services/mineru_client.py` | `bad_file`/`scanned_only` 文案去 PDF 专属化 |
| `backend/requirements.txt` | 新增 `python-pptx>=1.0.0,<1.1.0` |
| `backend/tests/test_exercise_guard_v121.py` | **新增** 4 项：判定口径（含正对照）+ 两端点拦截 + 正文零回归 |
| `backend/tests/test_feynman_guide_v121.py` | **新增** 5 项：周期默认与可调、档位常量、第3/6轮校准、后续轮重申章节、档位切换与非法值 |
| `backend/tests/test_self_build_pptx_v121.py` | **新增** 8 项：幻灯片计数、抽取形状/去重/备注、上传/老ppt/坏文件、**入库后全文检索命中** |
| `backend/tests/test_feynman_collab_v1_1.py` | 版本断言 → 1.5.0 + 章节边界断言；新增 1.4.0 冻结哈希门禁 |

### 前端
| 路径 | 说明 |
|---|---|
| `frontend/src/components/auth/PurchaseFlow.vue` | `forceAfdian` prop；新增 `afdian` 步骤（打开主页 + 凭邮箱查码 + 提示）；须知页错误提示；done 步按钮文案分流 |
| `frontend/src/components/trial/TrialExpiredModal.vue` / `TrialPill.vue` / `views/SelfBuildLockedView.vue` | 购买入口传 `force-afdian`；药丸与锁页文案含 PPT |
| `frontend/src/utils/metaPage.ts` | 新增 `isExercisePage`；`bodyChapters` 排除习题 |
| `frontend/src/components/ai/FeynmanPanel.vue` | 章节下拉滤 meta、习题灰化+标注；档位按钮 + 逐字小字说明；设置态拦截提示；**上一轮 `<details>` 抽屉** |
| `frontend/src/components/ai/QuizModal.vue` | 前置条渲染习题拦截提示 |
| `frontend/src/stores/feynman.ts` | `guide` + `setGuide`（默认 exam，open/reset 复位）；开轮习题拦截；`lastRound` 快照（close 存 / start 清 / reset 清） |
| `frontend/src/stores/quiz.ts` | 开轮前习题拦截 |
| `frontend/src/stores/ai.ts` | 按书历史持久化（读回/落盘/显式清空）；`reset(clearPersisted=false)`；setSpace 先 reset 后换 slug |
| `frontend/src/stores/ui.ts` | `aiRailOpen` + `setAiRailOpen` |
| `frontend/src/components/ai/AiDock.vue` | 右栏用 `--w-ai-rail`；开合/视口同步旗标，卸载清旗标 |
| `frontend/src/views/ReaderLayout.vue` | 主区 `--ai-open` 让位 + 300ms 过渡 + reduced-motion 降级 |
| `frontend/src/styles/tokens.css` | 新增 `--w-ai-rail: clamp(420px, 42vw, 560px)` |
| `frontend/src/api/feynman.ts` | `FeynmanGuide` / `GUIDE_LABELS` / `DEFAULT_GUIDE` / `GUIDE_HINT`；请求体带 `guide` |
| `frontend/src/views/SelfBuildView.vue` | accept/校验/书名去扩展名/副标题/按钮/空态/指南全部支持 .pptx，.ppt 专属提示 |
| `frontend/src/__tests__/purchase-flow-afdian.spec.ts` | **新增** 6 项：force 入口不调 createOrder、主页 URL、查码命中/未命中、渠道未开、非 force 零回归 |
| `frontend/src/__tests__/ai-rail-layout.spec.ts` | **新增** 4 项：令牌加宽、让位规则与降级、宽屏写旗标、小屏不写 |
| `frontend/src/__tests__/ai-store.spec.ts` | 新增 4 项：同书重开保留、刷新恢复多轮、换书不串味、显式新对话不复活 |
| `frontend/src/__tests__/feynman-store.spec.ts` | 新增 3 项：档位传参、习题拦截、快照保留/覆盖/空轮不留 |
| `frontend/src/__tests__/feynman-panel.spec.ts` | 新增 2 项：抽屉折叠/展开内容完整、档位默认与切换与文案 |
| `frontend/src/__tests__/quiz-comprehensive.spec.ts` / `self-build.spec.ts` | 习题口径断言；pptx 校验 4 项 |
| `frontend/src/__tests__/weak-network.spec.ts` / `learning-view.spec.ts` | mock 工厂补 `GUIDE_*` 导出（漏一个就挂载报错） |
| `frontend/e2e/tablet.spec.ts` | **新增几何断言**：右栏宽度 > 420、笔记右缘 ≤ 右栏左缘、收起后让位归零 |
| `frontend/package.json` | 版本 1.2.1 |

### 配置
`.env.example` 新增 `AI_FEYNMAN_RECALIBRATE_EVERY_TURNS=3`（带注释）；三份 .env 与 config 版本 1.2.1。

---

## 三、验证基线（全部实测）

| 项目 | 结果 | 复现 |
|---|---|---|
| 后端全量 | **1412 passed / 8 failed** | 宿主机 venv + 一次性容器 55432/56379 |
| 　└ 8 项失败**均为既有缺陷，非本轮回归** | 改动前版本对照跑同一批：**9 failed**（含 1 项偶发），失败集合一致 | 见下「既有失败说明」 |
| 前端全量 | **529 passed / 3 skipped（51 文件）** | `npx vitest run` |
| 前端类型检查 | **exit 0** | `npm run typecheck` |
| 前端生产构建 | **exit 0**（33.85s） | `npm run build` |
| 迁移一致性门禁 | **3 passed**（真跑 `alembic upgrade head` 到 0032） | `pytest tests/test_migration_model_parity.py` |
| ruff（本轮改动文件） | **All checks passed** | 见下命令 |
| mypy --strict | **41 errors，与改动前逐条一致（仅行号位移），零新增** | 对照法见下 |

### 既有失败说明（8 项，本轮未动）
- `test_ai_gateway_api.py` 6 项：chat 端点 `bump_ai_usage` → `access_service.trial_config` →
  `config_service.get_config(session=None)` → `AttributeError`。**v1.9 引入的 AI 限额挂点**
  在这些用例的假 app 里没有 DB 依赖覆盖，属既有接线缺口。
- `test_assets_v1_2.py` 1–2 项：资产端点 401（同 v1.9 访问守卫路径），另一项为偶发。
- `test_stage_p1_1_tables.py::test_learning_entries_is_append_only_shaped`：
  断言 `learning_entries` 无 `deleted_at`，但 **v1.9 的 D3 逻辑删除已加该列**（迁移 0030）。
  这是**旧断言与 v1.9 决策冲突**，不是本轮引入。按项目纪律**未改历史断言凑绿**，留待站主裁决
  （要么放宽该断言承认 D3，要么回退 D3）。

### 变异测试（项目纪律，已做）
| 变异 | 结果 |
|---|---|
| `is_exercise_page` 恒返回 False | **3 红**（判定口径 + 命题拦截 + 费曼拦截） |
| 周期校准条件改 `if False` | **1 红**（第3/6轮校准） |
| `PurchaseFlow` 去掉 `forceAfdian` 分支 | **5 红**（爱发电强制入口全套） |
变异后已按 md5 校验和还原，`grep MUTATION` 计数为 0。

### 复现命令
```bash
# 后端（一次性容器 kbsite-v17-pg@55432 / kbsite-v17-rd@56379 需在跑）
cd C:\kb-site\backend
PYTHONIOENCODING=utf-8 \
DATABASE_URL="postgresql+asyncpg://kbsite:kbsite_dev_password@127.0.0.1:55432/postgres" \
POSTGRES_MAINT_DB=postgres REDIS_HOST=127.0.0.1 REDIS_PORT=56379 \
APP_ENV=development DEV_MODE=true \
./.venv/Scripts/python.exe -m pytest -q --no-header -p no:randomly

# 本轮新增套件
… -m pytest tests/test_exercise_guard_v121.py tests/test_feynman_guide_v121.py \
             tests/test_self_build_pptx_v121.py -q

# 静态检查（本轮改动文件全绿）
./.venv/Scripts/python.exe -m ruff check app/services/feynman_service.py \
  app/services/feynman_prompt_v1_4.py app/services/quiz_service.py \
  app/services/self_build_service.py app/services/mineru_client.py \
  app/api/v1/feynman.py app/api/v1/quiz.py app/api/v1/self_build.py \
  app/tasks/self_build_tasks.py alembic/versions/003*.py tests/test_*_v121.py

# mypy 零新增的对照法（比"看起来没新增"可靠）
# 把 git diff 的 backend 文件临时换入 HEAD 版跑全量，错误集合排序后 diff，再还原
# 本轮实测：41 = 41，逐条一致（仅行号位移）

# 前端
cd C:\kb-site\frontend
npm run typecheck; npx vitest run; npm run build
# 平板 e2e（慢机必须串行）
PW_TABLET=1 npx playwright test --config=playwright.slow.config.ts --project=chromium-tablet
```

⚠️ **宿主机跑 pptx 测试需先装依赖**：`./.venv/Scripts/python.exe -m pip install "python-pptx>=1.0.0,<1.1.0"`
（本轮已装，版本 1.0.2）。**容器内尚未装**——完整栈需重建镜像才会带上（见部署）。

---

## 四、部署注意事项（带迁移 + 带新依赖）

按 `docs/上线与运维手册.md` §8.5，本轮**两处特殊**：

1. **带迁移 0032**：第 6 步必须 `alembic upgrade head`。建议一次性容器：
   ```bash
   docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.low-memory.yml run --rm app migrate
   ```
   迁移只 INSERT 一行 `prompt_templates`（feynman-1.5.0），**不改表结构、不动业务数据**。
   回退 `alembic downgrade -1` 只删该行。

2. **带新 Python 依赖 python-pptx**：完整栈**不挂载 app/**，`requirements.txt` 变更
   **必须重建后端镜像**（重启容器无效）。且 **worker-selfbuild 也要重建/重启**——
   pptx 抽取跑在 selfbuild 队列的专职 worker 里，只重建 app 会让上传成功但解析报缺包。
   ```bash
   docker compose build app worker worker-selfbuild
   docker compose up -d app worker worker-selfbuild beat
   docker restart kbsite-nginx   # 重建后刷新上游缓存，否则 502
   ```
   ⚠️ C 盘余量紧张时先 `docker builder prune -f`（**绝不** `volume prune` / `down -v`）。

3. **渠道配置核对**（任务1 生效前提）：后台 `afdian_enabled=true`、`afdian_home_url` 有值、
   爱发电 webhook 常挂。试用入口即使虎皮椒开着也走爱发电；若 `afdian_enabled=false`，
   试用购买会提示「爱发电渠道暂未开启」而**不是**偷偷走虎皮椒。

4. **防漂移周期可调**：`AI_FEYNMAN_RECALIBRATE_EVERY_TURNS`（默认 3，1=每轮校准）。
   校准块约 60 token，不挤历史预算；调小不显著增加成本（system 本就每轮全量注入）。

5. **部署后抽查 SQL**：
   ```sql
   -- 提示词新版已播种，旧版仍在
   SELECT version, length(content) AS chars FROM prompt_templates
   WHERE name='feynman' ORDER BY version;
   -- 期望能看到 feynman-1.5.0，且 1.4.0/1.3.0 等历史行未被动过
   SELECT version_num FROM alembic_version;  -- 期望 0032_feynman_scope_v121
   ```

---

## 五、人工验收清单（平板 + 电脑各走一遍）

1. **试用购买走爱发电**（任务1）：试用账号点顶栏药丸 →「购买激活码」→ 须知 →
   下一步应进**「前往爱发电赞助」**步骤（不是二维码），全程网络面板**无 `/payments/orders` 请求**。
   点「打开爱发电主页」新标签打开配置 URL；回本站填邮箱点「我已赞助，查询激活码」：
   命中 → 展示码 + 「立即激活并继续」→ 弹窗消失全功能恢复；未命中 → 统一提示不暗示存在。
   到期弹窗与自建库锁页的购买入口同上。**登录页购买行为不变**（虎皮椒开着时仍是二维码）。
2. **习题章节不可选**（任务2）：进含「NN-章名练习」的书 → 费曼章节下拉里该项**灰化并标注
   「习题章节，不可讲解」**；综合测试多选弹窗里**不出现**练习文件；命题前置条若当前阅读章是习题，
   点开始出题 → 红字「…是习题章节，不能用于命题」。
   ⚠️ 正对照：`concepts/05-不定积分` 这类**数字前缀正文必须仍可选可命题**。
3. **费曼防漂移**（任务3）：选一章连聊 6+ 轮，AI 语气保持一致、提问**不跳到其它章节**；
   故意扯到别章内容，AI 应一句话拉回本章。
4. **双档引导**（任务4）：费曼设置区见「引导档位」两按钮，**默认高亮「备考复习」**；
   小字说明逐字为「深度探索模式下，AI 会更多地引导用户理解概念；备考复习模式下，AI 会更多地引导用户练习解题」。
   备考档提问以「给了××条件往哪个方向思考」「××定理用来解决什么问题」为主；
   切「深度探索」后提问转向概念定义/原理/边界。
5. **PPT 建库**（任务5）：自建库页选 `.pptx` → 书名自动去扩展名 → 开始解析 →
   进度走完 → 首页出现私有书 → 打开能读、**全文搜索能命中幻灯片里的词**、图谱/命题/费曼可用。
   选老 `.ppt` → 明确提示「另存为 .pptx」。额度按幻灯片数扣，失败/重试不扣。
6. **费曼抽屉**（任务6）：跑一轮到中途 → 关闭边栏 → 重开费曼 →
   设置区下方出现**折叠**「上一轮对话 · 章节名」→ 展开后问答记录完整（含最后一条 AI 提问）。
   开新轮后抽屉消失；再跑一轮再关，抽屉内容换成**最近那一轮**（不累积）。
7. **边栏加宽不遮挡**（任务7）：1080/1024 平板与桌面打开 AI 右栏 →
   **笔记卡片整体左移让位，右缘不被右栏压住**；收起后正文恢复全宽（有平滑过渡）。
   问答连问 3 轮 → 关闭重开 → 3 轮仍在；**刷新页面**后重进同书 → 3 轮仍在；
   切到另一本书 → 空白（不串味）→ 切回 → 原 3 轮恢复。
8. **reduced-motion**：系统开启「减少动态效果」后，让位与右栏动效降级为无动画，功能不变。

---

## 六、假设与待站主裁决

1. **`.ppt` 老格式不支持**（唯一与提示词的偏差）：python-pptx 读不了二进制 .ppt，
   引入 LibreOffice 对 2GB 机器负担过重。现按「拒绝 + 引导另存为 .pptx」实现。
   若站主必须支持 .ppt，需另行裁决（本地转换服务 / 上游能力核实）。
2. **习题判定是命名启发式**：若日后语料出现不带「练习/习题/practice」字样的习题册，
   需补判据（建议届时给 frontmatter 加显式类型字段，比正则可靠）。
   现有 `_QUESTION_RE`（≥3 题）可作辅助判据，本轮**未启用**以免误伤含例题的正文。
3. **爱发电取码仍依赖买家填邮箱**：平台不回传 URL 参数，自动匹配做不到（v1.4 已记载）。
   本轮把取码入口做进购买流程，但**买家必须在自定义信息里填对注册邮箱**。
4. **`learning_entries.deleted_at` 与旧「只追加」断言冲突**（v1.9 遗留）：见上「既有失败说明」，
   本轮未改历史断言，请站主裁决方向。
5. **`test_ai_gateway_api` / `test_assets_v1_2` 的既有失败**（v1.9 访问守卫/限额挂点在假 app 里缺 DB 覆盖）：
   本轮未动，属既有接线缺口，建议单列一轮修复。
6. **mypy 41 项既有类型债**未动（与改动前逐条一致）。
7. **运行栈镜像未重建**：本轮所有验证跑在宿主机 venv + 一次性容器上。
   线上生效需按第四节重建 app/worker/worker-selfbuild + migrate + restart nginx。
8. **容器内 python-pptx 未装**：重建镜像后才会带上；在此之前线上上传 pptx 会在解析阶段失败。

---

## 七、回滚方式

| 改动 | 回滚 |
|---|---|
| 防漂移周期 | `AI_FEYNMAN_RECALIBRATE_EVERY_TURNS=1`（每轮校准）或调大；无需改代码 |
| 双档引导 | 前端不传 `guide` 即落默认 exam；要回旧行为需改 `DEFAULT_GUIDE`（一处） |
| 提示词 1.5.0 | `alembic downgrade -1` 删 1.5.0 行；代码侧把活常量换回冻结模块 `feynman_prompt_v1_4` 的内容 |
| 试用购买渠道 | 去掉三个入口的 `force-afdian` 属性即回「按渠道开关」旧行为 |
| 习题拦截 | 前后端 `is_exercise_page` 恒 False 即放行（**不建议**，会放回习题命题） |
| pptx 支持 | 上传端点去掉 `is_pptx` 分支即回「只支持 PDF」；已建的 pptx 私有书不受影响 |
| 边栏加宽/让位 | `--w-ai-rail` 改回 `420px` 且去掉主区 `--ai-open` 规则即回 overlay 旧形态 |
| 问答历史持久化 | `readHistory` 返回 `[]` 即回内存态（已存 localStorage 键可留可清） |

数据面**零破坏性变更**：本轮唯一迁移只 INSERT 一行提示词，不改表结构、不删数据。