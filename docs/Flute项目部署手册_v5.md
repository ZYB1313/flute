# Flute 项目部署手册 v5

**目标：新代码覆盖全部旧代码 · 数据库与附件一条不丢 · HTTPS 不再被搞坏 · 前端真的渲染**

> 适用：2GB 内存生产服务器（`/opt/mywebsite`），域名 `flutekb.cn`。
> 本手册替代 v4。所有命令按顺序整段复制粘贴即可，每步都写了「看到什么才算对」。
> 验收不靠肉眼，靠 `scripts/check_deploy.sh`：**退出码 0 才算部署成功**。
> 结构：第 0 部分（开发机 commit+push）**每轮新版本必做**；第三部分（服务器流程）每轮必做；
> 第四部分（签证书）仅全新服务器/证书丢失时做。

---

## 〇、先看懂：v4 昨天为什么把 HTTPS 搞坏、又 404 / 502 / 白屏

| # | v4 的坑 | 后果 | v5 的对策 |
|---|---|---|---|
| 1 | **修复没推上 GitHub 就在服务器 `git reset --hard`**。reset 只认 origin/main，服务器上手改的 compose/tls.conf 全部被打回旧版 | HTTPS 当场坏 | 第 0 部分先在开发机 commit+push，服务器只拉已验证的仓库版本 |
| 2 | **只用一个 compose 文件**。2GB 机器必须叠低内存档，而低内存档会**整体替换** nginx 的 volumes 列表——旧仓库的低内存档里**没有证书挂载** | 叠档=证书丢失→nginx 拒启；不叠档=内存超限→容器被杀→502 | 两档一起用；两档的证书挂载都已固化进仓库；脚本两档都查 |
| 3 | **从不跑数据库迁移**。新代码的表/列在旧库里不存在 | 接口 500/404、前端拿不到数据白屏 | 第 8 步一次性迁移容器，迁移前后逐表对账 |
| 4 | **重建镜像后不重启 nginx**。nginx 缓存旧容器 IP | 全站 502 | 第 9 步强制 `restart nginx` |
| 5 | 备份用 plain SQL 且不验证可还原性；`scripts/backup.sh` 默认指向 core 栈的卷名，在生产栈上静默跳过附件备份 | 真出事时备份救不回来 | 第 3 步用 custom 格式 + `pg_restore --list` 验证 + 显式指定生产卷名 |
| 6 | v4「可选进阶」引用了不存在的 `snippets/lb-site.conf` | 照做必坏 | **整节作废，永远不要做** |
| 7 | 管理员邮箱写错（`zhangyibo1820768@admin.com`） | 验收时误判登录坏了 | 正确邮箱见第 11 步 |
| 8 | **reset 只覆盖被跟踪文件**：v4 第七节留在服务器的未跟踪 `tls.conf.template` 不被 reset 清除，每次启动被渲染成坏配置 | nginx 崩溃循环、全站打不开（2026-12-03 实测） | 第 6 步检查 templates/ 与 `git status --short deploy/`；发现即移走 |

**一句话总纲：服务器上的任何手改都是临时的，只有推进 GitHub 的配置才是永久的。**

---

## 一、红线（背下来，违反任何一条都可能丢数据）

1. 永不执行 `docker compose down -v`（删数据卷，库全没）。本手册全程**不用 down**。
2. 永不用 `git clean -f -d`（删未跟踪文件）。
3. 永不改 compose 项目名（数据卷按项目名 `kb-site` 归属，改名=换了一套空卷）。
4. `up` 必须带 `--build`（完整栈不挂载源码，不重建镜像新代码就不生效）。
5. 两个 `-f` 必须一起出现（基础栈 + 低内存档），`--env-file .env` 必须带。
6. 备份没验证可读之前，不准动代码。
7. 部署成功的唯一标准：`bash scripts/check_deploy.sh` 退出码 0。
8. v4 手册第七节「模板化进阶」**作废**，不要执行。

---

