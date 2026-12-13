# HANDOFF · V2.0.0（AI 导向重塑 + 费曼判定守卫 + 图片管线 + 知识库管理 + 大题刷题/改错题）

基线 d3d42b9 → 本轮工作区改动（未提交）。版本 1.2.1 → 2.0.0（config.app_version / frontend package.json / .env / .env.example / deploy/.env 已同步）。

## 一、五项需求落地

### 1. 费曼「未作答」误判 + 收尾清单缺失（已修复）
- 提示词 feynman-1.9.0 → **feynman-1.10.0**（3993 字节，门禁保留）：未作答仅限空回答/明确拒答；有实质解释哪怕短也按四档判；收尾「有非正确档 weaknesses 禁空」。
- 冻结纪律：1.9.0 冻结至 `services/feynman_prompt_v1_9.py`；0039/0040 播种改读冻结模块（文本逐字一致，哈希验证）；迁移 **0041_feynman_verdict_guard_v110** 条件预填 + 播新 + 对称降级（临时库验证）。
- 服务端确定性兜底：`reconcile_closing`（UNANSWERED_RE + TREE_VERDICT_TO_SEVERITY 映射）——收尾解析成功后按逐轮节点补齐模型漏判、correct 补 passed；解析失败但有 round_nodes 时直接合成清单（不再 closing_failed）；旧客户端不传记录行为逐字不变。
- 前端收尾轮上传 treeNodes 派生 round_nodes（≤24，extra=forbid 兼容）。
- 测试：新增 test_feynman_verdict_guard_v110.py 23 例（含变异验证）；费曼全套件 139 passed。

### 2. 自建库图片缺失 + 大文件韧性（已修复）
- 根因：vision vpart zip 无 images/、转写提示词无图片契约 → 模型编造 image_placeholder_N.png。
- 修复：`extract_page_images`/`extract_part_figures`（<64px/>8MB 跳过、每页≤12、xref 去重、每 part 200 张/40MB 预算、异常不致命）；`_VISION_TRANSCRIBE_SYSTEM` 加 [[FIGk]] 契约；`resolve_page_figures` 重写标记、超界删除、未标记图页末追加；`strip_unbacked_image_refs` 清理一切无字节支撑引用。merge/pack 语义未动。
- 测试：test_self_build_images_v2.py 12 例；self_build 全套+import_zip 137 passed。
- 顺带修复既有缺陷：资产端点 Bearer 路径内部直调 get_user_context 缺 request 参数 → 401（content.py space_asset 补传），test_assets_v1_2 5 例转绿。

### 3. 知识库管理（已完成）
- 后端：`services/space_delete.purge_space`（admin 删书同序级联）；POST /spaces/manage/delete（1..20，整批先校验归属再删，他人/不存在统一 404，混批整批拒绝，SPACE_DELETE 审计）；SpaceOut.is_owner 按访问者计算。
- 前端：HomeView「管理知识库」按钮 → 管理态仅 is_owner 自建库可勾选（站长书锁定）→ 全选/计数/内联二次确认删除 → 刷新退出。≤640 操作条换行、触控≥44px。
- 测试：test_space_manage_delete.py 4 例 + home-manage.spec 11 例。

### 4. 阅读页 AI 导向视觉重塑（已完成）
- 新组件 `AiCapsule.vue`：底部常驻液态玻璃长条胶囊（blur(28px) saturate(1.6)），点击拉出「请任意调用一个模式」抽屉（问答/命题测验/费曼模式）；未选模式输入禁用；选定后胶囊前部 skill 式 chip（可点换模式）；命题→既有 quiz 浮窗、输入禁用。
- 气泡浮层：半透明玻璃、按龄 opacity 渐隐 + mask-image 上缘渐隐、max-height 40vh、pointer-events:none 不拦笔记滚动；点气泡经 kbsite:capsule-open-panel 事件展开完整面板；章节经 kbsite:doc-chapter 事件预填。
- AiDock 三按钮/rail 原样保留；DocView 底部补偿 76px 防遮末段；平板 ≤900 让位目录按钮/safe-area，≤640 收窄。
- 测试：ai-capsule.spec.ts 19 例；ai-panel/ai-rail-layout/reader-interaction/responsive-shell 无回归。

