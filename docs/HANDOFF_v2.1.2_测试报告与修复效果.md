# HANDOFF — v2.1.2

> **沿革文档**：本文件是 v2.1.2 轮的过程记录，永久保留作基线对照，不要改写正文数字。最新状态见《项目概述.md》与后续 HANDOFF。 昵称体系、PBL 工作台、陪写/改错交互与公式转写修复
完成时间：2026-08-24（版本号 2.1.1 → 2.1.2）

## 1. 本阶段做了什么（8 条）

1. **昵称体系（需求 1/2/3/4）**：昵称复用 `users.username`（String(120) unique nullable，**无新迁移**）。新增 `POST /api/v1/auth/me/nickname`（≤20 字、去空白、重名报「这个昵称已被其他账号使用」）；`UserOut.nickname` 随登录态下发。首页米黄 hero 文案改为「今天做些什么，{昵称}？」（未登录退化为「今天做些什么？」），未设昵称时回退注册邮箱；昵称/邮箱下方虚线可点，弹 `NicknameDialog.vue`（提示取简短昵称）。新用户首次进主页自动弹该框；头像-设置内也可改；设置里字体预览例句改为「新的学习」。
2. **费曼称呼（需求 4 延伸）**：`_address_note(persona, nickname)` 生成 per-turn 指令——老师口气直称昵称，学生口气称「{昵称}老师」；closing 轮不注入；基础常量仍守 4000 字节门禁（称呼走 per-turn 段不占常量）。
3. **阅读页对话条（需求 5）**：`AiCapsule.vue` 未选模式时整条 bar 可点弹模式浮窗，input/send 置 `pointer-events:none` 让点击穿透；已选模式后恢复正常输入。
4. **顶栏与首页视觉（需求 6a/6c）**：删 slogan「让知识真正被看见」；「学/练/做」三组外围细线框＋每个按钮 active 按压反馈；首页知识库删液态玻璃图标，保留彩色边框与代表色按钮。
5. **PBL「做」板块（需求 6b）**：新增 `stores/project.ts`＋`views/ProjectView.vue`＋路由 `/app/project`。三栏工作台（项目列表／画布／卡点右栏），卡点三态 open/asking/resolved 复用 notice/hint/answer 边色，青绿 `--c-project`；首页新增项目条（当前卡点＋下一步＋继续推进）。数据本期存 localStorage 键 `kbsite.projects`。
6. **陪写交互（需求 6e）**：思路输入框与「提交思路」按钮删除，公式框兼收中文思路（placeholder 与顶部蓝色模式卡均写明）；提交本步后 verdict∈{correct, uncertain} 即「AI 写到下一步」按钮动态高亮（`solve-reveal-pulse` 1.6s，reduced-motion 降级为静态描边）；correct 自动续写。后端 `RevealRequest.include_anchor`＋`_reveal_window`＋`request_fill_text` 三处贯通：为 true 时锚关键步进窗口、首步先给该关键步完整正确解答，锚面板以 `kind:"key"` 插在两关键步之间并随内容延伸；缓存按 flag 隔离防串。
7. **改错「再做一遍」（需求 6e）**：新增 `POST /api/v1/solve/error-items/{id}/restart`——stage/explanation/corrected_latex/两级历史归零，保留错步快照与首错依据（学生端投影本就不下发后者），零 AI 调用、不写事件；corrected 态显示醒目主色按钮，点后三台阶从头重走，提示阶梯回到 level 1。
8. **化学价数口述修复（末段需求）**：`useFormulaParse.ts` chemSpecies 新增价数分支 `^([一二三四五六七八九]|[0-9]+)价(.+?)(?:离子)?$`——中文/阿拉伯价数→电荷上标，词根经 CHEM_WORDS 替换＋卤族原子兜底，金属正价、硫氧氯溴碘氟负价，1 价省略数字。既有整词通路（亚铁离子等）与命名盐类不受影响。

## 2. 验收门禁结果（实测数字）

