# HANDOFF — v4.0.0 机器人深化课与 AI 课程工作室
完成时间：2026-12-26

依据：`docs/en/robotics-interactive-deepening-plan-v2.md`（产品规划）与 `docs/en/robotics-deepening-implementation-plan.md`（实施计划，A/B/C/E）。

## 1. 本阶段做了什么
- **E 安全表达式语言与公式模型**：`backend/app/services/pbl/expr.py` / `frontend/src/sim/expr.ts`（手写分词 + 递归下降，编译成闭包求值，不用 eval / sympify；
  ≤300 字符、≤200 节点、嵌套 ≤30；除零等返回「算不出」）；`sim/formula.py` / `src/sim/formula.ts`（声明式公式模型，前向欧拉，≤20000 步）；
  4 个模型加公式钩子（gimbal / spin_top `control_law`、mecanum `wheel_speeds`、predict_shot `aim`，没写钩子时行为不变）。
- **A 教学引擎**：新题型 `explain / calc_verify / diagnose / predict / formula_sim / fit` 集中在 `services/pbl/kinds_v4.py`（校验、判题、投影、参考答案、教练事实），
  前端 `components/pbl/steps/*`；`sim` 加 `intent`（先想后调）与 `layers`；8 个场景共 16 个辅助层（`sim/layers.py` 与 `src/sim/layers.ts`，只改画面不改指标）；
  `optional` 挑战步（`POST /api/v1/pbl/sessions/{id}/steps/{step}/skip`，掌握度规则见 `sessions._grade`）、`clip` 动画提示、课内传值（`fixed: {"from"}`）、
  跨课传值（`carry_in`，存在 `steps_state["_carry"]`，不新增表）。
- **C 试点课**：`backend/app/content/pbl/authoring/robotics_v2.py` 生成 `robotics_v2_pack.json`：`robot-pid-1-see / -2-calc / -3-real`、`robot-ball-1-see / -2-calc / -3-real`
  + `path-robot-pid`、`path-robot-ball`，并把 `path-robot-aim / path-robot-chassis` 改为引用新课（老课留库不删）。后台「导入与导出」新增「装载机器人深化课」
  （`?pack=robotics_v2`，以覆盖方式装载，需先装载机器人互动课）。
- **B AI 课程工作室**：迁移 `0057_pbl_authoring`（`pbl_authoring_sessions / _revisions / _messages` + 审计动词 `pbl_studio`）；`services/pbl/studio.py`
  （大纲 → 全文 → 自检失败时自动修复 ≤2 轮 → 对话修改走手写 RFC 6902 JSON Patch，失败才整包 → 模拟学生只看学生端投影 → 回退 / 分支 / 逐块取回 / 保存为 pending 微项目）；
  Celery 任务 `app/tasks/pbl_studio_tasks.py`，路由到 `selfbuild` 队列（建库专职 worker 已在消费；历史测试锁定了 compose 队列清单，故不新增队列）；
  接口 `/api/v1/admin/pbl/studio/*`（15 个，均写审计）；前端后台新页签「AI 课程工作室」（`PblStudioPanel.vue`），浏览器每 2 秒轮询进度。
  提示词 4 条（`pbl_studio_outline/author/repair/student`）在「教练提示词」的新分组「工作室」（`domain=studio`）。
- **后台预览**：`POST /api/v1/admin/pbl/preview-steps` 用学生端同一套投影生成每一步题面 + 参考答案；编辑器底部「全部步骤预览」与工作室右栏共用 `PblStepPreview.vue`。
- **发布闸门**：内容里的公式模型须 `spec_reviewed: true` 才能发布（AI 自建模型须开发者复核）。
- 文档：`docs/数据接入说明.md`（新题型、辅助层、表达式语言、公式模型、工作室）、`项目概述.md`、`项目交接总纲.md`；版本 4.0.0。

## 2. 验收门禁结果
- 后端全量：2442 passed / 7 failed / 1 skipped（32 分钟）。7 条中 2 条为旧有 `enable_thinking`；3 条（昵称 ×2、试用注册）是本轮浏览器实走时
  example.com 的 MX 判定被写进测试共用 Redis（`kbsite:mxrep:example.com`），已删该键；1 条建库 worker 队列断言（改为复用 `selfbuild` 队列，
  compose 恢复原样）；1 条工作室测试缺内容源（测试补装）。修复后这 5 条所在的 7 个文件定向重跑 211 passed：PASS（除 2 条旧有失败）。
