"""G-group acceptance: demo-vault import, idempotency and the G2 connectivity gate.

一行命令跑起来（在项目根目录）::

    python scripts/_validate_g1.py

WHY THIS EXISTS
---------------
``seed_demo_vault.py`` prints statistics, but a printed number proves nothing on
its own. This script imports the two books into a THROWAWAY database and asserts
the things G1/G2/G3 actually require:

* the import reaches the database, not just the report (documents, links, tags,
  a working ``search_vector`` -- probed with a real CJK query, because a
  non-null tsvector can still be empty);
* a second run changes nothing and prints 「已导入，无变更」;
* the G2 gate reports zero cross-book links -- WITH a positive control, and then
  WITH AN INJECTED CROSS-BOOK LINK to prove the gate can fail. A gate that has
  never been seen to say FAIL is not a gate;
* the G3 environment gate refuses production, and ``--force`` alone is not enough
  without a human at a terminal.

Container plumbing (throwaway postgres/redis, alembic, psql assertions) is
IMPORTED from ``_validate_p1_2.py`` rather than copied: that module is the
project's single source of truth for "how to get a scratch database on this
Windows host", and a second copy is a second thing to fall out of date.

副作用范围：只创建两个一次性容器（用完即删），不触碰 kbsite-postgres 里的业务
数据，不改动 .env，不停你正在跑的任何服务。

退出码 0 表示全部通过，1 表示有失败项。
"""

from __future__ import annotations

import hashlib
import random
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Final

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

# Reused, not duplicated: see the module docstring.
from _validate_p1_2 import (  # noqa: E402
    docker,
    find_python,
    psql,
    run_alembic,
    start_postgres,
    start_redis,
    stop_container,
    test_env,
)

SEED_SCRIPT = ROOT / "scripts" / "seed_demo_vault.py"

#: The phrase G2 requires on a no-op second run. Matched verbatim in the child's
#: stdout, so a reworded message fails here rather than silently passing.
NO_CHANGE = "已导入，无变更"

#: Both books, as ``seed_demo_vault.py`` discovers them from ``vaultexample/``.
BOOK_COUNT = 2

#: Documents expected across both books. Measured from the corpus itself at
#: runtime (see ``count_corpus_files``) rather than hard-coded, so adding a third
#: book updates the expectation instead of breaking it.
EXPECTED_FILES = 75

PASS = 0
FAIL = 0
FAILURES: list[str] = []


def check(cond: bool, label: str) -> None:
    """Record one assertion and print its PASS/FAIL line.

    Args:
        cond: whether the assertion held.
        label: what was checked.
    """
    global PASS, FAIL  # a flat counter is the point here
    if cond:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        FAILURES.append(label)
        print(f"  FAIL  {label}")


def section(title: str) -> None:
    """Print a section heading.

    Args:
        title: the heading text.
    """
    print(f"\n--- {title} " + "-" * max(0, 66 - len(title)))


def summary() -> int:
    """Print the totals and return the process exit code.

    Returns:
        int: 0 when every check passed.
    """
    print("\n" + "=" * 72)
    print(f"checks run {PASS + FAIL} / failures {FAIL}")
    if FAILURES:
        print("失败项：")
        for item in FAILURES:
            print(f"  - {item}")
    print("=" * 72)
    return 1 if FAIL else 0


def count_corpus_files() -> int:
    """Count content files in ``vaultexample/`` straight from the archives.

    The expectation is derived from the corpus rather than hard-coded, so a book
    added later makes the check stricter instead of making it fail for the wrong
    reason.

    Returns:
        int: total ``.md`` / ``.base`` files across every book.
    """
    vault = ROOT / "vaultexample"
    total = 0
    for entry in sorted(vault.iterdir()):
        if entry.is_dir():
            total += sum(
                1
                for p in entry.rglob("*")
                if p.is_file() and p.suffix.lower() in {".md", ".base"}
            )
        elif entry.suffix.lower() == ".zip":
            with zipfile.ZipFile(entry) as zf:
                total += sum(
                    1
                    for info in zf.infolist()
                    if not info.is_dir()
                    and Path(info.filename).suffix.lower() in {".md", ".base"}
                )
    return total


