# HANDOFF — P4 低内存与磁盘治理（J1–J10）
完成时间：2026-11-15

## 1. 本阶段做了什么

- 新增 `services/resource_guard.py` —— **纯函数决策层**：磁盘三线（>=70/80/90）、内存两线（<300/<150）、日志裁剪（14 天 + 3GB）、备份裁剪（3 份 + 5GB）。返回**可执行动作元组**而非描述文字。
- 新增 `services/resource_state.py` —— 测量一次、发布给热路径读。**过期失效**（300s）：守护任务挂了不该把站点永久卡在 2 并发。
- 新增 `tasks/resource_tasks.py` + beat 每 60s —— 真正执行处置：80% 清日志、90% 触发清理任务、内存降级发布。
- 新增 `services/alerting.py` —— J9 的**连续 5 分钟** 429 率 >10% 状态机（跳号重置、恢复后可再告警、不重复刷屏）+ 熔断突增独立即时触发。
- 新增 `metrics.p99_from_histogram` —— J9 要求的 P99（此前只有 P95）。
- 改 `capacity.global_valve` 加 `memory_cap` —— J7 硬降到 2，**与 A12 减半是两条独立路径**，叠加取更严。
- 改 `gateway._slots_map` —— **准入本身**也受内存上限约束（只改 global_valve 显示值等于没降级）。
- 改 `metrics.RedisUsageSink.__call__` —— 降级时整条跳过，不写 Redis。
- 新增迁移 `0015_search_path_restore.py` —— ①给 4 个检索函数 `SET search_path`（**修复备份不可恢复**，见下）；②5 张高频写表补 `fillfactor=80`（login_sessions/users/payment_orders/activation_codes/licenses）。
- 改 `postgres/low-memory.conf` —— `max_connections 40→30`、`work_mem 2MB→4MB`、`max_wal_size 256MB→512MB`。
- 改 `config.py` 连接池默认值 —— web `10+20→3+2`、task `5+10→2+1`（总和 11 ≤ 15）。
- 新增 `deploy/logrotate/kbsite` —— 全量按天/gzip/14 天，`copytruncate`（app 持有句柄）、nginx `USR1` 重开。
- 新增 `scripts/prune_logs.py` / `prune_backups.py` —— 执行 logrotate 表达不了的**总量硬上限**，复用已单测的裁剪函数。
- 改 `scripts/backup.sh` —— plain→**custom 格式**（pg_restore 读不了 plain）、份数+配额替代按天、**80% 水位闸门**、`pg_restore --list` 校验。
- 新增 `scripts/_drill_inside.sh` / `restore_drill.sh` / `_disk_gate_probe.sh` / `verify_j_gates.py`。
- **新增表 0**；新增迁移 1（改函数选项 + 表选项，无 DDL 结构变更）。

## 2. 验收门禁结果（全部实测，`verify_j_gates.py` 退出码 0）

- **门禁一 PASS** —— 在**真实 ext4 回环盘**上人为填充，df 实测 **71% / 78% / 93% / 100%**：71/78 只告警；93/100 触发 `pause_backup+purge_logs+stop_upload+trigger_cleanup`。边界另由 32 项单测钉住（磁盘 >=、内存 <，两种比较不能统一）。
- **门禁二 PASS** —— `restore_rc=0 errors=0`，**耗时 1000–2000ms**，31 表 / 2 用户 / 12 节点 / alembic 版本全部恢复。
- **门禁三 PASS** —— 真实写入 5×800MB：**4194304000 B（4.19GB）→ 2516582400 B（2.52GB）**，上限 3221225472 B（3GB）。删最旧 2 份即达标，不多删。
- **门禁四 PASS** —— 全局阀 **25 → 2**；降级时用量写入 **0 次**，健康时 **8 次**（正对照，证明不是空跑）。
- 回归：后端 **1052 passed**（此前 993，新增 59）；迁移一致性 3 passed；新增代码 ruff 全绿。

## 3. 本阶段抓出并修复的真实缺陷

