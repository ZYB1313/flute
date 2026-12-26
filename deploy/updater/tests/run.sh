#!/usr/bin/env bash
# 一键更新执行器的流程测试（不碰真实 Docker）。在任意装有 bash/git/python3 的
# Linux 里运行，开发机上用：
#   docker run --rm -v "$PWD:/src:ro" python:3.12-slim bash /src/deploy/updater/tests/run.sh
# 用本地裸仓库扮演 GitHub、用桩 docker 命令扮演 Docker，FLUTE_UPDATER_DRY_RUN=1
# 让真正改动服务器的命令只记录不执行，只验证流程、状态文件和安全校验。
set -euo pipefail

command -v git >/dev/null || { apt-get update -qq >/dev/null && apt-get install -y -qq git >/dev/null; }

SRC="${SRC:-/src}"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
export HOME="$WORK"
git config --global user.email t@t; git config --global user.name t; git config --global init.defaultBranch main

# 桩 docker：一律成功，并记录被调用的参数。
mkdir -p "$WORK/bin"
cat > "$WORK/bin/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >> "$STUB_LOG"
exit 0
EOF
cat > "$WORK/bin/flock" <<'EOF'
#!/usr/bin/env bash
exit 0
EOF
chmod +x "$WORK/bin/"*
command -v flock >/dev/null 2>&1 && rm "$WORK/bin/flock"
export PATH="$WORK/bin:$PATH" STUB_LOG="$WORK/docker.log"

# 扮演 GitHub 的裸仓库 + 服务器上的工作区
git init -q --bare "$WORK/origin.git"
git clone -q "$WORK/origin.git" "$WORK/seed"
( cd "$WORK/seed"
  mkdir -p deploy/updater backend/alembic/versions
  echo v1 > app.txt; touch deploy/docker-compose.yml
  cp "$SRC/deploy/updater/flute-updater.sh" "$SRC/deploy/updater/state.py" deploy/updater/
  git add -A; git commit -qm "v1 初版"; git push -q origin main )
git clone -q "$WORK/origin.git" "$WORK/site"
echo "SECRET=1" > "$WORK/site/.env"

LIB="$WORK/lib"; mkdir -p "$LIB"
cp "$SRC/deploy/updater/flute-updater.sh" "$SRC/deploy/updater/state.py" "$LIB/"
DIR="$WORK/updater"
cat > "$WORK/conf" <<EOF
REPO_DIR=$WORK/site
FLUTE_UPDATER_DIR=$DIR
BACKUP_DIR=$WORK/backups
MIN_FREE_GB=0
EOF
export FLUTE_UPDATER_CONF="$WORK/conf" FLUTE_UPDATER_DRY_RUN=1

