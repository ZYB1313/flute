#!/usr/bin/env bash
# =====================================================================
# 后台「一键清理」的服务器端（v3.7.0）
#
# 网站容器碰不到宿主机的磁盘，也不该碰得到：把 docker.sock 挂给网站，等于网站
# 被攻破就丢整台服务器。所以后台只留一张申请（检查 / 清理），由本脚本每分钟取一次，
# 做的事全部写死在下面，申请里除了编号和这两个词之外什么都不认。
#
# 清理范围与红线照《Flute项目服务器清理指南_v1》：
#   清：/opt/backups 超出保留份数的旧备份（交给 prune_server_backups.sh）、
#       Docker 构建缓存、悬空镜像、超过 200M 的系统日志。
#   绝不碰：数据卷、证书、在用镜像、/opt/backups/stray。
#   不用 docker compose down / volume prune / system prune / image prune -a。
#
# 安装（服务器上用 root 执行一次；以后本脚本有更新，再执行一次）：
#   cd /opt/mywebsite && bash scripts/disk_cleaner.sh --install
# 卸载：
#   rm -f /etc/cron.d/kbsite-cleaner && rm -rf /usr/local/lib/kbsite
# =====================================================================
set -uo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C.UTF-8

LIB=/usr/local/lib/kbsite
APP=kbsite-app
BOX=/data/storage/.ops
BACKUPS="${KBSITE_BACKUPS:-/opt/backups}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ "${1:-}" = "--install" ]; then
    set -e
    [ "$(id -u)" = 0 ] || { echo "请用 root 执行"; exit 1; }
    # 复制到 root 才能写的目录再定时执行：代码目录可能挂进容器，不能让容器改得到
    # 会以 root 身份运行的脚本。
    install -d -m 755 "$LIB"
    install -m 755 "$HERE/disk_cleaner.sh" "$HERE/prune_server_backups.sh" "$LIB/"
    printf '* * * * * root %s/disk_cleaner.sh >> /var/log/kbsite-cleaner.log 2>&1\n' "$LIB" \
        > /etc/cron.d/kbsite-cleaner
    chmod 644 /etc/cron.d/kbsite-cleaner
    echo "装好了。一分钟后，后台「系统状态」页就能用一键清理。"
    exit 0
fi

in_app() { docker exec -i "$APP" sh -c "$1"; }

exec 9> "${KBSITE_LOCK:-/run/kbsite-cleaner.lock}"
flock -n 9 || exit 0

# 报到并取走申请；没有申请就安静退出，不写日志。
request="$(in_app "mkdir -p $BOX && date +%s > $BOX/heartbeat && if [ -f $BOX/request ]; then cat $BOX/request && rm -f $BOX/request; fi" 2>/dev/null)" || exit 0
[ -n "$request" ] || exit 0
# 只认「32 位编号 动作 时间」，其余一律丢弃。
[[ "$request" =~ ^([0-9a-f]{32})\ (preview|clean)\ ([0-9]{10})$ ]] || { echo "$(date -Is) 申请格式不对，已丢弃"; exit 0; }
id="${BASH_REMATCH[1]}"; action="${BASH_REMATCH[2]}"; asked="${BASH_REMATCH[3]}"
# 脚本停过一阵再恢复时，不执行早已过期的申请。
[ $(( $(date +%s) - asked )) -le 600 ] || { echo "$(date -Is) 申请已过期，已丢弃"; exit 0; }
echo "$(date -Is) 开始 $action $id"

report=""
add() { local IFS=$'\t'; report+="$*"$'\n'; }
send() {
    printf 'id\t%s\naction\t%s\nstate\t%s\nat\t%s\n%s' "$id" "$action" "$1" "$(date +%s)" "$report" \
        | in_app "cat > $BOX/result.tmp && mv $BOX/result.tmp $BOX/result"
}
disk() { df -PB1 / | awk 'NR==2 {print $3 "\t" $2}'; }
send running

add before "$(disk)"
clean() { [ "$action" = clean ]; }

# ---------- 1. 旧备份：最新一份确认能还原，才轮得到删旧的 ----------
if [ ! -d "$BACKUPS" ]; then
    add item backups skip 0 "没有找到备份目录"