### 5. V2.0.0 大题刷题 + 改错题（阶段 1 最小闭环，已完成）
- 迁移 **0042_solve_core_v2**：六表（solve_problems/ref_steps 内容态；attempts/steps/events/error_items 用户态双键+软删 V-C1）；EntryType.solve、AuditAction.solve_review 扩 CHECK；site_config 播 solve_enabled。trial 清理/恢复、导出/清空已接入。
- 符号判定（V-D1/V-E1/V-H1）：`services/solve/` 白名单 LaTeX 递归下降转换（禁 sympify/eval 用户输入）+ 独立子进程 worker（超时 1s→uncertain、Linux RLIMIT_AS 256MB）+ 定义域随机数值抽样交叉验证；不一致→uncertain（V-D2 不冤枉、不扣分、可申诉）。
- 抽取：solve_tasks.solve_extract（selfbuild 队列复用 worker-selfbuild）练习页切题+[!answer]- 切步 → needs_review；管理端 admin/solve.py 列表/publish/reject（solve_review 审计）。
- 用户端 api/v1/solve.py：problems（仅 published）/check（限速 30/min）/attempts/steps/complete（一条 learning_entries entry_type=solve 汇总，V-C2 步骤事件只进 solve_events）；改错三台阶 step1 确定性定位（响应不回传 idx/标答 V-F3）→ step2 SSE 小模型（失败降级「已记录暂不判定」）→ step3 符号订正。
- 总开关：SOLVE_ENABLED env + site_config.solve_enabled（DB 优先）；关闭时端点 404、顶栏入口隐藏。
- 前端：stores/solve.ts 独立状态机（D8）；SolveView（分步编辑器 LatexStepEditor：LaTeX textarea+本地 KaTeX 实时预览+符号面板+「/」分数快捷）；CorrectView 三台阶；router 绝对路径 /app/solve、/app/correct；AppHeader 新增「大题刷题」「改错题」按钮（开关显隐、窄屏横向滚动）。
- 测试：test_solve_core_v2.py（隔离/零 AI/白名单变异/恶意输入/清理恢复/导出清空）+ solve-store 11 例 + solve-views 9 例（含防泄露 DOM 断言）。

### 6. 补充需求：刷题大模式 + 自动命制 + 试用额度（已完成）
- **导航重构**：顶栏「大题刷题」「改错题」两按钮合并为单个「**刷题**」大模式入口（correct 路由也高亮）；页内 `SolveModeTabs.vue` 两小模式 tab：「大题陪写」(/app/solve)、「改错题」(/app/correct)。
- **试用额度（终身总量，两模式独立各 5 道）**：错误码 **40313 SOLVE_TRIAL_LIMIT**（SolveTrialLimit，403）。陪写按 distinct problem_id 计（含软删，防删数据刷额；**resumed 续用不扣额**）；改错按 source='auto' 条目数计（陪写答错自动入队的 source='attempt' 项**不占额**）。非试用（已激活）不限。闸口在 create_attempt 新建分支与 corrections/generate。GET /solve/trial-quota 返回 {trial,limit,practice_used,correction_used}。
- **购买弹窗**：`SolveQuotaModal.vue` 复用自建库同款 PurchaseFlow（force-afdian），激活成功 onQuotaUnlocked 留当前页；前端 40313→quotaBlocked 弹窗，与自建库锁定页同一套购买流。
- **自动命制改错题（V-D4 零模型调用）**：`services/solve/concept_perturb.py` 确定性概念变异规则引擎，6 规则固定优先序：不等号反向→分子分母颠倒→指数符号反转→根号去除→sin↔cos→移项丢变号；**只变异 kind=key 步、拒绝纯数值演算步**（严禁低级计算/化简错误）；每条带概念错因 standard_reason（存服务端，V-F3 不回传）。POST /spaces/{slug}/corrections/generate：优先未命制过且可变异题；同题幂等返回既有项不重复扣额；无可变异题 404 人话降级。落 SolveErrorItem(attempt_id=None, source='auto')，三台阶 step1/2/3 天然兼容。
- **迁移 0043_solve_modes_trial**：solve_error_items 加 source 列（String(16) default 'attempt' + CHECK solveerrorsource_enum）；attempt_id 0042 已 nullable 无需改。临时库 upgrade→downgrade 0042→upgrade 对称验证。
- **抽取自动发布启发**：created/needs_review 刷新分支中，answer_md 非空且 key 步≥2 → 直接 PUBLISHED（meta.source=heuristic_v1_auto, auto=true）；不足留 needs_review；published/rejected 不覆盖纪律不变。
- **上传题库**：按站主指示留后续版本；空态文案已明示「上传自定义题库的功能后续开放」。
- 测试：test_solve_trial_quota.py 13 例（额度/第6道40313/resume 免费/软删不退/激活不限/两模式独立/命制形状+幂等+step1/空书404/规则确定性+拒低级错误/自动发布边界）；前端 solve-store 16 + solve-views 14 = 30 passed；vue-tsc 干净。

