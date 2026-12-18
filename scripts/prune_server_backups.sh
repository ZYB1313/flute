#!/usr/bin/env bash
# =====================================================================
# 服务器备份积压安全清理脚本
#
# 背景：部署手册 v5 第 3 步每次升级都会往 /opt/backups 写
#   db_<时间戳>.dump / files_<时间戳>.tar.gz / config_<时间戳>.tar.gz
# 这些手工备份没有自动保留策略，会一路积压。本脚本按 J4 口径清理：
#   数据库 dump 与附件归档各保留最新 KEEP 份（默认 3），
#   体积很小的 config 归档保留最新 KEEP_CONFIG 份（默认 10）。
#
# 安全设计（和 find -delete 的本质区别）：
#   1. 默认 DRY_RUN=1，只打印"将要删什么"，不真正删除；
#      确认无误后用 DRY_RUN=0 才执行。
#   2. 删除前先校验每个类别**最新一份**备份的完整性
#      （dump 查 PGDMP 魔数，tar.gz 跑 tar -tzf）。最新的都坏了 =
#      备份体系已出问题，此时旧的可能是唯一能救命的，脚本直接中止。
#   3. 只删目录第一层、文件名精确匹配已知备份模式的文件。
#      MANIFEST.txt / rowcount_*.txt / stray/ 等一律不碰。
#   4. 每类最新一份永不删除（0 份备份就是数据丢失）。
#   5. 可设 OFFSITE=<rsync目的地> 且 OLD=1：删除前先把旧备份拷走。
#
# 用法（在服务器上执行）：
#   bash prune_server_backups.sh                        # 预览 /opt/backups
#   bash prune_server_backups.sh /opt/mywebsite/backup  # 预览其他目录
#   KEEP=2 DRY_RUN=0 bash prune_server_backups.sh       # 确认后真删，各留2份
#   OLD=1 OFFSITE=user@nas:/srv/kbsite DRY_RUN=0 bash prune_server_backups.sh
#
# 退出码：0 成功 | 1 前置条件不满足/完整性校验失败（未删除任何文件）
# =====================================================================
set -euo pipefail

BACKUP_DIR="${1:-/opt/backups}"
KEEP="${KEEP:-3}"                 # dump 与附件归档各保留最新几份
KEEP_CONFIG="${KEEP_CONFIG:-10}"  # config 归档体积很小，默认多留几份
DRY_RUN="${DRY_RUN:-1}"           # 1=只预览，0=真正删除
OFFSITE="${OFFSITE:-}"            # 可选：删除前把旧备份 rsync 到别处
OLD="${OLD:-0}"                   # 配合 OFFSITE：1=旧备份先外拷再删

# 已知的备份文件模式（部署手册手工备份 + backup.sh 定时备份 + 半截残留）
DUMP_PATTERNS=("db_*.dump" "kbsite-db-*.dump" "kbsite-db-*.sql.gz")
FILE_PATTERNS=("files_*.tar.gz" "kbsite-files-*.tar.gz")
CONF_PATTERNS=("config_*.tar.gz")
PART_PATTERNS=("*.dump.part" "*.tar.gz.part")

if [ ! -d "$BACKUP_DIR" ]; then
    echo "错误：目录不存在 $BACKUP_DIR"
    exit 1
fi
if [ "$KEEP" -lt 1 ] || [ "$KEEP_CONFIG" -lt 1 ]; then
    echo "错误：KEEP / KEEP_CONFIG 至少为 1，每类最新一份永不删除"
    exit 1
fi

echo "== 目录: $BACKUP_DIR  模式: $([ "$DRY_RUN" = 1 ] && echo '预览(不删除)' || echo '执行删除')  dump/附件保留: $KEEP 份, config 保留: $KEEP_CONFIG 份 =="
echo "-- 清理前磁盘 --"
df -h "$BACKUP_DIR" | sed -n '1,2p'

newest_first() {
    # $1=目录 $2=glob，按修改时间从新到旧输出完整路径
    find "$1" -maxdepth 1 -type f -name "$2" -printf '%T@ %p\n' 2>/dev/null \
        | sort -rn | cut -d' ' -f2-
}

collect_pattern() {
    # $1=目录数组名(间接) $2=glob，把该模式命中的文件追加进数组
    local -n _arr="$1"
    local f
    while IFS= read -r f; do
        if [ -n "$f" ]; then _arr+=("$f"); fi
    done < <(newest_first "$BACKUP_DIR" "$2")
}

# ---------- 1) 完整性守门：每个类别最新一份必须可读，否则整体中止 ----------
check_backup() {
    # $1=文件路径；dump 查 PGDMP 魔数，tar.gz 跑 tar -tzf
    local f="$1"
    case "$f" in
        *.dump)
            if [ "$(head -c 5 "$f" 2>/dev/null || echo)" != "PGDMP" ]; then
                echo "错误：数据库备份不是有效的 pg_dump custom 归档：$f"
                return 1
            fi ;;
        *.tar.gz)
            if ! tar -tzf "$f" >/dev/null 2>&1; then
                echo "错误：归档校验失败（tar -tzf 打不开）：$f"
                return 1
            fi ;;
    esac
    return 0
}

