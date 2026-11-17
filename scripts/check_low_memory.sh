#!/usr/bin/env bash
# =====================================================================
# 核对「省内存模式」是否真的生效 —— 只读，不改任何东西
#
# 为什么需要：漏配低内存档**不会报错**，网站看着完全正常，但实际跑的是
# 大服务器档（redis 上限 1GB、postgres 100 连接、后端 2 个 worker）。
# 在 2GB 机器上这套空载就吃掉近 900MB，一次导入就被 OOM killer 杀掉。
# 所以部署后必须核对，而不是"看着能打开就算好了"。
#
# 用法（在服务器上）：
#   bash scripts/check_low_memory.sh
#
# 退出码：0 = 三项全对；1 = 有项不对（会指出该改什么）。
# =====================================================================
set -uo pipefail

FAIL=0
ok()   { printf '  OK   %s\n' "$*"; }
bad()  { printf '  BAD  %s\n' "$*"; FAIL=1; }
head_() { printf '\n%s\n' "$*"; }

head_ "1) Redis 内存上限（应为 96MB = 100663296）"
REDIS_MM=$(docker exec kbsite-redis redis-cli CONFIG GET maxmemory 2>/dev/null | tail -1 | tr -d '\r')
if [ -z "${REDIS_MM:-}" ]; then
  bad "读不到 redis 配置，容器是否在跑？"
elif [ "$REDIS_MM" = "100663296" ]; then
  ok "maxmemory=96MB"
elif [ "$REDIS_MM" = "1073741824" ]; then
  bad "maxmemory=1GB —— 这是默认档！占了半台机器。请用两个 -f 重启（见下）"
else
  bad "maxmemory=$REDIS_MM（既不是 96MB 也不是 1GB，请人工确认）"
fi

head_ "2) PostgreSQL 最大连接数（应为 30）"
PG_CONN=$(docker exec kbsite-postgres psql -U kbsite -d kbsite -tAc "SHOW max_connections;" 2>/dev/null | tr -d '\r ')
if [ -z "${PG_CONN:-}" ]; then
  bad "读不到数据库参数，容器是否在跑？"
elif [ "$PG_CONN" = "30" ]; then
  ok "max_connections=30"
elif [ "$PG_CONN" = "100" ]; then
  bad "max_connections=100 —— 默认档。低内存档应为 30"
else
  bad "max_connections=$PG_CONN（预期 30）"
fi

head_ "3) 容器内存上限（都应非 0）"
for c in kbsite-app kbsite-worker kbsite-beat kbsite-postgres kbsite-redis kbsite-nginx; do
  MEM=$(docker inspect "$c" --format '{{.HostConfig.Memory}}' 2>/dev/null)
  if [ -z "${MEM:-}" ]; then
    bad "$c 不存在"
  elif [ "$MEM" = "0" ]; then
    bad "$c 无内存上限 —— 默认档"
  else
    ok "$c 上限 $((MEM / 1024 / 1024))MB"
  fi
done

head_ "4) 后端 worker 数（低内存档应为 1）"
W=$(docker exec kbsite-app printenv UVICORN_WORKERS 2>/dev/null | tr -d '\r')
if [ "${W:-}" = "1" ]; then
  ok "UVICORN_WORKERS=1"
else
  bad "UVICORN_WORKERS=${W:-未设置}（低内存档应为 1；每个 worker 先占约 110MB）"
fi

head_ "5) swap（2GB 机器必须有）"
if command -v swapon >/dev/null 2>&1; then
  SW=$(swapon --show=NAME --noheadings 2>/dev/null | wc -l)
  if [ "${SW:-0}" -gt 0 ]; then
    ok "已启用 swap"
    printf '       swappiness=%s（建议 15）\n' "$(cat /proc/sys/vm/swappiness 2>/dev/null)"
  else
    bad "未启用 swap —— 内存一满进程会被直接杀掉。跑 sudo bash scripts/setup_swap.sh --apply"
  fi
else
  printf '  SKIP 本机无 swapon（非 Linux？），请在目标服务器上核对\n'
fi

printf '\n'
if [ "$FAIL" -eq 0 ]; then
  printf '结论：省内存模式已生效。\n'
else
  printf '结论：有项未生效。用低内存档重启全栈：\n'
  printf '  docker compose -f deploy/docker-compose.yml \\\n'
  printf '                 -f deploy/docker-compose.low-memory.yml \\\n'
  printf '                 --env-file .env up -d\n'
  printf '  或直接：make up-full\n'
fi
exit "$FAIL"
