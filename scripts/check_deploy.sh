#!/usr/bin/env bash
# =====================================================================
# kb-site -- deployment acceptance check (v5 manual, 2026-12-02)
#
# Run from the repo root on the SERVER, before and after every deploy:
#     bash scripts/check_deploy.sh
#
# Exit 0 = every check passed. Any [FAIL] means the deploy is NOT done.
# Read-only: this script never modifies files, containers or data.
#
# Covers the four failure modes of the v4 era:
#   HTTPS broken   -> cert mount missing in one of the TWO compose files
#   404 / 502      -> migrations not applied / stale nginx upstream cache
#   blank frontend -> old bundle cached, or API envelope data:null
#   data loss      -> compose project name drift (volumes are per-project)
# =====================================================================
set -u

PASS=0; FAIL=0; WARN=0
ok()   { printf '  [OK]   %s\n' "$1"; PASS=$((PASS+1)); }
bad()  { printf '  [FAIL] %s\n' "$1"; FAIL=$((FAIL+1)); }
warn() { printf '  [WARN] %s\n' "$1"; WARN=$((WARN+1)); }
head2(){ printf '\n=== %s ===\n' "$1"; }

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || { echo "cannot locate repo root"; exit 1; }

# ---- parameters (override via environment if your setup differs) ----
DOMAIN="${DOMAIN:-flutekb.cn}"
NGINX_CTR="${NGINX_CTR:-kbsite-nginx}"
PG_CTR="${PG_CTR:-kbsite-postgres}"
APP_CTR="${APP_CTR:-kbsite-app}"
PG_USER="${POSTGRES_USER:-kbsite}"
PG_DB="${POSTGRES_DB:-kbsite}"
COMPOSE_BASE="deploy/docker-compose.yml"
COMPOSE_LOW="deploy/docker-compose.low-memory.yml"
CERT_DIR="/etc/letsencrypt/live/$DOMAIN"

dc() { docker compose -f "$COMPOSE_BASE" -f "$COMPOSE_LOW" --env-file .env "$@"; }

head2 "0. 环境与仓库"
if [ -f .env ]; then ok ".env 存在"; else bad ".env 缺失（密钥文件，不入库，必须手工准备）"; fi
if [ -f "$COMPOSE_BASE" ] && [ -f "$COMPOSE_LOW" ]; then
  ok "两档 compose 文件齐全"
else
  bad "compose 文件缺失"
fi
if git rev-parse --git-dir >/dev/null 2>&1; then
  ok "当前提交: $(git log -1 --oneline 2>/dev/null)"
  DIRTY=$(git status --porcelain -- deploy frontend backend 2>/dev/null | wc -l | tr -d ' ')
  if [ "$DIRTY" = "0" ]; then ok "deploy/frontend/backend 无未提交改动"; else warn "有 $DIRTY 处未提交改动（服务器上手改的配置会在下次 reset 时丢失，尽快固化进仓库）"; fi
fi

head2 "1. 宿主机证书"
if [ -d "$CERT_DIR" ]; then
  for f in fullchain.pem privkey.pem; do
    if [ -e "$CERT_DIR/$f" ]; then ok "$f 存在"; else bad "$f 缺失"; fi
  done
  EXP=$(openssl x509 -enddate -noout -in "$CERT_DIR/fullchain.pem" 2>/dev/null | cut -d= -f2)
  if [ -n "$EXP" ]; then
    EXP_TS=$(date -d "$EXP" +%s 2>/dev/null || echo 0); NOW_TS=$(date +%s)
    DAYS=$(( (EXP_TS - NOW_TS) / 86400 ))
    if [ "$DAYS" -lt 15 ]; then warn "证书剩余 $DAYS 天，尽快续期（certbot renew）"; else ok "证书剩余 $DAYS 天（到期 $EXP）"; fi
  fi
