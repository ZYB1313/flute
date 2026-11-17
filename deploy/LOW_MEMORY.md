# kb-site 在 2GB 内存主机上的部署与验证

本文档配合 `deploy/docker-compose.low-memory.yml` 使用。所有数值都基于在真实容器内的
实测，而不是估算；凡是推算出来的数字，文档中都会明确标注"推算"。

---

## 1. 这套配置解决了什么

`deploy/docker-compose.yml`（完整生产栈）的默认值在 8GB 主机上是合理的，在 2GB 主机上
是会崩的。三个最严重的：

| 问题 | 默认值 | 后果 |
|---|---|---|
| Redis 缓存上限 | `maxmemory 1gb` | 单这一项就占掉半台机器 |
| Redis 驱逐策略 | `allkeys-lru` | 内存满时**连任务队列一起驱逐**，任务静默消失 |
| 附件下载 | 整体读入内存 | 单次下载最多 200MB 常驻，两个并发即可被杀 |

低内存档修复以上全部，并为每个容器设定内存上限。

---

## 2. 内存预算

```
容器        空闲实测/推算   上限     依据
--------    ------------   -----   --------------------------------
postgres      69MB 实测    384MB   96MB 共享缓冲 + 30 连接 ×4MB + 48MB 清理 ≈ 264MB
app          140MB 推算    384MB   单个 uvicorn 进程；附件已改为磁盘流式下发
worker       142MB 推算    288MB   父进程 + 1 子进程，各约 71MB 地板
beat          71MB 推算    128MB   与 worker 导入相同模块，但不执行任务
redis          9MB 实测    192MB   96MB 上限 + 追加日志重写时的临时翻倍
nginx         15MB 实测     64MB   单工作进程（默认 8 个，实测已确认收紧为 1）
frontend      15MB 估算     64MB   单 worker（已烘焙进镜像）；见 §7
                                   ----------
                                    上限合计 ≈ 1.5GB
                                    推算空闲合计 ≈ 470MB
```

**上限是天花板，不是预留。** 正常空闲占用约 470MB，远低于合计上限。设上限的目的是
限制故障影响范围：某个请求失控或某处缓慢泄漏时，被杀的是那一个容器，而不是让内核
的 OOM 机制扫过整个栈——在 2GB 机器上它按体积挑选受害者，第一个被选中的会是数据库。

### 实测得出的关键基线

这个数字决定了任务层的整体规模，值得单独记住：

```
镜像内裸 Python 进程            11MB
导入 celery + app.tasks 之后    71MB   ← 每个任务进程的内存地板
```

所以 `CELERY_CONCURRENCY=1` 不是保守，是必需：prefork 模式下每个子进程在开始干活之前
就已经吃掉约 71MB。

---

## 3. Swap 建议

**必须配置。** 内存上限合计已接近 2GB 主机的可用量，Swap 是唯一的安全垫——它把"内存
不足时进程被杀"变成"变慢但活着"。

```bash
# 1. 创建 2GB swap 文件（等于物理内存大小）
sudo fallocate -l 2G /swapfile
sudo chmod 600 /swapfile          # 权限必须收紧，否则 mkswap 会拒绝
sudo mkswap /swapfile
sudo swapon /swapfile

# 2. 开机自动挂载
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab

# 3. 降低 swap 倾向：只在真正需要时才用，避免频繁换页拖慢数据库
echo 'vm.swappiness=10' | sudo tee /etc/sysctl.d/99-kbsite-swap.conf
sudo sysctl --system

# 4. 验证
free -m                            # Swap 行应显示 2048 total
cat /proc/sys/vm/swappiness        # 应为 10
```

**为什么 swappiness 设为 10 而不是 0**：设为 0 会让内核尽量不换页，在 2GB 机器上等于
放弃了安全垫，压力来临时直接触发 OOM 杀进程。10 表示"优先用物理内存，但真不够时愿意
换页"。