## 二、第 0 部分：开发机提交并推送（Windows PowerShell，**每轮新版本都要做**）

> 目的：让 GitHub 上的代码 = 你想部署的代码。服务器 `git reset --hard` 只认 origin/main，
> **没推上去的改动，服务器永远拿不到；服务器上手改的配置，reset 一律抹掉**。
> 所以每一轮新代码（哪怕只改一行）都必须先走完本部分，再上服务器。
>
> 历史说明：2026-12-02 的「首页白屏修复 + HTTPS 固化 + 验收脚本」已由开发助理
> 提交并推送（提交 `3479181`）。**那一批不需要你再手动 add/commit**；
> 下面这套通用命令是给以后每一轮用的。

打开 PowerShell，逐行执行：

```powershell
cd C:\kb-site
```

```powershell
git status --short
```

判读，三种情况：
- **一片空白**：本轮改动已经提交过了，直接跳到下面的 push 确认远端即可。
- **有 `M` / `??` 行**：这些就是本轮要提交的改动，继续往下走。
- **有 `D` 行**：说明有文件被删除或移走（比如把交付文件复制去别的文件夹）。
  **先弄清是不是你本意**；不是的话先恢复文件（`git checkout -- 文件路径`），再提交。
  2026-12-02 就发生过一次：手册文件被移走，`git add` 把「删除」提交了上去。

```powershell
git add frontend backend deploy docs scripts .env.example
```

> 这条**每轮通用，不用改**：只覆盖代码与配置目录。`.env`（真实密钥）被 gitignore
> 保护，永远不会被收进去。若本轮还改了 Makefile、README 等根目录文件，
> 照 `git status` 清单补一句 `git add 文件名` 即可。
> **不要**图省事用 `git add .` 或 `git add -A`——会把临时文件、备份一起收进仓库。

```powershell
git commit -m "本轮改动的一句话说明"
```

> 引号里换成本轮实际内容，例如 `feat: 新增XX功能` 或 `fix: 修复XX问题`。
> 若提示 `nothing to commit`：说明没有新改动，正常，直接去 push。

```powershell
git push origin main
```

判读：最后一行出现 `main -> main` 才算成功。
**若报 `Connection was reset` / `Failed to connect`**：GitHub 偶发抽风，隔几秒**重跑同一条 push** 即可（历史上重试即成功）。反复失败就换网络（手机热点）再推。

```powershell
git log origin/main --oneline -1
```

判读：显示的就是你刚提交的那条（或本轮最新一条）。**记住这个提交号，服务器第 5 步要对上。**

---

## 三、服务器日常更新流程（每次推新代码都跑这一套）

> 打开 PowerShell，SSH 进服务器后，从第 1 步开始逐段粘贴。
> 全程约 10–20 分钟（重建镜像占大头），站点中断窗口在第 9 步，约 1–2 分钟。

### 第 1 步：SSH 登录并进目录

```powershell
ssh root@你的服务器IP
```

登录后（以下全部在服务器 bash 里执行）：

```bash
cd /opt/mywebsite
```

> 目录不是 `/opt/mywebsite`？用 `docker inspect kbsite-app --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}'` 查出真实目录，替换本手册所有 `/opt/mywebsite`。

### 第 2 步：部署前体检（当前是好的，备份才有价值）

```bash
bash scripts/check_deploy.sh
```

判读：末尾 `失败: 0` 才继续。有 `[FAIL]` 先按第六节速查表修好再更新。

**若报 `No such file or directory`**：正常现象，不是故障——验收脚本随新代码进仓库，
服务器还停在旧提交上（首轮部署，或上一轮没走完第 5 步）就会这样。
**不要卡在这里**，用下面 4 条替代体检，全过就直接进第 3 步（脚本会在第 5 步拉完代码后自动到位，第 12 步照常验收）：

```bash
docker ps --format '{{.Names}}: {{.Status}}'
```

判读：kbsite-app / kbsite-nginx / kbsite-frontend / kbsite-postgres / kbsite-redis 都在且 Up（healthy）。