else
  bad "证书目录 $CERT_DIR 不存在 -- 先签证书再部署（deploy/certbot/README.md）"
fi

head2 "2. compose 配置（两档都查，低内存档会整体替换 volumes 列表）"
for f in "$COMPOSE_BASE" "$COMPOSE_LOW"; do
  if grep -qE '^\s*-\s*/etc/letsencrypt:/etc/letsencrypt:ro' "$f"; then
    ok "$f 含证书只读挂载"
  else
    bad "$f 缺证书挂载 -- nginx 会拒绝启动（v4 时代 HTTPS 反复坏的头号根因）"
  fi
done
if grep -qE '^\s*-\s*\./nginx/servers:/etc/nginx/servers:ro' "$COMPOSE_BASE"; then
  ok "servers 目录挂载存在"
else
  bad "servers 目录挂载缺失"
fi
if dc config -q 2>/dev/null; then
  ok "两档合并后 compose 语法通过"
else
  bad "compose 合并配置有错"
  dc config -q 2>&1 | tail -5 | sed 's/^/         /'
fi
MERGED=$(dc config 2>/dev/null | grep -c 'target: /etc/letsencrypt' || true)
if [ "${MERGED:-0}" -ge 1 ]; then ok "合并结果确认证书挂载生效"; else bad "合并结果里没有证书挂载"; fi
PROJ=$(dc config 2>/dev/null | grep -m1 '^name:' | awk '{print $2}')
if [ "$PROJ" = "kb-site" ]; then ok "compose 项目名 kb-site（数据卷按项目名归属，改名=丢数据）"; else warn "项目名是 '$PROJ' 而非 kb-site -- 确认数据卷归属，别换项目名启动"; fi

head2 "3. nginx 配置文件"
if [ -f deploy/nginx/templates/tls.conf.template ]; then
  bad "templates/ 有游离 tls.conf.template（v4 第七节遗留；未跟踪文件 reset 删不掉）-- 会被渲染成引用未定义变量的 conf.d/tls.conf，nginx 启动即崩。移走: mkdir -p /opt/backups/stray && mv deploy/nginx/templates/tls.conf.template /opt/backups/stray/ 然后 force-recreate nginx"
else
  ok "templates/ 无游离 TLS 模板"
fi
if [ -f deploy/nginx/servers/tls.conf ]; then
  ok "tls.conf 存在"
  grep -q "ssl_certificate" deploy/nginx/servers/tls.conf && ok "含 ssl_certificate" || bad "tls.conf 缺 ssl_certificate"
  grep -qE "listen\s+443\s+ssl" deploy/nginx/servers/tls.conf && ok "含 listen 443 ssl" || bad "tls.conf 缺 listen 443 ssl"
  grep -q "$DOMAIN" deploy/nginx/servers/tls.conf && ok "证书域名与 $DOMAIN 一致" || warn "tls.conf 域名与 $DOMAIN 不一致，核对证书目录名"
else
  bad "tls.conf 不存在 -- HTTPS 无从谈起"
fi
if grep -A1 'location / {' deploy/nginx/templates/app.conf.template | grep -q 'return 301 https://\$host\$request_uri;'; then
  ok ":80 模板在 location / 内强制 HTTPS 跳转（健康检查/ACME 不受影响）"
else
  warn ":80 模板的 301 不在 location / 内或缺失（server 级 return 会吞健康检查，见手册第六节）"
fi
if grep -q 'server frontend:8080' deploy/nginx/nginx.conf; then
  ok "前端上游指向 frontend:8080"
else
  bad "nginx.conf 前端上游不是 frontend:8080"
fi

head2 "4. 容器状态"
RUNNING=$(docker ps --format '{{.Names}}')
for c in "$NGINX_CTR" "$PG_CTR" "$APP_CTR" kbsite-frontend kbsite-worker kbsite-worker-selfbuild kbsite-beat kbsite-redis; do
  if echo "$RUNNING" | grep -qx "$c"; then ok "$c 运行中"; else bad "$c 未运行"; fi