**不要给数据库容器单独配 Swap 限制**：PostgreSQL 的共享缓冲被换出会严重拖慢查询，但
让它完全不许换页又会在压力时把整台机器推向 OOM。整机 2GB Swap + `swappiness=10` 是
这个规模下更稳妥的组合。

---

## 4. 部署步骤

```bash
cd <仓库根目录>/deploy

# 1. 准备环境变量（首次部署）
cp ../.env.example ../.env
#    编辑 ../.env：SECRET_KEY、POSTGRES_PASSWORD、虎皮椒/爱发电凭据等

# 2. 必须重建镜像，不能只重启容器
#    entrypoint.sh 是 COPY 进镜像的，compose 只挂载了 app/alembic/tests/scripts
#    四个目录。改过 entrypoint.sh 或 requirements.txt 之后，重启容器不会生效。
docker compose -f docker-compose.yml -f docker-compose.low-memory.yml \
  --env-file ../.env up -d --build

# 3. 应用数据库迁移（容器启动时会自动执行，这里确认结果）
docker exec kbsite-app python -m alembic current
#    应输出最新版本号，例如 0008_admin_totp (head)
```

**注意**：`--build` 这一步不能省。见 §6 的第 3 条，那是本配置唯一的静默故障陷阱。

---

## 5. 部署后验证

按顺序执行。每一条都给出了**期望结果**，不符合就是有问题。

```bash
# --- 5.1 全部容器都在运行，没有重启循环 ---
docker compose -f docker-compose.yml -f docker-compose.low-memory.yml ps
#    期望：所有服务 State 为 running，且不是 Restarting
#    若某容器反复重启，看它的日志找原因，不要直接调高内存上限

# --- 5.2 实际内存占用 vs 上限 ---
docker stats --no-stream
#    期望：每个容器的 MEM USAGE 明显低于 LIMIT
#    空闲状态下的健康值参考 §2 的预算表

# --- 5.3 主机余量（最该先看的一条）---
free -m
#    期望：available 大于 150MB
#    低于 150MB → 先确认 §3 的 Swap 已生效，再考虑下调某个容器上限

# --- 5.4 数据库参数真的生效了 ---
docker exec kbsite-postgres psql -U kbsite -d kbsite -c \
  "SELECT name, setting, unit FROM pg_settings
   WHERE name IN ('shared_buffers','work_mem','max_connections',
                  'effective_cache_size','maintenance_work_mem',
                  'temp_buffers','listen_addresses') ORDER BY name;"
#    期望（setting 的单位在 unit 列，需换算后对照 low-memory.conf）：
#      shared_buffers       = 12288  (8kB 单位 → 96MB)
#      effective_cache_size = 32768  (8kB 单位 → 256MB)
#      work_mem             = 4096   (kB 单位 → 4MB)
#      maintenance_work_mem = 49152  (kB 单位 → 48MB)
#      max_connections      = 30
#      listen_addresses     = *
#    listen_addresses 若为 localhost，其他容器将连不上数据库（见 §6 第 1 条）

# --- 5.5 连接数预算没有被撑破 ---
docker exec kbsite-postgres psql -U kbsite -d kbsite -c \
  "SELECT count(*) AS used, (SELECT setting::int FROM pg_settings
    WHERE name='max_connections') AS max FROM pg_stat_activity;"
#    期望：used 远小于 30（本配置下稳态约 8）
#    接近 30 说明有连接泄漏，先查是哪类连接：
docker exec kbsite-postgres psql -U kbsite -d kbsite -c \
  "SELECT application_name, state, count(*) FROM pg_stat_activity
   GROUP BY 1,2 ORDER BY 3 DESC;"

# --- 5.6 Redis 驱逐策略是 volatile-lru（不是 allkeys-lru）---
docker exec kbsite-redis redis-cli CONFIG GET maxmemory-policy
#    期望：volatile-lru
#    若为 allkeys-lru，任务队列会在内存压力下被静默丢弃

# --- 5.7 定时任务调度器真的在运行 ---
docker logs kbsite-beat --tail 20
#    期望：看到 beat 启动与调度信息，无 Traceback
#    这一条不可跳过：调度器不工作时不会有任何报错，只会"任务再也不执行了"

# --- 5.8 应用健康检查 ---
docker exec kbsite-app curl -fsS http://127.0.0.1:8000/health
#    期望：正常返回，数据库与缓存均为可达

# --- 5.9 nginx 工作进程确实只有 1 个 ---
docker exec kbsite-nginx ps -eo args | grep -c "nginx: worker process"
#    期望：1（默认配置下实测为 8）
```