```bash
docker exec kbsite-postgres psql -U kbsite -d kbsite -t -c "SELECT COUNT(*) FROM users;"
```

判读：输出一个数字（数据还在）。

```bash
curl -sk -o /dev/null -w '%{http_code}\n' https://127.0.0.1/nginx-health
```

判读：输出 `200`（HTTPS 当前是通的）。

```bash
docker exec kbsite-nginx nginx -t
```

判读：`test is successful`。

> 若替代体检发现站点当前就是坏的（容器没起 / HTTPS 不通）：备份仍照做（坏状态也要留底），
> 然后继续走完全流程——新代码 + 迁移 + 重建往往正是修复本身；走完第 12 步仍红再按第六节对症处理。

### 第 3 步：备份数据库 + 附件 + 配置（三重，全部验证）

```bash
mkdir -p /opt/backups
```

```bash
docker exec kbsite-postgres pg_dump -U kbsite -d kbsite --format=custom --compress=6 --no-owner --no-privileges > /opt/backups/db_$(date +%Y%m%d_%H%M%S).dump
```

```bash
ls -lh /opt/backups/db_*.dump | tail -1
```

判读：最新文件大小**不是 0**。

```bash
docker exec -i kbsite-postgres pg_restore --list < $(ls -t /opt/backups/db_*.dump | head -1) | head -5
```

判读：能列出 TOC 条目（证明备份**可还原**，不是半截文件）。报错就重跑上面的 pg_dump，不准往下走。

```bash
ATTACH_VOL=$(docker inspect kbsite-app --format '{{range .Mounts}}{{if eq .Destination "/data/storage"}}{{.Name}}{{end}}{{end}}')
echo "附件卷: $ATTACH_VOL"
```

判读：输出形如 `kb-site_attachments`。**不是空**才继续（空=查错容器，停下来核对）。

```bash
docker run --rm -v "$ATTACH_VOL":/source:ro -v /opt/backups:/backup alpine:3 tar -czf /backup/files_$(date +%Y%m%d_%H%M%S).tar.gz -C /source .
```

```bash
tar czf /opt/backups/config_$(date +%Y%m%d_%H%M%S).tar.gz deploy .env
```

```bash
ls -lh /opt/backups/ | tail -4
```

判读：db / files / config 三个新文件都在，大小非 0。

### 第 4 步：记录部署前数据基线（部署后对账用）

```bash
docker exec kbsite-postgres psql -U kbsite -d kbsite -At -c "SELECT relname || '=' || n_live_tup FROM pg_stat_user_tables ORDER BY relname;" > /opt/backups/rowcount_before.txt
cat /opt/backups/rowcount_before.txt
```

判读：能看到 `users=N`、`nodes=N` 等。**记住 users 和 nodes 的数字。**

### 第 5 步：拉取新代码（reset 覆盖全部旧代码，数据卷不受影响）

```bash
git fetch origin
```

```bash
git log HEAD..origin/main --oneline
```

判读：看清这次会带来哪些提交（应包含第 0 部分那条 fix）。

```bash
git reset --hard origin/main
```

```bash
git log -1 --oneline
```

判读：**与开发机第 0 部分最后看到的提交号一致**（若之后开发机又推过新提交，
以 `git log HEAD..origin/main --oneline` 预览里最新那条为准——关键是预览里
**包含**你本轮那条提交）。对不上=拉错了，停下来核对，不要往下走。

> 为什么敢 reset：数据库在命名卷、附件在命名卷、`.env` 被 gitignore、证书在宿主机 `/etc/letsencrypt`——这四样都不在 git 工作区里，reset 动不到它们。被覆盖的只有代码和仓库内配置，而这正是「覆盖全部旧代码」的目标。

### 第 6 步：30 秒内容级校验（防 origin/main 又是坏的）

```bash
grep -E '^\s*-\s*/etc/letsencrypt:/etc/letsencrypt:ro' deploy/docker-compose.yml deploy/docker-compose.low-memory.yml
```

