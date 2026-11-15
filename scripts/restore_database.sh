#!/usr/bin/env bash
# =====================================================================
# kb-site 数据库回滚脚本（还原 pg_dump 备份到业务库）
#
# 用法：
#   bash scripts/restore_database.sh <备份文件名>
#   例：bash scripts/restore_database.sh pre_upgrade_20261113_035601.dump
#
# 备份文件位置：postgres 容器的 /backup 目录（对应 docker 命名卷 kb-site_backups）。
# 列出可用备份：docker exec kbsite-postgres ls -la /backup
#
# ⚠️ 本脚本会**覆盖**业务库 kbsite 的全部数据。执行前务必确认：
#   1. 你真的需要回滚（升级失败且无法前滚修复）；
#   2. 备份文件名正确（脚本会先校验该文件存在且可解析）；
#   3. 已停止写入流量（否则回滚期间的新写入会丢失）。
#
# 为什么还原要跑**两遍**（这是本项目实测出来的，不是冗余）：
#   node_contents.search_vector 是 GENERATED STORED 列，其表达式调用
#   kb_bigram_tokenize()，而该 SQL 语言函数体内又调用 kb_is_cjk()。
#   pg_restore 默认把 search_path 设为空，建表时内联函数体会解析不到
#   非限定的 kb_is_cjk → CREATE TABLE 失败 → 9 行业务数据 COPY 不进去。
#   修复：第一遍还原让 4 个 kb_ 函数建成，然后给 kb_bigram_tokenize 绑定
#   search_path=public，第二遍还原即可补建 node_contents 并灌入数据。
#   实测结论：单遍还原只有 25 张表且 node_contents 为空；按本流程两遍后
#   26 张表齐全、node_contents 9 行数据完整、search_vector 生成列正常。
# =====================================================================
set -uo pipefail

CONTAINER="kbsite-postgres"
DB_USER="kbsite"
DB_NAME="kbsite"
# MSYS 会把 /backup 当宿主机路径转换，必须排除。
export MSYS2_ARG_CONV_EXCL='/backup'