### 长期观察

```bash
# 每天扫一眼：有没有容器在悄悄增长
docker stats --no-stream --format "table {{.Name}}\t{{.MemUsage}}\t{{.MemPerc}}"

# 有没有容器被 OOM 杀过（这条最重要，且容易被忽略）
docker ps -a --format "{{.Names}}: {{.Status}}" | grep -i restart
docker inspect --format '{{.State.OOMKilled}} {{.RestartCount}}' kbsite-app
docker inspect --format '{{.State.OOMKilled}} {{.RestartCount}}' kbsite-worker
#    期望：OOMKilled 为 false，RestartCount 不持续增长

# 内核层面的 OOM 记录
sudo dmesg | grep -i "killed process" | tail -20
```

**某个容器反复重启 = 它在撞自己的上限。** 正确做法是调高那一个容器的上限、同时调低
另一个的，而不是把所有上限一起调高——总量才是约束。

---

## 6. 三个已实测验证的陷阱

这三条都是实际踩到并验证过的，不是理论提醒。

### 6.1 数据库配置文件会顶掉镜像默认配置，必须自己声明监听地址

低内存档用 `-c config_file=/etc/postgresql/low-memory.conf` 加载调优参数。这会
**替换**镜像自带的 `postgresql.conf`，而不是叠加在其之上。

镜像默认配置里有 `listen_addresses = '*'`，而编译进 PostgreSQL 的默认值是
`localhost`。如果低配文件漏掉这一行，数据库就只监听容器内的回环地址：

- `docker exec ... psql` 照常工作（走 Unix socket）
- 其他容器（app / worker / beat）**全部连不上**，报"could not connect"

这个故障的迷惑性在于本地测试一切正常。`deploy/postgres/low-memory.conf` 里已显式
声明 `listen_addresses = '*'` 并注释了原因。已用两个容器实测验证跨容器 TCP 连接可用。

### 6.2 给 nginx 设工作进程数：两种显而易见的办法都不行

目标机器可能报告 8~10 个核心，`worker_processes auto` 就会启动同样数量的工作进程，
每个都持有自己的缓冲区。想收紧到 1 个，两种直觉做法**都无效**：

| 做法 | 结果 |
|---|---|
| 环境变量 `NGINX_WORKER_PROCESSES=1` | 无效。官方镜像只对 `templates/*.template` 做变量替换，`nginx.conf` 是直接挂载的，变量会以字面量形式抵达 nginx 并导致校验失败 |
| 命令行 `-g "worker_processes 1;"` | 启动失败。报 `"worker_processes" directive is duplicate`——`-g` 是与配置文件**合并**而非覆盖 |

可行做法是把工作进程声明抽成一个 include 片段，低内存档只替换那个小文件：

```
deploy/nginx/snippets/workers.conf              ← 默认档（auto）
deploy/nginx/snippets/workers-low-memory.conf   ← 低内存档（1）
```

已实测：默认档启动 **8** 个工作进程，替换片段后启动 **1** 个。挂载顺序也验证过——
Docker 按路径由浅到深应用挂载，所以先挂 `snippets` 目录、再把单个文件盖到目录内的
某个路径上是可行的，`nginx.conf` 无需改动。

