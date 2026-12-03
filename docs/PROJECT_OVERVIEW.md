# PROJECT_OVERVIEW — 项目现状说明（投喂给 AI 的背景资料）

> 用法：存成项目的 docs/PROJECT_OVERVIEW.md，与 docs/MASTER_PROMPT.md 同级。
> 文中所有 **[待填]** 需要你亲自填一次，填完就别再改；架构有实质变化时才更新，并在阶段短提示词里提一句「OVERVIEW 已更新」。

> **2026-11-24 更新（v1.5）**：可实测项已填好；仅服务器实际发行版/clone 路径等只有站主知道的项保留说明。现状以本文与 docs/HANDOFF_v1.5.md 为准。

> **2026-12-02 更新**：① 首页白屏（Cannot read properties of undefined (reading 'length')）已修：接口信封 data:null 会绕过类型检查流入 store，现在所有列表赋值处 Array.isArray 兜底、组件读长度用可选链，新增 16 条回归测试（frontend/src/__tests__/home-defensive.spec.ts）。② 线上 HTTPS 运维配置已代码化：80 端口 301 跳 HTTPS、deploy/nginx/servers/tls.conf（flutekb.cn 证书）随仓库生效、SPA 回源代理头补齐、低内存 compose 档补齐 /etc/letsencrypt:ro 挂载。**本地无证书跑完整栈会被 301 到未监听端口**，本地开发用 core 栈 + npm run dev。详见 docs/HANDOFF_2026-12-02_首页防御与HTTPS固化.md。

## 1. 一句话定位

一个「Obsidian 风格知识库 + AI 助学（普通问答 / 命题测验 / 费曼讲解）」的单机学习网站。用户凭激活码兑换账号读书，AI 只读不改书，所有学习痕迹（画线、批注、错题、薄弱概念）按用户隔离记账。

## 2. 技术栈与部署环境

| 项 | 值 |
|---|---|
| 后端 | Python + FastAPI + SQLAlchemy + Alembic |
| 前端 | Vue 3 + Vite（构建产物 dist 由外部构建后上传） |
| 数据库 | PostgreSQL（含 tsvector 全文检索） |
| 缓存与队列 | Redis + Celery |
| Web 服务 | nginx + uvicorn **单 worker** |
| 服务器 | 2GB 内存 / 40GB 磁盘 / Linux（推荐 Ubuntu 22.04 或 Debian 12，见《上线与运维手册》§1.1；实际发行版以所购阿里云镜像为准） |
| 项目根路径 | 开发机（Windows）：`C:\kb-site`；服务器：`git clone` 落地目录（默认 `~/flute`，以实际 clone 位置为准） |
| Python 版本 | 3.12（后端运行与测试均用 3.12） |

**这三项是硬约束，不能违反**：内存只有 2GB（必须配 swap）；磁盘只有 40GB（必须限日志与备份）；uvicorn 只有 1 个 worker（禁止任何依赖多进程共享状态的做法，跨进程状态一律走 Redis）。

## 3. 已有能力（不要重复造轮子）

| 模块 | 现状 |
|---|---|
| space 知识库 | 已有，全应用约 **150** 个端点、**37** 张表（含 alembic_version；2026-11-24 实测） |
| import_service | 已有：zip 解压防护 + sha256 增量对比 |
| parse_pipeline | 已有：井号标签与双链 wikilink 解析 |
| search_vector | 已有：PostgreSQL 全文检索 |
| links 图谱 | 已有：wikilink 聚合出图谱 |
| version_service | 已有：节点版本历史（本次要求降到留 3 版） |
| Redis ratelimit | 已有 |
| 审计流式导出 | 已有 |
| 测试门禁 | 已有，**pytest**（后端）+ **vitest**（前端）。后端 `cd backend && ./.venv/Scripts/python.exe -m pytest -q`（或容器内 `docker exec -w /app kbsite-app python -m pytest -q`）；前端 `cd frontend && npx vitest run`。2026-11-24 实测后端 1332 通过、前端 450 通过/3 跳过 |