done
UNHEALTHY=$(docker ps --filter "health=unhealthy" --format '{{.Names}}' | wc -l | tr -d ' ')
if [ "$UNHEALTHY" = "0" ]; then ok "无 unhealthy 容器"; else warn "$UNHEALTHY 个容器 unhealthy（刚启动可等 60 秒复查）"; docker ps --filter "health=unhealthy" --format '         {{.Names}}: {{.Status}}'; fi

head2 "5. 容器内可见性（挂载是否真生效）"
docker exec "$NGINX_CTR" ls "$CERT_DIR/fullchain.pem" >/dev/null 2>&1 && ok "nginx 内可见 fullchain.pem" || bad "nginx 内看不到证书 -- 挂载未生效，需 up -d --force-recreate nginx"
docker exec "$NGINX_CTR" ls /etc/nginx/servers/tls.conf >/dev/null 2>&1 && ok "nginx 内可见 tls.conf" || bad "nginx 内看不到 tls.conf"
docker exec "$NGINX_CTR" sh -c 'grep -q "return 301" /etc/nginx/conf.d/app.conf' >/dev/null 2>&1 && ok "渲染后的 app.conf 含 301 跳转" || warn "渲染后的 app.conf 无 301（模板未更新或 nginx 未重建）"

head2 "6. nginx 语法"
NGINX_OUT=$(docker exec "$NGINX_CTR" nginx -t 2>&1)
if echo "$NGINX_OUT" | grep -q "test is successful"; then ok "nginx -t 通过"; else bad "nginx -t 失败"; echo "$NGINX_OUT" | sed 's/^/         /'; fi

head2 "7. 端口与本机响应"
for p in 80 443; do
  if ss -lnt 2>/dev/null | grep -q ":$p "; then ok "宿主机 $p 端口监听中"; else bad "宿主机 $p 端口未监听"; fi
done
CODE80=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 http://127.0.0.1/ 2>/dev/null)
if [ "$CODE80" = "301" ]; then ok "HTTP / -> 301（强制 HTTPS 生效）"; elif [ "$CODE80" = "200" ]; then warn "HTTP / -> 200（未强制跳转）"; else bad "HTTP / -> $CODE80"; fi
CODEH=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 10 https://127.0.0.1/nginx-health 2>/dev/null)
if [ "$CODEH" = "200" ]; then ok "HTTPS 健康探测 200"; else bad "HTTPS /nginx-health -> $CODEH"; fi
CODEH80=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 http://127.0.0.1/nginx-health 2>/dev/null)
if [ "$CODEH80" = "200" ]; then ok "HTTP 健康探测 200（与 compose healthcheck 同源）"; else bad "HTTP /nginx-health -> $CODEH80（若 301=跳转吞掉健康检查，nginx 会永远 unhealthy；301 必须写在 location / 内）"; fi

head2 "8. 域名 HTTPS（真实证书链路）"
CODE=$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "https://$DOMAIN/" 2>/dev/null)
if [ "$CODE" = "200" ]; then ok "https://$DOMAIN/ -> 200（真实证书验证通过）"; else bad "https://$DOMAIN/ -> $CODE"; fi
CERT_INFO=$(echo | openssl s_client -servername "$DOMAIN" -connect "$DOMAIN:443" 2>/dev/null | openssl x509 -noout -subject -enddate 2>/dev/null)
if [ -n "$CERT_INFO" ]; then ok "线上证书: $(echo "$CERT_INFO" | tr '\n' ' ')"; else bad "443 握手失败，拿不到线上证书"; fi
REDIR=$(curl -sI --max-time 10 "http://$DOMAIN/" 2>/dev/null | grep -i '^location:' | tr -d '\r')
if echo "$REDIR" | grep -q "https://"; then ok "HTTP 域名访问自动跳 HTTPS"; else warn "HTTP 未跳转 HTTPS"; fi