- 前端全量：**PASS** —— `vitest run` 74 文件通过，**1077 passed / 3 skipped**（3 skip 为 vault 三件既有跳过）。
- 前端类型：**PASS** —— `vue-tsc --noEmit -p tsconfig.app.json` 零报错。
- 后端全量：**PASS** —— pytest **1931 passed, 0 failed**（1272s）。既有失败基线 8 项本轮未复现。
- 后端类型：**PASS（零新增）** —— mypy 当前 36 errors/18 files ＝ 基线 worktree(d031e49) 36/18，diff 仅 services/auth.py 一处行号平移（1018→1060，同一既有错误）。
- 后端风格：**PASS（零新增）** —— ruff 本轮改动 10 文件仅剩基线既有 5 项（schemas/auth.py D415＋S105×2、services/auth.py D417＋RUF100）；本轮引入的 8 项已全部修复。
- 本轮新增测试：后端 18 项（nickname 2＋feynman 昵称 7＋solve_v212 5＋restart 4）全绿；前端新增/改写 spec 5 个（nickname、solve-v212、correct-v212、formula-v212、project-v212）＋8 个既有 spec mock 补齐，全绿。
- 视觉验收口径：明暗两态可读、断点只用 1180/900/640、pointer:coarse 触控目标 ≥44px、reduced-motion 全降级、无 CDN 依赖——由 project-v212/solve-v212 源码契约测试钉住。

### 化学转写修复前后对照

| 输入 | 修复前 | 修复后 |
| --- | --- | --- |
| 亚铁离子 | `\mathrm{Fe}^{2+}` | 不变（整词通路） |
| 二价铁离子 | 无候选 | `\mathrm{Fe}^{2+}` |
| 三价铁离子 / 3价铁 | 无候选 | `\mathrm{Fe}^{3+}` |
| 二价铁（省「离子」） | 无候选 | `\mathrm{Fe}^{2+}` |
| 二价硫离子 | 无候选 | `\mathrm{S}^{2-}` |
| 一价氯离子 | 无候选 | `\mathrm{Cl}^{-}` |

数学/物理真实场景回归（formula-v212 新增 3 用例）：f(x)=x^2+2x+1、y=ln x、sin x/x、√(a^2+b^2)、x∈[0,1)、(1-t)/(1+t)、平方差、「y的导数」「1−t比上1+t」；F=ma、U=IR、P=UI、E=mc^2、ρ=m/V、v=s/t、Q=cmΔT、E=1.1V——既有管线已覆盖，全部通过 smoke（非空/≤8 候选/KaTeX 可渲染/确定性/去重）。

### 自然语言兜底证据

test_solve_v212 用例⑤：陪写框直接提交中文「先把分子分母同除以x，再用重要极限」→符号判定 uncertain→`judge_step_verdict`（_JUDGE_SYSTEM 明确接受中文表述）→verdict **correct**，且判分请求原文包含该中文思路。即：转写覆盖不到的场景，用自然语言写进公式框提交本步，AI 能理解并判定。

## 3. 已知偏差与未完成

- **故意没做**：图谱项目引用描边（方案 §5.3）、DocView 引用到项目标记（§5.4）、TagsView 按项目筛选——三者依赖后端项目数据模型，用户明示「视觉上的后端先不用做」，本期 PBL 数据走本地 store；后续建后端项目表时一并接。
- **已知偏差**：PBL 项目数据仅存浏览器 localStorage，换设备/清缓存会丢；首页项目条读同一 store。
- **既有环境问题（未修，与本轮无关）**：kbsite-app 容器重启循环（alembic KeyError '0030_trial_access'）、kbsite-nginx 缺 TLS 证书。本轮验证走宿主机 venv＋一次性容器 kbsite-v17-pg@55432 / kbsite-v17-rd@56379。
- **既有门禁基线**：mypy 36 项、ruff 5 项均为历史遗留，本轮零新增，未顺手修（避免混入无关改动）。

## 4. 环境事实

- 数据库：迁移头仍为 `0048_solve_explain_tiers_v211`，**本轮无新迁移**（昵称复用既有列）。
- 新增环境变量：**无**。版本号 2.1.2 已同步 frontend/package.json 与 .env / .env.example / deploy/.env 的 APP_VERSION（.env 与 deploy/.env 被 gitignore，不入库）。
- AI 通道配置未动；陪写 reveal 走既有通道与超时（前端 70s）。

## 5. 下一阶段开工前必读

- `frontend/src/views/ProjectView.vue`、`frontend/src/stores/project.ts`（PBL 现状与接后端的口子）
- `backend/app/api/v1/solve.py`（include_anchor 窗口与 restart）、`frontend/src/views/SolveView.vue`（高亮/锚面板）
- `frontend/src/composables/useFormulaParse.ts` chemSpecies（价数分支）
- 待办（优先级序）：①后端项目模型＋PBL 数据迁移上云；②图谱/DocView/TagsView 接项目引用；③修复 kbsite-app alembic 0030 断链与 nginx 证书；④清理 mypy/ruff 历史基线。

## 6. 内存与磁盘影响一行结论

零新表零新迁移；PBL 数据在浏览器 localStorage（量级 KB）；无常驻内存增量。