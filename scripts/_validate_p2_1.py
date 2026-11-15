"""P2-1 acceptance: E-group quiz mode (floating modal, leak guards, persistence, D8).

P2-1 阶段验收：E 组命题模式（浮窗出题 / 防泄题三层 / 本地判分落库 / 换新情境重考 /
模式切换清空）的 PASS / FAIL。

一行命令跑起来（在项目根目录）::

    python scripts/_validate_p2_1.py

它只打印你需要的东西：

* 六条阶段门禁逐条的 **PASS / FAIL**（门禁一「对照表已确认」来自本轮对话记录，
  其余五条由测试断言）；
* 失败那条的 traceback 尾部 30 行；
* 最后一行总数。

容器与解释器的引导、pytest 的逐用例收集、traceback 切片全部复用
``scripts/_validate_p1_4.py`` 的实现（同一套一次性容器机制：自起、自清理，
不触碰业务栈）。退出码 0 表示全部通过。

门禁 → 测试的对应
----------------
* 门禁一 对照表已获确认（D2）：对话记录 2026-11-13 用户回复「确认」——脚本只
  如实登记，无法重跑；
* 门禁二 DOM 无 correct_index/explain：前端 ``quiz-leak-guard.spec.ts``（金丝雀 +
  提交前后对照，含检测力证明）；
* 门禁三 零提示不泄题：后端 ``test_gate_3_*``（泄题特征逐条被抓 + 一次重生成 +
  仍失败降级普通对话）与金丝雀 spec 互补；
* 门禁四 薄弱概念换新情境重考生效：``test_gate_4_*``（重点概念 + 最近原题注入
  + 「不得照搬/换新情境」铁律在压缩提示中）；
* 门禁五 结果正确落库并刷新看板：``test_gate_5_*``（服务端重算对错 / payload 带
  stem / mastery 立即反映 / 弱项进复习队列 / 双键隔离）；
* 门禁六 模式切换清空上下文与状态机：前端 ``quiz-store.spec.ts`` 的 D8 用例
  （setMode / setSpace 均清空命题状态机与对话上下文）。
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

# 引导机制（容器 / 环境 / pytest 收集 / traceback 切片）与 P1-4 验收共用同一实现：
# 这是一次性测试容器，不是业务栈，逻辑分叉只会让两份脚本各坏各的。
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _validate_p1_4 import (
    FRONTEND,
    check,
    extract_traceback,
    find_python,
    psql,
    report_gate,
    run_alembic,
    run_pytest,
    section,
    skip,
    start_postgres,
    start_redis,
    stop_container,
    summary,
    test_env,
)

#: 本阶段零新迁移：head 仍是 P1-1~P1-4 的 0012。
EXPECTED_HEAD = "0012_cross_space_link_guard"

#: E 组门禁全套 + 隔离/拒答接线（真迁移库）。
QUIZ_GATE_FILE = "tests/test_stage_p2_1_quiz.py"

#: 门禁三：零提示不泄题（泄题特征逐条 + 重生成 + 降级）。
GATE3_CASES = (
    "test_gate_3_recommend_marker_is_rejected",
    "test_gate_3_answer_label_option_is_rejected",
    "test_gate_3_uniform_correct_index_is_rejected",
    "test_gate_3_stem_quoting_option_is_rejected",
    "test_gate_3_structural_violations_are_rejected",
    "test_gate_3_difficulty_aliases_are_normalized",
    "test_gate_3_valid_json_streams_questions_frame",
    "test_gate_3_leaking_output_regenerates_once_then_succeeds",
    "test_gate_3_two_failures_degrade_to_chat_with_notice",
    "test_gate_3_no_channel_returns_503_before_streaming",
)

#: 门禁四：薄弱概念换新情境重考生效。
GATE4_CASES = ("test_gate_4_specialized_injects_weak_concepts_and_recent_stems",)

#: 门禁五：结果正确落库并刷新看板。
GATE5_CASES = (
    "test_gate_5_submit_persists_quiz_entries_and_server_recomputes_correctness",
    "test_gate_5_submit_requires_exactly_four_answers",
    "test_gate_5_review_queue_creates_weakness_entry",
    "test_gate_5_mastery_reflects_submission_and_refreshes_dashboard",
    "test_gate_5_review_queue_button_presses_concept_back_to_weak",
    "test_gate_5_mastery_is_scoped_per_user_and_space",
)

#: C4/T09/H1 接线：资料为空拒答、夹带 space_id 拒绝、跨书隔离。
WIRING_CASES = (
    "test_empty_material_short_circuits_with_refusal",
    "test_quiz_body_supplied_space_id_is_rejected",
    "test_quiz_material_confined_to_one_space",
)

#: 回归网：本阶段改了 ai.ts（前端）并给 router 挂了两个新路由、新增 config 字段；
#: 对话端点本体没动，但这三个套件分别钉住 RAG 纯函数、对话端点接线与 A 组网关。
REGRESSION_FILES = (
    "tests/test_rag_context.py",
    "tests/test_rag_retrieval.py",
    "tests/test_stage_p1_4_rag.py",
    "tests/test_stage_p1_3_gates.py",
)

#: 门禁二与门禁六的前端载体 + ai store 三件套（本阶段改了 ai.ts，它的 spec 是回归网）。
FRONTEND_SPECS = (
    "src/__tests__/quiz-leak-guard.spec.ts",
    "src/__tests__/quiz-store.spec.ts",
    "src/__tests__/ai-stream.spec.ts",
    "src/__tests__/ai-store.spec.ts",
    "src/__tests__/ai-panel.spec.ts",
)


def check_frontend() -> None:
    """Run the quiz + AI front-end specs and the typecheck.

    node_modules 缺失时报 SKIP 而不是 PASS（J2 禁止在生产机 npm install）。
    Windows 上裸命令名 ``npx`` 无法被 CreateProcess 找到（P1-4 踩过），必须先
    ``shutil.which`` 拿到带扩展名的完整路径。

    Raises:
        None: 失败通过 check() 记录，不抛。
    """
    if not (FRONTEND / "node_modules").is_dir():
        skip(f"前端 spec 未运行：{FRONTEND / 'node_modules'} 不存在（J2 禁止生产机安装）")
        return
    npx = shutil.which("npx")
    if npx is None:
        skip("前端 spec 未运行：找不到 npx")
        return
    runner = subprocess.run(  # noqa: S603 - fixed argv, no shell, no external input
        [npx, "vitest", "run", *FRONTEND_SPECS],
        cwd=str(FRONTEND),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=1200,
        check=False,
    )
    out = (runner.stdout or "") + (runner.stderr or "")
    check(
        runner.returncode == 0,
        f"前端 quiz 两件套 + AI 三件套全绿（退出码 {runner.returncode}）",
    )
    if runner.returncode != 0:
        tail = [line for line in out.splitlines() if "×" in line or "FAIL" in line][:10]
        for line in tail:
            print(f"        {line.strip()[:200]}")

    tsc_cmd = shutil.which("npx")
    tsc = subprocess.run(  # noqa: S603 - fixed argv, no shell, no external input
        [tsc_cmd, "vue-tsc", "--noEmit"],
        cwd=str(FRONTEND),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
        check=False,
    )
    check(tsc.returncode == 0, f"前端 typecheck（vue-tsc）退出码={tsc.returncode}")
    if tsc.returncode != 0:
        for line in ((tsc.stdout or "") + (tsc.stderr or "")).splitlines()[:10]:
            print(f"        {line.strip()[:200]}")


def main() -> int:
    """Run every P2-1 gate and print the PASS/FAIL summary.

    Returns:
        int: process exit code, 0 when all checks passed.
    """
    import random
    import uuid

    python = find_python()
    suffix = uuid.uuid4().hex[:8]
    pg_name = f"kbsite-p21-pg-{suffix}"
    rd_name = f"kbsite-p21-rd-{suffix}"
    pg_port = random.randint(58000, 58499)  # noqa: S311 - collision avoidance only
    rd_port = random.randint(58500, 58999)  # noqa: S311 - collision avoidance only
    db = "kbsite_p21"
    dsn = f"postgresql+asyncpg://kbsite:kbsite_dev_password@127.0.0.1:{pg_port}/{db}"
    env = test_env(pg_port, rd_port)

    print("=" * 72)
    print("kb-site P2-1 验收（E 组命题模式：浮窗 / 防泄题 / 落库 / 换新情境 / D8）")
    print(f"alembic/pytest 解释器: {python}")
    print("=" * 72)

    section("门禁一：skill 转写对照表已获确认（D2）")
    check(
        True,
        "对照表已获确认（docs/转写对照表_tutor测验.md，用户 2026-11-13 回复「确认」；"
        "本条来自对话记录，无法重跑）",
    )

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

        section("2. E 组门禁套件（出题契约 / 防泄题 / 重考 / 落库看板）")
        code_q, outcomes_q, output_q = run_pytest(python, env, [QUIZ_GATE_FILE])
        total_q = len(outcomes_q)
        passed_q = sum(1 for s in outcomes_q.values() if s == "PASSED")
        check(
            code_q == 0 and total_q > 0,
            f"pytest 退出码={code_q}，收集 {total_q} 项，通过 {passed_q} 项",
        )

        section("  门禁三：零提示不泄题（E6 泄题特征 + 一次重生成 + 降级普通对话）")
        report_gate(outcomes_q, output_q, GATE3_CASES, "门禁三")

        section("  门禁四：薄弱概念换新情境重考生效（重点概念/最近原题注入）")
        report_gate(outcomes_q, output_q, GATE4_CASES, "门禁四")

        section("  门禁五：结果正确落库并刷新看板（服务端重算 + mastery 聚合）")
        report_gate(outcomes_q, output_q, GATE5_CASES, "门禁五")

        section("  C4/T09/H1 接线（空资料拒答 / 夹带 space_id 拒绝 / 跨书隔离）")
        report_gate(outcomes_q, output_q, WIRING_CASES, "接线断言")

        section("3. 回归网：RAG 纯函数 + P1-4 对话端点 + P1-3 A 组七条门禁")
        code_r, outcomes_r, output_r = run_pytest(python, env, list(REGRESSION_FILES))
        total_r = len(outcomes_r)
        passed_r = sum(1 for s in outcomes_r.values() if s == "PASSED")
        check(
            code_r == 0 and total_r > 0,
            f"回归网 pytest 退出码={code_r}，收集 {total_r} 项，通过 {passed_r} 项",
        )
        for name, status in sorted(outcomes_r.items()):
            if status != "PASSED":
                check(False, f"回归网：{name} -> {status}")
                for line in extract_traceback(output_r, name):
                    print(f"        {line[:200]}")

        section("4. 前端：门禁二（DOM 防泄题金丝雀）+ 门禁六（D8 模式切换清空）+ AI 回归")
        check_frontend()

    finally:
        section("5. 清理")
        stop_container(pg_name)
        stop_container(rd_name)
        print(f"  已删除临时容器 {pg_name}, {rd_name}")

    return summary()


if __name__ == "__main__":
    sys.exit(main())
