# Flute 项目服务器清理指南 v1

**目标：把服务器磁盘从高位安全降下来 · 一条数据和一份证书都不掉 · 清完能自证没清坏**

> 原配套《Flute项目部署手册_v5》与《上线操作单》已随 2026-12-18 文档清理删除；现行运维口径以本单与《项目交接总纲.md》§5B/§7 为准。本单把手册的备份/卷名/红线口径
> 填成清理场景的具体命令，从上往下整段复制粘贴即可，每步都写了「看到什么才算对」。
> 清理不靠肉眼，靠**删前校验最新备份可还原 + 删后数据/证书/站点三项复核**，全绿才算干净。
>
> 本单只**清理占用**，不改代码、不动数据库、不碰证书内容。
> 若清理动作发生在一次部署中途（比如第 8 步镜像构建报磁盘不足），只做到本文「三、回收 Docker 构建缓存」
> 即可回去继续部署，其余章节属于**独立的定期磁盘治理**。

---

## 〇、先看懂：磁盘是怎么被占满的（本次实测归因）

> 下表是在生产服务器（40G 系统盘，`/dev/vda3`）实测出来的，别照记忆估，每次都重新定位。

| # | 占用来源 | 实测体量 | 能不能清 | 怎么清 |
|---|---|---|---|---|
| 1 | **升级手工备份** `/opt/backups` 的 `db_*.dump` / `files_*.tar.gz` / `config_*.tar.gz` | 7.6G（其中附件 `files_*.tar.gz` 单份约 730MB×16 份=7.5G 是绝对大头） | **可清**，但必须留最新几份 | 见「二、清理备份积压」，用 `scripts/prune_server_backups.sh` |
| 2 | **Docker 构建缓存**（buildkit） | 10.56G（`docker system df` 显示 RECLAIMABLE） | **可清**，与镜像/数据卷无关 | `docker builder prune -f`，见「三」 |
| 3 | Docker 悬空镜像 | 约 265MB RECLAIMABLE | 谨慎可清 | 只清 `<none>`，见「三」 |
| 4 | 系统日志 `/var/log` | 约 161MB | 可选 | `journalctl --vacuum-size`，见「四」 |
| 5 | **数据卷** `kb-site_pgdata` / `kb-site_attachments` | 约 1.1G | **绝不能清** | —— 这是业务数据本体 |
| 6 | **证书** `/etc/letsencrypt` | 极小 | **绝不能动** | —— nginx 靠它，动=全站 HTTPS 挂 |

> **反直觉但关键的一点**：磁盘涨到 70%+，主因往往不是「备份」，而是 **Docker 构建缓存**。
> 光清备份能救急，但构建缓存每部署一轮都在长，两者都要治，否则下周又满。

---

## 一、红线（照抄手册，违反任何一条都可能丢数据 / 丢证书）

1. 全程**不用** `docker compose down`，更不用 `down -v`（`-v` 连数据卷一起删，库全没）。
2. 永不 `docker volume prune`、永不 `docker system prune -a`（`-a`/`volume` 会连**在用**镜像和数据卷一起删）。
3. Docker 只允许 `docker builder prune -f`（只清构建缓存，绝对安全）；悬空镜像只删 `<none>` 标签的。
4. 永不 `git clean -f -d`、永不碰 `/opt/backups/stray`、`/etc/letsencrypt`、任何 `kb-site_*` 数据卷。
5. **删任何备份之前，先校验「最新一份」备份真的能还原**；最新的都坏了就整体停手——此时旧的可能是唯一救命副本。
6. 每类备份**最新一份永不删除**（0 份备份 = 数据丢失，不是清理策略）。
7. 清理脚本 `scripts/prune_server_backups.sh` 若还没推进 GitHub，服务器下次 `git reset --hard` 后不在工作区里（见手册「手改必须当场固化」），先 `commit + push` 再长期用；应急也可临时传到 `/tmp` 跑。

---

## 二、清理备份积压（`/opt/backups`）

> 备份积压是「每次升级手工留一份、没有保留策略」造成的。清理**不要**用
> `find -mtime +N -delete` 这类一把梭——它既可能把唯一可用的旧备份删掉，
> 也校验不了备份是否损坏。统一走仓库自带的 `scripts/prune_server_backups.sh`。

### 第 1 步：确认脚本在位

```bash
cd /opt/mywebsite
test -f scripts/prune_server_backups.sh && echo "脚本 OK" || echo "脚本缺失"
```

判读：显示 `脚本 OK`。
- 若显示缺失：说明本轮还没提交这个脚本。**优先**回开发机 `git add scripts/prune_server_backups.sh && git commit && git push`，服务器 `git reset --hard origin/main` 后即到位（这才是永久的）。
- 急用时可临时上传（重启不丢，但不在 git 里）：本地执行
  ```bash
  ssh root@你的服务器IP 'cat > /tmp/prune_server_backups.sh' < scripts/prune_server_backups.sh
  ```
  后续命令里把路径从 `scripts/prune_server_backups.sh` 换成 `/tmp/prune_server_backups.sh`。