else
    newest="$(find "$BACKUPS" -maxdepth 1 -type f \( -name 'db_*.dump' -o -name 'kbsite-db-*.dump' \) -printf '%T@ %p\n' | sort -rn | head -1 | cut -d' ' -f2-)"
    if [ -n "$newest" ] && ! docker exec -i kbsite-postgres pg_restore --list < "$newest" > /dev/null 2>&1; then
        add item backups fail 0 "最新的数据库备份读不出来，旧备份一份都没动，请先重新备份"
    else
        out="$(KEEP=3 KEEP_CONFIG=10 DRY_RUN="$(clean && echo 0 || echo 1)" bash "$HERE/prune_server_backups.sh" "$BACKUPS" 2>&1)"; code=$?
        echo "$out"
        if [ $code -ne 0 ]; then
            add item backups fail 0 "备份没有通过完整性检查，没有继续删除"
        else
            rows="$(printf '%s\n' "$out" | sed -nE 's/^(WOULD_DELETE|DELETED) ([0-9.e+-]+) MB  .*\/([^/]+)$/\2 \3/p')"
            bytes="$(printf '%s\n' "$rows" | awk '{s += $1 * 1048576} END {printf "%.0f", s}')"
            add item backups ok "$bytes" "每类保留最新的：数据库和附件各 3 份，配置 10 份"
            while read -r mb name; do
                [ -n "$name" ] && add file "$name" "$(awk -v m="$mb" 'BEGIN {printf "%.0f", m * 1048576}')"
            done <<< "$rows"
        fi
    fi
fi

# ---------- 2. Docker 构建缓存与悬空镜像；正在构建时不碰 ----------
to_bytes() {
    awk '{ n = $1 + 0; u = $1; gsub(/[0-9.]/, "", u);
           m["B"]=1; m["kB"]=1e3; m["KB"]=1e3; m["MB"]=1e6; m["GB"]=1e9; m["TB"]=1e12;
           printf "%.0f", n * m[u] }'
}
if pgrep -f 'docker.* (build|--build)( |$)' > /dev/null 2>&1; then
    add item cache skip 0 "服务器正在构建镜像，这次先不清"
elif clean; then
    if out="$(docker builder prune -f 2>&1)"; then
        add item cache ok "$(printf '%s\n' "$out" | awk '/^Total/ {print $NF}' | to_bytes)" "只清构建过程的中间文件"
    else
        add item cache fail 0 "Docker 没有执行成功，详见服务器日志"
    fi
    if out="$(docker image prune -f 2>&1)"; then
        add item images ok "$(printf '%s\n' "$out" | awk '/^Total/ {print $NF}' | to_bytes)" "只清没有名字、也没在用的旧镜像"
    else
        add item images fail 0 "Docker 没有执行成功，详见服务器日志"
    fi
else
    size="$(docker system df --format '{{.Type}}|{{.Reclaimable}}' 2>/dev/null | awk -F'[|(]' '/^Build Cache/ {gsub(/ /, "", $2); print $2}')"
    add item cache ok "$(printf '%s' "${size:-0B}" | to_bytes)" "最多能清出这么多，不影响正在运行的网站"
    add item images ok 0 "$(docker images -f dangling=true -q 2>/dev/null | wc -l) 个没有名字、也没在用的旧镜像"
fi

# ---------- 3. 系统日志 ----------
if command -v journalctl > /dev/null 2>&1; then
    used() { journalctl --disk-usage 2>/dev/null | grep -oE '[0-9.]+[BKMGT]' | head -1 | awk '{n=$1+0; u=substr($1,length($1)); m["B"]=1; m["K"]=1024; m["M"]=1048576; m["G"]=1073741824; m["T"]=1099511627776; printf "%.0f", n*m[u]}'; }
    was="$(used)"; was="${was:-0}"
    if clean; then
        journalctl --vacuum-size=200M > /dev/null 2>&1; now="$(used)"; gain=$(( was - ${now:-0} ))
    else
        gain=$(( was - 209715200 ))
    fi
    add item logs ok "$(( gain > 0 ? gain : 0 ))" "系统日志留最近 200 MB"
fi

# ---------- 4. 清完复核：数据、证书、网站 ----------
add after "$(disk)"
if clean; then
    check() { if "${@:2}" > /dev/null 2>&1; then add check "$1" ok; else add check "$1" fail; fi; }
    rows() { [ "$(docker exec kbsite-postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -c "SELECT count(*) FROM users"')" -gt 0 ]; }
    check database rows
    check certificate docker exec kbsite-nginx nginx -t
    check site docker exec "$APP" curl -fsS --max-time 15 http://127.0.0.1:8000/health
fi
send done
echo "$(date -Is) 完成 $action $id"