### 6.3 entrypoint.sh 是烘焙进镜像的，改完必须重建

这是本配置唯一的**静默故障陷阱**，也是最需要记住的一条。

`backend/Dockerfile` 用 `COPY . .` 把 `entrypoint.sh` 打进镜像，而 compose 只挂载了
`app/`、`alembic/`、`tests/`、`scripts/` 四个目录——**不包括 entrypoint.sh**。实测
证据：文件已改到 5044 字节，容器内仍是 2918 字节、日期为改动之前。

后果：任何写在 `entrypoint.sh` 里的新行为，在**重建镜像之前都不存在**。

正因如此，低内存档**刻意不合并** beat 到 worker。合并能省约 71MB，但它依赖新的
`entrypoint.sh`；如果应用了低内存档却没重建镜像，就会出现：beat 服务被关掉、内嵌
beat 又不存在 → **所有定时任务永久停摆，且没有任何报错**。用 71MB 换这个风险不值得。

`entrypoint.sh` 现在支持 `CELERY_EMBED_BEAT=true` 来合并（已实测参数拼接正确，默认
关闭时行为与改动前完全一致）。想在重建镜像后启用：

```yaml
# worker 服务下
environment:
  CELERY_EMBED_BEAT: "true"
# 同时给 beat 服务加上
profiles: ["with-beat"]
```

启用后必须验证，这是唯一的证据：

```bash
docker logs kbsite-worker | grep embed_beat
#    期望：starting celery worker (pool=prefork concurrency=1 embed_beat=true)
```

### 附带一条：worker 上的 `DB_POOL_SIZE` 是无效配置

worker 与 beat 会从 `env_file` 继承 `DB_POOL_SIZE=10` / `DB_MAX_OVERFLOW=20`。这两个
值在任务进程里**不起作用**——已核实 `app/tasks/` 下没有任何模块导入 `app.db`，任务只用
`celery_app.py` 里独立构建的任务引擎（由 `TASK_DB_POOL_SIZE` / `TASK_DB_MAX_OVERFLOW`
控制）。

所以在 worker 上调 `DB_POOL_SIZE` 不会有任何效果。连接数预算见
`deploy/postgres/low-memory.conf` 里的算术。

---

## 7. 前端服务已可构建

`deploy/docker-compose.yml` 里的 `frontend` 服务构建上下文为 `../frontend`，仓库中
**已存在 `frontend/Dockerfile`**：两阶段构建（Node 打包 SPA → 官方 `nginx:alpine`
静态托管），运行镜像只含 `dist` 产物、不含 `node_modules`。`frontend/package-lock.json`
与 `npm ci` 配套，构建可复现；本地 `npm run build`（内含 `vue-tsc` 类型检查）通过。

低内存档为 frontend 设了 64MB 上限。**它没有、也不需要为该服务配置任何卷挂载**：
`frontend/nginx.conf` 由 Dockerfile `COPY` 烘焙进镜像，且已固定 `worker_processes 1`
（纯静态文件服务，多 worker 只增内存不增吞吐），所以不像边缘 nginx 那样需要用
`workers-low-memory.conf` 片段去覆盖工作进程数。

一个容易踩的点：上游端口是 **8080 而非 80**。镜像以 uid 10001 非 root 运行，绑定
非特权端口（见 `frontend/nginx.conf` 头部说明）。`deploy/nginx/nginx.conf` 的
`upstream kb_frontend`、compose 的 `expose` 与该配置的 `listen` 三处必须一致，当前均为
8080——改任何一处都要同步另两处，否则边缘 nginx 解析不到上游会直接退出。

---

## 8. 已知内存风险点（代码层，尚未全部修复）

以下问题经代码审查确认存在，按严重程度排序。**已修复的会标注**。