### 第 2 步：先预览，绝不直接删

```bash
KEEP=3 bash scripts/prune_server_backups.sh /opt/backups
```

判读：
- 顶部 `模式: 预览(不删除)`——默认就是预览，**不会真的删任何东西**。
- `-- 最新备份完整性校验通过 --`：脚本已实测每类最新一份可读（dump 查 PGDMP 魔数、tar 跑 `tar -tzf`）。若报「最新备份存在损坏……本次不删除任何文件」并退出码非 0，**先人工核实备份为何坏，别急着清**。
- 逐行 `WOULD_DELETE <MB> <文件>` 就是拟删清单；末尾 `预计/实际释放: N GB`。
- **看清清单**：`db_*.dump`、`files_*.tar.gz`、`config_*.tar.gz` 各只留最新几份，其余列在清单里；`MANIFEST.txt`、`rowcount_*.txt`、`stray/` **不应出现在清单里**（出现即脚本没被正确匹配，停下来核对）。

### 第 3 步：删前再手动复核一次「最新一份可还原」（双保险，对齐手册第 3 步）

```bash
NEWEST_DB="$(ls -t /opt/backups/db_*.dump | head -1)"; echo "最新库备份: $NEWEST_DB"
docker exec -i kbsite-postgres pg_restore --list < "$NEWEST_DB" | head -5
NEWEST_FILES="$(ls -t /opt/backups/files_*.tar.gz | head -1)"; echo "最新附件归档: $NEWEST_FILES"
tar -tzf "$NEWEST_FILES" | head -3
```

判读：
- `pg_restore --list` 能列出 TOC 条目（形如 `; 1234 0 0 TABLE kbsite public xxx`）——**不是** `--list` 报错或空输出。
- `tar -tzf` 能列出至少一个内部路径。
- 任一条报错：停手，说明最新备份本身有问题，先解决备份，再谈清理。

### 第 4 步：确认无误，真正删除

```bash
KEEP=3 DRY_RUN=0 bash scripts/prune_server_backups.sh /opt/backups
```

判读：
- 顶部变成 `模式: 执行删除`。
- 逐行 `DELETED <MB> <文件>`，末尾 `预计/实际释放: N GB`，最后打印「清理后磁盘」`df -h`。
- 想更保守（比如只留 2 份 dump）：`KEEP=2 DRY_RUN=0 ...`；想给小体量的 config 多留几份：加 `KEEP_CONFIG=20`（默认 10）。
- **要把旧备份先转到机器外再删**（推荐，同盘备份不算真备份）：
  ```bash
  OLD=1 OFFSITE=备份用户@备份机:/srv/kbsite KEEP=3 DRY_RUN=0 bash scripts/prune_server_backups.sh /opt/backups
  ```
  脚本会先 `rsync` 到 OFFSITE，**外拷失败就停止删除**、保留本机副本。

### 脚本参数速查

| 参数 | 默认 | 含义 |
|---|---|---|
| 位置参数 `$1` | `/opt/backups` | 要清理的目录（只扫第一层） |
| `KEEP` | `3` | 数据库 dump、附件归档**各**保留最新几份 |
| `KEEP_CONFIG` | `10` | config 归档保留份数（体积小，默认多留） |
| `DRY_RUN` | `1` | `1`=只预览，`0`=真正删除 |
| `OFFSITE` + `OLD=1` | 关 | 删除前先把旧备份 `rsync` 到此地址 |

脚本只匹配已知备份名（`db_*.dump` / `kbsite-db-*` / `files_*.tar.gz` / `kbsite-files-*` / `config_*.tar.gz` / `*.dump.part` / `*.tar.gz.part`），**其余文件与目录一律不碰**。

---

## 三、回收 Docker 构建缓存（磁盘大头，安全）

> 这一步**不碰任何镜像、容器、数据卷**，只清构建过程留下的中间缓存，是每次部署后都该顺手做的常规动作。

```bash
docker system df
```

判读：看 `Build Cache` 那行的 `RECLAIMABLE`。数值大（几个 G）就值得清。

```bash
docker builder prune -f
df -h /
```

判读：末尾打印 `Total: ...GB` 回收量；`df -h /` 的 `Use%` 明显下降。

> 如果还想再腾：只删**悬空镜像**（没有标签、没被任何容器引用的 `<none>`）：
> ```bash
> docker images -f dangling=true
> docker image prune -f          # 只删 <none>，安全
> ```
> **仍然绝不** `docker image prune -a`（会删掉当前 compose 栈依赖、只是暂时没起容器的镜像），
> **绝不** `docker volume prune`（会删 `kb-site_pgdata` / `kb-site_attachments` 等数据卷）。

---

## 四、可选：系统日志与临时残留

```bash
du -x -d1 -h / 2>/dev/null | sort -rh | head -12
```

判读：如果 `/var/log` 也成大头（通常只有百来 M，非主因），可收缩：