check_ok=1
for pat in "${DUMP_PATTERNS[@]}" "${FILE_PATTERNS[@]}" "${CONF_PATTERNS[@]}"; do
    latest="$(newest_first "$BACKUP_DIR" "$pat" | head -1 || true)"
    [ -z "$latest" ] && continue
    check_backup "$latest" || check_ok=0
done
if [ "$check_ok" != 1 ]; then
    echo "最新备份存在损坏，旧的可能是唯一救命副本——先人工核实，本次不删除任何文件。"
    exit 1
fi
echo "-- 最新备份完整性校验通过 --"

# ---------- 2) 生成删除清单：每类只保留最新 N 份 ----------
db_files=(); file_files=(); conf_files=()
for pat in "${DUMP_PATTERNS[@]}";  do collect_pattern db_files   "$pat"; done
for pat in "${FILE_PATTERNS[@]}";  do collect_pattern file_files "$pat"; done
for pat in "${CONF_PATTERNS[@]}";  do collect_pattern conf_files "$pat"; done

DELETE=()
take_old() {
    # $1=保留份数，其余参数为按新→旧排好的文件；第 N+1 个起进删除清单
    local keep="$1"; shift
    local seen=0 f
    for f in "$@"; do
        seen=$((seen + 1))
        if [ "$seen" -gt "$keep" ]; then DELETE+=("$f"); fi
    done
    return 0
}
# newest_first 已按 mtime 降序逐模式输出；跨模式合并后需要整体重排
resort() {
    # 从参数读文件清单（已是完整路径），按 mtime 新→旧输出并去重
    [ "$#" -gt 0 ] || return 0
    ls -1t "$@" 2>/dev/null | awk '!seen[$0]++'
}

if [ "${#db_files[@]}" -gt 0 ]; then
    mapfile -t db_sorted < <(resort "${db_files[@]}")
    take_old "$KEEP" "${db_sorted[@]}"
fi
if [ "${#file_files[@]}" -gt 0 ]; then
    mapfile -t file_sorted < <(resort "${file_files[@]}")
    take_old "$KEEP" "${file_sorted[@]}"
fi
if [ "${#conf_files[@]}" -gt 0 ]; then
    mapfile -t conf_sorted < <(resort "${conf_files[@]}")
    take_old "$KEEP_CONFIG" "${conf_sorted[@]}"
fi
# 半截 .part 残留（backup.sh 失败产物）：超过 1 天即视为垃圾
for pat in "${PART_PATTERNS[@]}"; do
    while IFS= read -r f; do if [ -n "$f" ]; then DELETE+=("$f"); fi; done \
        < <(find "$BACKUP_DIR" -maxdepth 1 -type f -name "$pat" -mtime +1 2>/dev/null)
done

# ---------- 3) 去重后执行 ----------
if [ "${#DELETE[@]}" -eq 0 ]; then
    echo "-- 没有超出保留份数的旧备份，无需清理 --"
else
    freed=0
    prev=""
    for f in "${DELETE[@]}"; do
        if [ "$f" = "$prev" ]; then continue; fi   # 去重（清单已排序）
        prev="$f"
        if [ ! -f "$f" ]; then continue; fi
        size_kb=$(du -k "$f" | cut -f1)
        freed=$((freed + size_kb))
        mb=$(awk -v k="$size_kb" 'BEGIN{print k/1024}')
        if [ "$DRY_RUN" = 1 ]; then
            echo "WOULD_DELETE ${mb} MB  $f"
            continue
        fi
        if [ "$OLD" = 1 ] && [ -n "$OFFSITE" ]; then
            if ! rsync -a "$f" "$OFFSITE/"; then
                echo "错误：外拷失败，停止删除（保留本机副本）：$f"
                exit 1
            fi
        fi
        rm -f -- "$f"
        echo "DELETED ${mb} MB  $f"
    done
    gb=$(awk -v k="$freed" 'BEGIN{print k/1024/1024}')
    echo "-- 预计/实际释放: ${gb} GB --"
fi

# ---------- 4) 提示不动的部分 ----------
stray_size=$(du -sk "$BACKUP_DIR/stray" 2>/dev/null | cut -f1 || echo 0)
if [ "${stray_size:-0}" -gt 1048576 ]; then
    echo "提示：$BACKUP_DIR/stray 占用较大，按运维纪律这里是「服务器残留不删」区，"
    echo "      需要人工过目后再决定处理。"
fi

echo "-- 清理后磁盘 --"
df -h "$BACKUP_DIR" | sed -n '1,2p'
if [ "$DRY_RUN" = 1 ]; then
    echo "这是预览。确认上面的 WOULD_DELETE 清单没问题后，用 DRY_RUN=0 重跑同一命令即可真正删除。"
fi
exit 0
