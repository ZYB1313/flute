"""P1-1 acceptance: repeatable migration up/down plus PASS/FAIL SQL assertions.

P1-1 阶段验收：迁移反复 up/down + 断言 SQL 的 PASS/FAIL。

一行命令跑起来（在项目根目录）::

    python scripts/_validate_p1_1.py

它只打印你需要的两类东西：

* 迁移 up 与 down 的**执行结果行**（成功/失败，以及 alembic 报告的版本号）；
* 每条断言 SQL 的 **PASS / FAIL**，最后给一行总数。

你不需要读 SQL，也不需要贴整份日志 —— 把最后的 PASS/FAIL 段落贴回来即可。

设计要点（为什么它不依赖你正在跑哪套栈）
----------------------------------------
项目有两套 compose，行为相反：核心栈把 postgres 映射到宿主机 127.0.0.1:5432 并挂载
代码；完整栈两者都不做。所以本脚本**不用**你的业务库，也不假设端口映射存在：

1. 自己起一个一次性 postgres 容器（随机端口、随机库名，``--rm`` + finally 双保险），
   用完即删；
2. 用宿主机 ``backend/.venv`` 的 alembic 连它跑迁移 —— 代码取自工作目录，所以**改完
   迁移不用重建镜像**，这正是完整栈做不到的；
3. SQL 断言全部走 ``docker exec psql``，不需要任何宿主机端口。

副作用范围：只创建一个临时容器与一个临时库，**不触碰** kbsite-postgres 里的业务数据，
不改动你的 .env，不停你正在跑的任何服务。

退出码 0 表示全部通过，1 表示有失败项。
"""

from __future__ import annotations

import argparse
import os
import random
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
VERSIONS = BACKEND / "alembic" / "versions"

#: 本阶段的最后一个修订号。断言 alembic **至少**走到了这里。
#:
#: 刻意不是「必须恰好等于当前 head」。原来写的是 ``current == EXPECTED_HEAD``，
#: 于是下一个阶段一加迁移（0012 起），本脚本就会红 —— 而它想证明的从来只是
#: 「P1-1 的迁移确实执行了」，不是「数据库永远停在本阶段」。用祖先判定
#: （:func:`_is_at_or_after`）表达这个意图：0012 是 0011 的后代，照样通过；
#: 而真的降级到 0009、或链条断了，仍然会红。
EXPECTED_HEAD = "0011_user_learning_tables"

#: 本阶段建的 5 张表。down 之后必须全部消失，up 之后必须全部存在。
STAGE_TABLES = (
    "model_channels",
    "channel_usage",
    "user_activations",
    "learning_entries",
    "highlights",
)

#: C2 / H4 点名的两张用户态表 —— 纪律断言的对象。
USER_STATE_TABLES = ("learning_entries", "highlights")

#: A4 钉死的初始并发数值。这是验收门禁第三条，写死在这里不读代码，
#: 否则「代码写错 + 断言读代码」会一起错而测不出来。
A4_CONCURRENCY = {"glm-4.7-flash": 1, "glm-4-flash-250414": 30}

#: 迁移注释里必须出现的纪律关键词（阶段短提示词要求）。
DISCIPLINE_KEYWORDS = ("search_vector", "links", "Redis", "version_service", "只追加")

PASS = 0
FAIL = 0
FAILURES: list[str] = []


def check(cond: bool, label: str) -> None:
    """Record one assertion outcome and print its PASS/FAIL line.

    Args:
        cond: whether the assertion held.
        label: human-readable description of what was checked.
    """
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        FAILURES.append(label)
        print(f"  FAIL  {label}")


def section(title: str) -> None:
    """Print a section banner.

    Args:
        title: the banner text.
    """
    print(f"\n[{title}]")


def summary() -> int:
    """Print the totals and return the process exit code.

    Returns:
        int: 1 when any check failed, else 0.
    """
    print("\n" + "=" * 72)
    print(f"checks run : {PASS + FAIL}")
    print(f"failures   : {FAIL}")
    if FAILURES:
        print("Failed checks:")
        for f in FAILURES:
            print(f"  - {f}")
    print("=" * 72)
    return 1 if FAIL else 0