```bash
journalctl --disk-usage
journalctl --vacuum-size=200M
```

> 备份目录里的 `*.dump.part` / `*.tar.gz.part` 是 `backup.sh` 写失败留下的半截文件，
> 已被上面的 `prune_server_backups.sh` 一并当作垃圾清理，无需单独处理。

---

## 五、清完必做：数据 / 证书 / 站点三项复核（自证没清坏）

> 清理不是删完就完。这三项全绿，才算「安全清理」。

### 5.1 数据还在

```bash
docker exec kbsite-postgres psql -U kbsite -d kbsite -At -c "SELECT 'spaces='||count(*) FROM spaces;"
docker exec kbsite-postgres psql -U kbsite -d kbsite -At -c "SELECT 'users='||count(*) FROM users;"
```

判读：数字与清理前一致（本次实测 spaces=15、表 46 张，都应原封不动）。

### 5.2 证书没丢、没坏

```bash
ls -la /etc/letsencrypt/live/flutekb.cn/
openssl x509 -in /etc/letsencrypt/live/flutekb.cn/fullchain.pem -noout -subject -enddate
docker exec kbsite-nginx nginx -t
```

判读：`live/flutekb.cn/` 下 `cert.pem/chain.pem/fullchain.pem/privkey.pem` 四个软链都在；`notAfter` 是未来的日期；`nginx -t` 显示 `test is successful`。
（清理脚本从不进 `/etc/letsencrypt`，这一步只是留个证据。）

### 5.3 站点在线

```bash
docker ps --format '{{.Names}}\t{{.Status}}' | sort
curl -fsS -o /dev/null -w 'HTTPS=%{http_code}\n' --max-time 20 https://flutekb.cn/
```

判读：8 个 `kbsite-*` 容器全部 `Up`（app/nginx/frontend/postgres/redis 带 healthy）；HTTPS 返回 `200`。

> 有 `check_deploy.sh` 就一并跑：`bash scripts/check_deploy.sh`，末尾 `失败: 0` 是最终判决。

---

## 六、防复发（配一次，以后不再积压）

1. **给手工备份也上保留策略**：本指南第二节已把 `/opt/backups` 纳入 `prune_server_backups.sh` 的口径（dump/附件各留 3 份、config 留 10 份）。把这条加进月度例行即可。
2. **启用定时备份脚本** `scripts/backup.sh`（仓库自带：pg_dump custom + `pg_restore --list` 验证 + 附件归档 + **自带「最新 3 份 + 5GB 配额 + 磁盘≥80% 自动跳过」闸门**），并挂到 cron。示例（每天 03:17）：
   ```bash
   crontab -l 2>/dev/null; echo '17 3 * * * cd /opt/mywebsite && ./scripts/backup.sh >> /var/log/kbsite-backup.log 2>&1' | crontab -
   ```
   > 注意：`backup.sh` 产物是 `kbsite-db-*.dump` 前缀，与本节手工备份 `db_*.dump` 前缀不同，两者都能被 `prune_server_backups.sh` 识别清理。
3. **最新备份拷到机器外**：同盘备份挡不住磁盘损坏 / 勒索。用第 4 步的 `OFFSITE` 机制，或 `cron.example` 里的 rsync 行。
4. **每次部署后顺手 `docker builder prune -f`**：手册第 8 步「磁盘不足」已把这列为标准应急动作，养成例行习惯后就不会再涨到 70%+。

---

## 七、症状速查表（清理遇到意外，对着治）

| 症状 | 最可能原因 | 一条命令定位 | 处理 |
|---|---|---|---|
| 脚本报「最新备份存在损坏……不删除」 | 最新 dump/tar 本身坏了 | `docker exec -i kbsite-postgres pg_restore --list < $(ls -t /opt/backups/db_*.dump\|head -1)` | 先重跑一次 `pg_dump` 做份新的、能 `--list` 了再清；**不要绕过校验强删** |
| `df -h` 清完没怎么降 | 大头其实是 Docker 构建缓存，不是备份 | `docker system df` | 走「三」`docker builder prune -f` |
| 误担心删多了 | 想看还剩哪些备份 | `ls -lh /opt/backups/db_*.dump /opt/backups/files_*.tar.gz` | 每类应剩最新 KEEP 份；不够就立刻重跑第 3 步备份补一份 |
| 清完 HTTPS 打不开 / nginx 起不来 | 清理时误碰了证书或卷（红线本已禁止） | `docker logs kbsite-nginx --tail 30` 看 `cannot load certificate` | 若证书真没了：按手册第四节重新 `certbot certonly` 签一张，再 `docker restart kbsite-nginx` |
| `builder prune` 报找不到命令 | Docker 版本或权限 | `docker version` | 用 root；仍不行则 `docker system df` 确认后逐项 `docker image prune -f` |

---

（清理指南 v1 · 2026-12-18 · 口径原对齐《Flute项目部署手册_v5》（该手册已删除），实测数据来自 2026-12-18 生产服务器清理记录）
