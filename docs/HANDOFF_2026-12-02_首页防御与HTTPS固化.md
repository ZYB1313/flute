# HANDOFF 2026-12-02 · 首页防御性修复 + HTTPS 运维配置代码化

> 本轮两件事：① 修复线上首页白屏（`TypeError: Cannot read properties of undefined
> (reading 'length')`，指向 HomeView.vue）；② 把当天线上手动改过的 Nginx / Docker
> 配置固化进仓库，防止下次部署被覆盖。**无迁移、无后端改动、无新增依赖。**

---

## 1. 任务一：前端防御性编程修复

### 1.1 根因（完整链路）

```
后端 DB 初始态/接口异常 → HTTP 200 {code:0, data:null}（或 data 缺字段）
  → api/client.ts unwrap()：return (body ? body.data : null) as T
    —— 信封类型本就声明 data: T | null，as T 把 null 抹掉，类型系统全程失明
  → stores/reader.ts loadSpaces()：spaces.value = await listSpaces()
    —— catch 分支只防 reject，resolve 出 null 直接存进 state
  → HomeView.vue onMounted 读 store.spaces.length → TypeError → 组件树卸载 → 白屏
```

第二、三崩溃点：`v-for="... in store.spaces"` 与空态条件 `!store.spaces.length`。
同源风险还波及 AppSidebar（flatNodes）、标签云（tags）、反链/文档标签（backlinks/docTags）、
搜索面板条目级 `hit.tags.length`、书目缩写 `spaceInitials(space.name)` 的 `.trim()`。

### 1.2 修复（两层防线）

**根治层——store 赋值处兜底**（`stores/reader.ts`）：
- `loadSpaces` / `loadTags`：`Array.isArray(x) ? x : []`
- `loadTree`：`payload?.space ?? null`、`Array.isArray(payload?.nodes) ? payload.nodes : []`，
  默认展开逻辑改读已兜底的 `flatNodes.value`（派生的 tree/folderKeys/revealNode 一处兜底全链路安全）
- `openDoc`：backlinks / docTags 同样 `Array.isArray` 兜底
- `stores/access.ts`：`info.value = (await fetchAccess()) ?? null` + `info.value?.state`

**使用层——组件可选链**（belt-and-braces）：
- `HomeView.vue`：`store.spaces?.length`（onMounted 与空态条件两处）、`v-for ... in store.spaces ?? []`
- `CommandPalette.vue`：`hit.tags?.length` / `hit.tags ?? []`
- `useSpacePalette.ts`：`spaceInitials` 入口 `name?.trim() ?? ""`（缺失走「库」占位）

风格与库内既有惯例一致（computed 派生 `?.` + `?? []`、不可信解析 `Array.isArray`）。
**刻意不动 `client.ts` 的 `unwrap` 签名**：改它会波及全部调用方的类型语义，超出本轮范围；
系统性原因已记录在《项目概述》§11 第 11 条，留待站主决策。

### 1.3 回归测试

新增 `frontend/src/__tests__/home-defensive.spec.ts`（16 条）：
- listSpaces resolve null / undefined / 字符串 / 数字 → spaces 兜底 `[]`
- getSpaceTree 载荷缺 nodes / 整体 null → flatNodes、tree、folderKeys 安全
- 反链/标签/标签云 resolve null → 兜底 `[]`
- HomeView 在 resolve-null、reject、state 被置 null/undefined、条目缺 name 时均不崩、显示空态
- spaceInitials 空名称返回占位字

**变异测试已做**：临时还原 `loadSpaces` 旧赋值 → 5 条用例如期报红 → 恢复修复 → 16 条全绿。
测试真实有效，不是假绿。

## 2. 任务二：运维配置代码化（IaC）

对照线上最终版本逐项固化：

| 要求 | 落点 | 状态 |
|---|---|---|
| 80 端口 301 → HTTPS | `deploy/nginx/templates/app.conf.template` :80 块 `return 301 https://$host$request_uri;` | 本轮改（原为 HTTP 直 serve，模板注释里预留的开关） |
| 443 + 证书路径 | `deploy/nginx/servers/tls.conf`：`/etc/letsencrypt/live/flutekb.cn/{fullchain,privkey,chain}.pem` | 文件已是激活态且路径正确；本轮把头部从「EXAMPLE 未激活」改为「ACTIVE 生产」说明 |
| `location /` 反代 → frontend:8080 | `snippets/kb-site.conf` SPA fallback 经 `upstream kb_frontend`（nginx.conf 中 `server frontend:8080 resolve`） | 目标本就正确（不是 worker、不是 80）；本轮补齐 `X-Real-IP` / `X-Forwarded-For` 两个缺失头（Host / X-Forwarded-Proto 已有） |
| compose 证书只读挂载 | `deploy/docker-compose.yml` nginx volumes `/etc/letsencrypt:/etc/letsencrypt:ro` | 已存在；注释更新为「已激活」 |
| **低内存档同步挂载** | `deploy/docker-compose.low-memory.yml` nginx volumes | **本轮新增**——该档整体重声明 volumes 列表（YAML 跨 -f 替换列表），此前漏掉证书挂载；2GB 生产机按手册必须叠此档，漏挂会让 nginx 加载不到证书直接拒绝启动。这是本轮发现的最危险隐患 |

