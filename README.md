# Flute

托管式 Markdown 知识库 + AI 助学网站（产品名 **Flute**，仓库目录名 `kb-site`）：管理员上传资料，用户凭**激活码**注册、用**邮箱验证码**登录，然后浏览、检索、多维筛选，并使用 **AI 问答 / 费曼讲解 / 命题测验**。

只读内容分发型产品。没有用户自建库、没有评论、没有多人协作编辑。激活码可线下发放，也可经**虎皮椒**支付自动售卖（爱发电渠道保留但默认隐藏）。

**当前状态**：P0–P4 全部阶段已交付。后端 **1078 项测试通过**，前端 **356 项通过**（31 个测试文件），`vue-tsc` 与 `npm run build` 均 exit 0，`ruff` 全绿。数据库迁移 head = `0015_search_path_restore`，**31 张表**。

---

## 目录

- [交付进度](#交付进度)
- [环境要求](#环境要求)
- [5 分钟跑起来](#5-分钟跑起来)
- [项目结构](#项目结构)
- [环境变量](#环境变量)
- [默认账号](#默认账号)
- [虎皮椒售卖激活码](#虎皮椒售卖激活码)
- [爱发电售卖激活码（暂不启用）](#爱发电售卖激活码暂不启用)
- [API 简要说明](#api-简要说明)
- [常用命令](#常用命令)
- [备份与恢复](#备份与恢复)
- [常见报错](#常见报错)
- [安全说明与能力边界](#安全说明与能力边界)
- [升级步骤](#升级步骤)
- [从本地 Docker 到服务器上线](#从本地-docker-到服务器上线)
- [文档索引](#文档索引)

---

## 交付进度

早期按 17 批交付基础平台，其后按阶段（P0–P4）增量开发，**全部已交付**：

| 阶段 | 内容 | 状态 |
|---|---|---|
| 批次 1–17 | 骨架/编排/核心层/模型/迁移/认证/行级权限/解析/存储/搜索/图谱/Celery/前端/防盗 | ✅ |
| P0-3 | 两册测试知识库内置导入（G 组）+ 语法探测报告 | ✅ |
| P1-1/1-2 | 数据层与激活码（B/C 组）、空间隔离、AI 网关基础 | ✅ |
| P1-3/1-4 | AI 网关七条破坏性门禁；RAG 上下文预算/检索过滤/拒答模板（C4/C5） | ✅ |
| P2-1/2-2 | 命题测验（E 组）、费曼讲解（D 组，含 skill 转写对照表） | ✅ |
| P3-1 | 渲染（F 组）：callout 折叠、KaTeX 本地化、固定渲染顺序、frontmatter 剥离 | ✅ |
| P3-2 | 画线与锚点（I1–I6）：乐观更新、红点预览、回找三段式、批量导出 | ✅ |
| P3-3 | 管理后台（I7–I19）：书籍/标签/模型通道/激活码/系统状态/审计/用户管理 | ✅ |
| P3-4 | 响应式与触屏（K 组）：底部抽屉、安全区、弱网降级、虚拟滚动、长按收藏 | ✅ |
| P4 | 低内存与磁盘治理（J 组）：水位处置、日志/备份裁剪、恢复演练、内存降级 | ✅ |

**验证基线**（实测，复现命令见[常用命令](#常用命令)）：

- 后端 `pytest` **1078 passed**；前端 `vitest` **356 passed / 3 skipped**（31 文件）；`vue-tsc`、`npm run build` exit 0。
- `scripts/_validate_p1_4.py` **29 checks / 0 failures**；`scripts/verify_j_gates.py` **四条门禁全 PASS**。
- 虎皮椒回调端到端 `tests/test_hupijiao_notify_e2e.py` **6 项通过**（正常到账/伪造签名/改金额/重复通知/未知订单/未支付状态）。
- 迁移 head `0015_search_path_restore`，31 张表；`test_migration_model_parity.py` 保证迁移与模型一致。

**已知遗留**（不阻塞使用，详见 [docs/项目交接总纲.md](docs/项目交接总纲.md)）：tpm 维度统计恒空（其余三道限速闸正常）、告警只判定不通知、P99 未落库、备份仅本地、导入仍同步执行。

完整文件清单见 [docs/00-文件清单与交付计划.md](docs/00-文件清单与交付计划.md)。各阶段过程记录见 `docs/HANDOFF_*.md`，当前状态汇总见 [docs/项目交接总纲.md](docs/项目交接总纲.md)。

---

## 环境要求

| 依赖 | 版本 | 说明 |
|---|---|---|
| Docker Desktop | 24+ | Windows/macOS 必装。含 Docker Engine 与 Compose V2 |
| 磁盘 | ≥ 5 GB | 镜像 + 数据库卷 |
| 内存 | ≥ 4 GB 可用 | postgres + redis + api 三个容器 |
| 端口 | 5432、6379、8000 空闲 | 被占用见[常见报错](#常见报错) |

**只有 Docker 是必须的。** Python、Node.js 都不需要装在你机器上——它们跑在容器里。

Windows 用户注意：
- 需要开启 WSL2 后端（Docker Desktop 安装时会引导）。
- 本项目提供 `scripts/dev.ps1`（PowerShell 版任务入口）和 `Makefile`（Linux/macOS/WSL/Git Bash 版）两套，功能等价，任选其一。

验证 Docker 可用：

```powershell
docker --version
docker compose version
docker info
```

三条都不报错才算就绪。`docker info` 报错通常意味着 Docker Desktop 没启动，等托盘图标停止动画再试。

---

## 5 分钟跑起来

以下命令都在项目根目录（`kb-site/`）执行。

> **最短路径**（首次已建好 `.env` 后，日常启动只需三步）：
>
> ```powershell
> .\scripts\dev.ps1 full      # 1. 启动全栈（首次会构建镜像，等几分钟）
> .\scripts\dev.ps1 health    # 2. 看到 status:ok 即就绪
> .\scripts\dev.ps1 seed      # 3. 首次写入演示数据（已存在则自动跳过）
> ```
>
> 然后浏览器打开 <http://localhost>。下面各步骤是首次配置的完整说明。

### 步骤 1：创建配置文件

**Windows（PowerShell）**

```powershell
cd "C:\kb-site"
.\scripts\dev.ps1 env
```

**Linux / macOS / WSL / Git Bash**

```bash
cd kb-site
make env
```

这会从 `.env.example` 复制出 `.env`。

### 步骤 2：改两个值

用记事本或 VS Code 打开 `.env`，改这两行（**上生产前必须改，本地体验可以先跳过**）：

```ini
SECRET_KEY=这里粘贴一串随机字符
SEED_ADMIN_PASSWORD=这里换成你自己的密码
```

生成随机密钥：

```powershell
python -c "import secrets;print(secrets.token_urlsafe(48))"
```

没装 Python 就在任意在线密码生成器要 48 位随机串，或者手敲一长串乱字符——本地开发够用。

### 步骤 3：启动

**Windows**

```powershell
.\scripts\dev.ps1 full     # 全栈：nginx + 前端 + 后端 + worker + beat + 数据库 + 缓存
```

**Linux / macOS / WSL**

```bash
make up-full
```

首次运行会拉取 postgres/redis 镜像并构建后端镜像，需要几分钟。看到 `Container kbsite-app Started` 就成功了。启动后直接打开 <http://localhost>（前台）或 <http://localhost/admin/login>（后台）。

> **资源档位：`full` 默认就是低内存档**（目标机 2 核 2G）。脚本会自动叠加
> `deploy/docker-compose.low-memory.yml`，把 uvicorn 压到 1 个 worker、celery 并发 1、
> redis 上限 96MB、postgres 连接 30，并给每个容器加内存上限。启动时会打印
> `profile: low-memory` 一行，可据此确认。
>
> 想在大机器上跑**不限额**的默认档（例如做压测对比）：
> ```powershell
> $env:KBSTACK_PROFILE = "default"; .\scripts\dev.ps1 full
> Remove-Item Env:\KBSTACK_PROFILE   # 用完清掉，避免下次误用
> ```
> 后端栈 `up` **不叠加**此档：低内存档还定义了 worker/beat/nginx/frontend，
> 套到后端栈会凭空多出这些服务。

> ⚠️ **用 `full`，不要用 `up`。** `up` 走的是另一套 core 编排（项目名 `kb-site-core`），与全栈（`kb-site`）**容器同名但项目不同**。如果全栈已在运行，再跑 `up` 会报 `container name "/kbsite-xxx" is already in use`。这不是故障，是两套编排撞名——统一用 `full` 即可。详见[常见报错](#常见报错)。
>
> 只想跑后端做接口调试时才用 `up`，且先 `full-down` 停掉全栈。

### 步骤 4：验证

```powershell
.\scripts\dev.ps1 health
```

这个命令会先试 `http://localhost:8000/health`，不通再自动改试全栈经 nginx 的 `http://localhost/health`——两套栈都能用。**跑全栈时请直接用浏览器打开 <http://localhost/health>**（全栈出于安全不把 8000 映射到本机，只有 nginx 的 80/443 对外开放），应该看到：

```json
{
  "status": "ok",
  "service": "kb-site",
  "version": "1.0.0",
  "environment": "development",
  "dev_mode": true,
  "uptime_seconds": 12.34,
  "checks": { "database": "ok", "redis": "ok" },
  "access_queue": { "queued": 0, "enqueued": 3, "dropped": 0, "consumers": 0 },
  "startup_error": null
}
```

> `checks` 里两项会**真正探测数据库和 Redis**：依赖正常时是 `ok`；连不上时显示 `fail:<原因>`，同时顶层 `status` 变为 `degraded`。`/health` 永远返回 200（表示进程活着），给编排器做「就绪门禁」的是 `/ready`——依赖不可用时它返回 503。
> `access_queue.consumers` 为 0 是正常的。

另外可以用 <http://localhost/>（全栈经 nginx）看服务横幅，用 <http://localhost/robots.txt> 看 robots 规则（`ROBOTS_NOINDEX=true` 时返回 `Disallow: /`）。只跑后端栈（`up`）时才用 `http://localhost:8000/`。

### 步骤 5：确认扩展与数据表都就位

```powershell
.\scripts\dev.ps1 dbshell
```

进入 psql 后执行：

```sql
SELECT extname, extversion FROM pg_extension;
```

应该看到 `pg_trgm` 和 `unaccent` 两行。

```sql
SELECT count(*) AS tables FROM pg_tables WHERE schemaname='public';
```

应该是 **31**（30 张业务表 + `alembic_version`）。

```sql
SELECT version_num FROM alembic_version;
```

应该是 `0015_search_path_restore`。输入 `\q` 退出。

> **容器启动会自动迁移**：`entrypoint.sh` 在 uvicorn 之前执行 `alembic upgrade head`，所以 `full` 起来后 31 张表就自动建好了，不用手动建库。
>
> 想手动重跑或回滚：
> ```powershell
> .\scripts\dev.ps1 migrate        # 等价于容器内 alembic upgrade head
> ```

### 看日志 / 停止

```powershell
.\scripts\dev.ps1 ps          # 查看容器状态（两套栈通用）
.\scripts\dev.ps1 logs        # 实时后端日志，Ctrl+C 退出（不会停容器）
.\scripts\dev.ps1 health      # 健康检查
.\scripts\dev.ps1 full-down   # 停止全栈（数据保留）
.\scripts\dev.ps1 down        # 停止后端栈（仅当你用 up 起的）
.\scripts\dev.ps1 clean       # 停止并删除全部数据（会二次确认，不可恢复）
```

> `ps`/`logs`/`health`/`dbshell`/`shell`/`seed`/`admin`/`migrate` 现在**按容器名直连**，无论你起的是全栈还是后端栈都能用，不必再关心用了哪套编排。`down` 与 `full-down` 分别对应两套栈，停哪个看你起的是哪个。

### 步骤 6：写入演示数据并打开网页界面

`full` 已自带前端（nginx 托管构建产物），**不需要**再跑 `npm run dev`。库里还是空的，先写入演示数据：

```powershell
.\scripts\dev.ps1 seed            # 写入演示知识库（已存在则跳过）
```

> 用 `dev.ps1 seed`，**不要**在宿主机直接跑 `python scripts\seed_demo.py`——依赖（sqlalchemy 等）装在容器里，宿主机没有。该命令会把脚本拷进正在运行的后端容器执行，并自动连容器内的数据库，两套栈都适用。

然后打开 <http://localhost>。登录用**邮箱验证码、无密码**（A4）：输入 `demo@example.com`，点「获取验证码」。开发环境 `MAIL_BACKEND=dev`，验证码直接返回并自动填入，点「登录」即可。`seed_demo.py` 结束时还会打印一个未使用的激活码，可用于注册新账号。

> **前端开发调试**（改 Vue 代码要热更新）才需要 `cd frontend && npm install && npm run dev`，打开 `http://127.0.0.1:5173`。注意：Vite 把 `/api` 代理到 `127.0.0.1:8000`，而**全栈不映射 8000**，所以热更新调试要配**后端栈**用——先 `.\scripts\dev.ps1 full-down` 停掉全栈，再 `.\scripts\dev.ps1 up`（它会映射 `8000`），然后再 `npm run dev`。只跑全栈看界面则不需要这套，直接开 <http://localhost> 即可。
> 想跳过登录页（本地开发/自动化用）：`http://127.0.0.1:5173/?autologin=demo@example.com`，
> 该入口由 `import.meta.env.DEV` 门控，生产构建里整个分支被折叠掉，不存在登录捷径。

界面已验证可用的能力：文档树浏览、Markdown 正文渲染（callout 折叠 / KaTeX 公式）、`Ctrl+K` 全文搜索、反链面板、标签云、知识图谱、收藏、画线批注、深色/浅色与字号切换、防盗水印与禁复制、**AI 问答 / 费曼讲解 / 命题测验**（右侧面板，小屏为底部抽屉）、响应式触屏布局。

---

## 项目结构

```
kb-site/
├── backend/                      # FastAPI 后端
│   ├── app/
│   │   ├── main.py               # 应用入口
│   │   ├── core/                 # 配置/安全/异常/缓存/限流
│   │   ├── db/                   # 会话与 SQL 检索函数
│   │   ├── models/               # ORM 模型（31 张表）
│   │   ├── schemas/              # Pydantic 校验
│   │   ├── services/             # 业务逻辑
│   │   │   ├── ai_gateway/       # AI 网关：准入/熔断/容量/路由/流式/埋点
│   │   │   ├── rag_context.py    # 上下文预算（400 token）与拒答模板
│   │   │   ├── rag_retrieval.py  # 强制 space_id 检索
│   │   │   ├── scope.py          # 行级权限（含 private 库排除）
│   │   │   ├── payment_service.py# 虎皮椒下单/回调/幂等结算
│   │   │   └── ...               # 认证/导入/画线/掌握度/资源治理等
│   │   ├── api/v1/               # 读者路由 + admin/ 管理路由
│   │   ├── middleware/           # trace/安全头/请求体限制/访问日志/角色守卫
│   │   └── tasks/                # Celery：导入/索引/维护/资源治理
│   ├── alembic/                  # 迁移（head=0015）
│   ├── tests/                    # 1078 项测试
│   ├── requirements.txt / pyproject.toml / Dockerfile / entrypoint.sh
├── frontend/                     # Vue 3 + Vite + TS + Pinia + Naive UI
│   ├── src/
│   │   ├── api/                  # 接口封装 + 令牌 + axios（401 自动刷新）
│   │   ├── stores/               # auth / reader / ui / ai / feynman / quiz / highlight
│   │   ├── router/               # 路由 + 守卫（读者/管理员双分支）
│   │   ├── composables/          # useMarkdown / useViewport / useVirtualWindow / useNetworkQuality / useAnchor
│   │   ├── components/           # ai/（AiDock/AiPanel/FeynmanPanel/QuizModal）/ doc / layout / common
│   │   ├── views/                # 读者页 + admin/ 13 个管理页
│   │   └── styles/               # tokens.css + base.css
│   ├── e2e/                      # Playwright 端到端（含移动端）
│   └── vite.config.ts / package.json
├── deploy/
│   ├── docker-compose.core.yml   # 后端栈（项目名 kb-site-core，仅调试用）
│   ├── docker-compose.yml        # 全栈（项目名 kb-site，日常用这个）
│   ├── docker-compose.low-memory.yml  # 2GB 内存档
│   ├── nginx/ · postgres/ · certbot/ · logrotate/
├── scripts/
│   ├── dev.ps1 / Makefile        # 双平台任务入口
│   ├── backup.sh / restore.sh / restore_drill.sh / restore_database.sh
│   ├── prune_logs.py / prune_backups.py   # 总量裁剪
│   ├── seed_demo.py / seed_demo_vault.py / seed_test_users.py / create_admin.py
│   ├── _validate_p1_4.py         # RAG 门禁（29 项）
│   ├── verify_j_gates.py         # 资源四门禁
│   └── _validate_batch*.py / _probe_live.py  # 早期自检
├── docs/
│   ├── MASTER_PROMPT.md          # 唯一权威约束
│   ├── 项目交接总纲.md            # 当前状态汇总（接手先读）
│   ├── 管理员使用指南.md          # 后台日常操作
│   ├── 上线与运维手册.md          # 非技术站长上线手册
│   ├── 项目概述.md / HANDOFF_*.md
│   └── 00-文件清单与交付计划.md
├── vaultexample/                 # 两册测试知识库（内置语料）
├── .env.example / .gitattributes / .gitignore
└── README.md
```

---

## 环境变量

完整清单见 [.env.example](.env.example)，每一项都有注释。关键项：

| 变量 | 默认 | 说明 |
|---|---|---|
| `APP_ENV` | `development` | `production` 时自动关闭 API 文档、收紧安全策略 |
| `DEV_MODE` | `true` | **本地调试开关**：为 `true` 时验证码不发邮件，直接打印到容器日志（`dev.ps1 logs` 就能看到）。`APP_ENV=production` 且 `DEV_MODE=true` 会**启动失败**，防止误上线 |
| `SECRET_KEY` | 占位符 | JWT 签名密钥，必须 ≥32 字符，泄露等于全部会话可伪造 |
| `MAIL_BACKEND` | `dev` | `dev`（打日志）/ `smtp` / `resend`。上线改成 `smtp` 并填 `SMTP_*` |
| `SEARCH_BACKEND` | `pg` | `pg`（内置，开箱可用）/ `meilisearch`（存根，需自行实现） |
| `STORAGE_BACKEND` | `local` | `local` / `minio`（存根） |
| `MAX_ACTIVE_SESSIONS` | `3` | 同一账号最多几台设备在线，超出踢掉最老的 |
| `VERIFY_CODE_TTL_SECONDS` | `300` | 验证码有效期 5 分钟 |
| `VERIFY_CODE_MAX_ATTEMPTS` | `3` | 验证码最多试 3 次 |
| `VERIFY_CODE_RESEND_INTERVAL_SECONDS` | `60` | 同邮箱 60 秒只能发一次 |
| `SIGNED_URL_TTL_SECONDS` | `300` | 附件签名链接有效期 5 分钟 |
| `WATERMARK_ENABLED` | `true` | 正文水印总开关 |
| `ROBOTS_NOINDEX` | `true` | 未完成备案前保持 `true`，告诉搜索引擎不要收录 |
| `ICP_NUMBER` | 空 | 备案号，填了会在页脚显示 |
| `RATE_LIMIT_PAYMENT_CREATE` | `5/minute` | 下单频率。每笔订单会从码池锁走一个码，因此比轮询更严 |
| `RATE_LIMIT_PAYMENT_QUERY` | `20/minute` | 支付结果轮询频率。购买页每几秒查一次 |
| `ACTIVATION_MAX_FAILURES` | `5` | 激活码/注册连续失败多少次后临时封禁 |
| `ACTIVATION_BLOCK_MINUTES` | `30` | 触发封禁后的封禁时长（分钟），存 Redis，到期自动解封 |
| `HUPIJIAO_APPID` / `HUPIJIAO_APPSECRET` | 空 | **仅作兜底**。正式值在后台「虎皮椒支付」里配置（数据库优先），`appsecret` 掩码存储、不下发前端、不进日志 |
| `HUPIJIAO_NOTIFY_URL` | 空 | 必须公网可达，且与虎皮椒商户后台登记的域名一致 |
| `HUPIJIAO_PRICE` | 空 | 元为单位的十进制字符串。**留空则拒绝下单**，避免误按 0 元收款 |
| `HUPIJIAO_ORDER_TTL_MINUTES` | `30` | 订单有效期。超时未付款由每日任务取消并释放锁定的激活码 |

---

## 默认账号

管理员账号由 `scripts/create_admin.py` 创建（**已交付**）。凭 `.env` 里的：

```ini
SEED_ADMIN_EMAIL=admin@example.com
SEED_ADMIN_PASSWORD=Replace-Me-Before-Launch
```

> ⚠️ 上面是**占位值**，公开在本仓库中，上线前必须替换。`APP_ENV=production` 会拒绝以该占位值启动。

**密码强度要求**：人工提供的密码须满足——长度 12~64 位、至少 6 种不同字符，且不含易猜内容（`password`、`admin`、`flute`、`123456` 等）。不满足时脚本会拒绝执行并说明原因，且不会写入任何数据。按 NIST SP 800-63B，策略只强制长度与熵，不强制大小写数字符号组合——那样只会催生 `Password1!`。

嫌麻烦就用 `--generate`，它会生成一个强随机密码并只打印一次（生成密码不受上述策略校验，其熵值远高于策略要求）：

创建方式：

```powershell
# Windows
.\scripts\dev.ps1 admin
```
```bash
# Linux / macOS / WSL
make admin
```

两者都等价于进容器执行 `python -m scripts.create_admin`。脚本是幂等的：账号已存在且已是管理员时不做任何改动。忘记管理员密码、或要为线下收款单独建账号时，可用这些选项：

```bash
python -m scripts.create_admin --email me@example.com --password '...'   # 指定邮箱与密码
python -m scripts.create_admin --reset-password                          # 重置既有管理员的密码
python -m scripts.create_admin --generate                                # 生成强密码并打印一次
python -m scripts.create_admin --promote                                 # 把既有普通账号提升为管理员
```

> ⚠️ **上线前务必修改这两个值。** 默认凭据写在公开的 README 里，任何人都能登进去。

普通用户不能用密码登录，只能走「邮箱验证码 + 激活码」注册；激活码可由站长在管理后台手动发放，或通过虎皮椒售卖自动发放（见[虎皮椒售卖](#虎皮椒售卖激活码)）。

---

## 虎皮椒售卖激活码

当前启用的支付渠道。买家付完款即自动开通，**不需要**再手动输入激活码：

```
买家在购买页填邮箱 → 收邮箱验证码 → 下单
   → 本站从码池锁一个激活码 → 调虎皮椒下单 → 展示二维码
   → 买家扫码付款 → 虎皮椒回调本站
   → 验签 + 核对金额 + 核对状态 → 激活码置 used 并绑定该邮箱
   → 自动为该邮箱创建/更新账号与访问许可
   → 买家用「邮箱验证码」登录即可阅读
```

### 1. 在虎皮椒侧准备

到虎皮椒商户后台取得 `appid` 与 `appsecret`，并**登记回调域名**（平台按域名区分 http/https 审核）。

### 2. 在本站后台配置

进入后台 → 「站点配置」→「虎皮椒支付」分组：

| 配置项 | 说明 |
|---|---|
| 启用虎皮椒支付 | 总开关。关闭时购买页与登录页入口都不显示 |
| 测试模式 | `true` 时用测试网关，联调完成务必关闭 |
| appid / appsecret | 商户凭据。`appsecret` 保存后只显示掩码，不下发前端、不写日志 |
| 支付网关 / 查询网关 | 默认官方地址，一般无需修改 |
| 回调地址 | 必须公网可达，形如 `https://你的域名/api/v1/payments/hupijiao/notify` |
| 默认价格 | 元为单位。**留空则拒绝下单**，避免误按 0 元收款 |
| 订单有效期 | 默认 30 分钟。超时未付款由每日任务取消并释放激活码 |

> 后台配置优先于环境变量；`HUPIJIAO_*` 环境变量只作兜底，便于容器首次启动。

### 3. ⚠️ 先生成激活码入池

**这是最容易漏的一步。** 虎皮椒渠道是「从预生成的码池里取码」，不是按订单现造码。池子是空的，下单就会直接失败。

后台 →「支付订单」页 → 顶部「码池存量」→ 填数量与批次 → 批量生成。生成的明文码**只显示这一次**（库里只存摘要），请立刻妥善保存。

### 4. 日常运营

后台 →「支付订单」页可以看：

- **码池存量**：可用 / 已锁定 / 已用 / 总量。可用数偏低就该补码了。
- **订单列表**：状态、金额、邮箱、平台交易号。
- **订单详情**：含**回调日志**（每次回调的原始报文、验签结果、金额是否匹配、处理结论）。掉单排查从这里开始。
- **复查补单**：回调丢失时，点「向网关复查」。注意它**不是无条件发卡**——本站会向虎皮椒查单，只有网关确认已支付才结算。

### 5. 安全设计（已实现，无需你配置）

- **回调必验签**：按虎皮椒规则（排除 `hash`、非空参数按 key 的 ASCII 升序、`key=value&` 拼接、末尾直连 `appsecret`、MD5 小写）计算并用常量时间比对。签名不对直接拒，**不发卡**。
- **金额必核对**：用 `Decimal` 严格比较回调金额与订单应付金额，不一致拒绝（不用浮点，避免精度误差放行）。
- **状态必核对**：只有 `OD`（已支付）才发卡；`CD`/`RD`/`UD`（退款类）不发卡。
- **幂等**：同一笔订单只发一张码。重复回调记为 `duplicate` 直接返回，不会重复发卡。
- **被拒也回 `success`**：这是虎皮椒的要求（否则平台会再重试 6 次刷日志）。拒绝意图体现在回调日志与审计里，而不是响应体。
- **码池只存摘要**：明文只在生成那一刻出现。库泄露也拿不到可用的码。
- **并发安全**：取码用 `FOR UPDATE SKIP LOCKED`，两个订单不会抢到同一个码。
- **下单需邮箱验证码**：否则任何人都能用任意邮箱批量下单锁码，把码池抽干造成拒绝服务。
- **暴力破解封禁**：激活码/注册连续失败超过 `ACTIVATION_MAX_FAILURES`（默认 5）次，按 IP 与邮箱双维度临时封禁 `ACTIVATION_BLOCK_MINUTES`（默认 30）分钟，并记审计。
- **每日清理**：回调日志超 90 天删除、过期或已用验证码删除、超 24 小时未付款订单取消并释放激活码。**已使用的激活码永久保留**。

### 6. 接口

| 用途 | 方法 | 路径 |
|---|---|---|
| 买家下单 | POST | `/api/v1/payments/orders` |
| 买家轮询结果 | GET | `/api/v1/payments/orders/{out_trade_no}` |
| 虎皮椒回调 | POST | `/api/v1/payments/hupijiao/notify` |
| 后台订单列表 | GET | `/api/v1/admin/payments/orders` |
| 后台订单详情 | GET | `/api/v1/admin/payments/orders/{order_id}` |
| 后台复查补单 | POST | `/api/v1/admin/payments/orders/{order_id}/recheck` |
| 后台码池存量 | GET | `/api/v1/admin/payments/pool` |
| 后台批量生成码 | POST | `/api/v1/admin/payments/pool/generate` |

### 7. 二维码有效期

虎皮椒返回的 `url_qrcode` **有效期只有 5 分钟**。购买页会内嵌展示并标注倒计时，同时提供「新窗口打开」兜底。前端每 6 秒轮询一次、**10 分钟后停止**（官方建议上限），停止后提示买家刷新。

### 8. 关于爱发电

爱发电渠道**代码完整保留、未删除**，只是前端入口默认隐藏（`site_config` 里的 `afdian_entry_visible`，默认 `false`）。需要重新开放时，在后台「站点配置 → 爱发电售卖」把它打开即可。

⚠️ **不要给爱发电 webhook 加开关**：该渠道的历史订单仍可能收到平台回调，加了开关会导致老订单掉单。目前的实现是「只隐藏入口，回调照常处理」，这是正确行为。

---

## 爱发电售卖激活码（暂不启用）

> ⚠️ **本渠道已由虎皮椒替代，前端入口默认隐藏。** 代码与数据完整保留，历史订单可在后台「爱发电订单」页查询。以下内容仅供重新启用时参考。

买家在爱发电付款后自动拿到激活码，无需你手动发码。整条链路：

```
买家在爱发电下单（填写邮箱）
   → 平台回调本站 / 或你在后台点「从爱发电拉取」
   → 本站核实订单已支付 → 生成激活码并与该邮箱绑定
   → 买家在登录页「已购买？点此查询激活码」输入邮箱 → 复制激活码 → 注册
```

### 1. 在爱发电侧准备

1. 到 [爱发电开发者后台](https://afdian.com/dashboard/dev) 取得 `user_id` 和 `API Token`。
2. 在商品/方案里开启**自定义收集信息**，加入「邮箱」一项——这是买家把邮箱告诉你的唯一结构化通道。
3. 在商品说明里写明：请填写用于注册的邮箱，购买后回到本站登录页查询激活码。

### 2. 在本站后台配置

进入 `/admin/config` → 「爱发电售卖」分组：

| 配置项 | 说明 |
|---|---|
| 启用爱发电售卖 | 总开关。关闭时登录页不显示购买入口 |
| 爱发电 user_id | 开发者后台的 user_id |
| 爱发电 token | 开发者后台的 API Token（密钥，保存后只显示掩码） |
| 爱发电主页地址 | 登录页「前往爱发电购买激活码」按钮的目标 |
| 邮箱字段名 | 自定义收集信息里承载邮箱的字段名，例如 `邮箱`。**留空则退回从订单留言里正则解析** |
| 回调密钥 | 一串随机长字符串，拼进回调 URL；防止别人伪造订单骗码 |
| 信任回调数据 | **建议保持关闭**。关闭时本站会用签名接口回查平台核实订单，未核实不发码 |
| 激活码类型 | `full` / `trial` / `internal` |
| 激活码长度 | 随机字符数，8–32，默认 16 |
| 激活码有效天数 | 兑换窗口，`0` 表示永久 |

填好后点「测试连接」，返回 `user_id` 即凭据正确。

### 3. 配置回调地址

在爱发电开发者后台填写 Webhook URL，格式为：

```
https://你的域名/api/v1/afdian/webhook/<回调密钥>
```

`<回调密钥>` 就是上一步在后台填的那串。回调密钥不匹配时本站一律丢弃（但仍按平台要求返回 `ec:200`，否则平台会无限重试）。

> **回调不是可信来源。** 爱发电官方文档没有为 Webhook 提供签名机制，也就是说这个 URL 是任何人都能 POST 的公开端点。因此本站默认把回调只当「提示」：收到后用带签名的 `query-order` 接口向平台回查，**以平台返回的数据为准**（金额、留言、邮箱都取平台的），核实不到就不发码。只有在你显式打开「信任回调数据」时才会直接采信回调内容。

### 4. 日常运营

进入 `/admin/orders`：

- **待绑定邮箱**：买家付了款但没留下可解析的邮箱，订单会停在这个状态。点「详情」看平台原始数据，找到邮箱后用「绑定邮箱」补上，系统立即发码。
- **从爱发电拉取**：回调漏收时的补救手段，也是核实单笔订单的方式。可指定订单号只拉一单。拉取是幂等的，重复执行不会产生第二个码。
- **手动登记订单**：银行转账、当面收款等平台外交易。填参考号和买家邮箱即可发码，买家同样能凭邮箱自助查询。

### 关于激活码的存储

普通（线下发放）激活码只存 SHA-256 摘要——库泄露也不会暴露未使用的码。

但爱发电渠道的码**额外存一份 Fernet 密文**（密钥由 `SECRET_KEY` 派生）。这是必须的：买家要能凭邮箱反查自己的码，而摘要不可逆。代价是 `SECRET_KEY` 一旦更换，已存的密文将无法解密——**不要随意轮换 `SECRET_KEY`**，轮换前需重新发码。

明文激活码只在三个「发码」动作的返回结果里出现一次（绑定邮箱、手动登记、拉取同步），订单列表和详情页只显示前 8 位前缀。所以发码后请当场复制或转交买家；万一漏了，买家自己仍可在登录页凭邮箱查询。

### 一个真实的约束

爱发电订单对象里**没有买家邮箱字段**——它只有 `out_trade_no`、`user_id`、`remark`（订单留言）、金额、`status` 等。邮箱只能通过两条途径拿到：

1. 你在商品里开启的**自定义收集信息**（推荐，结构化、可靠）；
2. 买家写在**订单留言**里的邮箱（兜底，靠正则解析）。

两者都拿不到时，订单停在「待绑定邮箱」等你手动处理。所以**务必在商品说明里引导买家填写邮箱**，否则你会频繁手工补绑。

---

## API 简要说明

全套 `/api/v1/*` 已交付。主要路由组：

| 组 | 路径前缀 | 说明 |
|---|---|---|
| 健康 | `/health` `/ready` | 存活/就绪探针 |
| 认证 | `/api/v1/auth` | 发码/注册/登录/刷新/登出 |
| 内容 | `/api/v1` | 书库/文档树/正文/反链/标签/图谱/搜索/收藏 |
| 画线 | `/api/v1/highlights` | 高亮/批注/回找/批量导出 |
| 学习 | `/api/v1/learning` | 命题提交/复习队列/掌握度/看板/导出 |
| AI | `/api/v1/ai` `/api/v1/feynman` | 问答/费曼（SSE 流式） |
| 命题 | `/api/v1/.../quiz` | 出题（SSE） |
| 支付 | `/api/v1/payments` | 下单/轮询/虎皮椒回调 |
| 管理 | `/api/v1/admin` | 书籍/节点/导入/版本/标签/通道/激活码/用户/订单/审计/系统状态/配置 |

- 交互式文档（Swagger UI）：全栈 <http://localhost/api/docs>，仅后端栈 <http://localhost:8000/api/docs>（`APP_ENV=production` 时自动关闭）
- OpenAPI JSON：<http://localhost/api/openapi.json>（后端栈用 `:8000`）

统一响应格式：

```json
// 成功
{ "code": 0, "msg": "ok", "data": { } }

// 失败
{ "code": 40301, "msg": "订阅已过期，请联系站长续期", "trace_id": "a1b2c3d4" }
```

报障时把 `trace_id` 一起给出来，可以在日志里精确定位这次请求。

---

## 常用命令

### Windows（PowerShell）

```powershell
.\scripts\dev.ps1 help        # 列出全部命令
.\scripts\dev.ps1 full        # 启动全栈（日常用这个，含前端+nginx）
.\scripts\dev.ps1 full-down   # 停止全栈（数据保留）
.\scripts\dev.ps1 up          # 仅后端栈（调试用，勿与 full 同时跑）
.\scripts\dev.ps1 down        # 停止后端栈
.\scripts\dev.ps1 ps          # 容器状态
.\scripts\dev.ps1 logs        # 实时日志
.\scripts\dev.ps1 health      # 健康检查
.\scripts\dev.ps1 build       # 只构建镜像不启动
.\scripts\dev.ps1 migrate     # 跑数据库迁移
.\scripts\dev.ps1 seed        # 载入演示数据
.\scripts\dev.ps1 admin       # 创建管理员
.\scripts\dev.ps1 test        # 跑测试
.\scripts\dev.ps1 backup      # 备份数据库
.\scripts\dev.ps1 shell       # 进容器 bash
.\scripts\dev.ps1 dbshell     # 进数据库 psql
.\scripts\dev.ps1 clean       # 停止并删除全部数据（二次确认）
```

如果 PowerShell 报「无法加载文件…因为在此系统上禁止运行脚本」，是执行策略拦的。临时放开当前窗口：

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
```

只影响当前窗口，关掉就恢复。

### Linux / macOS / WSL / Git Bash

```bash
make help        # 列出全部目标
make up-full     # 启动全栈（日常用这个，含 nginx + 前端）
make down-full   # 停止全栈（数据保留）
make up          # 仅后端栈（调试用，勿与 up-full 同时跑）
make down        # 停止后端栈
make ps          # 容器状态（两套栈通用）
make logs        # 实时后端日志（两套栈通用）
make health      # 健康检查（先试 :8000 再试 nginx :80）
make migrate     # 数据库迁移
make revision m="add xxx table"   # 自动生成迁移脚本
make downgrade   # 回滚一个版本
make seed        # 演示数据
make admin       # 创建管理员
make test        # 测试
make lint        # ruff + mypy
make format      # ruff format
make backup      # 备份（库 + 附件）
make restore f=backup/xxx.dump    # 恢复
make shell       # 进容器
make dbshell     # 进数据库
make clean       # 停止并删数据
```

> `make ps`/`logs`/`health`/`seed`/`admin`/`migrate`/`shell`/`dbshell`/`test` 已改为按容器名 `docker exec`，全栈与后端栈都能用。`up`/`down`（core）与 `up-full`/`down-full`（全栈）成对，起哪套停哪套。

### 跑测试与门禁

后端全量需要 PostgreSQL 与 Redis 在跑（测试容器 `kbsite-d-pg`@55432 / `kbsite-d-rd`@56379，或 compose 的库）：

```powershell
cd backend
$env:DATABASE_URL="postgresql+asyncpg://kbsite:kbsite_dev_password@127.0.0.1:55432/postgres"
$env:REDIS_HOST="127.0.0.1"; $env:REDIS_PORT="56379"
$env:APP_ENV="development"; $env:DEV_MODE="true"
.\.venv\Scripts\python.exe -m pytest -q --no-header -p no:randomly   # 1078 项
```

前端：

```powershell
cd frontend
npm run typecheck     # vue-tsc
npx vitest run        # 356 项
npm run build
```

门禁（自建一次性容器/回环盘，跑完即清理，不碰业务数据）：

```powershell
python scripts\_validate_p1_4.py    # RAG 29 项
python scripts\verify_j_gates.py    # 资源四门禁
```

### 不启动 Docker 也能自检

装了 Docker 但暂时不想拉镜像，或者只想确认配置文件没写坏，可以跑这几个静态检查脚本。它们只读文件，不启动任何容器、不修改任何东西：

```powershell
# Windows
python scripts\_validate_batch1.py     # 146 项：YAML/nginx 语法/权限红线/文件完整性
.\scripts\_check_batch1.ps1            #  93 项：编码/行尾/挂载路径/文档一致性
python scripts\_validate_batch2.py     # 322 项：核心层导入、加密原语、中间件实测
python scripts\_validate_batch3.py     # 158 项：建表、DDL、索引约束、业务规则
.\scripts\dev.ps1 help                 # （对照：可用命令一览）
```

```bash
# Linux / macOS / WSL
python3 scripts/_validate_batch1.py
python3 scripts/_validate_batch2.py
python3 scripts/_validate_batch3.py
```

都以退出码 0 表示全部通过，失败会逐条列出具体项。后续批次会往里加检查，你可以随时重跑确认没改坏东西。

`scripts\_validate_batch4.py`（55 项，迁移升级/回滚往返）是唯一的例外：它需要一个正在运行的 PostgreSQL，会新建一次性测试库、跑完即删。见[自检脚本清单](#交付进度)。

它们重点验证的几件事：

| 检查 | 为什么重要 |
|---|---|
| `.sh` 文件必须是 LF 换行 | CRLF 会让容器里的 bash 把 `\r` 当命令的一部分，报 `entrypoint.sh: not found` |
| 无 UTF-16 BOM | Linux 容器读不了带 BOM 的脚本 |
| `nginx.conf` 不含 `${}` 占位符 | 它不走 envsubst，写了变量 nginx 会直接启动失败 |
| 每个 `add_header` 的 location 都 include 了安全头片段 | nginx 的 `add_header` 不继承，漏一个就等于该路由没有安全头 |
| `nginx.conf` 不含 brotli 指令 | 标准镜像没这个模块，写了就 `unknown directive` |
| `restore.sh` 没有 `--force`/`--yes` 绕过 | 恢复会清空数据库，必须强制人工确认 |
| `backup.sh` 只删自己命名的文件、不用 `rm -rf` | 备份脚本不该有能力删掉你的其他东西 |
| 生产 compose 不把 postgres/redis 映射到宿主机 | 数据库不该对公网可见 |
| nginx 配置里没有指向附件卷的 `alias`/`root` | 这是 F1「禁用静态直链」的结构性保证 |

> 这些脚本文件名带 `_` 前缀，表示它们是开发期自检工具，不属于运行时代码。它们不会被打进镜像——不是靠 `.dockerignore` 排除，而是因为镜像的构建上下文是 `backend/`（见 compose 里的 `context: ../backend`），而 `scripts/` 在上下文之外，Docker 根本看不到它。
>
> 副作用：如果你在 `scripts/` 下跑过校验脚本，Python 会留下 `scripts/__pycache__/`，可以直接删，不影响任何东西。

---

## 备份与恢复

### 备份

**Linux / macOS / WSL / Git Bash（完整备份：数据库 + 附件）**

```bash
make backup
# 或直接
./scripts/backup.sh
```

产物落在 `./backup/`（数据库为 **custom 格式** `.dump`，可用 `pg_restore` 选择性恢复）：

```
backup/
├── kbsite-db-<时间戳>.dump        # 数据库（pg_dump -Fc）
├── kbsite-files-<时间戳>.tar.gz   # 附件卷
└── MANIFEST.txt                  # 校验和清单，恢复时用来配对
```

脚本会自动：
- 用 `pg_restore --list` 校验 dump 可读（截断的备份比没备份更危险）；
- 先写 `.part` 临时文件再改名，避免中途失败留下半个可用文件；
- 按**份数 + 总配额**裁剪旧备份（`BACKUP_KEEP` / `BACKUP_QUOTA_GB`），并在磁盘 ≥80% 时拒绝新备份——**只匹配自己生成的文件，不会碰你放在同目录的其他东西**。

**恢复演练**（强烈建议定期跑）：`./scripts/restore_drill.sh` 会真恢复一次到临时库并核对行数。
历史上曾有一个「备份文件看起来正常、实际一个字都恢复不了」的缺陷（检索函数未锁 `search_path`），
`pg_restore --list` 发现不了它，只有真恢复一次才会暴露。该缺陷已由迁移 0015 修复。

**Windows（仅数据库）**

```powershell
.\scripts\dev.ps1 backup
```

附件卷备份需要 `docker volume` + `tar`，Windows 下请用 WSL 或 Git Bash 跑 `./scripts/backup.sh` 拿完整备份。

**定时备份**

`crontab -e` 加入（详见 [scripts/cron.example](scripts/cron.example)）：

```cron
17 3 * * * cd /opt/kb-site && ./scripts/backup.sh >> /var/log/kbsite-backup.log 2>&1
```

> 备份放在和数据库同一块磁盘上，挡不住磁盘损坏和勒索软件。请另外同步一份到别处（cron.example 里有 rsync 示例）。

### 恢复

```bash
./scripts/restore.sh backup/kbsite-db-<时间戳>.dump
# 数据库 + 附件一起恢复
./scripts/restore.sh backup/kbsite-db-XXX.dump backup/kbsite-files-XXX.tar.gz
```

不带参数运行会列出所有可用备份：

```bash
./scripts/restore.sh
```

脚本的行为，逐条说明：

1. 显示将要覆盖什么，含文件大小和 SHA256，让你确认没选错；
2. **要求手动输入 `RESTORE` 才继续**——没有 `--yes` / `--force` 参数，这是故意的；
3. 恢复前**先给当前状态做一份备份**，万一恢复错了还能退回来；
4. 停掉 app/worker 容器，避免有事务正在写；
5. 用 `--single-transaction -v ON_ERROR_STOP=1` 载入，出错即整体回滚，不会留下半套数据；
6. 重启并打印验证命令。

恢复后务必验证：

```bash
# 全栈经 nginx 用 :80；仅后端栈才用 :8000。任一条通了即可。
curl -fsS http://localhost/health || curl -fsS http://localhost:8000/health
docker exec -it kbsite-postgres psql -U kbsite -d kbsite -c 'SELECT count(*) FROM nodes;'
```

> 数据库 dump 是用 `--clean --if-exists` 导出的，载入时会先删再建每个对象，所以不需要手动 `DROP DATABASE`。这也是为什么**不会**破坏 `init-extensions.sql` 装的扩展。

完整运维说明见 [docs/上线与运维手册.md](docs/上线与运维手册.md) 与 [docs/管理员使用指南.md](docs/管理员使用指南.md)。

---

## 常见报错

### `port is already allocated` / `bind: address already in use`

看是哪套栈：**全栈（`full`）**映射 80/443（nginx）；**后端栈（`up`）**映射 5432/6379/8000。哪个端口被占，先查是谁：

```powershell
# Windows
netstat -ano | findstr ":80"
netstat -ano | findstr ":5432"
netstat -ano | findstr ":8000"
```
```bash
# Linux / macOS
lsof -i :80
lsof -i :5432
```

两种解法，任选：

**A. 停掉占用者**（如果那是你不需要的旧服务）

**B. 改端口映射**——编辑 `.env`：

```ini
POSTGRES_PORT=15432
REDIS_PORT=16379
BACKEND_PORT=18000
```

然后重启对应的栈：全栈 `dev.ps1 full-down` 再 `dev.ps1 full`，后端栈 `dev.ps1 down` 再 `dev.ps1 up`。注意 `.env` 里这几个变量控制的是**宿主机映射端口**，容器内部仍用 5432/6379/8000，所以 `POSTGRES_HOST=postgres`、`POSTGRES_PORT=5432` 这些容器间通信的配置不用改。

### `container name "/kbsite-xxx" is already in use`

两套编排撞名：全栈（项目 `kb-site`）已在运行，你又跑了 `up`（core 编排，项目 `kb-site-core`），
两者容器同名但项目不同。**网站其实没坏**——直接打开 http://localhost 就能用。

日常统一用 `.\scripts\dev.ps1 full`（复用现有容器与数据，不撞名）。想干净重启：先 `full-down` 再 `full`。
不要从 `deploy/` 目录直接敲 compose，也不要在跑着全栈时跑 `up`。

### `docker: Cannot connect to the Docker daemon`

Docker Desktop 没启动，或 WSL2 后端没就绪。启动 Docker Desktop，等托盘图标停止动画。

### 容器反复重启，日志里是 `entrypoint.sh: not found` 或 `set: Illegal option -o pipefail`

Windows 的 CRLF 换行导致 bash 把 `\r` 当成了命令的一部分。项目已用 `.gitattributes` 强制 LF，但如果你是直接下载 zip（而非 `git clone`）拿到的代码，可能没生效。

修复：

```bash
# WSL / Git Bash
sed -i 's/\r$//' backend/entrypoint.sh scripts/*.sh
```

或 PowerShell：

```powershell
$c = Get-Content -Raw backend\entrypoint.sh
[IO.File]::WriteAllText("$PWD\backend\entrypoint.sh", $c -replace "`r`n","`n")
```

### `psql: error: connection to server ... failed`

数据库还没起来就执行了 `dbshell`。`dev.ps1 ps` 看 `kbsite-postgres` 是否 `healthy`，等到 healthy 再试。

### `nginx: [emerg] host not found in upstream "app:8000"`

nginx 起得比 app 早。`deploy/docker-compose.yml` 里 nginx 已配 `depends_on: app: condition: service_healthy`，如果仍出现，检查 `app` 容器是否真的健康：

```bash
docker compose -f deploy/docker-compose.yml ps
docker compose -f deploy/docker-compose.yml logs app
```

### `nginx: [emerg] open() "/etc/nginx/snippets/security-headers.conf" failed`

`./nginx/snippets` 卷没挂上。检查 `deploy/docker-compose.yml` 的 nginx `volumes:` 里这一行是否被误注释：

```yaml
      - ./nginx/snippets:/etc/nginx/snippets:ro
```

这行**不能**注释掉——`app.conf.template` 几乎每个 location 都 include 了它。

### `nginx: [emerg] unknown directive "brotli"`

`nginx.conf` 里出现了 brotli 指令。标准 nginx 镜像不含该模块，本项目只用 gzip。若你手动加过，删掉即可。

### 构建镜像时 `pip install` 很慢或超时

国内网络问题。在 `backend/Dockerfile` 的两个 `pip install` 前加镜像源：

```dockerfile
RUN /opt/venv/bin/pip config set global.index-url https://mirrors.aliyun.com/pypi/simple/ \
    && /opt/venv/bin/pip config set install.trusted-host mirrors.aliyun.com
```

### 镜像拉取失败 `dial tcp ... i/o timeout`

给 Docker Desktop 配镜像加速器：Settings → Docker Engine，加入

```json
{
  "registry-mirrors": ["https://docker.mirrors.ustc.edu.cn"]
}
```

Apply & Restart。

### 改了代码但容器里没生效

**两套栈行为不同，这是最容易混淆的点：**

- **全栈（`full`）**：代码是**打进镜像**的，容器不挂载源码，也没有热重载（`entrypoint.sh` 用 `--workers 2`，多进程模式下 uvicorn 不支持 `--reload`）。所以改 Python 代码后，全栈必须**重建镜像**才生效：

  ```powershell
  .\scripts\dev.ps1 full          # 带 --build，会重建后端镜像
  ```

  前端改动同理，`full` 会重新 `npm run build` 打包进前端镜像。

- **后端栈（`up`）**：`docker-compose.core.yml` 把 `../backend/app` **挂载**进容器，改 Python 代码不用重建镜像，但仍需重启让 uvicorn 重新加载：

  ```powershell
  docker restart kbsite-app
  ```

改 `requirements.txt` 或 `Dockerfile` 则**两套栈都必须重建镜像**：

```powershell
.\scripts\dev.ps1 full-down
.\scripts\dev.ps1 full            # 带 --build
```

> 想要改前端代码即时热更新的开发体验，用后端栈 + Vite：`full-down` 停全栈 → `up` 起后端（映射 8000）→ `cd frontend && npm run dev`（5173，代理到 8000）。见[步骤 6](#步骤-6写入演示数据并打开网页界面)的前端调试说明。

---

## 安全说明与能力边界

**已就位的安全措施：**

- 数据库和 Redis 端口只绑 `127.0.0.1`，不对公网暴露；生产 compose 文件里两者完全不映射宿主机端口，仅容器网络内可达。
- 后端容器以非 root 用户（uid 10001）运行。
- nginx `server_tokens off`，不泄露版本号。
- nginx 层限流：认证 5 次/分、搜索 30 次/分、上传 2 次/分、通用 API 30 次/秒。
- 请求体大小限制：默认 10 MB，导入端点单独放宽到 210 MB。
- 附件目录在 nginx 层直接 `return 403`，配置里**不存在**任何指向附件卷的 `alias`/`root`——静态直链和目录遍历在结构上就不可能。
- 安全响应头：`X-Content-Type-Options`、`X-Frame-Options`、`Referrer-Policy`、`Permissions-Policy`、`Cross-Origin-Opener-Policy`。
- 每个请求带 `X-Request-Id`，与应用侧 `trace_id` 打通，浏览器报错能追到服务端日志。
- `.env` 已进 `.gitignore`，不会被提交。

**管理端登录加固：**

- **不泄露账号是否存在。** 管理员登录的四条拒绝路径——邮箱不存在、密码错误、账号不是管理员、账号已被禁用——返回**完全相同**的状态码（401）、业务码（`40100`）与提示语（"邮箱或密码不正确"）。攻击者无法靠这个接口枚举出哪些邮箱是真实管理员。
- **没有响应耗时侧信道。** bcrypt（cost=12）单次校验约 250ms。邮箱不存在的路径同样会做一次等量计算，因此"秒回"与"慢回"无法区分账号是否存在。用于填充耗时的占位哈希，其明文在生成时即被丢弃，**任何人（包括读到源码的人）都无法用它登录**。
- **连续失败封禁。** 连续失败 `ADMIN_LOGIN_MAX_FAILURES`（默认 5）次后，封禁 `ADMIN_LOGIN_BLOCK_MINUTES`（默认 30）分钟，返回 429 并带 `Retry-After`。计数同时按 **IP 和邮箱**双标识累计，轮换其中任一个都不能重置进度；登录成功则两个计数都清零——正常管理员偶尔输错不会被锁。滑动窗口 `RATE_LIMIT_ADMIN_LOGIN`（默认 8/分钟）在此之上限制原始请求速率。
- **空闲自动登出。** 管理端会话空闲超过 `ADMIN_SESSION_IDLE_MINUTES`（默认 60）分钟后被拒绝，需重新登录；设为 `0` 可关闭。读者端**不受影响**：读者只能看内容、且本就是用邮箱验证码登录的，强制每小时重登只会伤害体验而没有对等收益。该检查在**请求路径与刷新路径上都强制执行**——只查请求路径的话，等 15 分钟的 access token 过期再刷新就能拿到全新会话，7 天的 refresh token 会让这个限制永远不生效。
- **审计不会随请求回滚丢失。** 登录失败会在审计表留下记录（含真实原因：`bad_password` / `not_admin` / `disabled` / `no_such_admin`，以及触发封禁时的 `admin_brute_force_blocked`）。这些记录写在**独立事务**中——因为登录失败会抛异常，请求会话被回滚，写在请求会话里的审计行会随之消失，导致"最需要看到的攻击恰恰没有留下痕迹"。真实原因只进审计表，**不返回给调用方**，所以既能排查又不泄露。为保护隐私，邮箱不存在时只记录**域名**（如 `example.org`）而非完整地址，提交的密码**任何情况下都不记录**。
- **密码强度策略。** 长度 12~64 位、至少 6 种不同字符，且不含易猜内容（`password`、`admin`、`flute`、`123456` 等）。按 NIST SP 800-63B 只强制长度与熵，**不强制**大小写数字符号组合——那只会催生 `Password1!`。策略只在 `scripts/create_admin.py` 里**真正写入密码的两处**校验，所以"管理员已存在、本次为空操作"的路径不受影响，`make admin` 在老环境上照常成功。嫌麻烦就用 `--generate`，它生成的随机密码熵值远高于策略要求，因此豁免校验。

  > 含站名或 `admin` 的密码一律设不进去，这正是策略的价值所在：它拦的是**形状**，不是某几个已知字符串。`.env.example` 里的公开占位值 `ChangeMe_Admin_2024` 因此既被策略拒绝、也额外列在生产启动的拒绝名单中（双保险，因为它本来就是公开的）。**不要把任何真实密码写进仓库文件**——一旦提交就等于公开，改名或轮换都追不回已经泄露的值。

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `ADMIN_SESSION_IDLE_MINUTES` | `60` | 管理端空闲登出分钟数，`0` 关闭；范围 0~1440 |
| `ADMIN_LOGIN_MAX_FAILURES` | `5` | 触发封禁的连续失败次数 |
| `ADMIN_LOGIN_BLOCK_MINUTES` | `30` | 封禁时长（分钟），失败计数也按此窗口老化 |
| `RATE_LIMIT_ADMIN_LOGIN` | `8/minute` | 管理端登录的滑动窗口速率 |

> 爆破封禁键存放在 Redis 的 `kbsite:rlb:admin_login:*` 与 `kbsite:rlf:admin_login:*`。如果误锁了自己，删除对应键即可立即解锁（容器内：`redis-cli --scan --pattern 'kbsite:rl*:admin_login:*'`）。

**明确的能力边界（不要误解）：**

| 想防的 | 能不能防 | 说明 |
|---|---|---|
| 未授权访问内容 | ✅ 能 | 行级权限在后端强制注入，含 private 库排除，有单测覆盖 |
| ID 遍历爬全站 | ✅ 能 | 同上，前端隐藏菜单不承担权限职责 |
| 伪造/篡改支付回调 | ✅ 能 | 回调必验签 + 金额 Decimal 核对 + 幂等，端到端测试覆盖 |
| 附件直链盗刷 | ✅ 能 | 5 分钟签名 URL + 单次可用 nonce |
| 泄露的截图追查到人 | ✅ 能 | 取证水印含邮箱后段 + 日期 + 用户指纹（批次 17） |
| 复制/右键/打印 | ⚠️ 威慑 | 能拦截，但开发者工具可绕过（批次 17） |
| **系统级截图**（Win+Shift+S、录屏软件） | ❌ **不能** | 浏览器 JS 没有权限拦截操作系统的截屏行为。唯一有效方案是 Electron 套壳调用系统级捕获排除，本项目已按你的要求**移除该方案** |
| **手机拍屏幕** | ❌ **不能** | 物理层面，任何技术都无法阻止 |

也就是说：**这个项目做不到「防截图」**。它做到的是「截了图也能查出是谁截的」。这个区别很重要，别对外承诺做不到的事。详见 [docs/管理员使用指南.md](docs/管理员使用指南.md) 的安全配置章节。

---

## 升级步骤

本地开发：

```powershell
.\scripts\dev.ps1 full-down
git pull                                  # 或替换文件
.\scripts\dev.ps1 full                    # 自动重建镜像
.\scripts\dev.ps1 migrate                 # 有新迁移时
```

上线后升级：

```bash
# 1. 先备份
./scripts/backup.sh

# 2. 拉新代码
git pull

# 3. 重建并滚动更新
docker compose -f deploy/docker-compose.yml up -d --build

# 4. 跑迁移（entrypoint.sh 在 api 启动前会自动执行 alembic upgrade head）

# 5. 验证
curl -fsS https://your-domain/health
docker compose -f deploy/docker-compose.yml logs --tail=50 app

# 6. 出问题时回滚
docker compose -f deploy/docker-compose.yml down
git checkout <上一个可用 tag>
docker compose -f deploy/docker-compose.yml up -d --build
./scripts/restore.sh backup/<升级前那份>.sql.gz
```

> 迁移脚本都实现了 `downgrade`，但**数据库回滚有风险**（可能丢列、丢数据）。优先用「代码回滚 + 备份恢复」这条路径，别依赖 `alembic downgrade`。升级前的那份备份是唯一可靠的后路。

---

## 从本地 Docker 到服务器上线

按顺序执行。⚠️ 标记的步骤漏了会直接导致收款失败或权限泄露。

### 步骤 0：本地先跑通

```powershell
.\scripts\dev.ps1 full
.\scripts\dev.ps1 migrate
```

进后台把虎皮椒参数填好、**保持「测试模式」开启**，然后到「支付订单」页**批量生成一批测试码入池**，走一笔 0.01 元测试单，确认：

- `payment_callbacks` 里出现 `result=accepted` 的记录；
- 订单状态变 `paid`、激活码变 `used`；
- 用该邮箱走「邮箱验证码」能登录并阅读。

⚠️ **码池为空时下单必定失败**，这一步不能跳过。

顺手验证迁移可逆：

```bash
docker compose -f deploy/docker-compose.yml exec app alembic downgrade -1
docker compose -f deploy/docker-compose.yml exec app alembic upgrade head
```

### 步骤 1：服务器环境变量

`.env` 不入版本库。必须设置的：

```ini
APP_ENV=production          # 关闭 API 文档、收紧安全策略
DEV_MODE=false              # production 下为 true 会启动失败（防误上线）
SECRET_KEY=<≥32 位强随机>
POSTGRES_PASSWORD=<强密码>
REDIS_PASSWORD=<强密码>
MAIL_BACKEND=smtp           # dev 会把验证码打进日志，生产必须换
SMTP_HOST=... SMTP_PORT=465 SMTP_USERNAME=... SMTP_PASSWORD=...
PUBLIC_SHARE_BASE_URL=https://你的域名
HUPIJIAO_APPID=<商户后台取>
HUPIJIAO_APPSECRET=<商户后台取>
HUPIJIAO_NOTIFY_URL=https://你的域名/api/v1/payments/hupijiao/notify
HUPIJIAO_PRICE=<例如 99.00>
HUPIJIAO_ENABLED=false      # 等域名与回调都验证好再开
```

⚠️ **`SEED_ADMIN_PASSWORD` 不要用真实密码长期留在 `.env` 里。** 它只在首次播种管理员时用一次；账号建好后立刻改成一个无意义的占位值（或清空），真实密码只存在数据库里。已播种的账号密码改动不受此变量影响。

### 步骤 2：数据库迁移

```bash
# ⚠️ 必须先备份，这是唯一可靠的后路
./scripts/backup.sh

docker compose -f deploy/docker-compose.yml up -d --build
# entrypoint.sh 会在 uvicorn 之前自动执行 alembic upgrade head
```

抽查迁移结果：

```bash
docker compose -f deploy/docker-compose.yml exec db psql -U <用户> -d <库> -c \
  "SELECT version_num FROM alembic_version;"
# 应为 0015_search_path_restore

docker compose -f deploy/docker-compose.yml exec db psql -U <用户> -d <库> -c \
  "SELECT status, count(*) FROM activation_codes GROUP BY status;"
# 确认历史码的 status 回填正确，没有该 used 的却是 available
```

### 步骤 3：后台初始配置

1. 用 `.\scripts\dev.ps1 admin`（或 `scripts/create_admin.py`）创建管理员，**立刻改成强密码**。
2. 登录后台 →「站点配置」→「虎皮椒支付」，填 appid / appsecret / 回调地址 / 价格。`appsecret` 保存后只显示掩码，这是正常的。
3. →「支付订单」页**批量生成正式激活码入池**。明文只显示一次，导出后离线妥善保管。
4. **关闭「测试模式」**。
5. **打开「启用虎皮椒支付」**。
6. 确认「爱发电售卖」里的 `afdian_entry_visible` 保持关闭（默认）。

### 步骤 4：域名解析与 SSL

```bash
# DNS：把域名 A 记录指向服务器公网 IP，等待生效
dig +short 你的域名

# SSL（仓库已带 certbot 方案，见 deploy/certbot/README.md）
NGINX_SERVER_NAME=你的域名
LETSENCRYPT_EMAIL=you@example.com
```

nginx 侧已配置：全站 HTTPS 跳转、上传目录禁执行脚本、静态资源缓存、安全响应头。确认 `ROBOTS_NOINDEX` 在备案完成前保持 `true`。

### 步骤 5：⚠️ 虎皮椒回调地址登记

这是最容易漏的一步，漏了会**全部掉单**：

1. 到虎皮椒商户后台登记回调域名，必须与 `HUPIJIAO_NOTIFY_URL` 的域名一致（平台按域名区分 http/https 审核）。
2. 本站回调地址固定为 `https://你的域名/api/v1/payments/hupijiao/notify`。
3. 确认该地址**公网可达**：

```bash
curl -i -X POST https://你的域名/api/v1/payments/hupijiao/notify -d "probe=1"
# 期望 200 且响应体为 success —— 验签失败的请求也返回 success（虎皮椒要求），
# 所以这里返回 success 恰恰说明端点活着；伪造请求不会发任何卡。
```

### 步骤 6：Celery 任务

每日清理任务（回调日志 90 天、过期验证码、超时订单释放码池）挂在 `maintenance` 队列、每天 03:00 执行。确认 worker 与 beat 都在跑：

```bash
docker compose -f deploy/docker-compose.yml ps
docker compose -f deploy/docker-compose.yml logs --tail=30 beat
```

手动触发一次验证：

```bash
docker compose -f deploy/docker-compose.yml exec worker \
  celery -A app.tasks.celery_app call app.tasks.maintenance_tasks.run_daily_maintenance
```

### 步骤 7：灰度验证后再放量

真实支付一笔小额，核对四处状态一致：

| 检查项 | 期望 |
|---|---|
| `payment_callbacks.result` | `accepted` |
| `payment_orders.status` | `paid` |
| `activation_codes.status` | `used` |
| 该邮箱的 `licenses` | 已生效、`space_ids` 覆盖目标知识库 |

确认无误后再打开正式售卖。

### 步骤 8：掉单排查

买家反馈付了钱没开通时，**先看后台「支付订单 → 订单详情 → 回调日志」**：

| 现象 | 原因与处置 |
|---|---|
| 完全没有回调记录 | 回调地址没登记或不可达 → 查步骤 5；然后点「向网关复查」补单 |
| `result=rejected_signature` | appsecret 填错或与商户后台不一致 |
| `result=rejected_amount` | 回调金额与订单应付不符，**必须人工核实**，可能是伪造请求 |
| `result=rejected_status` | 平台回的是退款类状态（`CD`/`RD`/`UD`），不发卡是正确的 |
| `result=not_found` | 回调带的订单号在本站查不到，看 `raw_payload` 核对 |
| `result=duplicate` | 重复回调，已幂等处理，无需动作 |

⚠️ **金额不符不要手动放行。** 先用「向网关复查」让本站直接向虎皮椒核实，只有网关确认已支付才结算——不要仅凭人工判断发卡。

---

## 文档索引

| 文档 | 给谁看 | 内容 |
|---|---|---|
| [docs/小白版_导读.md](docs/小白版_导读.md) | **非技术站长** | 17 份技术文档的通俗解读索引，按「我想做什么」查找 |
| [docs/MASTER_PROMPT.md](docs/MASTER_PROMPT.md) | 开发 | 唯一权威约束（A–L 组），冲突时以它为准 |
| [docs/项目交接总纲.md](docs/项目交接总纲.md) | 接手开发 | 当前状态、验证基线、遗留缺陷、环境事实 |
| [docs/上线与运维手册.md](docs/上线与运维手册.md) | **非技术站长** | 买服务器/域名→配置→启动→搬数据→接支付→升级，一步步教 |
| [docs/管理员使用指南.md](docs/管理员使用指南.md) | 站长 | 后台日常：账号/两步验证/审计/上传/AI/支付/故障排查 |
| [docs/项目概述.md](docs/项目概述.md) | 开发 | 架构心智模型、请求流动、鉴权设计、邮件与人机验证接线（§4.4）、性能实测（§8.4.1） |
| [docs/小白版_性能优化建议.md](docs/小白版_性能优化建议.md) | **非技术站长** | 2核2G 压力评估与优化建议清单，第 1/2/3 项已实施，其余待审批 |
| [docs/00-文件清单与交付计划.md](docs/00-文件清单与交付计划.md) | 开发 | 完整文件清单 |
| `docs/PROJECT_OVERVIEW.md` | 开发 | ⚠️ **项目启动时的背景模板**，其中「尚不存在需新建」各项现已全部建成。判断现状请看《项目概述》与《项目交接总纲》，勿据此文件 |
| `docs/HANDOFF_*.md` | 开发 | 各阶段过程记录（早期已归档清理） |

> 面向非技术站长的操作请优先读《上线与运维手册》与《管理员使用指南》；本 README 偏开发视角。

---

## 许可与致谢

技术栈：FastAPI · SQLAlchemy 2 · PostgreSQL · Redis · Celery · Vue 3 · Naive UI · markdown-it · KaTeX · nginx · Docker

文档与问题反馈：见项目仓库 issue。