判读：**两个文件各输出一行**不带 `#` 的挂载。少一个=仓库版本有问题，立刻走第五节回滚，不要往下走。

```bash
grep -A1 'location / {' deploy/nginx/templates/app.conf.template
test -f deploy/nginx/servers/tls.conf && echo "tls.conf OK"
test -f .env && echo ".env OK"
grep -E '^NGINX_SERVER_NAME=' .env
```

判读：`location / {` 下一行是 `return 301 https://$host$request_uri;`（**301 必须在 location 内**；
server 级 return 会连健康检查一起跳走，nginx 永远 unhealthy）、两个 OK、
`NGINX_SERVER_NAME=flutekb.cn`（必须与证书目录名一致；若是 localhost 或 www 前缀，先改 `.env` 再继续）。

```bash
ls deploy/nginx/templates/
git status --short deploy/
```

判读：templates/ 里**只能有 `app.conf.template`**；`git status --short deploy/` 应无输出。
若出现 `tls.conf.template`：那是 v4 第七节「模板化进阶」的遗留物。**未跟踪文件 reset 删不掉**，
镜像启动时会把它渲染成一份引用未定义变量的 `conf.d/tls.conf`，nginx 启动即崩
（日志特征：`unknown "nginx_domain" variable`，80/443 无监听）。移走并重建：

```bash
mkdir -p /opt/backups/stray && mv deploy/nginx/templates/tls.conf.template /opt/backups/stray/
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.low-memory.yml --env-file .env up -d --force-recreate nginx
```

`git status` 里的其它 `??` 行同理：服务器上手改/遗留的未跟踪文件都是隐患，逐个核对来源，
该固化的固化（第 0 部分）、该移走的移走，不要留着。

### 第 7 步：校验 compose 合并配置

```bash
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.low-memory.yml --env-file .env config -q && echo "compose 合并语法 OK"
```

判读：必须显示 `compose 合并语法 OK`。

### 第 8 步：重建镜像（数据卷不动，站点此时仍在线）

```bash
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.low-memory.yml --env-file .env build app worker worker-selfbuild beat frontend
```

判读：五个镜像全部构建成功（末尾无 ERROR）。这一步只是造镜像，**不重启任何容器**，旧站点继续服务。

> **构建失败报网络错**（拉不到基础镜像/pip/npm 超时）：服务器到 Docker Hub 偶发不通。镜像本地已有缓存时重试通常能过；反复失败等几分钟再重试同一条命令。**不要**为了绕过而删镜像或删卷。
> **磁盘不足**：`docker builder prune -f` 只清构建缓存（安全），然后重试。**绝不** `volume prune`。

### 第 9 步：数据库迁移（一次性容器，服务不停）

```bash
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.low-memory.yml --env-file .env run --rm app migrate
```

判读：输出 `Running upgrade ... -> 0033_ai_content_admin`（或已是 head 则无升级动作），无 ERROR。
迁移只加表/列，不动已有数据。新镜像里的 alembic 会把库升到代码要求的版本——**v4 缺的就是这一步，404/500 的根源**。

### 第 10 步：切换全部容器到新镜像 + 重启 nginx

```bash
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.low-memory.yml --env-file .env up -d --force-recreate
```

判读：所有容器 Recreated/Started，无 ERROR。

```bash
docker restart kbsite-nginx
```

> 为什么必须重启 nginx：重建后的容器换了 IP，nginx 可能缓存旧上游地址，不重启就全站 502。这是实测踩过的坑，不是可选动作。

```bash
sleep 45
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.low-memory.yml --env-file .env ps
```

判读：8 个容器全部 `Up`，app/nginx/frontend/postgres/redis 显示 `(healthy)`（worker/beat 无健康检查属正常）。有 `Restarting` 的容器看第六节速查表。

### 第 11 步：数据对账（一条都不能少）

```bash
docker exec kbsite-postgres psql -U kbsite -d kbsite -At -c "SELECT relname || '=' || n_live_tup FROM pg_stat_user_tables ORDER BY relname;" > /opt/backups/rowcount_after.txt
diff /opt/backups/rowcount_before.txt /opt/backups/rowcount_after.txt
```

