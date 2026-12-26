#!/usr/bin/env bash
# =====================================================================
# 安装 / 升级「一键更新执行器」（v4.0.1）—— 在服务器上执行一次即可。
#
#   cd /opt/mywebsite
#   sudo bash scripts/install_updater.sh            # 安装或升级
#   sudo bash scripts/install_updater.sh --status   # 查看是否在运行
#   sudo bash scripts/install_updater.sh --uninstall
#
# 它会：
#   1. 检查依赖（docker / git / python3 / flock / curl）
#   2. 写 /etc/flute-updater.conf（已存在则保留不动）
#   3. 把执行器复制到 /usr/local/lib/flute-updater/
#   4. 建立 /opt/flute-updater/{requests,state,logs}，requests 交给网站容器用户(10001)可写
#   5. 安装并启动 systemd 服务 flute-updater
#   6. 等待心跳出现，确认执行器在线
# 不会改动网站数据、不会重启任何网站容器。
# =====================================================================
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
LIB=/usr/local/lib/flute-updater
DIR=/opt/flute-updater
CONF=/etc/flute-updater.conf
UNIT=/etc/systemd/system/flute-updater.service
APP_UID=10001

green() { printf '\033[32m%s\033[0m\n' "$*"; }
red()   { printf '\033[31m%s\033[0m\n' "$*"; }

if [ "$(id -u)" -ne 0 ]; then red "请用 sudo 运行：sudo bash scripts/install_updater.sh"; exit 1; fi

case "${1:-}" in
  --status)
    systemctl --no-pager status flute-updater || true
    echo; echo "最近心跳："; cat "$DIR/state/heartbeat.json" 2>/dev/null || echo "（没有心跳文件）"
    exit 0 ;;
  --uninstall)
    systemctl disable --now flute-updater 2>/dev/null || true
    rm -f "$UNIT"; systemctl daemon-reload
    rm -rf "$LIB"
    green "已卸载执行器。$DIR 中的历史记录与 $CONF 保留未删。"
    exit 0 ;;
esac

echo "== 1/6 检查依赖"
missing=0
for bin in docker git python3 flock curl; do
  if command -v "$bin" >/dev/null 2>&1; then echo "  ✓ $bin"; else red "  ✗ 缺少 $bin"; missing=1; fi
done
docker compose version >/dev/null 2>&1 && echo "  ✓ docker compose" || { red "  ✗ 缺少 docker compose 插件"; missing=1; }
[ "$missing" = 0 ] || { red "请先安装缺少的组件（例如 apt-get install -y git python3 util-linux curl）"; exit 1; }
[ -f "$REPO/.env" ] || { red "在 $REPO 没找到 .env，请在网站代码目录里运行本脚本"; exit 1; }

echo "== 2/6 配置文件 $CONF"
if [ -f "$CONF" ]; then
  echo "  已存在，保留不动"
else
  cat > "$CONF" <<EOF
# Flute 一键更新执行器配置（改完执行：sudo systemctl restart flute-updater）
REPO_DIR=$REPO
FLUTE_UPDATER_DIR=$DIR
BRANCH=main
BACKUP_DIR=/opt/backups
# 每类备份保留最近几份
KEEP_BACKUPS=5
# 磁盘可用空间低于这个数（GB）就不开始更新
MIN_FREE_GB=5
# 切换前最多等待后台任务多少秒
TASK_WAIT_SECONDS=600
EOF
  chmod 644 "$CONF"
  echo "  已写入（代码目录：$REPO）"
fi

echo "== 3/6 安装执行器到 $LIB"
mkdir -p "$LIB"
install -m 755 "$REPO/deploy/updater/flute-updater.sh" "$LIB/flute-updater.sh.new" && mv -f "$LIB/flute-updater.sh.new" "$LIB/flute-updater.sh"
install -m 644 "$REPO/deploy/updater/state.py" "$LIB/state.py.new" && mv -f "$LIB/state.py.new" "$LIB/state.py"
echo "  ✓"

echo "== 4/6 工作目录 $DIR"
mkdir -p "$DIR/requests" "$DIR/state" "$DIR/logs" /opt/backups
chown "$APP_UID:$APP_UID" "$DIR/requests"; chmod 755 "$DIR/requests"
chown root:root "$DIR/state" "$DIR/logs"; chmod 755 "$DIR" "$DIR/state" "$DIR/logs"
echo "  ✓ requests 归网站容器用户（$APP_UID）可写；state / logs 只读给网站"

echo "== 5/6 systemd 服务"
install -m 644 "$REPO/deploy/updater/flute-updater.service" "$UNIT"
systemctl daemon-reload
systemctl enable flute-updater >/dev/null 2>&1
systemctl restart flute-updater
echo "  ✓ 已启动并设为开机自启"

echo "== 6/6 等待执行器心跳"
for _ in $(seq 1 20); do
  if [ -f "$DIR/state/heartbeat.json" ] && [ $(( $(date +%s) - $(python3 -c 'import json;print(json.load(open("/opt/flute-updater/state/heartbeat.json"))["at"])') )) -lt 30 ]; then
    green "安装完成：执行器在线。"
    echo "下一步：网站后台 → 系统更新 → 点「检查更新」。"
    mounts=$(docker inspect kbsite-app --format '{{range .Mounts}}{{.Destination}} {{end}}' 2>/dev/null || true)
    if [[ "$mounts" != *"/data/updater"* ]]; then
      red "提示：网站容器还没有挂载 $DIR（需要按操作单重建一次 app 容器后，后台才能看到执行器）。"
    fi
    exit 0
  fi
  sleep 1
done
red "20 秒内没有看到心跳，请执行：journalctl -u flute-updater -n 50 --no-pager  并把输出发给开发者"
exit 1