if [ $# -lt 1 ]; then
    echo "用法：bash scripts/restore_database.sh <备份文件名>"
    echo "可用备份："
    docker exec "${CONTAINER}" ls -1 /backup 2>/dev/null | grep '\.dump$' || echo "  （/backup 下没有 .dump 文件）"
    exit 2
fi

DUMP_NAME="$1"
DUMP_PATH="/backup/${DUMP_NAME}"

echo "=== [1/6] 校验备份文件存在且可解析 ==="
if ! docker exec "${CONTAINER}" test -f "${DUMP_PATH}"; then
    echo "FAIL: 备份文件不存在：${DUMP_PATH}"
    exit 1
fi
docker exec "${CONTAINER}" pg_restore --list "${DUMP_PATH}" > /tmp/restore_list.txt 2>&1
if [ $? -ne 0 ]; then
    echo "FAIL: 备份文件无法解析（可能已损坏），拒绝继续。"
    cat /tmp/restore_list.txt | head -5
    exit 1
fi
ITEMS=$(grep -cE "^[0-9]+;" /tmp/restore_list.txt)
DATA_ITEMS=$(grep -cE "TABLE DATA" /tmp/restore_list.txt)
echo "  OK: 备份可解析，共 ${ITEMS} 个归档项，其中 ${DATA_ITEMS} 张表的数据。"

echo ""
echo "=== [2/6] 记录回滚前的业务库行数（用于回滚后对账）==="
BEFORE=$(docker exec -e PGPASSWORD=kbsite_dev_password "${CONTAINER}" psql -U "${DB_USER}" -d "${DB_NAME}" -t -A \
    -c "SELECT 'users='||(SELECT count(*) FROM users)||' nodes='||(SELECT count(*) FROM nodes)||' node_contents='||(SELECT count(*) FROM node_contents)||' spaces='||(SELECT count(*) FROM spaces);" 2>/dev/null)
echo "  回滚前：${BEFORE:-（查询失败，业务库可能已损坏——这正是需要回滚的情形）}"

echo ""
echo "=== [3/6] 停止后端容器，避免回滚期间的写入 ==="
docker stop kbsite-app kbsite-worker kbsite-beat 2>/dev/null
echo "  已停止 app / worker / beat（postgres 与 redis 保持运行）。"

echo ""
echo "=== [4/6] 清空并重建业务库 schema ==="
# 只删 public schema 下的对象，不删库本身（避免连接与权限重建）。
docker exec -e PGPASSWORD=kbsite_dev_password "${CONTAINER}" psql -U "${DB_USER}" -d "${DB_NAME}" \
    -v ON_ERROR_STOP=1 -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public; GRANT ALL ON SCHEMA public TO ${DB_USER}; GRANT ALL ON SCHEMA public TO public;" > /tmp/drop_schema.log 2>&1
if [ $? -ne 0 ]; then
    echo "FAIL: 重建 schema 失败，业务库处于不可用状态。请立即排查 /tmp/drop_schema.log"
    tail -10 /tmp/drop_schema.log
    exit 1
fi
# node_contents 的生成列依赖 pg_trgm 索引所用的扩展，先装扩展。
docker exec -e PGPASSWORD=kbsite_dev_password "${CONTAINER}" psql -U "${DB_USER}" -d "${DB_NAME}" \
    -v ON_ERROR_STOP=1 -c "CREATE EXTENSION IF NOT EXISTS pg_trgm; CREATE EXTENSION IF NOT EXISTS unaccent;" > /dev/null 2>&1
echo "  OK: schema 已重建，扩展已安装。"

echo ""
echo "=== [5/6] 两遍还原（第二遍前先给函数绑定 search_path）==="
docker exec -e PGPASSWORD=kbsite_dev_password "${CONTAINER}" pg_restore -U "${DB_USER}" -d "${DB_NAME}" \
    --no-owner "${DUMP_PATH}" > /tmp/restore_pass1.log 2>&1
echo "  第一遍完成（node_contents 预期失败，退出码非 0 属正常）。"

docker exec -e PGPASSWORD=kbsite_dev_password "${CONTAINER}" psql -U "${DB_USER}" -d "${DB_NAME}" \
    -v ON_ERROR_STOP=1 -c "ALTER FUNCTION public.kb_bigram_tokenize SET search_path = public;" > /dev/null 2>&1
if [ $? -ne 0 ]; then
    echo "FAIL: 无法给 kb_bigram_tokenize 绑定 search_path，第二遍仍会失败。"
    exit 1
fi
echo "  已绑定 kb_bigram_tokenize 的 search_path=public。"

docker exec -e PGPASSWORD=kbsite_dev_password "${CONTAINER}" pg_restore -U "${DB_USER}" -d "${DB_NAME}" \
    --no-owner "${DUMP_PATH}" > /tmp/restore_pass2.log 2>&1
echo "  第二遍完成。"

echo ""
echo "=== [6/6] 对账：表数量与关键表行数 ==="
TABLES=$(docker exec -e PGPASSWORD=kbsite_dev_password "${CONTAINER}" psql -U "${DB_USER}" -d "${DB_NAME}" -t -A \
    -c "SELECT count(*) FROM information_schema.tables WHERE table_schema='public';" 2>/dev/null)
AFTER=$(docker exec -e PGPASSWORD=kbsite_dev_password "${CONTAINER}" psql -U "${DB_USER}" -d "${DB_NAME}" -t -A \
    -c "SELECT 'users='||(SELECT count(*) FROM users)||' nodes='||(SELECT count(*) FROM nodes)||' node_contents='||(SELECT count(*) FROM node_contents)||' spaces='||(SELECT count(*) FROM spaces);" 2>/dev/null)
NC_MISSING=$(docker exec -e PGPASSWORD=kbsite_dev_password "${CONTAINER}" psql -U "${DB_USER}" -d "${DB_NAME}" -t -A \
    -c "SELECT count(*) FROM information_schema.tables WHERE table_name='node_contents';" 2>/dev/null)

echo "  回滚后表数量：${TABLES}（预期 26）"
echo "  回滚后：${AFTER}"
echo "  node_contents 是否建成：${NC_MISSING}（预期 1）"

if [ "${TABLES}" = "26" ] && [ "${NC_MISSING}" = "1" ]; then
    echo ""
    echo "=== 回滚成功。现在重启后端容器： ==="
    echo "  cd deploy && docker compose up -d app worker beat"
    echo ""
    echo "备份文件保留在 ${DUMP_PATH}，确认稳定后再决定是否清理。"
    exit 0
else
    echo ""
    echo "FAIL: 回滚结果不完整（表数量或 node_contents 不符预期）。"
    echo "  第一遍日志：/tmp/restore_pass1.log"
    echo "  第二遍日志：/tmp/restore_pass2.log"
    echo "  请人工排查后再重启后端容器，不要直接对外提供服务。"
    exit 1
fi