| 状态 | 位置 | 问题 |
|---|---|---|
| ✅ 已修 | `services/audit_query.py` | 审计导出原先 `scalars().all()` + 拼巨型字符串。审计日志永久保留，无过滤条件的导出在 2GB 主机上是 OOM 事件。现已改为流式生成器 + 5 万行上限，超限显式提示 |
| ✅ 已修 | `api/v1/assets.py` | 附件下载原先整体读入内存（上限 200MB/次）。现优先用 `FileResponse` 从磁盘分块下发，保留 Content-Length 以显示下载进度 |
| ✅ 已修 | `services/import_service.py` | 导入逐文件 `f.read()` 整体读入（单文件上限 50MB）。现在算完 sha256、解码文本并记录长度后**立即 `del raw_bytes`** 释放字节缓冲，使其不在整个"解析入库"期间常驻 worker 堆。对外行为不变（校验和/正文/文件大小三项取值一致）；峰值从"字节+文本+解析结构同时存在"降到"文本+解析结构" |
| ✅ 已修 | `tasks/index_tasks.py` | 重建搜索索引原先对全表执行**单事务** `UPDATE ... SET body=body`（借此触发 STORED 生成列 `search_vector` 重算）。因每行都会被完整重写，单事务使 WAL 峰值随行数线性增长，并对整表持锁到结束——打在仅 384MB 上限的数据库上。现改为按主键 keyset **分批提交**（每批 200 行），WAL 峰值降为常量，批间释放行锁不阻塞普通读写。幂等性与 `reindexed_count` 返回不变 |
| ✅ 已修 | `services/property_service.py` | 重算属性原先一次性把全库 `Frontmatter`（含 JSONB `data`）`.all()` 进 Python 列表再遍历，堆占用随语料规模增长。现改为按 `Node.id` keyset **分批**（每批 200 行），把峰值降为常量；用独立 ID 游标也规避了"边遍历边经同一会话写入"的并发陷阱。返回契约 `{"nodes", "properties"}` 与 `.base` 结构键排除规则不变 |
| ⬜ 不改 | `services/content.py` | `_visible_ids` 只 `select` 节点 id 加 `visible_scope`/`visible_user_ids` 两个小列——**不含正文**，单条开销是 UUID 加一个短 JSON，而非文档体。它是标签云与图谱的高频读路径，压力要上万节点才显现，远超单操作者知识库规模；改成 SQL 侧聚合会让"users 白名单成员判定"逻辑复杂化，回归风险高、收益低。故保留，据实记录而非列为待修 |
| ⬜ 不改 | `tasks/maintenance_tasks.py` | `cancel_stale_orders` 全量加载积压订单，但订单 ORM 对象很小（每条数百字节，非文档体），数千条也就数 MB。真正的成本在**单事务**而非内存，而"整批要么全取消要么全回滚"是刻意的正确性语义——分批会破坏它。故保留 |

**已核实为不存在风险、因此未改动的**：`storage/local.py` 的 `put` 方法虽然整体读入
内存，但全仓无任何调用方（只有下载路径用 `get`），属于死代码路径。

---

## 8.1 免费/付费分类 + 排队时优先付费（已实施）

站主要求「接入 API 时分免费模型/付费模型；有请求排队时优先接入 DeepSeek，加快
响应」。分类是通道属性：`model_channels.tier`（`free`/`paid`，迁移 0019），在后台
**新增通道时**选定，列表里有「分类」列。既有通道升级后默认 `free`；站主的 DeepSeek
通道已标记 `paid`。

分配规则落在 `app/services/ai_gateway/routing.py` 的 `rank_candidates`，是**所有**
AI 功能（普通问答、费曼、命题）的唯一通道选择入口，所以一处改动即全覆盖。

**改动前的问题**：排序键里「模型偏好等级」压过「拥堵度」，所以一条**满载**的免费
GLM 通道仍排在空闲的 DeepSeek 之前。而满载意味着请求要挂在它的队列上等
（`ai_queue_wait_seconds` 默认 **30 秒**），等预算耗尽才轮到 DeepSeek —— 那条通道
从第一秒起就接得下。用户白等半分钟，纯粹是排序造成的。