- 前端全量 1882 passed / 3 skipped（112 个 spec）；vue-tsc 零错误；`npm run build` 通过：PASS。
- 6 节新课：校验零错误零警告；规范化内容可往返（发布时重校验通过）；全部用作者答案端到端走到交付，评级 green；拟合值确实带入下一步；跨课传值生效：PASS。
- 共享向量：表达式 291 条、钩子 34 条、公式模型 18 条、新包实验 10 条、辅助层目录；v3.9.0 的 `sim_vectors.json` 口径保持不变：PASS。
- 老内容：21 节老课内容指纹与 v3.9.0 完全一致（新字段只在用到时才写入）：PASS。
- 历史断言：一条未改。为此把新课放进独立包、`formula` 画面不进 `SCENES`、工作室提示词另设分组。

## 3. 已知偏差与未完成
- **Ballistics ③ 拟合**用的是阻力下的闭式下坠公式（`d(x)=g/2·((e^{kx}−1)/(k·v0))²`），没有用公式模型做 target：fit 的 target 目前只支持表达式。
  公式模型已经可以在 `sim`、`explain`、`predict(curve)` 中使用。
- **predict 画曲线**只支持 `gimbal_pid` 与公式模型（其它模型的 Python 版不产出时间曲线）。
- **工作室 B3「逐块接受」**做成了「逐块取回上一版」（每次取回都生成一条人工修订）；修订对比是两版改动块的 JSON 并排，不是逐行 diff。
- **工作室的 Celery 任务没有在真实 worker 上跑过**：测试把入队换成就地执行、网关用脚本。上线后先在后台建一节课看进度轮询是否正常。
- **浏览器实走（已做，部分）**：临时迁移库 `kb_v400_scratch`（0057 降级 → 再升级通过）+ 本机 uvicorn/vite，学员用开发验证码登录：
  云台①分镜 5 帧 + 小问题、画曲线预测与揭晓、先想后调；云台③拟合（RMSE 实时下降）、用自己拟合的 τ=0.118 手算 Kp/Kd 一次通过、
  故障诊断选错修法拿到复算数字；手机宽度 375 排版正常。实走中修了 5 处：P/I/D 图在分栏场景里被挤窄、先想后调题干的 Markdown 未渲染、
  曲线图例写死颜色、拟合数据点太淡且显示英文键名、带入值看不到（新增「用到你前面得出的」提示，后端投影加 `carried`）。
  **没走的**：后台管理端（管理员登录要 TOTP，一次性账号无法在浏览器里完成第二因子），工作室三栏界面只由组件测试与接口测试覆盖；
  弹道三节只用接口端到端走过。临时库、一次性管理员与学员已删除。
- 仍需人做：竞赛队员审核 6 节新课的物理与表述；小规模学生试用（首次通过率、完成率等指标要靠试用数据）。
- 需要站主拍板（未擅自决定）：新课发布后是否归档老 `robot-gimbal-pid / robot-ballistics`；工作室默认 AI 通道与每次会话预算；AI 自建公式模型是否永远需要开发者复核（当前实现：是）。

## 4. 环境事实
- 迁移 head：`0057_pbl_authoring`（新 3 表 + 审计 CHECK 加 `pbl_studio`）；ORM 64 张表；API 331 个方法路由。
- 无新队列：工作室任务走 `selfbuild`，与建库共用专职 worker（一次建库较长时，工作室任务会排在其后）。
- 无新环境变量。

## 5. 下一阶段开工前必读
- `backend/app/services/pbl/kinds_v4.py`、`studio.py`、`expr.py`、`sim/formula.py`；`frontend/src/components/pbl/steps/`、`admin/pbl/PblStudioPanel.vue`。
- 待办：① 临时迁移库上的浏览器实走（6 节课 + 工作室一轮 + 手机宽度）；② 上线后在真实 worker 上跑一次工作室；③ 竞赛队员审课；
  ④ D 阶段：其余 6 个主题按同一模板深化（可用工作室导入 / 生成）；⑤ 学生试用并按规划 §6 收指标。

## 6. 内存与磁盘影响
新增 3 表（工作室内容包修订为 JSONB，每版约 20–40 KB）；无常驻内存增量；工作室任务由建库专职 worker 消费，不占主 worker。