head2 "9. 前端真的在渲染（防白屏/旧缓存）"
# 根路径 / 按设计是静态宣传页（edge 的 location = / 精确匹配 -> /home/index.html），
# SPA 壳在 /app（SPA fallback）。拿 / 找 #app 必然误报，2026-12-03 实测踩过。
LAND_CODE=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 15 "https://$DOMAIN/" 2>/dev/null)
if [ "$LAND_CODE" = "200" ]; then ok "宣传首页 / -> 200"; else bad "宣传首页 / -> $LAND_CODE"; fi
HTML=$(curl -sk --max-time 15 "https://$DOMAIN/app" 2>/dev/null)
if echo "$HTML" | grep -q '<div id="app">'; then ok "/app 返回 SPA 壳（含 #app）"; else bad "/app 没有 SPA 壳 -- 前端镜像或路由异常"; fi
ASSET=$(echo "$HTML" | grep -oE '/assets/index-[^"]+\.js' | head -1)
if [ -n "$ASSET" ]; then
  ACODE=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 15 "https://$DOMAIN$ASSET" 2>/dev/null)
  if [ "$ACODE" = "200" ]; then ok "主 JS 资源 $ASSET -> 200"; else bad "主 JS 资源 -> $ACODE（旧壳引用了新哈希或资源丢失）"; fi
else
  warn "/app HTML 里没找到主 JS 引用（核对前端镜像是否本轮重建）"
fi
CC=$(curl -skI --max-time 10 "https://$DOMAIN/app" 2>/dev/null | grep -i '^cache-control:' | tr -d '\r')
if echo "$CC" | grep -qi 'no-cache\|no-store'; then ok "/app no-cache（不会缓存旧壳）"; else warn "/app 缓存头异常: $CC"; fi

head2 "10. 后端 API 与数据库"
SITE_CODE=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 15 "https://$DOMAIN/api/v1/site/config" 2>/dev/null)
if [ "$SITE_CODE" = "200" ]; then ok "公开配置接口 200（nginx->app 链路通）"; else bad "/api/v1/site/config -> $SITE_CODE（502=上游缓存/容器未起；404=路由/迁移问题）"; fi
USERS=$(docker exec "$PG_CTR" psql -U "$PG_USER" -d "$PG_DB" -t -c "SELECT COUNT(*) FROM users;" 2>/dev/null | tr -d ' ')
if [ -n "$USERS" ]; then ok "数据库可查，users 表 $USERS 条（数据还在）"; else bad "数据库查询失败"; fi
MIG=$(docker exec "$APP_CTR" sh -c 'cd /app && alembic heads 2>/dev/null' | awk '{print $1}' | head -1)
CUR=$(docker exec "$PG_CTR" psql -U "$PG_USER" -d "$PG_DB" -t -c "SELECT version_num FROM alembic_version;" 2>/dev/null | tr -d ' ')
if [ -n "$MIG" ] && [ -n "$CUR" ]; then
  case "$MIG" in
    "$CUR"*) ok "迁移已到位（库 $CUR = 代码 head $MIG）";;
    *) bad "迁移落后：库 $CUR，代码 head $MIG -- 跑一次性迁移容器（手册第 8 步）";;
  esac
else
  warn "拿不到迁移版本（app 容器未起或 alembic 不可用）"
fi

head2 "结果汇总"
printf '  通过: %s   失败: %s   警告: %s\n' "$PASS" "$FAIL" "$WARN"
if [ "$FAIL" -eq 0 ]; then
  printf '  部署验收通过。浏览器再开 https://%s 确认绿锁与登录。\n' "$DOMAIN"
  exit 0
else
  printf '  有 %s 项失败，本次部署不算成功。按 [FAIL] 从上往下修，或走手册回滚节。\n' "$FAIL"
  exit 1
fi