**改动后的规则（条件性，不是把付费放首位）**：

| 情形 | 走哪条 | 为什么 |
|---|---|---|
| 免费通道有空位 | **免费通道** | 成本取向不变，不无谓花钱 |
| 免费全满载 + 付费有空位 | **付费提前** | 这就是站主要的「排队时优先」 |
| 两者都满载 | 仍按原偏好 | 提前只是换个地方排队，白花钱 |
| 付费没配 Key / 已熔断 | 不参与提前 | 空 Key 请求必失败并把自己熔断 |

分类以通道行的 `tier` 为准，不按模型名认付费：将来新增的付费模型（A13「加一行只是
扩容」）同样享受排队提前；被标成免费的 DeepSeek 行（如赠送额度）则按免费对待。

判定用 `拥堵度 >= 1`（真满载）而不是 `> 0`（有点忙）：否则一个在途请求就切付费，
免费通道的并发额度几乎永远用不上。

**A11 与 I16 未被违反**：偏好表仍写死在代码里、没有新增后台可配项。新增的 `tier`
是通道注册数据（和 weight、上游并发同类），在新增通道时填一次，不是路由配置开关。

**验证**：排序门禁 9 条 + 分类门禁 5 条（含「都空闲仍走免费」「都满载不提前」
「空 Key 不提前」「已熔断不提前」「有点忙不算排队」「未知付费模型也提前」
「标免费的 DeepSeek 不提前」等正对照），迁移一致性门禁通过。变异测试确认检测力：
无条件提前 → 3 条红；满载判定放宽成「有点忙」→ 1 条红；忽略分类 → 1 条红。

---

## 9. 需要调大时怎么办

顺序很重要——反过来做会先撞上数据库连接数。

1. **加内存上限**：只调真正撞上限的那一个容器（用 §5 的长期观察命令确认是哪个）
2. **加并发**：`UVICORN_WORKERS` 或 `CELERY_CONCURRENCY`。但**每加一个进程，就要同步
   重算连接数预算**：

   ```
   uvicorn 进程数 × (DB_POOL_SIZE + DB_MAX_OVERFLOW)
   + celery 子进程数 × (TASK_DB_POOL_SIZE + TASK_DB_MAX_OVERFLOW)
   + 迁移/脚本/运维会话若干
   必须 < max_connections (30)
   ```

   超过就会看到 `FATAL: too many connections`。要同时提高并发和连接数，必须连带调整
   `low-memory.conf` 里的 `max_connections` 与数据库容器的内存上限——连接数 ×
   `work_mem` 是随连接数线性增长的那一项，也是最容易把容器撑爆的一项。

3. **加 Swap**：最便宜的缓冲，见 §3

---

## 附：本文档中数字的来源

为避免后续维护者误判哪些是实测、哪些是推算：

**实测值**（在真实容器内取得）：
- 容器空闲占用：`docker stats`（postgres 69MB / app 210MB 双 worker / redis 9MB / nginx 15MB）
- 进程内存地板：容器内 `resource.getrusage().ru_maxrss`（裸 Python 11MB，导入 celery+tasks 后 71MB）
- PostgreSQL 16.15 默认参数：`SHOW` 命令
- 低配参数注入生效：一次性隔离容器 + 第二个容器验证跨容器 TCP 连接
- nginx 工作进程数：默认档 8 个 vs 低配档 1 个
- `pids_limit` 顶层写法在 Compose v5.5.1 下校验失败，`deploy.resources.limits.pids` 可用
- entrypoint.sh 未被挂载：容器内 2918 字节 / 9 月 27 日 vs 仓库 5044 字节
- entrypoint 参数拼接：四种环境变量组合下的实际 argv 均已打印验证

**推算值**：各容器空闲占用（由实测基线 × 进程数得出）、最坏情况内存合计。