def find_python() -> str:
    """Locate an interpreter that has alembic and asyncpg installed.

    优先用 backend/.venv（项目既有静态检查也用它），否则退回当前解释器。
    这里必须用真实存在的解释器：迁移要在宿主机跑，而 alembic 只装在 venv 里。

    Returns:
        str: path to the interpreter to run alembic with.
    """
    for candidate in (
        BACKEND / ".venv" / "Scripts" / "python.exe",  # Windows
        BACKEND / ".venv" / "bin" / "python",  # Linux / macOS
    ):
        if candidate.is_file():
            return str(candidate)
    return sys.executable


#: 匹配迁移文件里的 ``revision = "..."``（含 ``revision: str = ...`` 注解形态）。
_REV_RE = re.compile(r'^revision(?::\s*str)?\s*=\s*["\']([^"\']+)["\']', re.M)

#: 匹配 ``down_revision``：字符串形式捕获父修订号，``None`` 形式捕获为空。
_DOWN_RE = re.compile(r'^down_revision(?::[^=]+)?\s*=\s*(?:["\']([^"\']+)["\']|None)', re.M)


def _revision_chain() -> dict[str, str | None]:
    """Parse the migration files into a "revision -> down_revision" chain.

    只读文本、不执行迁移：这里只需要一条祖先关系，用正则读两行赋值即可，不必为此
    初始化 alembic 的 ScriptDirectory。

    Returns:
        dict[str, str | None]: 每个修订号映射到它的 down_revision，根节点映射到 None。
    """
    chain: dict[str, str | None] = {}
    for path in sorted(VERSIONS.glob("*.py")):
        body = path.read_text(encoding="utf-8")
        rev = _REV_RE.search(body)
        if rev is None:
            continue
        down = _DOWN_RE.search(body)
        chain[rev.group(1)] = down.group(1) if down else None
    return chain


def _is_at_or_after(current: str, expected: str) -> bool:
    """Whether ``current`` is ``expected`` itself or one of its descendants.

    Args:
        current: 数据库 alembic_version 里的实际修订号。
        expected: 本阶段应当至少走到的修订号。

    Returns:
        bool: True 表示 expected 是 current 本身或其祖先。当前修订号不在链条里时
        返回 False —— 解析不到就报失败，绝不让断言静默通过。
    """
    if current == expected:
        return True
    chain = _revision_chain()
    if current not in chain:
        return False
    seen = {current}
    node = chain.get(current)
    while node is not None and node not in seen:
        if node == expected:
            return True
        seen.add(node)
        node = chain.get(node)
    return False


