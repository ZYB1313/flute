# HANDOFF — v2.2.0 文档整理与中英双轨

完成时间：2026-12-18

## 1. 本轮做了什么（文档轮，无代码变更）

- 重写 `docs/项目概述.md` —— v2.2.0 交接主文档，13 节（演进脉络含工科/双语未来方向、实测规模表、目录、架构原理、数据模型、前端、部署、测试、工程红线十条、已知问题、PBL 速览、阅读路径、数字复现命令）。
- 重写 `docs/项目交接总纲.md` —— v2.2.0 现行版，9 节 + §5A 早期 HANDOFF 抢救档案 + §5B 不可丢失环境事实 + §8 交接如何达成（clone 通道 / 投喂通道 / 验收口径 / 红线重申）。
- 重写 `docs/PROJECT_OVERVIEW.md` —— 改为精简投喂卡 v2，全貌指向《项目概述.md》。
- 修订 `docs/MASTER_PROMPT.md` —— 头部注入校准注记（工程纪律仍有效；建设时口描述已是历史；固化四件套与 PBL 定位红线），修 3 处过时表述（端点引用指向、图片口径注外链 177 处、账号"尚不存在"改"已建成"）。
- 修订 `docs/HANDOFF模板.md` —— 补"每轮结束四件套"纪律（测试全绿→当场 commit+push→写 HANDOFF→同步文档数字）。
- 修断链：`数学建模PBL试点规划_v1.md`（部署手册_v5 引用→总纲 §5B/§6+清理指南）、`Flute项目服务器清理指南_v1.md` 两处、`语法探测报告.md` 一处、`项目交接说明_数学建模PBL试点_v1.md` 两处（含变现规划_v1 已删说明）、`费曼对话树方案_v1.md` 实施提示词已删注记。
- 注入新口径（站主 2026-12-18 决策）：素材源三层（数模 L1 / 大厂开源工程卡点 L2 / 工科竞赛库 L3）、`kind` 预留 engineering_issue/engineering_comp、项目包 `lang` 维度中英双轨、zh 轨教材反查 / en 轨对接 OpenStax 与 MIT OCW、主线体验不变——落在《数学建模PBL试点规划_v1.md》新增 §一·五 与《项目交接说明》。
- 参考类加沿革注记：真机测试清单、三份转写对照表、HANDOFF_v2.1.2（沿革文档，禁改正文数字）。
- 新建英文组 `docs/en/` 4 篇：PROJECT_OVERVIEW / HANDOFF_MASTER / PBL_PILOT_PLAN / PROJECT_HANDOFF（与中文组同口径，多文档形式，不揉一篇）。
- `.gitignore` 追加 `/backend/backups-local/` 与 `/frontend/.tmp-formula/`。
- **同日追加清理（站主指令）**：删除 docs 内 6 份纯沿革存档——三份转写对照表（tutor测验/费曼讲解/自建库搭建）、语法探测报告、费曼对话树方案_v1、HANDOFF_v2.1.2。其结论均已冻结在代码 prompt 模块（quiz_prompt_v*、feynman_prompt_v1_*、自建库模块）与概述/总纲正文，原件 git 历史可找回；HANDOFF模板、概述 §12、总纲 §3、en/PROJECT_HANDOFF 的残留引用已同步改写。

## 2. 验收结果

- 断链扫描：docs/ 内对已删文档的引用全部改写或加注（残留命中均为"历史注记中提及已删文件名"，属合法保留）。
- 补丁脚本预检唯一命中后才落盘，全部 [wrote]。
- 本轮无代码/迁移/端点变更，测试基线不变：后端 ~1940 用例、前端 1115 用例（worktree 基线 8 项既有失败照旧，见总纲 §2）。

## 3. 已知偏差与未完成

- `frontend/package.json` version 停在 2.1.3，未 bump 到 2.2.0 —— 文档轮不动代码，留给下轮代码轮顺手改（已记入总纲 §5 未完成项）。
- 变现规划文档（PBL教育模式落地与变现规划_v1.md）已被站主删除，其结论沉淀在本 HANDOFF 引用链与两册 PBL 文档中；若日后要恢复商业细则，以记忆文件 pbl_business_plan.md 记载的口径为线索重写，**不要**试图从仓库找回原文件。
- 三处"待站主拍板"事项未决（见总纲 §5）：外链图片展示策略、双语内容生产流程（先中后英 vs 并行）、L2 工程卡点素材的首批来源清单。

## 4. 环境事实

- 仓库 head：main，本轮提交前最新为 6a1f2ae（v2.2.0 代码轮）；迁移 head 0049_nickname_ai_owner_v220。
- 测试容器 kbsite-v17-pg@55432 / kbsite-v17-rd@56379 当前 Exited，用时 `docker start` 恢复。
- 本机工作脚本与笔记在 `backend/backups-local/`（已 gitignore）：docs_refresh_notes.md（实测数字底稿）、patch_docs.py / patch_docs2.py（本轮定点替换脚本，留档可审计）。

## 5. 下轮开工前必读

- `docs/项目概述.md` §9 工程红线十条 + `docs/项目交接总纲.md` §8 交接达成路径。
- PBL S0 第一步：backend 建 pbl_projects / pbl_blockers / pbl_progress / pbl_blocker_refs 四表（迁移 0050 起），口径见《数学建模PBL试点规划_v1.md》§一·五（三层素材源 + lang 字段）与 §四（管理后台同步）。
- 英文读者向的接手材料在 `docs/en/`，与中文组冲突时以中文组为准（zh 是主轨）。

## 6. 资源影响一行结论

纯文档轮：docs/ 净增约 9 个文件（en/ 4 篇 + 本文件），仓库体积增量 < 200KB，无数据库与运行时影响。