def run_seed(python: str, env: dict[str, str], dsn: str, extra: list[str]) -> tuple[int, str]:
    """Run ``seed_demo_vault.py`` once as a subprocess.

    Args:
        python: interpreter to run it with.
        env: base environment.
        dsn: the scratch database URL, injected as ``DATABASE_URL``. This MUST be
            set explicitly: ``test_env`` leaves ``DATABASE_URL`` pointing at the
            ``postgres`` maintenance database, and an unset override would run the
            import against the wrong database rather than failing -- the exact
            trap recorded for the discrete ``POSTGRES_*`` settings.
        extra: extra CLI arguments.

    Returns:
        tuple[int, str]: exit code and combined output.
    """
    child = dict(env)
    child["DATABASE_URL"] = dsn
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell, no external input
        [python, str(SEED_SCRIPT), *extra],
        cwd=str(ROOT),
        env=child,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=1800,
        check=False,
        # No TTY: the child's stdin is a pipe, which is exactly the unattended
        # condition the G3 gate must refuse.
        stdin=subprocess.DEVNULL,
    )
    return proc.returncode, ((proc.stdout or "") + (proc.stderr or ""))


#: Whitelist patterns for the only two kinds of value this file splices into SQL.
#: Both match strings that cannot contain a quote, a semicolon or whitespace, so
#: a value passing either check cannot terminate its literal or start a second
#: statement. Keeping the patterns next to the one helper that uses them is what
#: makes "cannot inject" a structural property rather than a per-call promise.
#:
#: The node-id pattern matches the canonical hyphenated UUID form psql returns
#: for a ``Guid`` column; it is deliberately NOT the loose ``[0-9a-fA-F-]{36}``
#: that would also accept 36 stray hyphens. Validating with ``uuid.UUID`` as well
#: would be stricter still, but the regex is the gate that keeps quotes out, and
#: a canonical-form match is already sufficient for that.
_NODE_ID_RE: Final[re.Pattern[str]] = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_SLUG_RE: Final[re.Pattern[str]] = re.compile(r"[a-z0-9][a-z0-9_-]*")


def _sql_literal(raw: str, *, pattern: re.Pattern[str], what: str) -> str:
    """Validate *raw* against *pattern* and return it as a quoted SQL literal.

    This is the single place any value becomes part of a statement. ``sql_for_node``
    and ``sql_for_slug`` are thin wrappers that name the placeholder and pick the
    pattern, so a reader sees intent at the call site while the quoting -- and the
    guarantee that only whitelisted characters ever reach the database -- lives
    here once.

    Args:
        raw: the value to splice in.
        pattern: whitelist the value must fully match.
        what: human-readable name for the error message.

    Returns:
        str: the value wrapped in single quotes.

    Raises:
        SystemExit: *raw* does not match *pattern*. Refusing to build the
        statement is the point: a value that fails the whitelist must never reach
        psql, not even partially.
    """
    value = raw.strip()
    if not pattern.fullmatch(value):
        raise SystemExit(f"[error] 非法 {what}：{value!r}")
    return f"'{value}'"


def sql_for_node(template: str, raw: str) -> str:
    """Fill one ``{node_id}`` placeholder with a validated node id.

    Args:
        template: SQL containing exactly one ``{node_id}`` placeholder.
        raw: the id as returned by psql.

    Returns:
        str: the statement with the placeholder replaced by a quoted literal.
    """
    return template.format(node_id=_sql_literal(raw, pattern=_NODE_ID_RE, what="node id"))


def sql_for_slug(template: str, slug: str) -> str:
    """Fill one ``{slug}`` placeholder with a validated space slug.

    Args:
        template: SQL containing exactly one ``{slug}`` placeholder.
        slug: the space slug to match.

    Returns:
        str: the statement with the placeholder replaced by a quoted literal.
    """
    return template.format(slug=_sql_literal(slug, pattern=_SLUG_RE, what="slug"))


def sql_int(container: str, db: str, sql: str) -> int:
    """Run a scalar SQL query and return it as an int.

    Args:
        container: throwaway postgres container name.
        db: database name.
        sql: a query returning one integer.

    Returns:
        int: the value, or -1 when the query errored -- a sentinel that cannot
        be mistaken for a real count, so a broken assertion fails loudly instead
        of passing on an empty result.
    """
    code, out = psql(container, db, sql)
    if code != 0:
        print(f"    [sql error] {out[:200]}")
        return -1
    try:
        return int(out.strip() or 0)
    except ValueError:
        print(f"    [sql unparsable] {out[:200]}")
        return -1