def run_alembic(python: str, dsn: str, args: list[str]) -> tuple[int, str]:
    """Run one alembic subcommand under ``backend/`` and capture its output.

    encoding='utf-8' + errors='replace' 是必须的：alembic 会把迁移 docstring 首行
    当日志 message 输出，Windows 上默认 locale 编码（GBK）会让读取线程抛
    UnicodeDecodeError。

    Args:
        python: interpreter from :func:`find_python`.
        dsn: database URL to migrate, injected as ``DATABASE_URL``.
        args: alembic subcommand and its arguments.

    Returns:
        tuple[int, str]: exit code and combined stdout/stderr.
    """
    env = dict(os.environ)
    env["DATABASE_URL"] = dsn
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(  # noqa: S603 - 固定 argv，无 shell，无外部输入
        [python, "-m", "alembic", *args],
        cwd=str(BACKEND),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=900,
        check=False,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def alembic_result_lines(out: str, limit: int = 6) -> None:
    """Print alembic's result lines, dropping the noise.

    只留有信息量的行（Running upgrade / Running downgrade / ERROR），因为你要求的是
    「迁移 up 与 down 的执行结果行」，不是整份日志。

    Args:
        out: combined alembic output.
        limit: maximum number of lines to print.
    """
    interesting = [
        line.strip()
        for line in out.splitlines()
        if ("Running upgrade" in line or "Running downgrade" in line or "ERROR" in line.upper())
    ]
    for line in interesting[-limit:]:
        print(f"    {line}")
    if not interesting:
        for line in out.strip().splitlines()[-limit:]:
            print(f"    {line.strip()}")


def psql(container: str, db: str, sql: str) -> tuple[int, str]:
    """Run one SQL statement inside the container and return its output.

    ``-t -A`` 去掉表格边框与对齐空格，``ON_ERROR_STOP=1`` 让 SQL 错误反映在退出码上
    而不是被静默忽略 —— 否则一条报错的断言查询会被当成空结果，看起来像 PASS。

    Args:
        container: name of the throwaway postgres container.
        db: database to connect to.
        sql: the statement to run.

    Returns:
        tuple[int, str]: exit code and stripped output.
    """
    proc = subprocess.run(  # noqa: S603 - 固定 argv，无 shell，无外部输入
        [  # noqa: S607 - docker 以部分路径调用，与 batch4/b5_support 的既有调用一致
            "docker", "exec", "-e", "PGPASSWORD=kbsite_dev_password",
            container, "psql", "-U", "kbsite", "-d", db,
            "-t", "-A", "-v", "ON_ERROR_STOP=1", "-c", sql,
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        check=False,
    )
    return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip()


def scalar(container: str, db: str, sql: str) -> str:
    """Run a scalar query and return the trimmed result.

    Args:
        container: name of the throwaway postgres container.
        db: database to connect to.
        sql: the statement to run.

    Returns:
        str: the single value the query produced.

    Raises:
        RuntimeError: if psql failed. 失败必须抛异常而不是返回空串 —— 断言不该
            因为查询本身出错而静默通过。
    """
    code, out = psql(container, db, sql)
    if code != 0:
        raise RuntimeError(f"psql 失败 ({code}): {out}")
    return out.strip()


# ---------------------------------------------------------------------------
# Catalog-query helpers
#
# These queries must splice table/column names into SQL: ``psql -c`` has no bind
# parameters. Rather than interpolate at 11 separate call sites (each one an
# injection surface, each one needing its own noqa to claim "this one is safe"),
# every interpolated value goes through ONE function -- ``_sql`` -- which
# whitelists identifiers via ``_ident`` before substitution.
#
# So "cannot inject" is a structural property of the module, not a promise the
# reader has to verify at each call site. The single noqa lives there too.
# ---------------------------------------------------------------------------

#: Matches one identifier, or a comma-separated list of them. The list form is
#: needed by ``count_leading_btree``, which builds a ``LIKE 'user_id,space_id%'``
#: prefix. A comma is the ONLY extra character allowed -- still no quotes, spaces,
#: semicolons or comment markers, i.e. nothing an injection payload needs.
_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*(,[a-z_][a-z0-9_]*)*$")


def _ident(value: str) -> str:
    """Validate one SQL identifier (or a comma-separated list) and return it.

    Args:
        value: the identifier, e.g. ``user_id``, or list, e.g. ``user_id,space_id``.

    Returns:
        str: ``value`` unchanged, once proven safe to splice into SQL.

    Raises:
        ValueError: if it contains anything outside ``[a-z_][a-z0-9_]*`` (comma
            separated) -- which is precisely the shape an injection payload needs
            (quotes, spaces, semicolons, comment markers).

    Note:
        Deliberately NOT a general-purpose SQL sanitizer: it accepts identifiers
        only. A value like ``count(*)`` is rejected, which is why every query below
        keeps its SELECT list in a module constant instead of parameterising it.
    """
    if not _IDENT_RE.match(value):
        raise ValueError(f"illegal SQL identifier: {value!r}")
    return value


def _sql(template: str, **idents: str) -> str:
    """Build a catalog query, substituting only whitelisted identifiers.

    Args:
        template: SQL with ``{name}`` placeholders for identifiers.
        **idents: identifier values, each validated before substitution.

    Returns:
        str: the assembled query.
    """
    safe = {key: _ident(val) for key, val in idents.items()}
    return template.format(**safe)


#: Read ONE catalog field (is_nullable / data_type / ...) for a column.
_COLUMN_FIELD = (
    "SELECT {field} FROM information_schema.columns "
    "WHERE table_schema='public' AND table_name='{table}' AND column_name='{column}'"
)

#: Count matching rows in information_schema.columns. Kept separate from
#: ``_COLUMN_FIELD`` because ``count(*)`` is not an identifier and therefore must
#: not pass through ``_ident`` -- see the note there.
_COLUMN_COUNT = (
    "SELECT count(*) FROM information_schema.columns "
    "WHERE table_schema='public' AND table_name='{table}' AND column_name='{column}'"
)

#: Count tsvector columns on a table.
_TSVECTOR_COUNT = (
    "SELECT count(*) FROM information_schema.columns "
    "WHERE table_schema='public' AND table_name='{table}' AND data_type='tsvector'"
)

#: Count indexes of one access method on a table.
_INDEX_BY_AM = (
    "SELECT count(*) FROM pg_index i "
    "JOIN pg_class ic ON ic.oid=i.indexrelid "
    "JOIN pg_class t ON t.oid=i.indrelid "
    "JOIN pg_am am ON am.oid=ic.relam "
    "WHERE t.relname='{table}' AND am.amname='{am}'"
)

#: Same as ``_INDEX_BY_AM`` but restricted to indexes whose leading columns match.
_LEADING_BTREE = _INDEX_BY_AM + (
    " AND (SELECT array_to_string(array_agg(a.attname ORDER BY k.ord), ',') "
    "FROM unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord) "
    "JOIN pg_attribute a ON a.attrelid=i.indrelid AND a.attnum=k.attnum"
    ") LIKE '{like}%'"
)


def column_field(container: str, db: str, table: str, column: str, field: str) -> str:
    """Read one ``information_schema.columns`` field (is_nullable, data_type, ...).

    Args:
        container: name of the throwaway postgres container.
        db: database inside it.
        table: table to inspect.
        column: column to inspect.
        field: which catalog field to return.

    Returns:
        str: the field value, e.g. ``NO`` or ``jsonb``.
    """
    return scalar(
        container, db,
        _sql(_COLUMN_FIELD, field=field, table=table, column=column),
    )


def has_column(container: str, db: str, table: str, column: str) -> bool:
    """Whether a table has a column.

    Args:
        container: name of the throwaway postgres container.
        db: database inside it.
        table: table to inspect.
        column: column to look for.

    Returns:
        bool: True when the column exists.
    """
    return scalar(container, db, _sql(_COLUMN_COUNT, table=table, column=column)) == "1"


def table_exists(container: str, db: str, table: str) -> bool:
    """Whether a table exists in the public schema.

    Args:
        container: name of the throwaway postgres container.
        db: database inside it.
        table: table to look for.

    Returns:
        bool: True when the table exists.
    """
    return scalar(container, db, _sql(
        "SELECT to_regclass('public.{table}') IS NOT NULL", table=table
    )) == "t"


def count_triggers(container: str, db: str, table: str) -> int:
    """Count the *user* triggers on a table.

    Only ``NOT tgisinternal`` rows: unique constraints and foreign keys leave
    internal entries in ``pg_trigger``. Those are implementation details of the
    constraint, not business triggers, and counting them would produce a
    permanent false positive.

    Args:
        container: name of the throwaway postgres container.
        db: database inside it.
        table: table to inspect.

    Returns:
        int: number of non-internal triggers.
    """
    return int(scalar(container, db, _sql(
        "SELECT count(*) FROM pg_trigger tg "
        "JOIN pg_class c ON c.oid=tg.tgrelid "
        "WHERE c.relname='{table}' AND NOT tg.tgisinternal",
        table=table,
    )))


def count_indexes_by_am(container: str, db: str, table: str, amname: str) -> int:
    """Count indexes of one access method (gin / btree) on a table.

    In this project GIN *is* the full-text-search and graph pipeline (the indexes
    migration 0002 creates), so "zero GIN" is exactly "not on the search path".
    B-tree is the ordinary index C3 needs for double-key filtering -- the two are
    not in conflict, which is why the gate forbids one and requires the other.

    Args:
        container: name of the throwaway postgres container.
        db: database inside it.
        table: table to inspect.
        amname: access method, ``gin`` or ``btree``.

    Returns:
        int: number of matching indexes.
    """
    return int(scalar(container, db, _sql(_INDEX_BY_AM, table=table, am=amname)))


def count_tsvector_columns(container: str, db: str, table: str) -> int:
    """Count tsvector columns on a table (what ``search_vector`` is made of).

    Args:
        container: name of the throwaway postgres container.
        db: database inside it.
        table: table to inspect.

    Returns:
        int: number of tsvector columns.
    """
    return int(scalar(container, db, _sql(_TSVECTOR_COUNT, table=table)))


def count_inbound_fks(container: str, db: str, table: str) -> int:
    """Count foreign keys pointing *at* a table.

    Zero inbound edges means the table is not on the ``links`` graph or
    ``version_service`` path: for a content-side table to drag user-state data in,
    it would have to hold an FK to it. The allowed direction is the reverse
    (``highlights.node_id`` -> ``nodes``), and ``nodes`` never learns who drew on it.

    Args:
        container: name of the throwaway postgres container.
        db: database inside it.
        table: table to inspect.

    Returns:
        int: number of inbound foreign keys.
    """
    return int(scalar(container, db, _sql(
        "SELECT count(*) FROM pg_constraint c "
        "JOIN pg_class dst ON dst.oid=c.confrelid "
        "WHERE c.contype='f' AND dst.relname='{table}'",
        table=table,
    )))


def count_leading_btree(container: str, db: str, table: str, columns: tuple[str, ...]) -> int:
    """Count B-tree indexes on a table whose leading columns match ``columns``.

    C3 requires every user-state read/write to filter on the (user_id, space_id)
    pair. It must be a **composite** index: two single-column indexes push PG into
    a bitmap AND, and by C6 (300 rows per user per book) x 200 users that is 60k
    rows to start with -- near J7's 150MB degrade line, a slow query eats exactly
    the memory that line is protecting.

    The match is a prefix, not an exact list, so an index whose trailing column is
    ``created_at`` (for ordering) still counts.

    Args:
        container: name of the throwaway postgres container.
        db: database inside it.
        table: table to inspect.
        columns: expected leading column sequence, e.g. ``("user_id", "space_id")``.

    Returns:
        int: number of matching indexes.
    """
    # ``_ident`` accepts the comma-separated list form, so the whole LIKE prefix
    # goes through the same whitelist as every other identifier -- no f-string
    # splice, and nothing reaches the query that was not validated.
    return int(scalar(container, db, _sql(
        _LEADING_BTREE,
        table=table,
        am="btree",
        like=",".join(columns),
    )))


def docker(args: list[str], timeout: int = 180) -> tuple[int, str]:
    """Run one docker command with a fixed argv (no shell).

    Args:
        args: docker subcommand and its arguments.
        timeout: seconds before the command is considered hung.

    Returns:
        tuple[int, str]: exit code and stripped output.
    """
    proc = subprocess.run(  # noqa: S603 - 固定 argv，无 shell，无外部输入
        # S607：docker 以部分路径调用，理由同 psql() 处的注释。
        ["docker", *args],  # noqa: S607
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, check=False,
    )
    return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip()


def start_postgres(name: str, port: int) -> bool:
    """Start a throwaway postgres container and wait until it accepts connections.

    Args:
        name: container name (random per run, so parallel runs cannot collide).
        port: loopback host port to publish.

    Returns:
        bool: True when ``pg_isready`` succeeded within 90 seconds.
    """
    code, out = docker([
        "run", "-d", "--name", name,
        "-e", "POSTGRES_USER=kbsite",
        "-e", "POSTGRES_PASSWORD=kbsite_dev_password",
        "-e", "POSTGRES_DB=postgres",
        "-p", f"127.0.0.1:{port}:5432",
        "postgres:16-alpine",
    ])
    if code != 0:
        print(f"  FAIL  启动临时数据库容器失败: {out}")
        return False
    for _ in range(45):
        code, _ = docker(["exec", name, "pg_isready", "-U", "kbsite", "-d", "postgres"], 30)
        if code == 0:
            return True
        time.sleep(2)
    print("  FAIL  临时数据库容器 90 秒内未就绪")
    return False


def stop_postgres(name: str) -> None:
    """Remove the throwaway container (idempotent: a missing one is not an error).

    Args:
        name: container name to remove.
    """
    docker(["rm", "-f", name], 120)


def main() -> int:
    parser = argparse.ArgumentParser(description="P1-1 阶段验收")
    parser.add_argument("--keep-db", action="store_true", help="跑完不删临时容器（排查用）")
    args = parser.parse_args()

    if shutil.which("docker") is None:
        print("找不到 docker 命令。请先启动 Docker Desktop 再重试。")
        return 1

    python = find_python()
    name = f"kbsite-p11-{uuid.uuid4().hex[:8]}"
    port = random.randint(55000, 55999)  # noqa: S311 - 只为避开端口冲突，非安全用途
    db = "kbsite_p11"
    dsn = f"postgresql+asyncpg://kbsite:kbsite_dev_password@127.0.0.1:{port}/{db}"

    print("=" * 72)
    print("kb-site P1-1 验收（C 组四表 + B 组账号/激活码 + 学习记录与画线）")
    print(f"alembic 解释器: {python}")
    print("=" * 72)

    section("0. 启动一次性数据库容器")
    if not start_postgres(name, port):
        stop_postgres(name)
        return summary()
    check(True, f"临时容器 {name} 已就绪（端口 {port}）")

    code, out = psql(name, "postgres", f'CREATE DATABASE "{db}"')
    check(code == 0, "创建临时库" if code == 0 else f"创建临时库失败: {out}")
    if code != 0:
        stop_postgres(name)
        return summary()

    # 0002 建了 pg_trgm / unaccent 扩展上的函数与索引，缺了会在 upgrade 时失败。
    for ext in ("pg_trgm", "unaccent"):
        code, _ = psql(name, db, f"CREATE EXTENSION IF NOT EXISTS {ext}")
        check(code == 0, f"扩展 {ext} 已安装")

    try:
        # ---------------- 门禁一：迁移可反复 up 与 down ----------------
        section("1. 迁移 up（第一次）")
        code, out = run_alembic(python, dsn, ["upgrade", "head"])
        alembic_result_lines(out)
        check(code == 0, f"alembic upgrade head 退出码={code}")
        if code != 0:
            return summary()

        current = scalar(name, db, "SELECT version_num FROM alembic_version")
        check(
            _is_at_or_after(current, EXPECTED_HEAD),
            f"当前版本已走到 {EXPECTED_HEAD} 或其后代（实际 {current}）",
        )

        for table in STAGE_TABLES:
            check(table_exists(name, db, table), f"表 {table} 已创建")

        section("2. 迁移 down（回到 base）")
        code, out = run_alembic(python, dsn, ["downgrade", "base"])
        alembic_result_lines(out)
        check(code == 0, f"alembic downgrade base 退出码={code}")

        for table in STAGE_TABLES:
            check(not table_exists(name, db, table), f"down 后表 {table} 已删除")

        section("3. 迁移 up（第二次，验证可反复执行）")
        code, out = run_alembic(python, dsn, ["upgrade", "head"])
        alembic_result_lines(out)
        check(code == 0, f"第二次 alembic upgrade head 退出码={code}")

        seeded = scalar(name, db, "SELECT count(*) FROM model_channels")
        check(seeded == "2", f"A4 种子恰好两行且未因重复执行而翻倍（实际 {seeded}）")

        # ---------------- 门禁三：A4 初始两行数值 ----------------
        section("4. 门禁三：model_channels 按 A4 填数")
        rows = scalar(
            name, db,
            "SELECT lower(model) || '=' || upstream_max_concurrency "
            "FROM model_channels ORDER BY lower(model)",
        ).splitlines()
        found = dict(line.split("=") for line in rows if "=" in line)
        for model, expected in A4_CONCURRENCY.items():
            got = found.get(model)
            check(
                got == str(expected),
                f"{model} 的 upstream_max_concurrency = {expected}（实际 {got}）",
            )

        section("5. A4：三个上游能力字段非空（禁止留空或猜大值）")
        for col in ("upstream_max_concurrency", "upstream_max_rpm", "upstream_max_tpm"):
            nullable = column_field(name, db, "model_channels", col, "is_nullable")
            check(nullable == "NO", f"model_channels.{col} 为 NOT NULL")

        # ---------------- B 组 ----------------
        section("6. B1：users 含 role / password_hash / status / username")
        for col in ("role", "password_hash", "status", "username"):
            check(has_column(name, db, "users", col), f"users.{col} 存在")
        nullable = column_field(name, db, "users", "role", "is_nullable")
        check(nullable == "NO", "users.role 为 NOT NULL")

        section("7. B2/B3：激活码与兑换表就位")
        for col in ("space_id", "valid_from"):
            check(has_column(name, db, "activation_codes", col), f"activation_codes.{col} 存在")
        for col in ("user_id", "code_id", "space_id", "activated_at"):
            check(has_column(name, db, "user_activations", col), f"user_activations.{col} 存在")

        # B3 的防重复兑换唯一约束。直接查约束定义里有没有 NULLS NOT DISTINCT ——
        # 缺了它，全站码（space_id IS NULL）可以被同一用户无限次兑换，约束形同虚设。
        condef = scalar(
            name, db,
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid='user_activations'::regclass AND contype='u'",
        )
        check("NULLS NOT DISTINCT" in condef.upper(), f"唯一约束含 NULLS NOT DISTINCT：{condef}")
        check(
            "user_id" in condef and "code_id" in condef and "space_id" in condef,
            f"唯一约束覆盖三列：{condef}",
        )

        # ---------------- C 组：只追加 ----------------
        section("8. C1：learning_entries 为只追加形态（无 updated_at / deleted_at）")
        for col in ("updated_at", "deleted_at"):
            check(
                not has_column(name, db, "learning_entries", col),
                f"learning_entries 没有 {col}",
            )
        payload_type = column_field(name, db, "learning_entries", "payload", "data_type")
        check(payload_type == "jsonb", f"learning_entries.payload 为 jsonb（实际 {payload_type}）")

        # ---------------- 门禁二：两张用户态表的隔离断言 ----------------
        section("9. 门禁二：两张用户态表不在任何触发器 / GIN / tsvector 链路上")
        for table in USER_STATE_TABLES:
            n = count_triggers(name, db, table)
            check(n == 0, f"{table} 上零触发器（实际 {n}）")

            # GIN 在本项目就是全文检索与图谱那条链路（0002 建的索引）。
            n = count_indexes_by_am(name, db, table, "gin")
            check(n == 0, f"{table} 上零 GIN 索引（实际 {n}）")

            n = count_tsvector_columns(name, db, table)
            check(n == 0, f"{table} 上零 tsvector 列（实际 {n}）")

            # 没有任何外键指向它 = 它不在 links 图谱与 version_service 链路上。
            n = count_inbound_fks(name, db, table)
            check(n == 0, f"零外键指向 {table}（实际 {n}）")

        # 正对照：证明上面四条检测不是恒返回 0 的空转查询。
        section("10. 正对照：证明上述检测确实有效（不是恒为 0）")
        n = count_indexes_by_am(name, db, "node_contents", "gin")
        check(n >= 1, f"node_contents 上确有 GIN 索引（实际 {n}）")

        vec_type = column_field(name, db, "node_contents", "search_vector", "data_type")
        check(vec_type == "tsvector", f"search_vector 确为 tsvector（实际 {vec_type}）")

        n = int(
            scalar(
                name, db,
                "SELECT count(*) FROM pg_constraint c "
                "JOIN pg_class src ON src.oid=c.conrelid "
                "JOIN pg_class dst ON dst.oid=c.confrelid "
                "WHERE c.contype='f' AND src.relname='links' AND dst.relname='nodes'",
            )
        )
        check(n >= 1, f"links 确有指向 nodes 的外键（实际 {n}）")

        # highlights 反向引用 nodes 是允许且必要的（I2 的锚点要认节点）。
        n = int(
            scalar(
                name, db,
                "SELECT count(*) FROM pg_constraint c "
                "JOIN pg_class src ON src.oid=c.conrelid "
                "JOIN pg_class dst ON dst.oid=c.confrelid "
                "WHERE c.contype='f' AND src.relname='highlights' AND dst.relname='nodes'",
            )
        )
        check(n == 1, f"highlights 确有指向 nodes 的外键（实际 {n}）")

        expr = scalar(
            name, db,
            "SELECT pg_get_expr(ad.adbin, ad.adrelid) FROM pg_attrdef ad "
            "JOIN pg_attribute a ON a.attrelid=ad.adrelid AND a.attnum=ad.adnum "
            "JOIN pg_class c ON c.oid=ad.adrelid "
            "WHERE c.relname='node_contents' AND a.attname='search_vector'",
        )
        check("kb_bigram_tokenize" in expr, "search_vector 生成表达式确含分词函数")
        for table in USER_STATE_TABLES:
            check(table not in expr, f"search_vector 生成表达式不引用 {table}")

        funcs = int(scalar(name, db, "SELECT count(*) FROM pg_proc WHERE proname LIKE 'kb\\_%'"))
        check(funcs >= 1, f"kb_* 检索函数存在（实际 {funcs} 个）")
        leaked = int(
            scalar(
                name, db,
                "SELECT count(*) FROM pg_proc WHERE proname LIKE 'kb\\_%' "
                "AND (prosrc LIKE '%learning_entries%' OR prosrc LIKE '%highlights%')",
            )
        )
        check(leaked == 0, f"kb_* 检索函数源码不引用两张用户态表（实际 {leaked}）")

        # ---------------- 纪律写死在迁移注释里 ----------------
        section("11. 迁移注释写死纪律")
        creators = []
        for path in sorted(VERSIONS.glob("*.py")):
            body = path.read_text(encoding="utf-8")
            if 'op.create_table(\n        "learning_entries"' in body:
                creators.append(path)
        check(bool(creators), f"找到创建 learning_entries 的迁移: {[p.name for p in creators]}")
        for path in creators:
            body = path.read_text(encoding="utf-8")
            missing = [kw for kw in DISCIPLINE_KEYWORDS if kw not in body]
            if missing:
                check(False, f"{path.name} 注释缺少纪律关键词: {missing}")
            else:
                check(True, f"{path.name} 注释含全部纪律关键词")

        # ---------------- C3 双键索引 ----------------
        section("12. C3：两张用户态表有 (user_id, space_id) 打头的索引")
        for table in USER_STATE_TABLES:
            n = count_leading_btree(name, db, table, ("user_id", "space_id"))
            check(n >= 1, f"{table} 有 (user_id, space_id) 打头的 B-tree 索引（实际 {n}）")

    finally:
        section("13. 清理")
        if args.keep_db:
            print(f"  保留临时容器: {name}（排查完请手动 docker rm -f {name}）")
        else:
            stop_postgres(name)
            print(f"  已删除临时容器 {name}")

    return summary()


if __name__ == "__main__":
    sys.exit(main())