判读：`users`、`nodes`、`spaces`、`licenses` 等核心表数字**与第 4 步一致**（新增表出现属正常；访问日志类小表波动属正常）。核心表数字变少=立刻停，走第六节速查表。

### 第 12 步：验收（唯一判决）

```bash
bash scripts/check_deploy.sh
```

判读：末尾 `通过: N 失败: 0`，退出码 0。脚本覆盖：证书与两档挂载、容器内可见性、nginx -t、80→301、域名真实 HTTPS、**宣传首页 / 200 + /app SPA 壳与主 JS 资源 200（防白屏/旧缓存；根路径按设计是宣传页，SPA 壳在 /app）**、公开 API 200（防 502/404）、users 表可查、**迁移版本=代码 head**。

有 `[FAIL]`：按第六节速查表对症处理，修完重跑本脚本。**不要凭感觉宣布成功。**

### 第 13 步：浏览器最终确认

1. 打开 `https://flutekb.cn` —— 绿锁、宣传首页正常。
2. 打开 `https://flutekb.cn/app` —— 登录页正常渲染（不白屏）。
3. 用站主读者账号 `1820768@qq.com` 登录 —— 首页书目正常显示。
4. 管理员后台 `https://flutekb.cn/admin/login`，账号 `zhangyiboflute1820768@admin.com`（**注意是 zhangyiboflute，v4 写错了**）能登录。
5. 若页面显示旧内容：`Ctrl+F5` 强制刷新一次（首页本身 no-cache，正常不会发生）。

**全部通过 = 本次部署完成。**

---

## 四、首次使用 / 证书丢了怎么办（一次性）

正常更新不需要本节。只有「全新服务器」或「证书目录不存在」时才做：

```bash
ls /etc/letsencrypt/live/flutekb.cn/
```

有 fullchain.pem / privkey.pem 就跳过本节。没有则：

```bash
docker run --rm -v /etc/letsencrypt:/etc/letsencrypt -v /opt/mywebsite/deploy/certbot/www:/var/www/certbot certbot/certbot certonly --webroot -w /var/www/certbot --email 你的邮箱 -d flutekb.cn --agree-tos --no-eff-email
```

> 前提：80 端口对公网开放、域名 A 记录已指向本机、nginx 已在跑（ACME 路径由 :80 块提供，301 不影响它）。若 nginx 因缺证书起不来，先临时把 `deploy/nginx/servers/tls.conf` 改名为 `tls.conf.bak` 并把模板 :80 块的 `return 301 ...` 换回 `include /etc/nginx/snippets/kb-site.conf;`，`up -d nginx` 后再签证书，签完改回来（改完记得 commit+push，否则下次 reset 又丢）。

续期（证书 90 天有效期，建议加 cron，一次即可）：

```bash
crontab -l 2>/dev/null; echo '17 3 * * * docker run --rm -v /etc/letsencrypt:/etc/letsencrypt -v /opt/mywebsite/deploy/certbot/www:/var/www/certbot certbot/certbot renew --webroot -w /var/www/certbot --quiet && docker restart kbsite-nginx >> /var/log/certbot-renew.log 2>&1' | crontab -
```

---

## 五、回滚方案（验收失败时）

### 5.1 配置被 reset 打回坏版本 / 新配置有问题

```bash
cd /opt/mywebsite
tar xzf $(ls -t /opt/backups/config_*.tar.gz | head -1) -C /opt/mywebsite
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.low-memory.yml --env-file .env up -d --force-recreate
docker restart kbsite-nginx
bash scripts/check_deploy.sh
```

> 回滚只是止血。修好后必须把正确配置 commit+push（第 0 部分），否则下次更新还会坏。

### 5.2 代码要回退到上一版