def main() -> int:  # one linear acceptance script reads better than six
    """Run every G-group check against a throwaway database.

    Returns:
        int: process exit code.
    """
    if shutil.which("docker") is None:
        print("找不到 docker 命令。请先启动 Docker Desktop 再重试。")
        return 1
    if not SEED_SCRIPT.is_file():
        print(f"找不到 {SEED_SCRIPT}")
        return 1

    python = find_python()
    suffix = uuid.uuid4().hex[:8]
    # 56xxx, deliberately NOT the 55xxx band ``_validate_p1_2.py`` uses, so both
    # acceptance scripts can run at the same time without stealing a port.
    pg_name = f"kbsite-g1-pg-{suffix}"
    rd_name = f"kbsite-g1-rd-{suffix}"
    pg_port = random.randint(56000, 56499)  # noqa: S311 - collision avoidance only
    rd_port = random.randint(56500, 56999)  # noqa: S311 - collision avoidance only
    db = f"kbsite_g1_{suffix}"
    # The database name reaches ``CREATE DATABASE`` as a quoted identifier, which
    # cannot be parameterised. It is built from ``uuid4().hex`` above, and this
    # assertion is what makes that a STRUCTURAL guarantee rather than a comment:
    # anything outside the whitelist raises before any SQL is issued.
    if not re.fullmatch(r"[a-z0-9_]+", db):
        raise SystemExit(f"[error] 非法库名：{db}")
    dsn = f"postgresql+asyncpg://kbsite:kbsite_dev_password@127.0.0.1:{pg_port}/{db}"
    env = test_env(pg_port, rd_port)

    expected_files = count_corpus_files()

    print("=" * 72)
    print("kb-site G 组验收（seed_demo_vault 导入 / 幂等 / G2 连通性门禁 / G3 环境门禁）")
    print(f"解释器: {python}")
    print(f"语料实测文件数: {expected_files}（硬编码参考值 {EXPECTED_FILES}）")
    print("=" * 72)

    ok = start_postgres(pg_name, pg_port) and start_redis(rd_name, rd_port)
    if not ok:
        print("临时容器启动失败，终止。")
        stop_container(pg_name)
        stop_container(rd_name)
        return 1

    try:
        section("1. 建库并跑迁移")
        code, out = psql(pg_name, "postgres", f'CREATE DATABASE "{db}"')
        check(code == 0, f"创建临时库 {db}")
        code, out = run_alembic(python, dsn, ["upgrade", "head"], env)
        check(code == 0, f"alembic upgrade head 退出码={code}")
        code, head = psql(pg_name, db, "SELECT version_num FROM alembic_version")
        check(
            head.strip().startswith("0012"),
            f"迁移 head = {head.strip()}（G 组不新增迁移，应仍是 0012）",
        )

        section("2. 首次导入（G1：两册各为一个独立 space）")
        code, out = run_seed(python, env, dsn, [])
        check(code == 0, f"首次导入退出码={code}")
        if code != 0:
            print(out[-3000:])
        check(
            f"发现 {BOOK_COUNT} 册书" in out,
            f"脚本发现 {BOOK_COUNT} 册书",
        )
        spaces = sql_int(pg_name, db, "SELECT count(*) FROM spaces")
        check(spaces == BOOK_COUNT, f"spaces 行数 = {spaces}（应为 {BOOK_COUNT}，各册独立）")
        nodes = sql_int(pg_name, db, "SELECT count(*) FROM nodes")
        check(nodes == expected_files, f"nodes 行数 = {nodes}（应为 {expected_files}）")

        # Every node must belong to exactly one of the two spaces -- G1 forbids
        # one import path writing across spaces.
        orphan = sql_int(
            pg_name,
            db,
            "SELECT count(*) FROM nodes n LEFT JOIN spaces s ON s.id = n.space_id "
            "WHERE s.id IS NULL",
        )
        check(orphan == 0, f"无主节点数 = {orphan}（应为 0）")

        # Distinct slug prefix proves both came from the seed script, and two
        # distinct slugs prove they are two books and not one book twice.
        demo = sql_int(
            pg_name, db, "SELECT count(*) FROM spaces WHERE slug LIKE 'demo-vault-%'"
        )
        check(demo == BOOK_COUNT, f"demo-vault-* 前缀的 space 数 = {demo}")

        section("3. G1 落库深度：链接 / 标签 / frontmatter / search_vector")
        links = sql_int(pg_name, db, "SELECT count(*) FROM links")
        check(links > 0, f"links 行数 = {links}（应 > 0）")
        tag_rows = sql_int(pg_name, db, "SELECT count(*) FROM node_tags")
        check(tag_rows > 0, f"node_tags 行数 = {tag_rows}（应 > 0）")
        fm = sql_int(pg_name, db, "SELECT count(*) FROM frontmatters")
        check(fm > 0, f"frontmatters 行数 = {fm}（应 > 0，F4 元数据来源）")
        contents = sql_int(pg_name, db, "SELECT count(*) FROM node_contents")
        check(contents == expected_files, f"node_contents 行数 = {contents}")

        indexed = sql_int(
            pg_name,
            db,
            "SELECT count(*) FROM node_contents WHERE search_vector IS NOT NULL",
        )
        check(
            indexed == expected_files,
            f"search_vector 非空 = {indexed}/{expected_files}",
        )

        # A non-null tsvector can still be EMPTY. Only a real match proves the
        # bigram tokenizer ran over CJK text -- this is the check that would
        # catch a silently broken kb_search_vector.
        hits = sql_int(
            pg_name,
            db,
            "SELECT count(*) FROM node_contents nc JOIN nodes n ON n.id = nc.node_id "
            "WHERE nc.search_vector @@ websearch_to_tsquery('simple', kb_bigram_tokenize('极限'))",
        )
        check(hits > 0, f"全文检索「极限」命中 {hits} 篇（应 > 0）")

        section("4. G2 门禁：跨书 wikilink 数必须为 0")
        cross_edges = sql_int(
            pg_name,
            db,
            "SELECT count(*) FROM links l "
            "JOIN nodes s ON s.id = l.src_id JOIN nodes d ON d.id = l.dst_id "
            "WHERE s.space_id <> d.space_id",
        )
        same_edges = sql_int(
            pg_name,
            db,
            "SELECT count(*) FROM links l "
            "JOIN nodes s ON s.id = l.src_id JOIN nodes d ON d.id = l.dst_id "
            "WHERE s.space_id = d.space_id",
        )
        refused = sql_int(
            pg_name,
            db,
            "SELECT coalesce(sum(jsonb_array_length(nc.cross_space_links)), 0)::int "
            "FROM node_contents nc JOIN nodes n ON n.id = nc.node_id",
        )
        check(cross_edges == 0, f"跨书 links 边数 = {cross_edges}（G2 要求 = 0）")
        check(refused == 0, f"跨书被拒标题数 = {refused}（G2 要求 = 0）")
        # The positive control: without it, zero could mean the join matched
        # nothing at all.
        check(same_edges > 0, f"正对照 同书 links 边数 = {same_edges}（应 > 0）")
        check(
            "PASS  跨书 wikilink 数为 0" in out,
            "脚本自身也判定 G2 PASS",
        )

        section("5. G2 门禁的可失败性（注入跨书数据，门禁必须变红）")
        # Inject what H3 forbids, then re-run. This is the check that makes
        # section 4 mean anything: a gate that has never been observed to fail
        # cannot distinguish a clean corpus from a broken query.
        injected = psql(
            pg_name,
            db,
            "UPDATE node_contents SET cross_space_links = '[\"注入的跨书标题\"]'::jsonb "
            "WHERE node_id = (SELECT id FROM nodes LIMIT 1)",
        )[0]
        check(injected == 0, "已注入一条假的跨书被拒标题")
        code2, out2 = run_seed(python, env, dsn, [])
        check(code2 == 1, f"注入后脚本退出码 = {code2}（应为 1，门禁判失败）")
        check(
            "FAIL  存在被 H3 拒绝的跨书标题" in out2,
            "脚本明确报出跨书被拒标题非 0",
        )
        # Clean up so the idempotency check below runs against the real state.
        psql(
            pg_name,
            db,
            "UPDATE node_contents SET cross_space_links = '[]'::jsonb "
            "WHERE jsonb_array_length(cross_space_links) > 0",
        )
        back = sql_int(
            pg_name,
            db,
            "SELECT coalesce(sum(jsonb_array_length(cross_space_links)), 0)::int "
            "FROM node_contents",
        )
        check(back == 0, f"清理注入后跨书被拒标题数 = {back}（应为 0）")

        section("6. G2 幂等：二次执行返回「已导入，无变更」")
        code3, out3 = run_seed(python, env, dsn, [])
        check(code3 == 0, f"二次执行退出码 = {code3}")
        check(NO_CHANGE in out3, f"二次执行输出含「{NO_CHANGE}」")
        nodes_after = sql_int(pg_name, db, "SELECT count(*) FROM nodes")
        check(nodes_after == nodes, f"二次执行后 nodes 仍为 {nodes_after}（未翻倍）")
        spaces_after = sql_int(pg_name, db, "SELECT count(*) FROM spaces")
        check(
            spaces_after == BOOK_COUNT,
            f"二次执行后 spaces 仍为 {spaces_after}（未建重复书）",
        )
        # "新增 0 / 更新 0" is what makes 无变更 a measured fact rather than a
        # printed claim.
        check(
            re.search(r"合计\s+0\s+0", out3) is not None,
            "二次执行的合计行新增与更新均为 0",
        )

        section("7. G1 增量语义：改动一个文件只更新那一个")
        # The importer decides "changed" by comparing the DISK file's sha256 with
        # ``nodes.sha256``. Editing ``node_contents.body`` in the database
        # therefore changes nothing -- the seed would still skip every file. So
        # the stored hash is what gets invalidated here, which is exactly the
        # state a real content edit produces. The update path then rewrites body
        # and restores the correct hash, leaving the database as it was.
        code_t, target = psql(
            pg_name,
            db,
            "SELECT n.id FROM nodes n JOIN node_contents nc ON nc.node_id = n.id "
            "ORDER BY n.path LIMIT 1",
        )
        target = target.strip()
        if code_t == 0 and target:
            psql(
                pg_name,
                db,
                sql_for_node(
                    "UPDATE nodes SET sha256 = repeat('0', 64) WHERE id = {node_id}",
                    target,
                ),
            )
            code4, out4 = run_seed(python, env, dsn, [])
            check(code4 == 0, f"改动后重导退出码 = {code4}")
            check(
                NO_CHANGE not in out4,
                "改动一个文件后不再报「已导入，无变更」",
            )
            check(
                re.search(r"合计\s+0\s+1", out4) is not None,
                "改动一个文件后合计行为 新增 0 / 更新 1（增量精确到文件）",
            )
            restored = sql_int(
                pg_name,
                db,
                sql_for_node(
                    "SELECT count(*) FROM nodes WHERE id = {node_id} "
                    "AND sha256 <> repeat('0', 64)",
                    target,
                ),
            )
            check(restored == 1, "更新路径把真实 sha256 写了回去")
        else:
            check(False, "取不到待改动的节点 id")

        section("7b. G1 目录形态：与 zip 形态产生一致 path，不产生重复节点")
        # G1 requires BOTH the zip and directory paths to work, but both demo
        # books ship as zips, so the directory path has no natural coverage --
        # which is exactly where a path-prefix mismatch hides. Before the fix the
        # zip form stored `微积分上/x.md` while the directory form stored `x.md`:
        # 47 entries, zero overlap. Re-importing the same book in the other form
        # then matched none of the existing paths.
        #
        # What that actually does is measured, not assumed: a mutation run
        # (removing the prefix) made THIS section fail -- the directory import
        # exited 1 and its transaction rolled back. So the load-bearing
        # assertions are the exit code and the "no change" line, NOT the node
        # count: under the mutation the count still read 75 because the failed
        # transaction rolled back, so a count-only check would have been a false
        # green. (The precise reason the mismatched-path import aborts was not
        # pinned down here; what matters for this gate is that it does not
        # silently succeed.) The count is kept because a NON-crashing mismatch --
        # e.g. a future importer that upserts by title instead of path -- would
        # surface there rather than as an exit code.

        # Recompute the slug the way seed_demo_vault.slug_for does, so the space
        # can be located by an ASCII key rather than a Chinese name in SQL. If
        # this ever drifts from slug_for the node query returns 0 and the check
        # below fails loudly rather than passing on a missing space.
        demo_slug = "demo-vault-" + hashlib.sha256("微积分上".encode()).hexdigest()[:12]
        count_in_book = (
            "SELECT count(*) FROM nodes WHERE space_id = "
            "(SELECT id FROM spaces WHERE slug = {slug})"
        )
        nodes_before = sql_int(pg_name, db, "SELECT count(*) FROM nodes")
        book_before = sql_int(
            pg_name, db, sql_for_slug(count_in_book, demo_slug)
        )
        check(book_before > 0, f"定位到微积分上 space（slug={demo_slug[:20]}…，{book_before} 篇）")

        tmpvault = Path(tempfile.mkdtemp(prefix="g1_dirform_"))
        try:
            src_zip = ROOT / "vaultexample" / "微积分上.zip"
            with zipfile.ZipFile(src_zip) as zf:
                zf.extractall(tmpvault)  # -> tmpvault/微积分上/...
            check(
                (tmpvault / "微积分上").is_dir(),
                "目录形态源已就绪（解压出 微积分上/ 目录）",
            )
            code_d, out_d = run_seed(python, env, dsn, ["--vault", str(tmpvault)])
            check(code_d == 0, f"目录形态导入退出码 = {code_d}")

            # The whole point: the totals must not grow. Every document already
            # exists under an identical path with an identical sha256, so the
            # directory run must skip all of them.
            nodes_after = sql_int(pg_name, db, "SELECT count(*) FROM nodes")
            check(
                nodes_after == nodes_before,
                f"目录形态重导后 nodes 仍为 {nodes_after}（导入前 {nodes_before}，未产生重复节点）",
            )
            book_after = sql_int(
                pg_name, db, sql_for_slug(count_in_book, demo_slug)
            )
            check(
                book_after == book_before,
                f"微积分上文档数不变（{book_before} → {book_after}）",
            )
            check(
                NO_CHANGE in out_d or "本册无变更" in out_d,
                "目录形态识别为无变更（path 与 sha256 均与 zip 形态一致）",
            )
        finally:
            shutil.rmtree(tmpvault, ignore_errors=True)

        section("8. G3 环境门禁：生产环境直接报错退出")
        prod = dict(env)
        prod["APP_ENV"] = "production"
        code5, out5 = run_seed(python, prod, dsn, [])
        check(code5 == 2, f"APP_ENV=production 退出码 = {code5}（应为 2）")
        check("[refused]" in out5, "输出含 [refused]")
        check(
            "validation error" not in out5.lower() and "Traceback" not in out5,
            "不是崩在配置校验或异常上，而是门禁主动拒绝",
        )

        section("9. G3：--force 但没有交互终端，仍须拒绝")
        code6, out6 = run_seed(python, prod, dsn, ["--force"])
        check(code6 == 2, f"production + --force（无 TTY）退出码 = {code6}（应为 2）")
        check("[refused]" in out6, "输出含 [refused]")
        check(
            "无人值守" in out6 or "交互式终端" in out6,
            "拒绝理由说明了无人值守入口不得导入（G4）",
        )

        section("10. G3：dev/test 环境白名单")
        for name in ("development", "dev", "test", "testing"):
            trial = dict(env)
            trial["APP_ENV"] = name
            code7, out7 = run_seed(python, trial, dsn, [])
            check(
                code7 == 0 and "[refused]" not in out7,
                f"APP_ENV={name} 允许执行（退出码 {code7}）",
            )
        for name in ("staging", "prod", ""):
            trial = dict(env)
            trial["APP_ENV"] = name
            code8, out8 = run_seed(python, trial, dsn, [])
            check(
                code8 == 2 and "[refused]" in out8,
                f"APP_ENV={name or '(未设置)'} 被拒绝（退出码 {code8}）",
            )

        section("11. G4：仓库内没有任何东西会自动导入这两册书")
        offenders: list[str] = []
        for pattern in ("*.sh", "*.yml", "*.yaml", "Dockerfile*", "entrypoint*"):
            for path in (ROOT / "deploy").rglob(pattern):
                text = path.read_text(encoding="utf-8", errors="replace")
                if "seed_demo_vault" in text:
                    offenders.append(str(path.relative_to(ROOT)))
        for path in ROOT.glob("Makefile"):
            if "seed_demo_vault" in path.read_text(encoding="utf-8", errors="replace"):
                offenders.append(path.name)
        check(
            not offenders,
            f"deploy/ 与 Makefile 均未引用 seed_demo_vault（命中：{offenders or '无'}）",
        )

    finally:
        section("12. 清理")
        stop_container(pg_name)
        stop_container(rd_name)
        code, out = docker(["ps", "-a", "--filter", f"name=kbsite-g1-{suffix}", "-q"])
        check(not out.strip(), f"无残留容器（{out.strip() or '已清空'}）")

    return summary()


if __name__ == "__main__":
    sys.exit(main())