## 4. 尚不存在、需要新建的东西

> **历史清单（开工前）**：下列各项在 v1.0–v1.5 已**全部建成**，保留仅作沿革；当前真正未做的见 docs/HANDOFF_v1.5.md §4。

- users 账号表（含 role）、activation_codes、user_activations：全部从零建。**目前没有任何账号，也没有激活码。**
- model_channels 与 channel_usage：AI 通道注册与用量。
- learning_entries 与 highlights：学习记录与画线批注。
- AI 网关：SSE 透传、熔断、双层舱壁、本地预判、队列、埋点。
- 普通对话、命题模式、费曼模式三种前端交互。
- 管理员后台 6 个页面。
- prompt_templates：压缩版 system 提示与版本号。

## 5. 仓库里两个关键目录

**vaultexample/（项目根，两册测试书）**
- 内容：两册 Obsidian 风格 Markdown 知识库，作为开发期测试数据，各导入为一个独立 space。
- 正文语法：frontmatter（source_pdf / part / keywords / **tags**；解析器无固定 schema，任意键进属性索引，tags 键额外生成标签）、井号标签、双链 wikilink、LaTeX 公式（单美元、双美元、cases 环境）、**callout 折叠框**（形如 大于号 [!hint]- 、[!answer]- 、[!summary]-；结尾减号表示默认折叠，点箭头展开，不同类型不同底色，框内可嵌表格与公式）。
- 几乎没有图片。**是否真的完全没有需要点选项、能判对错的选择型或填空型标记，由 P0-3 的《语法探测报告》确认后决定。**
- 生产镜像不得自动导入这两册书（上线后书籍一律由管理员后台上传）。

**skills/（项目根，两份原始 skill 文件）**
- 内容：费曼讲解 skill、tutor 命题测验 skill 的原始说明文件。
- 性质：**给人看的设计说明书。不是插件、不需要安装、不被 import、不参与运行。**
- 用法：程序运行时注入模型的是从原文提炼的**压缩版 system 提示**（存 prompt_templates，带版本号与内容哈希）。转写前必须先输出《skill 转写对照表》交我确认（总纲 D2）。
- 文件名：`skills/feynman-skill.zip`、`skills/tutor-universal-skills.zip`（v1.3 另含自建库搭建 skill，见 docs/转写对照表_自建库搭建.md）

## 6. AI 通道现状（重要，别写错）

| 通道 | 用途 | 上游真实并发 | 说明 |
|---|---|---|---|
| GLM-4.7-Flash | 费曼、命题（吃长上下文与出题质量） | **1 并发** | 免费；同一账号第 2 条在途请求会直接 429 |
| GLM-4-Flash-250414 | 普通问答 | 30 并发 / 30 QPS | 免费，128K 上下文 |

- 免费模型的并发与频次**按账号（实名认证主体）计算，不按 API Key 计算**。同一账号建 10 个 Key 不会涨并发。
- 全局并发阀不是固定 5，而是「各 enabled 通道槽位之和」动态算出来的（总纲 A5）。
- 当前通道：2 个智谱免费通道（enabled）+ 1 个 deepseek 付费通道 + 1 个百炼自建库通道（qwen3.8-flash）；MinerU 令牌 3 把属同一账号（每日 2000 页优先池共享）。Key 只加密入库，永不进前端、不进 Git

## 7. 规模预期（用于判断配置是否够用）

注册用户预期**几十至 200 人**，零散使用；常态同时问 AI 的人不超过 5 个。集中并发（几十人同时提问）不在当前设计目标内，需要排队而不是扩容。

## 8. 我做不到的事（请不要假设我会做）

我不懂前端调试，看不到浏览器控制台以外的东西，也不会读 SQL。因此：
- 任何校验、压测、隔离测试都请写成**我能一行命令跑起来的脚本**，并只让我看 PASS / FAIL 行。
- 需要我提供信息时，把问题集中放在回复末尾的「假设清单」里，不要中途反复问我。
- 不要让我贴整份日志；我只会贴 traceback 尾部 30 行。
