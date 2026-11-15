"""P1-3 acceptance: the seven destructive AI-gateway gates, one command.

P1-3 阶段验收：A 组 AI 网关的**七条破坏性门禁**端到端 PASS/FAIL。

一行命令跑起来（在项目根目录）::

    python scripts/_validate_p1_3.py

它只打印你需要的两类东西：

* 七条门禁逐条的 **PASS / FAIL**（门禁名称按阶段短提示词原文列出）；
* 失败那条的 **traceback 尾部 30 行**；
* 最后一行总数。

你不需要读 SQL，也不需要贴整份日志 —— 把七条 PASS/FAIL 段落贴回来即可；有 FAIL
时脚本已经把那条的 traceback 尾部 30 行打出来了，一并贴回。

为什么要这个脚本，而不是直接让你跑 pytest
------------------------------------------
门禁测试需要两个外部依赖：PostgreSQL（门禁自己建一次性 scratch 库并跑真迁移，
因为 loader 要查真实的 ``model_channels`` 表 + 走真的 Fernet 解密）与 Redis
（准入闸的三维预判是 Lua 脚本，连不上就**挂住**而不是失败）。项目有两套 compose
且行为相反：核心栈把 postgres 映射到宿主机 127.0.0.1:5432，完整栈不映射。所以直接
``pytest`` 在完整栈下会卡死 —— 这正是 PROJECT_OVERVIEW §8 要求「写成我能一行命令
跑起来的脚本」的原因。

本脚本与 ``_validate_p1_1.py`` / ``_validate_p1_2.py`` 同一模式，**不依赖你正在跑
哪套 compose**：

1. 自己起一次性 postgres 与 redis 容器（随机端口、``--rm`` + finally 双保险）；
2. 用宿主机 ``backend/.venv`` 跑 alembic 与 pytest，代码取自工作目录；
3. 前端门禁（门禁 6 的前端半：静默重试一次、用户输入不丢）用 vitest 跑，缺
   ``node_modules`` 时如实报 SKIP 而不是假装通过。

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

#: 迁移后的 head。本阶段**零新表零新迁移**（A 组字段已在 P1-1 的 0010/0011 建好），
#: 所以 head 必须仍是 P1-2 的那个修订。断言它，等于钉住「没人偷偷加迁移」。
EXPECTED_HEAD = "0012_cross_space_link_guard"

#: 门禁测试文件（七条门禁 + 两条交叉验证 + 一条配置数字）。
GATE_TEST_FILE = "tests/test_stage_p1_3_gates.py"

#: Celery 落库任务测试（#7 交付：注册链 + 快照语义）。
USAGE_TASK_TEST_FILE = "tests/test_ai_gateway_usage_task.py"

#: 七条破坏性门禁。名称必须与测试文件里的函数名逐字一致，否则这里会报「找不到
#: 测试」而不是静默通过 —— 「测试缺失」与「测试通过」绝不能长得一样。
SEVEN_GATES: tuple[tuple[str, str], ...] = (
    (
        "门禁 1",
        "test_gate_1_wrong_key_opens_breaker_and_is_skipped",
    ),
    (
        "门禁 2",
        "test_gate_2_qps_limit_prevents_upstream_429",
    ),
    (
        "门禁 3",
        "test_gate_3_first_byte_timeout_aborts_and_falls_back",
    ),
    (
        "门禁 4",
        "test_gate_4_redis_outage_degrades_without_cascading",
    ),
    (
        "门禁 5",
        "test_gate_5_overflow_goes_to_queue_without_blocking_the_loop",
    ),
    (
        "门禁 6",
        "test_gate_6_mid_stream_disconnect_is_not_resumed_by_the_gateway",
    ),
    (
        "门禁 7",
        "test_gate_7_single_concurrency_channel_never_429s_upstream",
    ),
)

#: 七条门禁的**共同前提**（不是门禁本身，但门禁全绿依赖它们）：
#: * 种子通道（Key 为空串）永不被选中 —— 否则每条门禁都多出两条必然失败的候选，
#:   把熔断计数搞乱、让结果不可解释；
#: * A13 的阈值确实从环境变量传到了**装配后**的网关行为上；
#: * 门禁跑的就是生产默认数字（5/6/60/90、3 次、2 次），不是缩小版。
CROSSCHECK_CASES = (
    "test_gate_crosscheck_seeded_channels_are_never_selected",
    "test_gate_crosscheck_settings_reach_the_assembled_gateway",
    "test_gate_settings_are_the_a_group_numbers",
)

#: 前端三个 spec：SSE 消费层、状态机（门禁 6 的前端半）、面板组件。
FRONTEND_SPECS = (
    "src/__tests__/ai-stream.spec.ts",
    "src/__tests__/ai-store.spec.ts",
    "src/__tests__/ai-panel.spec.ts",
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

    优先用 ``backend/.venv``（项目既有静态检查与前两阶段验收也用它），否则退回当前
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

    Required, not optional: the gate file's ``redis_client`` fixture wipes
    ``kbsite:aigw:*`` before and after every test, and the admission gate's
    three-dimensional pre-check is a **Lua script** -- an unreachable Redis makes
    the whole suite HANG rather than fail, which is the specific trap the complete
    compose stack sets, since it does not publish a host port.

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
    settings and send the whole run at the business database. The gate file builds
    its OWN scratch database on top of this one (``tests/_migrated_db.py``), so
    ``POSTGRES_MAINT_DB`` must name a database that always exists.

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

#: Matches the underscore rule pytest prints above a failure's traceback.
_TB_HEADER = re.compile(r"^_{5,}\s+(?P<name>\S+)\s+_{5,}$")


def run_pytest(
    python: str, env: dict[str, str], files: list[str]
) -> tuple[int, dict[str, str], str]:
    """Run pytest over the given files and collect per-test outcomes.

    Per-test results are parsed rather than trusting the exit code alone, because
    the gates the stage prompt names are SEVEN SPECIFIC tests. An aggregate
    "10 passed" cannot show that those seven ran, and a renamed or silently
    deselected test would still leave the total looking healthy.

    ``--tb=short`` (not ``--tb=line``) is deliberate: the stage prompt asks the
    operator to paste back "失败那条 traceback 尾部 30 行", so the full output has
    to be retained and sliced per failing test -- one line per failure would make
    that impossible.

    Args:
        python: interpreter from :func:`find_python`.
        env: environment from :func:`test_env`.
        files: test paths relative to ``backend/``.

    Returns:
        tuple[int, dict[str, str], str]: exit code, a map of short test name to
        outcome, and the raw combined output (for traceback extraction).
    """
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell, no external input
        [python, "-m", "pytest", "-v", "--color=no", "--tb=short", *files],
        cwd=str(BACKEND),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=2400,
        check=False,
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    outcomes: dict[str, str] = {}
    for line in output.splitlines():
        match = _PYTEST_LINE.match(line.strip())
        if match:
            test_id = match.group("id")
            outcomes[test_id.rsplit("::", 1)[-1]] = match.group("status")
    return proc.returncode, outcomes, output


def extract_traceback(output: str, test_name: str, tail: int = 30) -> list[str]:
    """Slice one failing test's traceback out of the raw pytest output.

    pytest prints each failure as ``____ test_name ____`` followed by the traceback,
    up to the next such rule or the summary banner. Taking the LAST ``tail`` lines of
    that block is what the stage prompt asks for: the assertion that actually fired
    sits at the bottom, and the top of a long traceback is mostly frames the reader
    does not need.

    Args:
        output: raw combined pytest output.
        test_name: the short test function name to locate.
        tail: how many trailing lines of the block to return.

    Returns:
        list[str]: the traceback lines, or a one-line explanation when the block
        could not be located (never an empty list -- silence would look like "no
        problem" to the reader).
    """
    lines = output.splitlines()
    start: int | None = None
    for index, line in enumerate(lines):
        header = _TB_HEADER.match(line.strip())
        if header and test_name in header.group("name"):
            start = index
            break
    if start is None:
        # 找不到分段（例如收集阶段就报错）。退而取 short summary 里的那一行，
        # 至少让读者知道是哪条、报了什么。
        fallback = [
            ln.strip()
            for ln in lines
            if test_name in ln and ln.strip().startswith(("FAILED", "ERROR"))
        ]
        return fallback or [f"（未能在 pytest 输出中定位 {test_name} 的 traceback 分段）"]

    end = len(lines)
    for index in range(start + 1, len(lines)):
        stripped = lines[index].strip()
        if _TB_HEADER.match(stripped) or (
            stripped.startswith("=") and "short test summary" in stripped
        ):
            end = index
            break
    block = [ln for ln in lines[start:end] if ln.strip()]
    return block[-tail:]


def report_gate(
    outcomes: dict[str, str], output: str, cases: tuple[str, ...], gate: str
) -> None:
    """Report one named gate, test by test, with the traceback tail on failure.

    A case that did not run at all is reported as FAIL, not silently skipped:
    "the test is missing" and "the test passed" must not look alike, which is the
    whole reason this script parses per-test results.

    Args:
        outcomes: per-test results from :func:`run_pytest`.
        output: raw pytest output, for traceback extraction.
        cases: the test names this gate requires.
        gate: human-readable gate name.
    """
    for case in cases:
        status = outcomes.get(case)
        if status is None:
            check(False, f"{gate}：找不到测试 {case}（未运行）")
            continue
        check(status == "PASSED", f"{gate}：{case} -> {status}")
        if status != "PASSED":
            print(f"        ---- {case} 的 traceback 尾部 ----")
            for line in extract_traceback(output, case):
                print(f"        {line[:200]}")
            print("        ---- traceback 尾部结束 ----")


def check_frontend() -> None:
    """Run the three front-end AI specs, if the toolchain is present.

    Reported as SKIP rather than PASS when ``node_modules`` is missing: J2 forbids
    ``npm install`` on the production box, so a deployment environment legitimately
    cannot run this, and pretending it passed would hide an unverified gate.

    门禁 6 的**前端半**（流式中途断连 → 静默重试一次、用户输入不丢）就在
    ``ai-store.spec.ts`` 里，所以这三个 spec 不是可选项，而是门禁 6 的另一半证据。
    """
    if not (FRONTEND / "node_modules").is_dir():
        skip(
            f"前端 AI spec 未运行：{FRONTEND / 'node_modules'} 不存在"
            "（J2 禁止在生产机 npm install）"
        )
        return
    runner = shutil.which("npx")
    if runner is None:
        skip("前端 AI spec 未运行：找不到 npx")
        return
    # ``runner`` is the ABSOLUTE path shutil.which resolved, not the bare name.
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
        f"前端 AI 三件套（SSE 消费层 / 状态机 / 面板）全绿（退出码 {proc.returncode}）",
    )
    if proc.returncode != 0:
        tail = [line for line in out.splitlines() if "×" in line or "FAIL" in line][:10]
        for line in tail:
            print(f"        {line.strip()[:200]}")


def main() -> int:
    """Run every P1-3 gate and print the PASS/FAIL summary.

    Returns:
        int: process exit code, 0 when all checks passed.
    """
    parser = argparse.ArgumentParser(description="P1-3 阶段验收（A 组 AI 网关七条门禁）")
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
    pg_name = f"kbsite-p13-pg-{suffix}"
    rd_name = f"kbsite-p13-rd-{suffix}"
    # S311 does not apply: these ports are chosen to avoid collisions, not for
    # any security property.
    pg_port = random.randint(56000, 56499)  # noqa: S311 - collision avoidance only
    rd_port = random.randint(56500, 56999)  # noqa: S311 - collision avoidance only
    db = "kbsite_p13"
    dsn = f"postgresql+asyncpg://kbsite:kbsite_dev_password@127.0.0.1:{pg_port}/{db}"
    env = test_env(pg_port, rd_port)

    print("=" * 72)
    print("kb-site P1-3 验收（A 组 AI 网关：七条破坏性门禁）")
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

        section("1. 迁移 up 到 head（本阶段零新迁移，head 必须仍是 0012）")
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

        # A 组字段在 P1-1 的 0010 就建好了。抽两个本阶段真正依赖的列钉一下：
        # 门禁 2 要 ``qps_limit``（自设每秒上限），门禁 7 要
        # ``upstream_max_concurrency``（上游真实并发）。列不在，门禁会在运行期
        # 报一个和「网关写错了」长得一模一样的错。
        # 用**纯字面量** SQL 一次查两列，不做任何字符串拼接（S608）：这里没有外部
        # 输入，拼接只会让读者以为存在注入面。
        code, cols = psql(
            pg_name,
            db,
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name='model_channels' "
            "AND column_name IN ('qps_limit', 'upstream_max_concurrency') "
            "ORDER BY column_name",
        )
        found = {line.strip() for line in cols.splitlines()}
        for column in ("qps_limit", "upstream_max_concurrency"):
            check(
                column in found,
                f"model_channels.{column} 存在（实际查到 {sorted(found) or '无'}）",
            )

        section("2. 运行门禁测试套件（七条门禁 + 交叉验证 + 配置数字）")
        code, outcomes, output = run_pytest(python, env, [GATE_TEST_FILE])
        total = len(outcomes)
        passed = sum(1 for status in outcomes.values() if status == "PASSED")
        check(
            code == 0 and total > 0,
            f"pytest 退出码={code}，收集 {total} 项，通过 {passed} 项",
        )
        if total == 0:
            print("  （没有解析到任何测试结果，下面按门禁逐条报 FAIL）")
            print(output[-3000:])

        # 七条门禁逐条点名。每条单独成节，读者一眼能数出「七条里有几条红」。
        for gate_label, case in SEVEN_GATES:
            section(f"{gate_label}：{case}")
            report_gate(outcomes, output, (case,), gate_label)

        section("共同前提：种子通道过滤 / A13 配置接线 / 生产默认数字")
        report_gate(outcomes, output, CROSSCHECK_CASES, "交叉验证")

        section("3. Celery 落库任务（#7：注册链 + 快照覆盖语义）")
        code_u, outcomes_u, output_u = run_pytest(python, env, [USAGE_TASK_TEST_FILE])
        total_u = len(outcomes_u)
        passed_u = sum(1 for status in outcomes_u.values() if status == "PASSED")
        check(
            code_u == 0 and total_u > 0,
            f"落库任务测试 退出码={code_u}，收集 {total_u} 项，通过 {passed_u} 项",
        )
        failed_u = [name for name, status in outcomes_u.items() if status != "PASSED"]
        for name in failed_u:
            check(False, f"落库任务：{name} -> {outcomes_u[name]}")
            print(f"        ---- {name} 的 traceback 尾部 ----")
            for line in extract_traceback(output_u, name):
                print(f"        {line[:200]}")
            print("        ---- traceback 尾部结束 ----")

        section("4. 前端：门禁 6 的前端半（静默重试一次、用户输入不丢）")
        if args.skip_frontend:
            skip("前端 AI spec：--skip-frontend")
        else:
            check_frontend()

    finally:
        section("5. 清理")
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
