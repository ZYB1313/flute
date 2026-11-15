"""P1-2 acceptance: H-group isolation, B-group redemption, I7 role guard.

P1-2 阶段验收：H 组隔离 + B 组兑换全链路 + I7 role 守卫的 PASS/FAIL。

一行命令跑起来（在项目根目录）::

    python scripts/_validate_p1_2.py

它只打印你需要的两类东西：

* 每条门禁的 **PASS / FAIL**（门禁名称按阶段短提示词原文列出）；
* 最后一行总数。

你不需要读 SQL，也不需要贴整份日志 —— 把最后的 PASS/FAIL 段落贴回来即可。

为什么要这个脚本，而不是直接让你跑 pytest
------------------------------------------
本阶段的 pytest 测试需要两个外部依赖：PostgreSQL（``conftest.py`` 自建一次性库）
与 Redis（``conftest`` 的 autouse 夹具要清限流键，连不上就会**挂住**而不是失败）。
项目有两套 compose 且行为相反：核心栈把 postgres 映射到宿主机 127.0.0.1:5432，
完整栈不映射。所以直接 ``pytest`` 在完整栈下会卡死 —— 这正是 PROJECT_OVERVIEW §8
要求「写成我能一行命令跑起来的脚本」的原因。

本脚本与 ``_validate_p1_1.py`` 同一模式，**不依赖你正在跑哪套 compose**：

1. 自己起一次性 postgres 与 redis 容器（随机端口、``--rm`` + finally 双保险）；
2. 用宿主机 ``backend/.venv`` 跑 alembic 与 pytest，代码取自工作目录；
3. 生产环境门禁单独用子进程直接跑 ``seed_test_users.py``，不经过 pytest。

副作用范围：只创建两个临时容器，**不触碰** kbsite-postgres 里的业务数据，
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
FRONTEND = ROOT / "frontend"

#: 迁移后的 head。断言 alembic 确实走到了本阶段新增的修订。
EXPECTED_HEAD = "0012_cross_space_link_guard"

#: 本阶段的三个后端测试文件。
STAGE_TEST_FILES = (
    "tests/test_stage_p1_2_isolation.py",
    "tests/test_stage_p1_2_activation.py",
    "tests/test_stage_p1_2_role_guard.py",
)

#: H5 的五条强制隔离测试（阶段短提示词点名的门禁一）。
#: 名称必须与测试文件里的函数名逐字一致，否则这里会报「缺少测试」而不是静默通过。
H5_CASES = (
    "test_search_inside_book_a_returns_only_book_a_nodes",
    "test_highlight_in_book_a_is_invisible_in_book_b",
    "test_user_a_cannot_read_user_b_highlights_or_entries",
    "test_concurrent_writes_from_two_users_do_not_overwrite",
    "test_deleting_a_document_in_book_a_leaves_book_b_unchanged",
)

#: I7 的三条强制 role 测试（阶段短提示词点名的门禁二）。
I7_CASES = (
    "test_reader_token_gets_403_on_every_admin_route",
    "test_redeemed_account_is_always_role_user",
    "test_seed_is_idempotent_and_creates_no_second_admin",
)

#: 前端门禁测试（可选，缺 node_modules 时如实报 SKIP）。
#: 两个 spec 分别对应 I8 的 role 守卫与 H3 的「存为纯文本」渲染。
FRONTEND_SPECS = (
    "src/__tests__/admin-role-guard.spec.ts",
    "src/__tests__/cross-space-wikilink.spec.ts",
)

PASS = 0
FAIL = 0
SKIP = 0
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


def skip(label: str) -> None:
    """Record a check that could not run, printed distinctly from a failure.

    A SKIP is not a PASS: it means the gate was not verified. Reporting it as a
    pass would be exactly the false green this project keeps getting bitten by.

    Args:
        label: what could not be checked, and why.
    """
    global SKIP
    SKIP += 1
    print(f"  SKIP  {label}")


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
    print(f"skipped    : {SKIP}")
    if FAILURES:
        print("Failed checks:")
        for item in FAILURES:
            print(f"  - {item}")
    print("=" * 72)
    return 1 if FAIL else 0


def find_python() -> str:
    """Locate the interpreter that has alembic, pytest and asyncpg installed.

    优先用 ``backend/.venv``（项目既有静态检查与 P1-1 验收也用它），否则退回当前
    解释器。必须用真实存在的解释器：alembic 与 pytest 只装在 venv 里。

    Returns:
        str: path to the interpreter to run alembic and pytest with.
    """
    for candidate in (
        BACKEND / ".venv" / "Scripts" / "python.exe",  # Windows
        BACKEND / ".venv" / "bin" / "python",  # Linux / macOS
    ):
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def docker(args: list[str], timeout: int = 180) -> tuple[int, str]:
    """Run one docker command with a fixed argv (no shell).

    Args:
        args: docker subcommand and its arguments.
        timeout: seconds before the command is considered hung.

    Returns:
        tuple[int, str]: exit code and stripped output.
    """
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell, no external input
        ["docker", *args],  # noqa: S607 - docker invoked by partial name, as in P1-1
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip()


def start_container(name: str, args: list[str], ready: list[str], label: str) -> bool:
    """Start a throwaway container and wait until its readiness probe passes.

    Args:
        name: container name (random per run, so parallel runs cannot collide).
        args: the ``docker run`` arguments after the image name.
        ready: a ``docker exec`` argv whose exit code 0 means "ready".
        label: what to print on failure.

    Returns:
        bool: True when the probe succeeded within 90 seconds.
    """
    code, out = docker(["run", "-d", "--rm", "--name", name, *args])
    if code != 0:
        print(f"  FAIL  启动{label}失败: {out}")
        return False
    for _ in range(45):
        probe, _ = docker(["exec", name, *ready], 30)
        if probe == 0:
            return True
        time.sleep(2)
    print(f"  FAIL  {label} 90 秒内未就绪")
    return False


def start_postgres(name: str, port: int) -> bool:
    """Start a throwaway PostgreSQL and wait for it to accept connections.

    Args:
        name: container name.
        port: loopback host port to publish.

    Returns:
        bool: True when ``pg_isready`` succeeded.
    """
    return start_container(
        name,
        [
            "-e",
            "POSTGRES_USER=kbsite",
            "-e",
            "POSTGRES_PASSWORD=kbsite_dev_password",
            "-e",
            "POSTGRES_DB=postgres",
            "-p",
            f"127.0.0.1:{port}:5432",
            "postgres:16-alpine",
        ],
        ["pg_isready", "-U", "kbsite", "-d", "postgres"],
        "临时数据库容器",
    )


def start_redis(name: str, port: int) -> bool:
    """Start a throwaway Redis and wait for PING.

    Required, not optional: ``conftest.py``'s autouse fixture clears rate-limit
    keys on every test, and an unreachable Redis makes the whole suite HANG rather
    than fail -- which is the specific trap the complete compose stack sets, since
    it does not publish a host port.

    Args:
        name: container name.
        port: loopback host port to publish.

    Returns:
        bool: True when ``redis-cli ping`` answered.
    """
    return start_container(
        name,
        ["-p", f"127.0.0.1:{port}:6379", "redis:7-alpine"],
        ["redis-cli", "ping"],
        "临时 Redis 容器",
    )


def stop_container(name: str) -> None:
    """Remove a throwaway container (idempotent: a missing one is not an error).

    Args:
        name: container name to remove.
    """
    docker(["rm", "-f", name], 120)


def psql(container: str, db: str, sql: str) -> tuple[int, str]:
    """Run one SQL statement inside the container and return its output.

    ``-t -A`` drops table borders, and ``ON_ERROR_STOP=1`` makes a SQL error show
    up in the exit code instead of being silently swallowed as an empty result --
    an assertion that errors must not look like a pass.

    Args:
        container: name of the throwaway postgres container.
        db: database to connect to.
        sql: the statement to run.

    Returns:
        tuple[int, str]: exit code and stripped output.
    """
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell, no external input
        [  # noqa: S607 - docker invoked by partial name, as in P1-1
            "docker",
            "exec",
            "-e",
            "PGPASSWORD=kbsite_dev_password",
            container,
            "psql",
            "-U",
            "kbsite",
            "-d",
            db,
            "-t",
            "-A",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            sql,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip()


def test_env(pg_port: int, redis_port: int) -> dict[str, str]:
    """Build the environment the pytest subprocess needs.

    ``DATABASE_URL`` points at the throwaway database rather than the developer's
    ``.env`` value, which would otherwise win over the discrete ``POSTGRES_*``
    settings and send the whole run at the business database.

    Args:
        pg_port: published postgres port.
        redis_port: published redis port.

    Returns:
        dict[str, str]: environment for the subprocess.
    """
    env = dict(os.environ)
    env["DATABASE_URL"] = (
        f"postgresql+asyncpg://kbsite:kbsite_dev_password@127.0.0.1:{pg_port}/postgres"
    )
    env["POSTGRES_MAINT_DB"] = "postgres"
    env["REDIS_HOST"] = "127.0.0.1"
    env["REDIS_PORT"] = str(redis_port)
    env["REDIS_URL"] = ""
    env["APP_ENV"] = "development"
    env["DEV_MODE"] = "true"
    env["MAIL_BACKEND"] = "dev"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def run_alembic(python: str, dsn: str, args: list[str], env: dict[str, str]) -> tuple[int, str]:
    """Run one alembic subcommand under ``backend/``.

    ``encoding='utf-8'`` + ``errors='replace'`` are required: alembic logs each
    revision's docstring first line, and the Windows locale codec (GBK) raises
    UnicodeDecodeError in the reader thread otherwise.

    Args:
        python: interpreter from :func:`find_python`.
        dsn: database URL, injected as ``DATABASE_URL``.
        args: alembic subcommand and arguments.
        env: base environment.

    Returns:
        tuple[int, str]: exit code and combined output.
    """
    child = dict(env)
    child["DATABASE_URL"] = dsn
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell, no external input
        [python, "-m", "alembic", *args],
        cwd=str(BACKEND),
        env=child,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=900,
        check=False,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


#: Matches one ``pytest -v`` result line and captures the test id and outcome.
#: Written to tolerate the percentage column and trailing whitespace.
_PYTEST_LINE = re.compile(r"^(?P<id>\S+::\S+)\s+(?P<status>PASSED|FAILED|ERROR|SKIPPED)\b")


def run_pytest(python: str, env: dict[str, str], files: list[str]) -> tuple[int, dict[str, str]]:
    """Run pytest over the stage files and collect per-test outcomes.

    Per-test results are parsed rather than trusting the exit code alone, because
    the gates the stage prompt names are SPECIFIC tests ("H5 五条", "I7 三条"). An
    aggregate "28 passed" cannot show that those eight ran, and a renamed or
    silently-deselected test would still leave the total looking healthy.

    Args:
        python: interpreter from :func:`find_python`.
        env: environment from :func:`test_env`.
        files: test paths relative to ``backend/``.

    Returns:
        tuple[int, dict[str, str]]: exit code and a map of short test name to
        outcome.
    """
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell, no external input
        [python, "-m", "pytest", "-v", "--color=no", "--tb=line", *files],
        cwd=str(BACKEND),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=2400,
        check=False,
    )
    outcomes: dict[str, str] = {}
    for line in ((proc.stdout or "") + (proc.stderr or "")).splitlines():
        match = _PYTEST_LINE.match(line.strip())
        if match:
            test_id = match.group("id")
            outcomes[test_id.rsplit("::", 1)[-1]] = match.group("status")
    return proc.returncode, outcomes


def report_gate(outcomes: dict[str, str], cases: tuple[str, ...], gate: str) -> None:
    """Report one named gate, test by test.

    A case that did not run at all is reported as FAIL, not silently skipped:
    "the test is missing" and "the test passed" must not look alike, which is the
    whole reason this script parses per-test results.

    Args:
        outcomes: per-test results from :func:`run_pytest`.
        cases: the test names this gate requires.
        gate: human-readable gate name.
    """
    for case in cases:
        status = outcomes.get(case)
        if status is None:
            check(False, f"{gate}：找不到测试 {case}（未运行）")
        else:
            check(status == "PASSED", f"{gate}：{case} -> {status}")


def check_seed_production_gate(python: str) -> None:
    """Run ``seed_test_users.py`` under production env and require refusal.

    Checked by direct subprocess rather than only through pytest, because this is
    the gate the stage prompt names in operational terms ("在生产环境变量下直接报错
    退出") and the operator needs to see the script's own behaviour.

    Three claims, each of which caught a real defect while mutation-testing:

    * exit code **2**, the gate's dedicated code -- any crash is non-zero too, so
      "non-zero" alone would accept a script that died for an unrelated reason;
    * the ``[refused]`` marker, proving the GATE fired;
    * no configuration traceback. With the gate removed the script proceeds to
      ``get_settings()``, whose production validator rejects the development
      defaults and raises -- exit 1, message containing "production". A check
      asserting only "non-zero and mentions production" passes on that path with
      the gate completely gone.
    """
    env = dict(os.environ)
    env["APP_ENV"] = "production"
    env["DEV_MODE"] = "false"
    env["MAIL_BACKEND"] = "smtp"
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell, no external input
        [python, str(ROOT / "scripts" / "seed_test_users.py")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=180,
        check=False,
    )
    combined = (proc.stdout or "") + (proc.stderr or "")
    check(
        proc.returncode == 2,
        f"门禁三：生产环境下 seed 以退出码 2 拒绝（实际 {proc.returncode}）",
    )
    check("[refused]" in combined, "门禁三：输出含门禁拒绝标记 [refused]")
    check(
        "validation error" not in combined.lower() and "Traceback" not in combined,
        "门禁三：确实是被门禁拦下，而不是崩在配置校验上",
    )


def check_dev_run_is_idempotent(python: str, dsn: str, env: dict[str, str]) -> None:
    """Run the seed twice against the migrated database and require idempotency.

    The production gate proves refusal; this proves the script actually WORKS where
    it is allowed to. Both runs must exit 0, and the second must create nothing --
    a seed that duplicates accounts on re-run would break the isolation tests that
    depend on a stable roster.

    Args:
        python: interpreter from :func:`find_python`.
        dsn: the migrated database URL.
        env: base environment.
    """
    child = dict(env)
    child["DATABASE_URL"] = dsn
    child["APP_ENV"] = "development"
    child["DEV_MODE"] = "true"
    child["MAIL_BACKEND"] = "dev"

    outcomes: list[tuple[int, str]] = []
    for _ in range(2):
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell, no external input
            [python, str(ROOT / "scripts" / "seed_test_users.py"), "--count", "3"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=child,
            timeout=300,
            check=False,
        )
        outcomes.append((proc.returncode, (proc.stdout or "") + (proc.stderr or "")))

    check(outcomes[0][0] == 0, f"seed 在 dev 环境首次执行成功（退出码 {outcomes[0][0]}）")
    check(outcomes[1][0] == 0, f"seed 在 dev 环境二次执行成功（退出码 {outcomes[1][0]}）")
    check(
        "created 0" in outcomes[1][1],
        "seed 二次执行未重复创建账号（输出含 created 0）",
    )
    check(
        "password_hash=NULL" in outcomes[1][1],
        "seed 输出的账号无密码凭证（B6：不留可登录后门）",
    )


def check_frontend_guard() -> None:
    """Run the front-end I8 role-guard spec, if the toolchain is present.

    Reported as SKIP rather than PASS when ``node_modules`` is missing: J2 forbids
    ``npm install`` on the production box, so a deployment environment legitimately
    cannot run this, and pretending it passed would hide an unverified gate.

    Args:
        None.
    """
    if not (FRONTEND / "node_modules").is_dir():
        skip(
            f"前端门禁未运行：{FRONTEND / 'node_modules'} 不存在"
            "（J2 禁止在生产机 npm install）"
        )
        return
    runner = shutil.which("npx")
    if runner is None:
        skip("前端门禁未运行：找不到 npx")
        return
    # ``runner`` is the ABSOLUTE path shutil.which resolved, not the bare name.
    # Using the literal "npx" would both trip S607 and depend on the child
    # process inheriting a PATH that contains it; the resolved path is unambiguous.
    #
    # Both specs run in ONE invocation rather than two: they share the transform
    # cache, and separate runs would each pay the markdown-it/DOMPurify import.
    labels = {
        "admin-role-guard.spec.ts": "前端 I8：后台路由守卫按 role 校验",
        "cross-space-wikilink.spec.ts": "前端 H3：跨 space 双链渲染为纯文本",
    }
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell, no external input
        [runner, "vitest", "run", *FRONTEND_SPECS],
        cwd=str(FRONTEND),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=900,
        check=False,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    check(
        proc.returncode == 0,
        f"{' + '.join(labels[s.rsplit('/', 1)[-1]] for s in FRONTEND_SPECS)}"
        f"（退出码 {proc.returncode}）",
    )
    if proc.returncode != 0:
        tail = [line for line in out.splitlines() if "×" in line or "FAIL" in line][:8]
        for line in tail:
            print(f"        {line.strip()[:160]}")


def main() -> int:
    """Run every P1-2 gate and print the PASS/FAIL summary.

    Returns:
        int: process exit code, 0 when all checks passed.
    """
    parser = argparse.ArgumentParser(description="P1-2 阶段验收")
    parser.add_argument(
        "--keep-db",
        action="store_true",
        help="跑完不删临时容器（排查用）",
    )
    parser.add_argument(
        "--skip-frontend",
        action="store_true",
        help="不跑前端 vitest（只验后端门禁）",
    )
    args = parser.parse_args()

    if shutil.which("docker") is None:
        print("找不到 docker 命令。请先启动 Docker Desktop 再重试。")
        return 1

    python = find_python()
    suffix = uuid.uuid4().hex[:8]
    pg_name = f"kbsite-p12-pg-{suffix}"
    rd_name = f"kbsite-p12-rd-{suffix}"
    # S311 does not apply: these ports are chosen to avoid collisions, not for
    # any security property.
    pg_port = random.randint(55000, 55499)  # noqa: S311 - collision avoidance only
    rd_port = random.randint(55500, 55999)  # noqa: S311 - collision avoidance only
    db = "kbsite_p12"
    dsn = f"postgresql+asyncpg://kbsite:kbsite_dev_password@127.0.0.1:{pg_port}/{db}"
    env = test_env(pg_port, rd_port)

    print("=" * 72)
    print("kb-site P1-2 验收（H 组隔离 + B 组兑换全链路 + I7 role 守卫）")
    print(f"alembic/pytest 解释器: {python}")
    print("=" * 72)

    section("0. 启动一次性数据库与 Redis 容器")
    ok_pg = start_postgres(pg_name, pg_port)
    ok_rd = start_redis(rd_name, rd_port)
    if not (ok_pg and ok_rd):
        stop_container(pg_name)
        stop_container(rd_name)
        return summary()
    check(True, f"临时容器就绪（pg={pg_name}:{pg_port}, redis={rd_name}:{rd_port}）")

    try:
        code, out = psql(pg_name, "postgres", f'CREATE DATABASE "{db}"')
        check(code == 0, "创建临时库" if code == 0 else f"创建临时库失败: {out}")
        if code != 0:
            return summary()

        # 0002 建了 pg_trgm / unaccent 上的函数与索引，缺了 upgrade 会失败。
        for ext in ("pg_trgm", "unaccent"):
            code, _ = psql(pg_name, db, f"CREATE EXTENSION IF NOT EXISTS {ext}")
            check(code == 0, f"扩展 {ext} 已安装")

        section("1. 迁移 up 到本阶段 head")
        code, out = run_alembic(python, dsn, ["upgrade", "head"], env)
        check(code == 0, f"alembic upgrade head 退出码={code}")
        if code != 0:
            print(out[-2000:])
            return summary()

        code, version = psql(pg_name, db, "SELECT version_num FROM alembic_version")
        check(
            version.strip() == EXPECTED_HEAD,
            f"当前版本为 {EXPECTED_HEAD}（实际 {version.strip() or '空'}）",
        )

        code, col = psql(
            pg_name,
            db,
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_name='node_contents' AND column_name='cross_space_links'",
        )
        check(col.strip() == "jsonb", f"H3 的 cross_space_links 列为 jsonb（实际 {col.strip()}）")

        section("2. 运行本阶段测试套件（H/B/I7 全部用例）")
        code, outcomes = run_pytest(python, env, list(STAGE_TEST_FILES))
        total = len(outcomes)
        passed = sum(1 for status in outcomes.values() if status == "PASSED")
        check(
            code == 0 and total > 0,
            f"pytest 退出码={code}，收集 {total} 项，通过 {passed} 项",
        )
        if total == 0:
            print("  （没有解析到任何测试结果，下面按门禁逐条报 FAIL）")

        section("3. 门禁一：H5 五条隔离测试")
        report_gate(outcomes, H5_CASES, "门禁一 H5")

        section("4. 门禁二：I7 三条 role 测试")
        report_gate(outcomes, I7_CASES, "门禁二 I7")

        section("5. H1 / H2 / H3 的其余强制用例")
        report_gate(
            outcomes,
            (
                "test_space_isolation_resolves_from_the_route_parameter",
                "test_space_isolation_rejects_a_body_supplied_space_id",
                "test_space_isolation_refuses_a_space_the_caller_cannot_see",
                "test_user_a_cannot_read_user_b_highlights_or_entries",
                "test_space_narrowing_also_constrains_an_administrator",
                "test_cross_space_wikilink_is_refused_and_kept_as_plain_text",
            ),
            "H1/H2/H3",
        )

        section("6. B 组兑换全链路（B2 / B3 / B4）")
        report_gate(
            outcomes,
            (
                "test_redeem_writes_a_user_activation_ledger_row",
                "test_redeem_grants_only_the_bound_space",
                "test_redeem_whole_site_code_grants_all_spaces",
                "test_redeem_rejects_a_code_before_its_valid_from",
                "test_redeem_enforces_the_seat_limit",
                "test_revoked_code_cannot_be_redeemed",
                "test_revoke_marks_the_code_and_writes_an_audit",
                "test_plaintext_is_never_stored_only_its_hash",
                "test_admin_can_revoke_a_code_through_the_endpoint",
                "test_payment_binding_also_creates_only_role_user",
                # B2 的产生端：限次 / 绑定书 / 有效期起点必须能被运营真正设置，
                # 否则兑换端的校验是校验在一个谁也提不上去的值上。
                "test_generate_can_mint_a_multi_seat_code",
                "test_generate_can_bind_a_code_to_one_space",
                "test_generate_can_set_a_validity_start",
                "test_generate_defaults_leave_existing_behaviour_unchanged",
                "test_generate_rejects_an_out_of_range_seat_count",
                "test_admin_can_generate_a_multi_seat_code_through_the_endpoint",
            ),
            "B 组",
        )

        section("6b. H3 存为纯文本：被拒标题必须到达 API 响应")
        report_gate(
            outcomes,
            ("test_document_detail_exposes_the_refused_titles",),
            "H3 渲染链路",
        )

        section("7. 门禁三：seed_test_users.py 生产环境直接报错退出")
        check_seed_production_gate(python)

        section("8. seed_test_users.py 在 dev 环境可用且幂等")
        check_dev_run_is_idempotent(python, dsn, env)

        section("9. 前端 I8：后台路由守卫按 role 校验")
        if args.skip_frontend:
            skip("前端 I8 守卫测试：--skip-frontend")
        else:
            check_frontend_guard()

    finally:
        section("10. 清理")
        if args.keep_db:
            print(f"  保留临时容器: {pg_name}, {rd_name}")
            print(f"  排查完请手动 docker rm -f {pg_name} {rd_name}")
        else:
            stop_container(pg_name)
            stop_container(rd_name)
            print(f"  已删除临时容器 {pg_name}, {rd_name}")

    return summary()


if __name__ == "__main__":
    sys.exit(main())
