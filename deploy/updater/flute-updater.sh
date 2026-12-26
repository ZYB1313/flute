#!/usr/bin/env bash
# =====================================================================
# Flute 一键更新执行器（v4.0.1）
#
# 在服务器本机以 systemd 服务常驻运行（见 flute-updater.service，安装用
# scripts/install_updater.sh）。网站后台只能往 $DIR/requests/ 放一张「申请单」，
# 执行器读到后按《上线操作单》的流程执行，并把逐步进度写进 $DIR/state/。
#
# 安全边界（为什么这样设计）：
# * 网站容器拿不到 Docker 权限，也不能执行命令；它只能提交四种动作之一：
#   check / update / rollback / cleanup。申请单里的其他内容一律忽略。
# * 更新目标永远是 GitHub 上 origin/$BRANCH 的最新提交，申请单无法指定别的
#   地址或版本；退回永远是「上一次成功上线的版本」。
# * 红线写死：不执行 compose down、不删数据卷、不 git clean、不自动恢复数据库备份。
#
# 整个脚本包在 main 函数里、最后一行才调用：bash 会先把文件读完再执行，
# 更新过程中脚本文件被新版本替换也不会读到半截。
# =====================================================================

main() {
set -Eeuo pipefail

UPDATER_VERSION="4.0.1"
CONF="${FLUTE_UPDATER_CONF:-/etc/flute-updater.conf}"
# shellcheck disable=SC1090
[ -f "$CONF" ] && . "$CONF"

REPO="${REPO_DIR:-/opt/mywebsite}"
DIR="${FLUTE_UPDATER_DIR:-/opt/flute-updater}"
BRANCH="${BRANCH:-main}"
BACKUP_DIR="${BACKUP_DIR:-/opt/backups}"
KEEP_BACKUPS="${KEEP_BACKUPS:-5}"
MIN_FREE_GB="${MIN_FREE_GB:-5}"
TASK_WAIT_SECONDS="${TASK_WAIT_SECONDS:-600}"
LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STATE_PY="$LIB/state.py"
DRY_RUN="${FLUTE_UPDATER_DRY_RUN:-0}"
# 仅测试用：空跑时让匹配这个片段的命令（或 "health" 验收）假装失败，用来验证失败与回滚路径。
FAKE_FAIL="${FLUTE_UPDATER_FAKE_FAIL:-}"
export FLUTE_UPDATER_DIR="$DIR"

APP_SERVICES=(frontend app worker worker-selfbuild beat)
BACKEND_IMAGE="kbsite-backend"
FRONTEND_IMAGE="kbsite-frontend"

st() { python3 "$STATE_PY" "$@" || true; }

JOB_LOG=/dev/null
say() {
  local line="$*"
  printf '%s %s\n' "$(date '+%F %T')" "$line" >> "$JOB_LOG"
  st log "$line"
}

# 运行一条命令，完整输出进任务日志；DRY_RUN=1 时只记录不执行（测试用）。
run() {
  printf '%s $ %s\n' "$(date '+%F %T')" "$*" >> "$JOB_LOG"
  if [ "$DRY_RUN" = "1" ]; then
    if [ -n "$FAKE_FAIL" ] && [[ "$*" == *"$FAKE_FAIL"* ]]; then return 1; fi
    return 0
  fi
  "$@" >> "$JOB_LOG" 2>&1
}

dc() { run docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.low-memory.yml --env-file .env "$@"; }

tail_log() { tail -n 30 "$JOB_LOG" 2>/dev/null || true; }

# 步骤失败：记录错误说明，返回非零让调用方决定是否回滚。
step_fail() {
  local code="$1" key="$2" note="${3:-}"
  st step "$key" failed "$note"
  st fail "$code" "$key" "$(tail_log)"
  say "失败：$key（$code）$note"
}

# ---------------------------------------------------------------- 心跳
heartbeat() { st heartbeat "$UPDATER_VERSION"; }

# ---------------------------------------------------------------- 申请单
# 只取 action / id / requested_by 三个字段，且逐一校验格式；不合格直接丢弃。
read_request() {
  python3 - "$1" <<'PY'
import json, re, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    sys.exit(1)
action = str(data.get("action", ""))
job_id = str(data.get("id", ""))
who = re.sub(r"[^\w@.\-]", "", str(data.get("requested_by", "")))[:80]
if action not in ("check", "update", "rollback", "cleanup") or not re.fullmatch(r"[a-z0-9\-]{8,40}", job_id):
    sys.exit(1)
print(action, job_id, who or "-")
PY
}

# ---------------------------------------------------------------- 工具
free_gb() { df -Pk "$1" | awk 'NR==2 {printf "%d", $4/1024/1024}'; }

current_sha() { git -C "$REPO" rev-parse HEAD; }

fetch_origin() {
  local i
  for i in 1 2 3; do
    # 只读操作，测试空跑时也真实执行（不经过 run）。
    printf '%s $ git fetch origin %s\n' "$(date '+%F %T')" "$BRANCH" >> "$JOB_LOG"
    if timeout 180 git -C "$REPO" fetch --quiet origin "$BRANCH" >> "$JOB_LOG" 2>&1; then return 0; fi
    say "连接 GitHub 失败，第 $i 次，稍后重试…"
    sleep $((i * 10))
  done
  return 1
}

container_health() { docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$1" 2>/dev/null || echo missing; }

wait_healthy() {
  local deadline=$((SECONDS + ${1:-180}))
  if [ "$DRY_RUN" = "1" ]; then
    # 测试：FAKE_FAIL=health 时只让第一次验收失败，自动回滚后的验收照常通过。
    if [ "$FAKE_FAIL" = "health" ] && [ ! -f "$DIR/state/.fake_health_failed" ]; then
      touch "$DIR/state/.fake_health_failed"; return 1
    fi
    return 0
  fi
  while [ $SECONDS -lt $deadline ]; do
    if [ "$(container_health kbsite-app)" = "healthy" ]; then
      local code
      code=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 10 https://127.0.0.1/health 2>/dev/null || true)
      [ "$code" = "200" ] || code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 http://127.0.0.1/health 2>/dev/null || true)
      if [ "$code" = "200" ]; then return 0; fi
    fi
    sleep 5
  done
  return 1
}

row_counts() {
  # 逐表精确计数（不是 n_live_tup 估算值），用于更新前后对账。
  docker exec kbsite-postgres psql -U kbsite -d kbsite -At -c \
    "SELECT format('SELECT %L || ''='' || count(*) FROM %I.%I;', relname, schemaname, relname) FROM pg_stat_user_tables ORDER BY relname" \
    | docker exec -i kbsite-postgres psql -U kbsite -d kbsite -At
}

prune_backups() {
  local prefix
  for prefix in upd_db_ upd_files_ upd_config_ upd_rows_; do
    # shellcheck disable=SC2012
    ls -1t "$BACKUP_DIR"/${prefix}* 2>/dev/null | tail -n +$((KEEP_BACKUPS + 1)) | xargs -r rm -f --
  done
}

switch_services() {
  # 只重建程序容器；数据库和 Redis 不动（重启它们会让停机变长，也没有必要）。
  dc up -d --no-deps --force-recreate "${APP_SERVICES[@]}" || return 1
  # nginx 只在编排配置变化时才会被重建；随后重启以加载仓库里的新网关配置。
  dc up -d --no-deps nginx || return 1
  run docker restart kbsite-nginx || return 1
}

# ---------------------------------------------------------------- 动作：检查
do_check() {
  st step fetch "running"
  local cur target="" err=""
  cur=$(current_sha)
  if fetch_origin; then
    target=$(git -C "$REPO" rev-parse "origin/$BRANCH")
    if ! git -C "$REPO" merge-base --is-ancestor "$cur" "$target"; then
      err="GitHub 上的代码历史和服务器上的不一致（被改写过），一键更新会拒绝执行，请联系开发者。"
    fi
  else
    err="连不上 GitHub，过几分钟再点「检查更新」。"
  fi
  st scan "$REPO" "$cur" "$target" "$err"
  if [ -n "$err" ]; then
    step_fail "$([ -z "$target" ] && echo network || echo history)" fetch
    st finish failed "$err"
  else
    st step fetch "done"
    st finish "done" "检查完成。"
  fi
}

# ---------------------------------------------------------------- 动作：清理
do_cleanup() {
  st step cleanup "running"
  local before after
  before=$(free_gb /var/lib/docker 2>/dev/null || free_gb /)
  run docker builder prune -f || true
  run docker image prune -f || true
  after=$(free_gb /var/lib/docker 2>/dev/null || free_gb /)
  st step cleanup "done" "可用空间 ${before}GB → ${after}GB"
  st finish "done" "清理完成，可用空间 ${after}GB。"
}

# ---------------------------------------------------------------- 退回（更新失败时自动调用，也可手动）
restore_previous() {
  local prev_sha="$1" ok=0
  st step restore_images "running" 2>/dev/null || true
  for img in "$BACKEND_IMAGE" "$FRONTEND_IMAGE"; do
    run docker image inspect "$img:prev" >/dev/null 2>&1 && run docker tag "$img:prev" "$img:latest" || ok=1
  done
  st step restore_images "$([ $ok = 0 ] && echo "done" || echo "failed")"
  st step restore_code "running"
  run git -C "$REPO" reset --hard "$prev_sha" || ok=1
  st step restore_code "done"
  st step switch "running"
  switch_services || ok=1
  st step switch "done"
  st step verify "running"
  if wait_healthy 240; then st step verify "done"; else ok=1; st step verify "failed"; fi
  return $ok
}

do_rollback() {
  local prev_sha
  prev_sha=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("sha",""))' "$DIR/state/previous.json" 2>/dev/null || true)
  if [ -z "$prev_sha" ] || ! docker image inspect "$BACKEND_IMAGE:prev" >/dev/null 2>&1; then
    step_fail no_previous restore_images
    st finish failed "没有可退回的上一版本。"
    return
  fi
  st field from_sha "$(current_sha)"
  st field to_sha "$prev_sha"
  say "退回到上一版本 ${prev_sha:0:7}"
  if restore_previous "$prev_sha"; then
    st version "$prev_sha" "$(git -C "$REPO" log -1 --format=%s)" "$(git -C "$REPO" log -1 --format=%cI)"
    st finish "done" "已退回到上一版本 ${prev_sha:0:7}，数据未受影响。"
  else
    st fail rollback verify "$(tail_log)"
    st finish failed "退回过程中遇到问题，请联系技术人员。"
  fi
}

# ---------------------------------------------------------------- 动作：更新
do_update() {
  local old_sha target ts
  ts=$(date +%Y%m%d_%H%M%S)

  # ① 体检
  st step preflight "running"
  if ! docker info >/dev/null 2>&1; then step_fail docker preflight; st finish failed "Docker 未运行，未做任何改动。"; return; fi
  if [ ! -f "$REPO/.env" ] || [ ! -f "$REPO/deploy/docker-compose.yml" ]; then
    step_fail config preflight; st finish failed "配置文件缺失，未做任何改动。"; return
  fi
  local free
  free=$(free_gb /var/lib/docker 2>/dev/null || free_gb /)
  if [ "${free:-0}" -lt "$MIN_FREE_GB" ]; then
    step_fail disk preflight "可用 ${free}GB，至少需要 ${MIN_FREE_GB}GB"
    st finish failed "磁盘空间不足，未做任何改动。"; return
  fi
  if ! dc config --quiet; then step_fail config preflight "compose 配置校验失败"; st finish failed "配置有误，未做任何改动。"; return; fi
  st step preflight "done" "可用磁盘 ${free}GB"

  # ② 获取新代码信息
  st step fetch "running"
  old_sha=$(current_sha)
  if ! fetch_origin; then step_fail network fetch; st finish failed "连不上 GitHub，网站未受影响。"; return; fi
  target=$(git -C "$REPO" rev-parse "origin/$BRANCH")
  st scan "$REPO" "$old_sha" "$target" ""
  if [ "$old_sha" = "$target" ]; then
    st step fetch "done" "已经是最新版本 ${target:0:7}"
    for k in backup snapshot checkout build wait_tasks migrate switch verify; do st step "$k" skipped; done
    st finish noop "已经是最新版本，无需更新。"; return
  fi
  if ! git -C "$REPO" merge-base --is-ancestor "$old_sha" "$target"; then
    step_fail history fetch; st finish failed "代码历史不一致，已停止，网站未受影响。"; return
  fi
  st field from_sha "$old_sha"
  st field to_sha "$target"
  st step fetch "done" "${old_sha:0:7} → ${target:0:7}，共 $(git -C "$REPO" rev-list --count "$old_sha..$target") 个提交"

  # ③ 备份数据（数据库 + 附件 + 配置，数据库备份必须验证可读）
  st step backup "running"
  mkdir -p "$BACKUP_DIR"
  local db_dump="$BACKUP_DIR/upd_db_$ts.dump"
  if [ "$DRY_RUN" != "1" ]; then
    if ! docker exec kbsite-postgres pg_dump -U kbsite -d kbsite --format=custom --compress=6 --no-owner --no-privileges > "$db_dump" 2>>"$JOB_LOG" \
      || [ ! -s "$db_dump" ] \
      || ! docker exec -i kbsite-postgres pg_restore --list < "$db_dump" >/dev/null 2>>"$JOB_LOG"; then
      step_fail backup backup "数据库备份失败或无法读取"; st finish failed "备份失败，已停止，网站未受影响。"; return
    fi
    local attach_vol
    attach_vol=$(docker volume ls -q | grep -E '(^|_)attachments$' | head -1 || true)
    if [ -n "$attach_vol" ]; then
      run docker run --rm -v "$attach_vol":/source:ro -v "$BACKUP_DIR":/backup alpine:3 \
        tar -czf "/backup/upd_files_$ts.tar.gz" -C /source . \
        || { step_fail backup backup "附件备份失败"; st finish failed "备份失败，已停止，网站未受影响。"; return; }
    fi
    run tar -czf "$BACKUP_DIR/upd_config_$ts.tar.gz" -C "$REPO" deploy .env \
      || { step_fail backup backup "配置备份失败"; st finish failed "备份失败，已停止，网站未受影响。"; return; }
    row_counts > "$BACKUP_DIR/upd_rows_${ts}_before.txt" 2>>"$JOB_LOG" || true
    prune_backups
  fi
  st step backup "done" "数据库备份 $(du -h "$db_dump" 2>/dev/null | cut -f1)，已验证可读"

  # ④ 保存当前版本（镜像另存为 :prev，记录提交号）
  st step snapshot "running"
  run docker tag "$BACKEND_IMAGE:latest" "$BACKEND_IMAGE:prev"
  run docker tag "$FRONTEND_IMAGE:latest" "$FRONTEND_IMAGE:prev"
  printf '{"sha": "%s", "saved_at": "%s"}\n' "$old_sha" "$(date -Iseconds)" > "$DIR/state/previous.json"
  chmod 644 "$DIR/state/previous.json"
  st step snapshot "done" "上一版本 ${old_sha:0:7} 已保留"

  # ⑤ 下载新代码（只动受版本管理的程序文件）
  st step checkout "running"
  run git -C "$REPO" reset --hard "$target"
  st step checkout "done"

  # 从这里开始，任何失败都要把代码和镜像退回旧版。
  undo_build() {
    run docker tag "$BACKEND_IMAGE:prev" "$BACKEND_IMAGE:latest" || true
    run docker tag "$FRONTEND_IMAGE:prev" "$FRONTEND_IMAGE:latest" || true
    run git -C "$REPO" reset --hard "$old_sha" || true
  }

  # ⑥ 构建新版本（网站照常运行）
  st step build "running"
  cd "$REPO"
  export BUILD_SHA="${target:0:7}"
  # 逐个构建，不并行：2GB 服务器上前端构建一项就要 1.5GB 堆，并行会挤压正在运行的网站。
  # 后端四个服务共用同一个镜像，第一个构建完，后面三个直接命中缓存。
  local svc build_ok=1
  for svc in app worker worker-selfbuild beat frontend; do
    say "构建 $svc …"
    if ! dc build "$svc"; then build_ok=0; break; fi
  done
  if [ "$build_ok" != 1 ]; then
    local why=""
    [ "$(free_gb /var/lib/docker 2>/dev/null || free_gb /)" -lt 2 ] && why="（磁盘可能已满）"
    undo_build
    step_fail "$([ -n "$why" ] && echo disk || echo build)" build "$why"
    st finish failed "构建失败，网站仍是旧版本、正常运行。"; return
  fi
  st step build "done"

  # ⑦ 等待后台任务（最多 TASK_WAIT_SECONDS 秒；查不到就继续，任务会被重新投递）
  st step wait_tasks "running"
  local waited=0 active
  while [ "$DRY_RUN" != "1" ] && [ $waited -lt "$TASK_WAIT_SECONDS" ]; do
    active=$(docker exec kbsite-worker-selfbuild celery -A app.tasks.celery_app inspect active -j 2>/dev/null \
      | python3 -c 'import json,sys
try:
    d=json.load(sys.stdin); print(sum(len(v) for v in d.values()))
except Exception:
    print(-1)' 2>/dev/null || echo -1)
    if [ "$active" = "0" ] || [ "$active" = "-1" ]; then break; fi
    [ $((waited % 60)) -eq 0 ] && say "还有 $active 个后台任务在运行，等待中…"
    sleep 15; waited=$((waited + 15))
  done
  st step wait_tasks "done" "$([ $waited -gt 0 ] && echo "等待了 ${waited} 秒" || echo "没有进行中的任务")"

  # ⑧ 升级数据库结构（一次性容器；整体一个事务，失败自动撤销）
  st step migrate "running"
  if ! dc run --rm app migrate; then
    undo_build
    step_fail migrate migrate
    st finish failed "数据库升级失败并已撤销，网站仍是旧版本、数据完好。"; return
  fi
  st step migrate "done"

  # ⑨ 切换前先检查新网关配置；不通过就不切换
  st step switch "running"
  if [ "$DRY_RUN" != "1" ] && ! docker exec kbsite-nginx nginx -t >> "$JOB_LOG" 2>&1; then
    undo_build
    run docker exec kbsite-nginx nginx -t || true
    step_fail nginx switch
    st finish failed "网关配置检查不通过，未切换，网站仍是旧版本。"; return
  fi
  if ! switch_services; then
    say "切换出错，开始自动退回旧版本"
    st step switch "failed"
    auto_rollback "$old_sha" health; return
  fi
  st step switch "done"

  # ⑩ 验收：网站可访问 + 部署检查脚本 + 数据对账
  st step verify "running"
  if ! wait_healthy 240; then
    say "新版本验收不通过，开始自动退回旧版本"
    st step verify "failed"
    auto_rollback "$old_sha" health; return
  fi
  local note="网站访问正常"
  if [ "$DRY_RUN" != "1" ] && [ -f scripts/check_deploy.sh ]; then
    local fails
    fails=$(bash scripts/check_deploy.sh 2>&1 | tee -a "$JOB_LOG" | grep -c '\[FAIL\]' || true)
    note="$note；部署检查失败项 ${fails:-0}"
  fi
  if [ "$DRY_RUN" != "1" ]; then
    row_counts > "$BACKUP_DIR/upd_rows_${ts}_after.txt" 2>>"$JOB_LOG" || true
    local fewer
    fewer=$(python3 - "$BACKUP_DIR/upd_rows_${ts}_before.txt" "$BACKUP_DIR/upd_rows_${ts}_after.txt" <<'PY'
import sys
def load(p):
    out = {}
    for line in open(p, encoding="utf-8"):
        if "=" in line:
            k, v = line.strip().rsplit("=", 1)
            out[k] = int(v)
    return out
try:
    a, b = load(sys.argv[1]), load(sys.argv[2])
    print(", ".join(f"{k} {a[k]}→{b.get(k, 0)}" for k in a if b.get(k, 0) < a[k]))
except Exception:
    print("")
PY
)
    if [ -n "$fewer" ]; then
      note="$note；注意：以下表条数比更新前少（可能是用户在更新期间删除了内容）：$fewer"
    else
      note="$note；数据条数核对无减少"
    fi
  fi
  st step verify "done" "$note"

  st version "$target" "$(git -C "$REPO" log -1 --format=%s)" "$(git -C "$REPO" log -1 --format=%cI)"
  run docker image prune -f || true
  st finish "done" "更新成功：${old_sha:0:7} → ${target:0:7}。已打开网站的用户会收到“点击刷新”提示。"

  # 执行器自身有更新：换用新版本（systemd 会立刻按新文件重启本服务）。
  if ! cmp -s "$REPO/deploy/updater/flute-updater.sh" "$LIB/flute-updater.sh" \
     || ! cmp -s "$REPO/deploy/updater/state.py" "$LIB/state.py"; then
    say "执行器有新版本，正在换用"
    install -m 755 "$REPO/deploy/updater/flute-updater.sh" "$LIB/flute-updater.sh.new" && mv -f "$LIB/flute-updater.sh.new" "$LIB/flute-updater.sh"
    install -m 644 "$REPO/deploy/updater/state.py" "$LIB/state.py.new" && mv -f "$LIB/state.py.new" "$LIB/state.py"
    # 任务在子 shell 里跑，改不了主循环的变量；用标记文件通知主循环退出重启。
    touch "$DIR/state/.restart"
  fi
}

auto_rollback() {
  local old_sha="$1" code="$2"
  st fail "$code" "$(st get current_step)" "$(tail_log)"
  if restore_previous "$old_sha"; then
    st finish rolled_back "新版本验收不通过，已自动退回旧版本 ${old_sha:0:7}，数据完好。"
  else
    st fail rollback verify "$(tail_log)"
    st finish failed "自动退回时也遇到问题，请立即联系技术人员。"
  fi
}

# ---------------------------------------------------------------- 主循环
mkdir -p "$DIR/requests" "$DIR/state" "$DIR/logs"
exec 9>"$DIR/.lock"
if ! flock -n 9; then echo "另一个执行器实例正在运行"; exit 0; fi

RESTART_SELF=0
ONCE="${1:-}"
while true; do
  heartbeat
  req=$(ls -1tr "$DIR"/requests/*.json 2>/dev/null | head -1 || true)
  if [ -n "$req" ]; then
    if parsed=$(read_request "$req"); then
      read -r action job_id who <<<"$parsed"
      rm -f "$req"
      JOB_LOG="$DIR/logs/$job_id.log"
      : > "$JOB_LOG"; chmod 644 "$JOB_LOG"
      st begin "$job_id" "$action" "$who"
      say "开始：$action（由 $who 发起）"
      # 长任务（构建要十几分钟）期间主循环被占住，另起一个心跳，后台才不会误判执行器离线。
      # 9>&- ：心跳子进程不能继承锁文件描述符，否则任务结束后锁还会被 sleep 占住。
      ( while sleep 20; do heartbeat; done ) 9>&- &
      hb_pid=$!
      ( cd "$REPO" && "do_$action" ) || true
      kill "$hb_pid" 2>/dev/null || true
      wait "$hb_pid" 2>/dev/null || true
      # 任务中途意外退出（脚本自身出错）时，状态还停在 running：补记为失败，页面给出重试。
      if [ "$(st get state)" = "running" ]; then
        st fail unknown "$(st get current_step)" "$(tail_log)"
        st finish failed "出现未预料的错误，网站状态请看上面各步骤。"
      fi
      if [ -f "$DIR/state/.restart" ]; then rm -f "$DIR/state/.restart"; RESTART_SELF=1; fi
      # 只保留最近 30 份任务日志
      ls -1t "$DIR"/logs/*.log 2>/dev/null | tail -n +31 | xargs -r rm -f --
    else
      rm -f "$req"
    fi
  fi
  [ "$RESTART_SELF" = "1" ] && exit 0
  [ "$ONCE" = "--once" ] && exit 0
  sleep 3
done
}

main "$@"