配套说明同步：`.env.example`（NGINX_SERVER_NAME 与 301/证书域名的约束）、
`deploy/certbot/README.md`（当前状态与续期约束：ACME location 优先于 server 级 return，
301 之下续期仍可达）、《上线与运维手册》§2.1/§9.2、《项目概述》§8.2/§8.3/§11、
《项目交接总纲》头部、`PROJECT_OVERVIEW.md` 头部。

**ACME 与健康检查不受 301 影响**：`/.well-known/acme-challenge/` 与 `/nginx-health`
是 :80 块内的 location，匹配优先于 server 级 return（compose 健康检查打 127.0.0.1/nginx-health）。

### 2.1 部署注意（接手必读）

1. **生产机**：`NGINX_SERVER_NAME` 必须与证书目录名一致（flutekb.cn）。证书在宿主机
   `/etc/letsencrypt`，两档 compose 都已只读挂载。续期后 `nginx -s reload`。
2. **全新服务器**：先签证书再启完整栈（tls.conf 已激活，nginx 找不到证书会拒绝启动）；
   或临时移除 tls.conf 并把模板 :80 块恢复为 `include snippets/kb-site.conf;`。
3. **本地无证书跑完整栈**会被 301 到未监听的 443——本地开发走 core 栈 + `npm run dev`。
4. **改 nginx 挂载必须两档同步**（基础栈 + 低内存档），改完跑
   `docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.low-memory.yml --env-file .env config --quiet`。

## 3. 修改文件清单

前端（5 改 1 增）：
- `frontend/src/stores/reader.ts` — 4 处赋值兜底 + 默认展开改读兜底值
- `frontend/src/stores/access.ts` — fetchAccess 空值兜底
- `frontend/src/views/HomeView.vue` — 3 处可选链/空数组防护
- `frontend/src/composables/useSpacePalette.ts` — spaceInitials 空名称防护
- `frontend/src/components/search/CommandPalette.vue` — hit.tags 防护
- `frontend/src/__tests__/home-defensive.spec.ts` — 新增 16 条回归

部署（5 改）：
- `deploy/nginx/templates/app.conf.template` — :80 强制 301 + 注释同步
- `deploy/nginx/servers/tls.conf` — 头部改为激活态说明（指令未变）
- `deploy/nginx/snippets/kb-site.conf` — SPA fallback 补 X-Real-IP / X-Forwarded-For + 头部说明
- `deploy/docker-compose.yml` — 证书挂载注释更新（挂载项本就在）
- `deploy/docker-compose.low-memory.yml` — **补 /etc/letsencrypt:ro 挂载**

配置与文档（7 改 1 增）：
- `.env.example`、`deploy/certbot/README.md`、`docs/上线与运维手册.md`、
  `docs/项目概述.md`、`docs/项目交接总纲.md`、`docs/PROJECT_OVERVIEW.md`
- `docs/HANDOFF_2026-12-02_首页防御与HTTPS固化.md`（本文，新增）

## 4. 验证结果（全部本机实测）

| 项 | 结果 |
|---|---|
| 前端全量 vitest | **553 passed / 3 skipped（53 文件）**。全量首跑有 1 项既有偶发超时（reader-interaction「标签渲染为可点击按钮」，5s 超时），**单跑该文件 29 项全过（该用例 2.6s）**，判定为负载抖动非回归——与总纲 §6.2 记载的既有现象一致 |
| 新增防御回归 | 16/16 绿；变异测试 5 条如期红后恢复 |
| typecheck（vue-tsc） | exit 0 |
| build（vite） | 成功（ui 分包 >500kB 与 access.ts 动态导入两条警告为既有，非本轮引入） |
| compose 合并校验 | 基础栈、基础+低内存档 `config --quiet` 均通过；合并后 nginx volumes 含 /etc/letsencrypt |
| nginx -t | 一次性 nginx:1.27-alpine 容器挂载真实配置 + 渲染模板 + 自签临时证书：**syntax is ok / test is successful**；渲染产物确认含 `return 301 https://$host$request_uri;`（自签证书无 OCSP 地址的 stapling 警告属预期，真实证书不受影响） |

**未验证项（如实说明）**：本机没有真实 flutekb.cn 证书，未做真实 TLS 握手与线上
301 跳转的端到端验证；生产部署后按 certbot README 步骤 5 用 `curl -I` 复核。

## 5. 遗留与边界

- `client.ts unwrap` 的 `as T` 是类型链失明的系统性原因，本轮按最小侵入原则未动，
  已在《项目概述》§11 记录，改它需要全站调用方回归，留站主决策。
- 相邻视图（Highlights/Starred/Graph/Learning/SelfBuild）读同一 spaces/flatNodes，
  store 层兜底已一并覆盖，未逐组件加可选链（避免无差别改动）。
- 后端既有 8 项失败（v1.9 遗留）与本轮无关，未触碰后端。