**备份此前根本恢复不了。** 演练报 `function kb_is_cjk(text) does not exist`，而该函数明明已创建。逐一排除了「依赖顺序」「扩展缺失」后定位到真因：`kb_bigram_tokenize` 是 LANGUAGE sql 函数，体内**未限定 schema** 引用 `kb_is_cjk`；PostgreSQL 在 CREATE 时校验函数体，而 `pg_restore` 刻意用**空 search_path** 运行，故无论创建顺序如何都解析不到。修复是给函数加 `SET search_path = public, pg_temp`（PG 官方推荐做法）。**这个缺陷只有真跑一次恢复才会暴露**——`pg_restore --list` 查不出来。

## 4. 已知偏差与未完成

- **swap 2G / swappiness 10–20 未落地**：属宿主机内核设置，容器内无权限，且本机是 Docker Desktop（WSL2）非目标 Linux 生产机。需在真实生产机执行 `fallocate -l 2G /swapfile && mkswap && swapon` + `sysctl vm.swappiness=15`，并写入 `/etc/fstab`。**未验，不勾选**。
- **PG 配置改动未在运行栈生效**：`low-memory.conf` 已改，但当前生产栈跑的是**默认 compose**（实测 `max_connections=100`）。需以 `docker-compose.low-memory.yml` 重启才生效。文件里的值是对的，运行值不是。
- **迁移 0015 未应用到生产库**：容器内是旧镜像。已用等价 SQL 直接对生产库执行了 `ALTER FUNCTION`（这是门禁二能过的前提），但 `alembic_version` 仍是 0012。**下次部署需 `alembic upgrade head`**，届时 0013/0014/0015 会一并补上。
- **J9 告警未接通知渠道**：状态机与判定已实现并单测，但没有把 `AlertDecision.fire` 接到邮件/webhook。现有 `services/email.py` 只服务验证码。
- **J9 的 P99 未落库**：函数已实现，`channel_usage` 没有 p99 列，落库任务也未写它。
- **logrotate 未安装到宿主机**：配置文件已写好，需 `cp deploy/logrotate/kbsite /etc/logrotate.d/`。总量裁剪脚本可独立跑。
- **J4 异机上传未做**：本地 3 份 + 5GB 已实现，「更旧份传对象存储后删本地」未做。
- 门禁一的回环盘实测在**特权临时容器**内做（app 容器 uid 10001 无 CAP_SYS_ADMIN）。测的是真实文件系统真实百分比，但不是生产盘本身。

## 5. 环境事实

- 迁移 head = **0015_search_path_restore**（代码侧）；生产库实际停在 0012 + 手工 ALTER FUNCTION。
- 测试容器 `kbsite-d-pg`@55432 / `kbsite-d-rd`@56379 **本轮重建**（此前不存在，导致上一阶段后端全量卡住）。
- 生产栈七容器健康。实测 df 1%（1007G 盘，非目标 40G 机器）。
- 新增环境变量：无。新增可调项：`BACKUP_KEEP` / `BACKUP_QUOTA_GB` / `DISK_STOP_BACKUP_PCT`。

## 6. 下一阶段开工前必读

- `scripts/verify_j_gates.py` 可一键复测四门禁；`scripts/_drill_inside.sh` 单独跑恢复演练。
- **恢复演练的三个坑**（都已写进脚本注释）：①函数必须 `SET search_path`；②扩展要预建否则连锁失败；③不能用 `--exit-on-error`（"扩展已存在"会中止全局），成败按**行数**判而非退出码。
- 下一步待办：①生产机 swap + 切低内存 compose；②`alembic upgrade head`；③告警接通知；④p99 落库；⑤J4 异机上传。

## 7. 本阶段内存与磁盘影响一行结论

连接池默认 30→5、PG 连接 100→30 使最坏排序内存从 400MB 降到 120MB；日志硬上限 3GB、备份 3 份 5GB、版本 3 版共同封住磁盘增长；内存降级时 AI 并发 25→2 且用量写入归零，无常驻内存增量。