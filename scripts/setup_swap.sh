#!/usr/bin/env bash
# =====================================================================
# 目标机（Linux）配 2G swap —— 2 核 2G 服务器的保命措施
#
# 为什么需要：内存只有 2GB。没有 swap 时，内存一满内核的 OOM killer 会
# **直接杀掉进程** —— 表现是网站某块功能突然打不开、日志里只留一句 Killed。
# 有了 swap，内核可以先把暂时不用的页挪到磁盘，撑过导入这类内存尖峰。
# 代价是用到 swap 时会卡（磁盘比内存慢得多），但"卡一下"远好过"挂掉"。
#
# 用法（在服务器上，以 root 或 sudo 执行）：
#   bash scripts/setup_swap.sh          # 预演：只打印将要做什么，不改系统
#   sudo bash scripts/setup_swap.sh --apply
#
# 幂等：已存在 /swapfile 且大小足够时不会重复创建；fstab 里已有条目不会重复追加。
# =====================================================================
set -euo pipefail

SWAPFILE="${SWAPFILE:-/swapfile}"
SIZE_GB="${SIZE_GB:-2}"
SWAPPINESS="${SWAPPINESS:-15}"
APPLY=0
[ "${1:-}" = "--apply" ] && APPLY=1

say()  { printf '[swap] %s\n' "$*"; }
run()  { if [ "$APPLY" -eq 1 ]; then "$@"; else printf '  DRY-RUN: %s\n' "$*"; fi; }

if [ "$(id -u)" -ne 0 ] && [ "$APPLY" -eq 1 ]; then
  say "需要 root：请用 sudo bash scripts/setup_swap.sh --apply"
  exit 1
fi

say "目标：${SWAPFILE} ${SIZE_GB}G，vm.swappiness=${SWAPPINESS}"
if [ "$APPLY" -eq 0 ]; then
  say "预演模式，不会改动系统。加 --apply 才真正执行。"
fi

# ---- 1. 现状 -------------------------------------------------------
if swapon --show=NAME --noheadings 2>/dev/null | grep -qx "$SWAPFILE"; then
  say "$SWAPFILE 已启用，跳过创建。"
  CREATED=0
elif [ -f "$SWAPFILE" ]; then
  say "$SWAPFILE 已存在但未启用，将直接启用。"
  CREATED=0
else
  CREATED=1
fi

# ---- 2. 磁盘余量检查（创建前必须看，避免把磁盘写满）----------------
AVAIL_KB=$(df -Pk "$(dirname "$SWAPFILE")" | awk 'NR==2 {print $4}')
NEED_KB=$((SIZE_GB * 1024 * 1024))
say "可用磁盘 $((AVAIL_KB / 1024))MB，需要 ${NEED_KB}KB"
if [ "$CREATED" -eq 1 ] && [ "$AVAIL_KB" -lt "$NEED_KB" ]; then
  say "磁盘不足，放弃。请先清理磁盘或调小 SIZE_GB。"
  exit 1
fi

# ---- 3. 创建并启用 -------------------------------------------------
if [ "$CREATED" -eq 1 ]; then
  # fallocate 快，但某些文件系统（如部分 XFS/overlay）不支持，回退 dd。
  if [ "$APPLY" -eq 1 ]; then
    if ! fallocate -l "${SIZE_GB}G" "$SWAPFILE" 2>/dev/null; then
      say "fallocate 不可用，改用 dd（会慢一些）"
      dd if=/dev/zero of="$SWAPFILE" bs=1M count=$((SIZE_GB * 1024)) status=none
    fi
  else
    printf '  DRY-RUN: fallocate -l %sG %s\n' "$SIZE_GB" "$SWAPFILE"
  fi
  run chmod 600 "$SWAPFILE"
  run mkswap "$SWAPFILE"
fi
run swapon "$SWAPFILE"

# ---- 4. 开机自动挂载（幂等追加）-----------------------------------
if grep -qsE "^[^#]*[[:space:]]${SWAPFILE}[[:space:]]" /etc/fstab; then
  say "/etc/fstab 已有条目，跳过。"
else
  if [ "$APPLY" -eq 1 ]; then
    printf '%s none swap sw 0 0\n' "$SWAPFILE" >> /etc/fstab
  else
    printf '  DRY-RUN: append "%s none swap sw 0 0" to /etc/fstab\n' "$SWAPFILE"
  fi
fi

# ---- 5. swappiness -------------------------------------------------
# 15 而不是默认 60：优先用物理内存，只在真有压力时才换出，避免平时就卡。
run sysctl "vm.swappiness=${SWAPPINESS}"
if grep -qs '^vm.swappiness' /etc/sysctl.conf; then
  if [ "$APPLY" -eq 1 ]; then
    sed -i "s/^vm.swappiness.*/vm.swappiness=${SWAPPINESS}/" /etc/sysctl.conf
  else
    printf '  DRY-RUN: set vm.swappiness=%s in /etc/sysctl.conf\n' "$SWAPPINESS"
  fi
else
  if [ "$APPLY" -eq 1 ]; then
    printf 'vm.swappiness=%s\n' "$SWAPPINESS" >> /etc/sysctl.conf
  else
    printf '  DRY-RUN: append vm.swappiness=%s to /etc/sysctl.conf\n' "$SWAPPINESS"
  fi
fi

say "完成。核对：swapon --show; free -h; cat /proc/sys/vm/swappiness"