```bash
git log --oneline -5
git reset --hard 上一个好的提交号
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.low-memory.yml --env-file .env build app worker worker-selfbuild beat frontend
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.low-memory.yml --env-file .env up -d --force-recreate
docker restart kbsite-nginx
bash scripts/check_deploy.sh
```

> 注意：若第 9 步已跑过新迁移，回退代码后**库结构比旧代码新**——旧代码通常兼容（迁移只加不改），但不要再跑 downgrade。拿不准就停在 5.1 并找开发支持。

### 5.3 数据库要回滚（最后手段，会丢备份点之后的新数据，先想清楚）

```bash
docker exec -i kbsite-postgres pg_restore -U kbsite -d kbsite --clean --if-exists --no-owner < $(ls -t /opt/backups/db_*.dump | head -1)
docker restart kbsite-app kbsite-worker kbsite-worker-selfbuild
bash scripts/check_deploy.sh
```

---

## 六、症状速查表（昨天那四种病，对着治）

| 症状 | 最可能原因 | 一条命令定位 | 处理 |
|---|---|---|---|
| HTTPS 坏 / nginx 起不来 | 某一档 compose 缺证书挂载；或证书目录名与域名不符 | `docker logs kbsite-nginx --tail 30` 看 `cannot load certificate` | 第 6 步两条 grep；缺挂载=仓库版本坏，走 5.1 回滚并补推 |
| 全站 502 | nginx 缓存旧上游 IP；或 app 没起来 | `docker ps` 看 app 状态；`docker logs kbsite-app --tail 30` | `docker restart kbsite-nginx`；app 异常看日志 |
| 接口 404 / 500 | 迁移没跑，新表不存在 | `docker exec kbsite-app sh -c 'cd /app && alembic current'` 对比 `alembic heads` | 重跑第 9 步迁移 |
| 前端白屏 / 旧页面 | 旧 bundle 缓存；或接口 data:null（旧代码缺陷） | 验收脚本第 9、10 节；浏览器 F12 看控制台 | Ctrl+F5；确认第 5 步提交号含首页修复；接口 500 按上一行治 |
| 容器反复 Restarting | 内存超限（没叠低内存档）或配置错 | `docker logs 容器名 --tail 30`；`docker inspect 容器名 --format '{{.HostConfig.Memory}}'` 应为非 0 | 确认两个 `-f` 都带了；配置错走 5.1 |
| `conflicting server name` | 手改过模板加了重复 server 块 | `docker exec kbsite-nginx nginx -t` | 恢复仓库版模板（5.1），不要在服务器手改 |
| nginx 崩溃循环 + `unknown "nginx_domain" variable` + 80/443 无监听 | templates/ 里未跟踪的 tls.conf.template（v4 第七节遗留）被渲染成坏 conf | `ls deploy/nginx/templates/`；`docker logs kbsite-nginx --tail 40` | 第 6 步的 mv 移走命令 + force-recreate nginx |
| nginx `Up (unhealthy)` 但站点能开 | 301 写在 server 级，运行在 location 匹配之前，吞掉 /nginx-health；healthcheck wget 跟跳 https://127.0.0.1 证书不符失败 | `curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1/nginx-health` 得 301 即中招 | 拉含 location 级 301 修复的仓库版（≥`5c1da19` 之后的提交）+ force-recreate nginx |

---

## 七、与 v4 的对照（为什么这套能稳）

- v4 赌「服务器手改的配置还在」→ v5 只信 GitHub：**一切配置以仓库为准，手改必须当场固化**。
- v4 单 compose 文件 → v5 固定两档 + `--env-file`，与 `make up-full` 完全同口径。
- v4 无迁移、无数据对账 → v5 迁移前后双份行数基线 + 脚本查迁移版本。
- v4 验收只看 HTTPS → v5 验收 10 组：证书/挂载/容器/nginx/端口/域名/前端渲染/API/数据/迁移。
- v4 的 `check_https.sh` 留在服务器未跟踪 → v5 的 `scripts/check_deploy.sh` 在仓库里，reset/clean 都动不了它。

（手册结束 v5 · 2026-12-02）
