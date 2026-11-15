"""P1-4 acceptance: RAG assembly, space-scoped retrieval, refusal template, chat UI.

P1-4 阶段验收：C4/C5 的 RAG 组装 + 对话框 UI 的 PASS/FAIL。

一行命令跑起来（在项目根目录）::

    python scripts/_validate_p1_4.py

它只打印你需要的东西：

* 三条门禁逐条的 **PASS / FAIL**（跨书拒绝 / 空检索拒答 / tokens_in 不膨胀）；
* **门禁三的 tokens_in 首末两个数字**（20 轮连聊后，你点名要的）；
* 门禁四：P1-3 七条破坏性门禁**复跑**是否仍全绿；
* 失败那条的 traceback 尾部 30 行；
* 最后一行总数。

关于「门禁四：P0-4 七条测试」的指代
----------------------------------
项目里**没有** P0-4（交接文档序列是 P0-3 → P1-1 → P1-2 → P1-3，全仓 grep「P0-4」零
命中）。数目吻合「七条」且当前全绿的，只有 **P1-3 的七条破坏性门禁**
（``tests/test_stage_p1_3_gates.py``）。本阶段改了 ``gateway._relay`` 的埋点契约，这
七条全部流经 ``gateway.stream``，所以「复跑仍全绿」正是这次改动该有的回归验证。本脚
本按此理解执行门禁四；若你指的是别的七条，请在假设清单回复里更正。

为什么用这个脚本而不是直接跑 pytest
--------------------------------
门禁测试需要真 PostgreSQL（自建 scratch 库 + 跑真迁移，因为 loader 要查真实
``model_channels``、检索依赖迁移 0002 的 ``kb_bigram_tokenize``）与真 Redis（准入闸
的 Lua 预判、埋点计数）。项目有两套 compose 且行为相反，直接 ``pytest`` 在完整栈下会
挂住。本脚本自起一次性容器，不依赖你在跑哪套 compose。

副作用范围：只创建两个临时容器，**不触碰**业务库，不改 .env，不停任何服务。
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

def _resolve_expected_head() -> str:
    """Derive the migration head from the version files, not a literal.

    Returns:
        str: the revision id that no other migration lists as its down_revision.

    This used to be the literal ``"0012_cross_space_link_guard"``, which encoded
    "P1-4 added no migrations" as "the head must be 0012 forever". That is a
    different claim, and it went stale the moment P3-3 added 0013/0014 and P4
    added 0015 -- the gate then failed on a *correct* repository, which trains
    people to ignore red gates.

    What the check actually needs to assert is "alembic reached the head of
    whatever chain is in the tree". Deriving it keeps that assertion intact and
    stops it from rotting. A forked chain (two files nobody points at) raises
    rather than silently picking one, because a fork is a real defect that this
    script should surface, not paper over.
    """
    versions = BACKEND / "alembic" / "versions"
    revisions: dict[str, str | None] = {}
    for path in sorted(versions.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        rev = re.search(r'^revision(?:\s*:\s*[^=]+)?\s*=\s*["\']([^"\']+)["\']', text, re.M)
        down = re.search(r'^down_revision(?:\s*:\s*[^=]+)?\s*=\s*["\']([^"\']+)["\']', text, re.M)
        if rev:
            revisions[rev.group(1)] = down.group(1) if down else None
    if not revisions:
        raise RuntimeError(f"no migration files found under {versions}")
    parents = {d for d in revisions.values() if d}
    heads = [r for r in revisions if r not in parents]
    if len(heads) != 1:
        raise RuntimeError(f"migration chain is forked or empty: heads={heads}")
    return heads[0]


#: 迁移后的 head，**从迁移目录推导**而不是写死版本号（见上方 docstring）。
EXPECTED_HEAD = _resolve_expected_head()

#: C4/C5 的单元测试（纯函数层：预算裁剪、检索、画像）。
RAG_UNIT_FILES = (
    "tests/test_rag_context.py",
    "tests/test_rag_retrieval.py",
)

#: 三条门禁 + 接线断言（端到端，真迁移库 + 真 Redis）。
GATE_FILE = "tests/test_stage_p1_4_rag.py"

#: 门禁四：P1-3 七条破坏性门禁复跑。
P13_GATE_FILE = "tests/test_stage_p1_3_gates.py"

#: 门禁三测试打印的 tokens_in 数字用 ``P14_GATE3_TOKENS`` 作标记（见
#: :data:`_GATE3_LINE`），验收脚本据此提取你点名要的首末两个数。
_GATE3_TEST = "test_gate_3_tokens_in_does_not_grow_with_history"

#: 门禁一：跨书提问被拒（C4 / H1）。三条一起构成完整判据。
GATE1_CASES = (
    "test_gate_1_cross_book_content_never_reaches_the_model",
    "test_gate_1_body_supplied_space_id_is_rejected",
    "test_gate_1_unknown_or_unlicensed_slug_is_404",
)

#: 门禁二：空检索返回拒答模板而非自由发挥（C4）。
GATE2_CASES = (
    "test_gate_2_empty_retrieval_short_circuits_with_the_template",
    "test_gate_2_refusal_is_byte_identical_across_calls",
    "test_gate_2_refusal_still_streams_as_sse",
)

#: C5 预算与历史不累积 + A11 拒答时机（接线断言，与门禁三互补）。
C5_CASES = (
    "test_context_stays_within_the_400_token_budget",
    "test_history_is_capped_at_six_turns",
    "test_client_supplied_system_message_is_stripped",
    "test_no_channel_still_returns_503_json_before_streaming",
)

#: 门禁四的七条（与 _validate_p1_3.py 同名，逐字一致）。
P13_SEVEN_GATES: tuple[str, ...] = (
    "test_gate_1_wrong_key_opens_breaker_and_is_skipped",
    "test_gate_2_qps_limit_prevents_upstream_429",
    "test_gate_3_first_byte_timeout_aborts_and_falls_back",
    "test_gate_4_redis_outage_degrades_without_cascading",
    "test_gate_5_overflow_goes_to_queue_without_blocking_the_loop",
    "test_gate_6_mid_stream_disconnect_is_not_resumed_by_the_gateway",
    "test_gate_7_single_concurrency_channel_never_429s_upstream",
)

#: 前端三个 spec（对话框 UI 与体验项；门禁 6 前端半也在其中）。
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
        ["docker", *args],  # noqa: S607 - docker invoked by partial name, as in P1-2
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

    Args:
        container: name of the throwaway postgres container.
        db: database to connect to.
        sql: the statement to run.

    Returns:
        tuple[int, str]: exit code and stripped output.
    """
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell, no external input
        [  # noqa: S607 - docker invoked by partial name, as in P1-2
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
_PYTEST_LINE = re.compile(r"^(?P<id>\S+::\S+)\s+(?P<status>PASSED|FAILED|ERROR|SKIPPED)\b")

#: Matches the underscore rule pytest prints above a failure's traceback.
_TB_HEADER = re.compile(r"^_{5,}\s+(?P<name>\S+)\s+_{5,}$")

#: Matches the machine-readable tokens_in line the gate-3 test prints.
_GATE3_LINE = re.compile(
    r"P14_GATE3_TOKENS\s+first=(?P<first>\d+)\s+last=(?P<last>\d+)"
    r"\s+cumulative=(?P<cum>\d+)"
)


def run_pytest(
    python: str, env: dict[str, str], files: list[str], *, capture_stdout: bool = False
) -> tuple[int, dict[str, str], str]:
    """Run pytest over the given files and collect per-test outcomes.

    Args:
        python: interpreter from :func:`find_python`.
        env: environment from :func:`test_env`.
        files: test paths relative to ``backend/``.
        capture_stdout: pass ``-s`` so a test's own ``print`` reaches the captured
            output. Used only for the gate-3 run, which prints the tokens_in numbers.

    Returns:
        tuple[int, dict[str, str], str]: exit code, a map of short test name to
        outcome, and the raw combined output.
    """
    argv = [python, "-m", "pytest", "-v", "--color=no", "--tb=short"]
    if capture_stdout:
        argv.append("-s")
    argv.extend(files)
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell, no external input
        argv,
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

    Args:
        output: raw combined pytest output.
        test_name: the short test function name to locate.
        tail: how many trailing lines of the block to return.

    Returns:
        list[str]: the traceback lines, or a one-line explanation when the block
        could not be located.
    """
    lines = output.splitlines()
    start: int | None = None
    for index, line in enumerate(lines):
        header = _TB_HEADER.match(line.strip())
        if header and test_name in header.group("name"):
            start = index
            break
    if start is None:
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

    A case that did not run at all is reported as FAIL, not silently skipped.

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


def report_gate3_tokens(output: str) -> None:
    """Extract and print the gate-3 tokens_in first/last numbers the user asked for.

    The stage prompt says the operator pastes back "20 轮后 tokens_in 的首末两个数
    字". These come from the gate-3 test's own ``print`` (real measured values, not
    invented). If the test did not print them -- because it failed before reaching
    the print -- report that honestly rather than showing a number that was never
    measured.

    Args:
        output: raw pytest output from the ``-s`` gate-3 run.
    """
    match = _GATE3_LINE.search(output)
    if match is None:
        print("  （门禁三未打印 tokens_in 数字 —— 它没跑到最后，见上面的 FAIL/traceback）")
        return
    first = int(match.group("first"))
    last = int(match.group("last"))
    cum = int(match.group("cum"))
    print(f"  >>> 门禁三 tokens_in：首轮={first}  末轮(第20轮)={last}  累积={cum}")
    print(f"      末/首 = {last / max(first, 1):.2f} 倍（历史累积会远大于 4 倍）")
    check(last <= first * 4 + 200, f"门禁三：tokens_in 未随历史线性膨胀（末{last} ≤ 首{first}×4）")


def check_frontend() -> None:
    """Run the three front-end AI specs, if the toolchain is present.

    Reported as SKIP rather than PASS when ``node_modules`` is missing (J2 forbids
    ``npm install`` on the production box).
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
        f"前端对话框 UI 三件套（SSE / 状态机 / 面板）全绿（退出码 {proc.returncode}）",
    )
    if proc.returncode != 0:
        tail = [line for line in out.splitlines() if "×" in line or "FAIL" in line][:10]
        for line in tail:
            print(f"        {line.strip()[:200]}")