## 二、验证口径
- 后端：临时库（55432）全量回归；solve+装配+parity 81 passed；费曼 139；self_build 137；资产 5。
- 全量回归终态：首轮 12 failed 逐项归因——assets 1 项为既有缺陷（space_asset 内部直调缺 request 参数）已修；预填 3 项为**测试相对降级步数随链头漂移**（0042 加入后 -1/-2 落点偏移一级），已把 5 处 downgrade 钉成显式修订号（断言未动，干净库重放实验证明迁移链本身正确）；其余 8 项（网关 6＋RAG 历史截断 1＋learning_entries 形状 1）经 HEAD 基线 worktree 对照**在改动前同样失败**，属既有债，按纪律未改历史断言凑绿。
- **迁移测试纪律（本轮踩坑）**：预填/降级类测试的 downgrade 目标必须钉显式修订号，禁用 -N 相对步数——每加一级迁移，所有 -N 落点整体漂移，会把「重放不到目标迁移」伪装成「预填断链」。
- **最终全量复跑（类型收尾+补充需求后，日志 backups-local/regression_backend_supp2.log）**：8 failed, 1745 passed——失败清单与 HEAD 基线**逐字一致**（网关 6＋RAG 1＋append_only 1，既有债），新增测试全部通过。注：汇总打印后解释器退出段出现 segfault（EXIT=139），为 Windows 宿主 pymupdf/asyncpg 清理段已知现象，测试结果以已完整打印的汇总为准；如需复核可在 Linux 容器复跑。
- 前端：vue-tsc -p tsconfig.app.json 干净；vitest 全量复跑（含补充需求改动）714 passed/3 skip（59 文件通过/3 跳过）。
- ruff：本轮改动文件零告警（全仓余量为 v1.2.4 时代旧测试基线遗留，未动）。
- mypy：补充需求收尾后**零新增**（签名差集为空），且顺带清掉 8 条基线旧账（space_asset 修复＋建库任务 space 变量收窄＋access_service getattr 口径），45→37。修法：cast 收窄仓储返回／CursorResult、变量改名、delete() 语句化、sympy 行内 import-untyped、Linux-only 块加 sys.platform 守卫（运行行为不变）。
- 迁移 0041/0042/0043 临时库 upgrade/downgrade 对称验证。
- 补充需求定向：test_solve_trial_quota + test_solve_core_v2 合计 30 passed；类型修复后复跑 quota+core+trial_v19+self_build_images_v2 共 **54 passed**；改动文件 ruff check+format 零告警。

## 三、上线步骤（服务器 /opt/mywebsite，单流程）
1. git pull（本轮提交后）。
2. docker compose build app frontend（镜像旧于代码是此前 Restarting 根因）。
3. docker compose run --rm app alembic upgrade head（0041+0042+0043）。
4. docker compose up -d && docker compose restart nginx。
5. 后台确认 site_config.solve_enabled=true（默认播 true）；如需灰度先置 false。
6. 冒烟：顶栏「刷题」入口与两小模式 tab、/app/solve 分步判定、/app/correct 三台阶+自动命制按钮、试用号第 6 道弹购买窗、阅读页胶囊三模式、首页管理删除、费曼收尾清单、自建库含图 PDF 重建。
- sympy 已入 requirements（BSD）；worker-selfbuild 无需改 compose；符号子进程仅瞬时内存。

## 四、假设与取舍清单（需站主确认）
1. **sympy 新依赖**（BSD 许可证）：V-E1 符号计算必需；仅子进程瞬时占用，2GB 内存约束下安全。
2. **公式输入用 textarea+KaTeX+符号面板**，未引入 mathlive（体积/内存取舍）；体验达标后可阶段 2 升级。
3. **solve_drafts/solve_theorems 留阶段 2/3**：本轮交付最小闭环（抽取→审核→刷题→改错三台阶）。
4. **申诉复核**把参考步骤 md 原样传 /solve/check，依赖白名单 md 抽取口径；不一致落 uncertain（不扣分，安全侧）。
5. 删除知识库为**物理级联删除不可恢复**（与 admin 删书同语义），UI 已内联二次确认明示。
6. 0039/0040 历史迁移改读冻结模块：播种文本逐字未变（哈希验证），属冻结纪律补全而非语义变更。
7. 胶囊 z-index=25：侧栏抽屉/命题浮窗打开时自然覆盖胶囊，属预期层级。
8. 费曼 setup 态无章节时首输仅提示，完整参数配置仍走既有面板。
9. **试用额度=终身总量各 5 道**（非每日）：陪写按做过的不同题数、改错按自动命制条目数；续用既有作答不扣额；软删不退额；陪写答错入队的改错项不占改错额度。
10. **自动发布启发边界**：仅「答案非空且关键步≥2」的抽取题直接发布，其余留管理员审核；已发布/已拒绝行永不被重抽取覆盖。
11. **概念变异为确定性规则引擎**（零模型调用，V-D4）：覆盖 6 类概念错误；无可变异关键步的题不出改错题（404 人话提示），不做低级计算/化简错误。
12. **用户/管理员上传题库留后续版本**（站主指示）；当前题目全部来自本书练习页自动抽取。

## 五、遗留（非本轮引入，未动）
- 全仓 ruff 余量告警集中在 v1.2.4 旧测试（F811 fixture 重定义等），建议另开清理任务。
- 既有失败 8 项（HEAD d3d42b9 基线对照复现，非本轮回归）：test_ai_gateway_api 6 项（_StubSession 缺 execute，chat 读 ai_chat_system_prompt 配置未打桩）；test_stage_p1_4_rag::test_history_is_capped_at_six_turns（实发 2 条而非 14）；test_stage_p1_1_tables::test_learning_entries_is_append_only_shaped（v1.9 D3 逻辑删除冲突，留站主裁决）。
- 工作区另有并行任务痕迹（docs/小白版_* 删除标记、根目录费曼树*.md 未跟踪、backend/backups-local/mypy-baseline），未纳入本轮提交。
- docs 目录既有删除项与未跟踪《上线操作单_v1.2.3.md》为工作区先前状态，未触碰。