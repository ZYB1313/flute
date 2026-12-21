# HANDOFF — v2.5.0 项目本账号同步、卡点教练与 AI 图解稳定性

完成时间：2026-12-20

## 1. 本阶段做了什么

- **真实 ds-flash 图解验证**：在现有应用通道上强制路由到 `deepseek-flash`，用 15 道覆盖五类图解的真实问题跑生产 prompt/校验器/网关。发现该通道会消耗 `reasoning_content` 推理 token：默认模式下长提示会把 `max_tokens` 用完而正文为空。网关现在按供应商使用正确的思考开关（DeepSeek 用 `thinking.type=disabled`，其它供应商保留既有 `enable_thinking`），AI 图解和卡点教练调用都关闭思考；既提高稳定性也避免白烧推理 token。
- **把图解质量约束前移到校验器**：几何标识允许 `A' / B'` 这类撇号；禁止用 `segment` 冒充弧线，禁止用一条线段配文字冒充正方形/矩形；标为正方形、矩形、菱形、直角三角形的 polygon 必须真的满足对应边长/直角关系，失败会进入一次修复重试，仍不合格则报错退款，不把错误图交给学生。几何 prompt 补充了用向量算正方形顶点的公式，以及“无法准确画就省略/返回 unsupported”的降级规则。
- **项目本账号同步**：新增 `project_workspaces` 表（一人一行 JSONB 快照 + 乐观版本号）、`GET/PUT /api/v1/projects/workspace`、`project_workspace_service`；本机 localStorage 继续作为离线缓存，账号云端为跨设备同步源。首次登录把本机旧项目上传；另一台设备自动载入；两边都有不同修改时进入显式冲突选择，不自动覆盖。保存带 revision，旧版本写入返回 409。
- **跨账号隔离**：`ReaderLayout` 在登录态变化时同步调用 `prepareAccount`；不同账号不复用上一账号在内存或 localStorage 的项目快照，首页项目条也不会短暂显示上一账号的数据。同步加载已提升到登录后的布局，所以即使先打开首页也能显示云端项目本。
- **导出 / 导入备份**：导出 `flute.project-book` v1 JSON（含卡点草稿、下一步、引用、日志、AI 想法卡，不含账号凭据）；导入严格校验格式并按项目 id 合并——同 id 以备份替换，新 id 追加，不删除其它本机项目。空态也可导入备份。
- **卡点教练**：新增 `POST /api/v1/projects/coach`（SSE），复用现有 AI 网关、试用次数 `bump_ai_usage`、AI 输入/回复台账和 `AiMarkdown` 渲染；只发送当前项目及选中卡点的标题、来源、演算草稿、下一步和引用，不检索书库、不虚构书内引用。提示词要求一次聚焦一个缺口，优先给可检验的下一步，不代写完整答案。右栏占位已替换为真实多轮对话面板。
- **AI 好想法 → 画板卡片**：每条 AI 回答下都有「把这条想法收进画板」，只有用户主动点击才生成 `project.ideas` 里的「AI 想法卡」（标题取自回答首句，正文保留 Markdown/公式）；卡片显示在同一工程画布里，可「设为下一步」（写入关联卡点的下一步，open→asking）或移除。想法卡随项目本一起账号同步、导出和备份。
- **版本/文档**：`frontend/package.json` 与 lock → `2.5.0`；迁移 head `0053_project_workspaces`；无新 npm/Python 依赖、无新队列/worker。

新增代码入口：

- 后端：`app/models/project_workspace.py`、`app/services/project_workspace_service.py`、`app/services/project_coach_service.py`、`app/api/v1/projects.py`、`alembic/versions/0053_project_workspaces.py`。
- 前端：`src/types/project.ts`、`src/api/projects.ts`、`src/utils/projectBackup.ts`、`src/api/projectCoach.ts`、`src/components/project/ProjectCoachPanel.vue`；`stores/project.ts` 扩展同步/冲突/备份/想法卡，`ProjectView.vue` 接入面板、同步条和想法卡。

## 2. 验收门禁结果

- **真实通道稳定性**（2026-12-20，实际应用库通道强制 `deepseek-flash`，不是 fake/GLM）：15 例，3 例/类。
  - 五类首轮被严格校验接受：**14/15**；唯一失败为「用面积关系说明勾股定理」的几何面积拼图——模型两轮都未能给出合格且准确的 14 元素以内图示，最终报错并退回 Credits，没有错误图展示。
  - 通过项耗时：平均 **1.99s**、P95 **3.0s**；15 例总 token **13,601**（含失败例两次尝试）。
  - 分类：概念关系 3/3、对比表 3/3、流程图 3/3、函数图像 3/3；几何探索 2/3（三角形内角和、圆内接四边形通过；勾股面积拼图失败）。
  - 过程证据：修复前曾出现「14 例 schema 通过但勾股图中的正方形坐标其实是矩形」；严格几何事实校验就是为了拦截这种“看起来通过、实际教错图”的情况。最终接受 14 例且几何约束通过；真实通道大样本与成本仍应在预发继续观察。