def main() -> int:
    """Run every P1-4 gate and print the PASS/FAIL summary.

    Returns:
        int: process exit code, 0 when all checks passed.
    """
    parser = argparse.ArgumentParser(description="P1-4 阶段验收（RAG 组装 + 对话框 UI）")
    parser.add_argument("--keep-db", action="store_true", help="跑完不删临时容器（排查用）")
    parser.add_argument("--skip-frontend", action="store_true", help="不跑前端 vitest")
    args = parser.parse_args()

    if shutil.which("docker") is None:
        print("找不到 docker 命令。请先启动 Docker Desktop 再重试。")
        return 1

    python = find_python()
    suffix = uuid.uuid4().hex[:8]
    pg_name = f"kbsite-p14-pg-{suffix}"
    rd_name = f"kbsite-p14-rd-{suffix}"
    # S311 does not apply: ports are chosen to avoid collisions, not for security.
    pg_port = random.randint(57000, 57499)  # noqa: S311 - collision avoidance only
    rd_port = random.randint(57500, 57999)  # noqa: S311 - collision avoidance only
    db = "kbsite_p14"
    dsn = f"postgresql+asyncpg://kbsite:kbsite_dev_password@127.0.0.1:{pg_port}/{db}"
    env = test_env(pg_port, rd_port)

    print("=" * 72)
    print("kb-site P1-4 验收（RAG 组装 / space_id 强制过滤 / 拒答模板 / 对话框 UI）")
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
        for ext in ("pg_trgm", "unaccent"):
            code, _ = psql(pg_name, db, f"CREATE EXTENSION IF NOT EXISTS {ext}")
            check(code == 0, f"扩展 {ext} 已安装")

        section(f"1. 迁移 up 到 head（head 从迁移目录推导：{EXPECTED_HEAD}）")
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

        section("2. C4/C5 单元测试（预算裁剪 / 检索 / 画像）")
        code, outcomes, output = run_pytest(python, env, list(RAG_UNIT_FILES))
        total = len(outcomes)
        passed = sum(1 for status in outcomes.values() if status == "PASSED")
        check(
            code == 0 and total > 0,
            f"pytest 退出码={code}，收集 {total} 项，通过 {passed} 项",
        )
        for name, status in sorted(outcomes.items()):
            if status != "PASSED":
                check(False, f"单元测试：{name} -> {status}")
                for line in extract_traceback(output, name):
                    print(f"        {line[:200]}")

        section("3. 端到端门禁套件（门禁一 / 门禁二 / 门禁三 / C5 接线）")
        code_g, outcomes_g, output_g = run_pytest(python, env, [GATE_FILE])
        total_g = len(outcomes_g)
        passed_g = sum(1 for status in outcomes_g.values() if status == "PASSED")
        check(
            code_g == 0 and total_g > 0,
            f"pytest 退出码={code_g}，收集 {total_g} 项，通过 {passed_g} 项",
        )

        section("  门禁一：跨书提问被拒（C4 / H1）")
        report_gate(outcomes_g, output_g, GATE1_CASES, "门禁一")

        section("  门禁二：空检索返回拒答模板而非自由发挥（C4）")
        report_gate(outcomes_g, output_g, GATE2_CASES, "门禁二")

        section("  门禁三：连聊 20 轮后 tokens_in 不随历史线性膨胀（C5）")
        report_gate(outcomes_g, output_g, (_GATE3_TEST,), "门禁三")

        section("  C5 接线断言（预算 / 6 轮 / system 过滤 / A11 拒答时机）")
        report_gate(outcomes_g, output_g, C5_CASES, "C5 接线")

        # 单独再跑一次门禁三、带 -s，把它 print 的 tokens_in 首末数字捞出来。
        section("  门禁三 tokens_in 首末两个数字（你点名要的）")
        _code3, _out3, output3 = run_pytest(
            python, env, [f"{GATE_FILE}::{_GATE3_TEST}"], capture_stdout=True
        )
        report_gate3_tokens(output3)

        section("4. 门禁四：P1-3 七条破坏性门禁复跑仍全绿")
        code_p, outcomes_p, output_p = run_pytest(python, env, [P13_GATE_FILE])
        check(
            code_p == 0,
            f"P1-3 七条门禁复跑 退出码={code_p}（本阶段改了 gateway._relay 埋点契约，"
            f"这七条是它的回归网）",
        )
        report_gate(outcomes_p, output_p, P13_SEVEN_GATES, "门禁四(P1-3)")

        section("5. 前端：对话框 UI 与体验项（乐观上屏 / 草稿 / 打字光标 / 排队 / 取消）")
        if args.skip_frontend:
            skip("前端 AI spec：--skip-frontend")
        else:
            check_frontend()

    finally:
        section("6. 清理")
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