pass=0; fail=0
ok()  { echo "  PASS $1"; pass=$((pass+1)); }
bad() { echo "  FAIL $1"; fail=$((fail+1)); }
field() { python3 -c 'import json,sys
d=json.load(open(sys.argv[1]))
for k in sys.argv[2].split("."):
    d = d[int(k)] if isinstance(d, list) else d.get(k) if isinstance(d, dict) else None
print("" if d is None else d)' "$1" "$2"; }

request() {
  mkdir -p "$DIR/requests"
  printf '{"id":"%s","action":"%s","requested_by":"admin@example.com"}' "$2" "$1" > "$DIR/requests/$2.json"
  bash "$LIB/flute-updater.sh" --once
}

push_commit() {
  ( cd "$WORK/seed"; echo "$1" > app.txt
    [ -n "${2:-}" ] && touch "backend/alembic/versions/$2.py"
    git add -A; git commit -qm "$1"; git push -q origin main )
}

echo "== 心跳"
bash "$LIB/flute-updater.sh" --once
[ -f "$DIR/state/heartbeat.json" ] && ok "写出心跳" || bad "没有心跳"

echo "== 检查更新：落后 2 个提交、含 1 条迁移"
push_commit "v2 新功能" 0058_demo
push_commit "v3 修复"
request check chk-00000001
[ "$(field "$DIR/state/check.json" behind)" = "2" ] && ok "behind=2" || bad "behind=$(field "$DIR/state/check.json" behind)"
[ "$(field "$DIR/state/check.json" migrations.0)" = "0058_demo" ] && ok "识别出新迁移" || bad "迁移识别失败"
[ "$(field "$DIR/state/check.json" commits.0.subject)" = "v3 修复" ] && ok "更新日志按时间倒序" || bad "更新日志不对"
[ "$(field "$DIR/state/status.json" state)" = "done" ] && ok "检查任务完成" || bad "检查任务状态不对"

echo "== 一键更新（空跑）"
request update upd-00000001
[ "$(field "$DIR/state/status.json" state)" = "done" ] && ok "更新完成" || { bad "更新状态 $(field "$DIR/state/status.json" state)"; cat "$DIR/logs/upd-00000001.log"; }
steps_done=$(python3 -c 'import json,sys;print(sum(s["status"]=="done" for s in json.load(open(sys.argv[1]))["steps"]))' "$DIR/state/status.json")
[ "$steps_done" = "10" ] && ok "十个步骤全部完成" || bad "完成步骤数 $steps_done"
target=$(git -C "$WORK/origin.git" rev-parse main)
[ "$(field "$DIR/state/version.json" sha)" = "$target" ] && ok "version.json 记为新版本" || bad "version.json 不对"
[ -f "$DIR/state/previous.json" ] && ok "保留了上一版本记录" || bad "没有 previous.json"
grep -q "build frontend" "$DIR/logs/upd-00000001.log" && ok "逐个构建（含 frontend）" || bad "构建命令未出现"
! grep -qE "compose[^\n]* down|volume (rm|prune)|git[^\n]* clean" "$DIR/logs/upd-00000001.log" "$STUB_LOG" && ok "没有触碰红线命令" || bad "出现了红线命令"
[ "$(field "$DIR/state/history.json" 0.state)" = "done" ] && ok "写入历史" || bad "历史缺失"

echo "== 构建失败：停止、不切换、可重试"
push_commit "v4 构建会失败"
FLUTE_UPDATER_FAKE_FAIL="build frontend" request update upd-0000000b
[ "$(field "$DIR/state/status.json" error.code)" = "build" ] && ok "错误码 build" || bad "错误码 $(field "$DIR/state/status.json" error.code)"
[ "$(field "$DIR/state/status.json" error.retryable)" = "True" ] && ok "给出重试" || bad "没有重试"
[ "$(field "$DIR/state/status.json" error.site_ok)" = "True" ] && ok "告知网站仍正常" || bad "site_ok 不对"
grep -q "tag kbsite-backend:prev kbsite-backend:latest" "$DIR/logs/upd-0000000b.log" && ok "镜像退回旧版" || bad "未退回镜像"
! grep -q "migrate" "$DIR/logs/upd-0000000b.log" && ok "没有继续迁移数据库" || bad "构建失败后仍迁移了"

echo "== 数据库迁移失败：撤销并保持旧版"
FLUTE_UPDATER_FAKE_FAIL="run --rm app migrate" request update upd-0000000m
[ "$(field "$DIR/state/status.json" error.code)" = "migrate" ] && ok "错误码 migrate" || bad "错误码 $(field "$DIR/state/status.json" error.code)"
! grep -q "force-recreate" "$DIR/logs/upd-0000000m.log" && ok "没有切换容器" || bad "迁移失败后仍切换了"

echo "== 新版本验收失败：自动退回旧版本"
FLUTE_UPDATER_FAKE_FAIL="health" request update upd-0000000h
[ "$(field "$DIR/state/status.json" state)" = "rolled_back" ] && ok "状态 rolled_back" || bad "状态 $(field "$DIR/state/status.json" state)"
[ "$(field "$DIR/state/status.json" error.code)" = "health" ] && ok "错误码 health" || bad "错误码 $(field "$DIR/state/status.json" error.code)"
[ "$(grep -c "force-recreate" "$DIR/logs/upd-0000000h.log")" = "2" ] && ok "切换一次、退回时再切换一次" || bad "切换次数不对"
rm -f "$DIR/state/.fake_health_failed"
git -C "$WORK/site" reset -q --hard "$(git -C "$WORK/origin.git" rev-parse main)"
target=$(git -C "$WORK/origin.git" rev-parse main)

echo "== 已是最新版本"
git -C "$WORK/site" reset -q --hard "$target"   # 空跑不真的切代码，这里手动对齐
request update upd-00000002
[ "$(field "$DIR/state/status.json" state)" = "noop" ] && ok "提示已是最新" || bad "状态 $(field "$DIR/state/status.json" state)"

echo "== GitHub 历史被改写：拒绝更新"
( cd "$WORK/seed"; git reset -q --hard HEAD~2; echo forced > app.txt; git commit -qam "强推"; git push -q -f origin main )
request update upd-00000003
[ "$(field "$DIR/state/status.json" error.code)" = "history" ] && ok "识别历史改写并停止" || bad "错误码 $(field "$DIR/state/status.json" error.code)"
[ "$(field "$DIR/state/status.json" error.retryable)" = "False" ] && ok "此类错误不给重试" || bad "retryable 不对"
[ "$(git -C "$WORK/site" rev-parse HEAD)" = "$target" ] && ok "服务器代码未被改动" || bad "代码被改动了"

echo "== 恶意/非法申请单被丢弃"
mkdir -p "$DIR/requests"
before=$(field "$DIR/state/status.json" id)
printf '{"id":"x; rm -rf /","action":"update"}' > "$DIR/requests/evil1.json"
printf '{"id":"abcdefgh1","action":"deploy --target http://evil"}' > "$DIR/requests/evil2.json"
printf 'not json' > "$DIR/requests/evil3.json"
bash "$LIB/flute-updater.sh" --once; bash "$LIB/flute-updater.sh" --once; bash "$LIB/flute-updater.sh" --once
[ -z "$(ls "$DIR/requests")" ] && ok "非法申请单已删除" || bad "申请单残留"
[ "$(field "$DIR/state/status.json" id)" = "$before" ] && ok "没有为非法申请启动任务" || bad "非法申请被执行了"

echo "== 无上一版本时退回"
rm -f "$DIR/state/previous.json"
request rollback rbk-00000001
[ "$(field "$DIR/state/status.json" error.code)" = "no_previous" ] && ok "无上一版本给出明确提示" || bad "错误码 $(field "$DIR/state/status.json" error.code)"

echo "== 清理缓存"
request cleanup cln-00000001
[ "$(field "$DIR/state/status.json" state)" = "done" ] && ok "清理完成" || bad "清理失败"

echo
echo "通过 $pass，失败 $fail"
[ "$fail" = 0 ]