- **迁移实测**：空库 `alembic upgrade head` → `0053_project_workspaces` 成功，public 表 59 张（58 ORM + `alembic_version`），`project_workspaces` 为 `user_id uuid PK / projects jsonb / revision integer / created_at / updated_at`。
- **后端新增定向**：`tests/test_projects_v250.py` + `tests/test_ai_charts_v240.py`（含新增几何校验用例）**18 passed**；连同 `test_router_assembly.py` 共 **83 passed**。覆盖快照新建/更新、乐观版本冲突、账号隔离、输入白名单、导出字段、DeepSeek thinking 字段路由、卡点 prompt 裁剪、引用错误。
- **前端新增定向**：`project-sync-v250.spec.ts`（7）+ `project-coach-v250.spec.ts`（3）**10 passed**；原有项目工作台/项目本/图表定向也通过。
- **真实 Chromium e2e**：`e2e/v250.spec.ts` **2 passed**（1440px 桌面：建项目→记卡点→问教练→收成想法卡→同步→导出下载→刷新仍显示；1024px：云端/本机冲突提示不自动 PUT，选择云端后恢复）。截图 `screenshots/v250-project-coach.png`、`v250-project-conflict.png`（gitignore）。
- **前端类型检查**：`npm run typecheck` 零错误；生产构建见下。
- **最终全量**：前端 **1272 passed / 3 skipped**（93 个 spec 文件：90 passed / 3 skipped files，耗时 344.28s，exit 0）。后端全量 **2054 passed / 3 warnings + 1 个环境 setup 错误**（2635.28s，exit 1）：错误出现在 `test_stage_p3_3_admin_gates.py::test_channel_detail_and_status_never_leak_either` 的 **fixture 准备阶段**，是 Windows 连接测试 PostgreSQL 时的 `OSError: [WinError 121] 信号灯超时时间已到`，不是断言失败；该用例单独重跑 **1 passed（24.90s）**，整个 `test_stage_p3_3_admin_gates.py` 重跑 **13 passed（66.94s）**。本轮没有改后端断言来凑绿，后续全量仍需继续观察该宿主机网络超时是否复现。

## 3. 已知偏差与未完成

- **复杂面积拼图的几何稳定性仍有限**：严格质量门禁下，勾股定理面积拼图连续失败；这不是服务崩溃，模型输出会被校验器拦截并退款。对这类“需要拼接多个正方形/大量辅助线”的问题，建议先选用概念关系/流程图，或在后续给几何 schema 增加更明确的拼图模板/版本化示例。不要放宽几何事实校验来换虚假的 100% 通过率。
- **真实通道抽测仍属小样本**：15 道人工编写问题已覆盖五类，但不是全面正确率评测；图解教学正确性仍应持续抽测。默认 `70 Credits/次` 与成本参数需按真实计价校准。
- **卡点问答范围**：复用 AI 网关/SSE/台账与试用额度，但只带用户填写的当前项目、选中卡点、草稿、下一步和引用；没有做书库 RAG，也不代表已引用某本书。提示词引导“不代写完整答案”，不能靠提示词保证模型永不犯错，回答仅作思路参考。
- **卡点对话仅在当前页面会话内保留**：切换卡点/刷新/关闭页面不保存聊天记录；已经收进画板的想法卡会保存并同步。刷新后不会继续加载旧对话。
- **冲突是显式选择而非自动逐条合并**：同一账号多设备同时编辑时，后写者看到冲突横幅，需选“云端版本”或“用本机覆盖云端”；选择云端会丢弃本机未同步修改。切换浏览器账号会清空上一账号的本地项目缓存（其已同步云端数据仍在原账号；上一账号未同步的离线修改不会保留，切换账号前先重试同步）。
- **快照上限**：最多 50 项目/项目、每项目 100 卡点与 300 想法卡、1000 日志；导入只合并不删除。账号同步是 JSON 快照，不是实时协同编辑。
- **AI 图解思考开关只对 DeepSeek 供应商切换为 `thinking`**：其它 OpenAI 兼容供应商继续沿用既有 `enable_thinking`；真实预发若接入新供应商仍需逐家验证。

## 4. 环境事实

- 数据库 58 张 ORM 表；迁移 53 个，head `0053_project_workspaces`；API 路由装饰器 271 个；后端测试文件 155；前端 spec 93；Pinia store 13；服务层顶层模块 80。
- 新增端点：GET `/api/v1/projects/workspace`、PUT `/api/v1/projects/workspace`、POST `/api/v1/projects/coach`（SSE）。
- 新增表：`project_workspaces`（无新字段挂到 users；删除用户 FK CASCADE）。
- Windows 宿主机后端全量仍须预导入 pymupdf 并用 `backups-local/run_pytest_v240.py` 显式退出；本机原生退出问题，不改断言。
- 真实通道验证脚本与 15 例原始结果在 `backend/backups-local/`（gitignore，不入库）；验证通过现有 worker 容器的环境变量和实际应用库通道运行，未把密钥写入仓库或日志。

## 5. 下一阶段开工前必读

- 先读：`backend/app/services/project_workspace_service.py`、`backend/app/api/v1/projects.py`、`backend/app/services/project_coach_service.py`、`backend/app/services/ai_chart_service.py`、`backend/app/services/ai_gateway/stream.py`、`frontend/src/stores/project.ts`、`frontend/src/components/project/ProjectCoachPanel.vue`、`frontend/src/views/ProjectView.vue`。
- 真模型稳定性重点是几何复杂拼图、长回答截断与不同供应商的 thinking 参数；同步重点是更多设备冲突场景和离线重连；下一步可按反馈加入“卡点对话本地保存/跨设备”但需先评估隐私与快照体积。

## 6. 内存与磁盘影响

新增 1 张一人一行的小表；项目本按用户快照读写，不新增常驻进程/队列/依赖；AI 教练按用户提问触发一次流式调用，仍受既有试用额度/通道并发约束。导出在浏览器本地生成，不经过服务器。
