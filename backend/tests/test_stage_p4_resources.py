"""J 组资源治理门禁（P4）。

这一组测的是**纯函数与配置**，不依赖数据库：水位判定、日志配额裁剪、备份份数
裁剪、连接池预算、降级后的有效上限。真实环境的 df / pg_restore / 日志总量 /
降级上限四项实测由 `scripts/verify_j_gates.py` 在容器里跑，两者互补：

* 本文件保证**判定逻辑**正确（阈值边界、并列、裁剪顺序）；
* 验证脚本保证**真的发生了**（水位真的触发、恢复真的成功）。

只测逻辑不测落地会假绿（上一阶段的水位就是「只报告不处置」），
所以每条处置动作都在这里断言它返回了**要执行的动作**，而不只是描述文字。
"""

from __future__ import annotations

import pytest

from app.services.resource_guard import (
    DISK_STOP_BACKUP,
    DISK_STOP_UPLOAD,
    DISK_WARN,
    MEM_DEGRADE_MB,
    MEM_WARN_MB,
    evaluate_disk,
    evaluate_memory,
    plan_backup_prune,
    plan_log_prune,
)

# ---------------------------------------------------------------------------
# J7 磁盘三线
# ---------------------------------------------------------------------------


def test_disk_thresholds_match_the_spec() -> None:
    """三条线的数值必须与 J7 逐字一致，不许自行放宽。"""
    assert (DISK_WARN, DISK_STOP_BACKUP, DISK_STOP_UPLOAD) == (0.70, 0.80, 0.90)


@pytest.mark.parametrize(
    ("used", "expect_warn", "expect_stop_backup", "expect_stop_upload"),
    [
        (0.00, False, False, False),
        (0.699, False, False, False),
        (0.70, True, False, False),  # 恰好 70% 就要告警，不是「超过」
        (0.799, True, False, False),
        (0.80, True, True, False),
        (0.899, True, True, False),
        (0.90, True, True, True),
        (1.00, True, True, True),
    ],
)
def test_disk_lines_are_inclusive_at_the_boundary(
    used: float, expect_warn: bool, expect_stop_backup: bool, expect_stop_upload: bool
) -> None:
    """边界取「达到即触发」。写成 > 会让恰好 80% 时还在写备份，正是要防的事。"""
    state = evaluate_disk(used_fraction=used)
    assert state.warn is expect_warn
    assert state.stop_backup is expect_stop_backup
    assert state.stop_upload is expect_stop_upload


def test_disk_actions_are_executable_not_prose() -> None:
    """处置必须是可执行的动作清单，不是一句描述。

    上一阶段的水位实现返回的 action 是字符串「已暂停新增备份并清理日志」，
    但没有任何代码真的去做。这条用例钉住「返回的动作能被调用方照着执行」。
    """
    state = evaluate_disk(used_fraction=0.85)
    assert "pause_backup" in state.actions
    assert "purge_logs" in state.actions
    assert "stop_upload" not in state.actions  # 85% 还没到 90%

    state90 = evaluate_disk(used_fraction=0.95)
    assert "stop_upload" in state90.actions
    assert "trigger_cleanup" in state90.actions


def test_disk_below_all_lines_has_no_actions() -> None:
    """健康时不产生任何处置动作，避免无谓地停备份。"""
    state = evaluate_disk(used_fraction=0.5)
    assert state.actions == ()


def test_disk_handles_unmeasurable_input() -> None:
    """量不到磁盘时不假装健康也不误触发：明确标为未知。"""
    state = evaluate_disk(used_fraction=None)
    assert state.warn is False
    assert state.stop_upload is False
    assert state.measured is False


# ---------------------------------------------------------------------------
# J7 内存两线
# ---------------------------------------------------------------------------


def test_memory_thresholds_match_the_spec() -> None:
    assert (MEM_WARN_MB, MEM_DEGRADE_MB) == (300, 150)


@pytest.mark.parametrize(
    ("available", "expect_warn", "expect_degrade"),
    [
        (1024, False, False),
        (301, False, False),
        (300, False, False),  # 「小于 300」才告警，等于不算
        (299, True, False),
        (151, True, False),
        (150, True, False),  # 「小于 150」才降级
        (149, True, True),
        (0, True, True),
    ],
)
def test_memory_lines_are_strictly_below(
    available: int, expect_warn: bool, expect_degrade: bool
) -> None:
    """J7 原文是「小于」，与磁盘的「达到」不同，不能统一处理。"""
    state = evaluate_memory(available_mb=available)
    assert state.warn is expect_warn
    assert state.degrade is expect_degrade


def test_memory_degrade_lists_both_required_actions() -> None:
    """降级必须同时停用量写入并把 AI 上限降到 2（J7 括号里的两件事）。"""
    state = evaluate_memory(available_mb=100)
    assert "pause_usage_writes" in state.actions
    assert "cap_ai_concurrency" in state.actions
    assert state.ai_concurrency_cap == 2


def test_memory_normal_has_no_cap() -> None:
    """正常时不设上限，交给网关按上游能力算。"""
    state = evaluate_memory(available_mb=2048)
    assert state.ai_concurrency_cap is None
    assert state.actions == ()


def test_memory_unmeasurable_does_not_degrade() -> None:
    """读不到内存（非 Linux）时不能误降级，否则开发机上 AI 永远只有 2 并发。"""
    state = evaluate_memory(available_mb=None)
    assert state.degrade is False
    assert state.measured is False


# ---------------------------------------------------------------------------
# J3 日志总量硬上限 3GB
# ---------------------------------------------------------------------------


def test_log_prune_keeps_newest_until_under_budget() -> None:
    """超预算时从最旧开始删，删到总量不超过上限即止（不多删）。"""
    # 每份 1GB，共 4 份 = 4GB，上限 3GB → 删最旧 1 份即降到 3GB，恰好达标。
    # 「删到 <= 上限」而不是「< 上限」：多删一份就是白丢一天日志。
    files = [
        ("app-2026-11-01.log.gz", 1_000_000_000, 1),
        ("app-2026-11-02.log.gz", 1_000_000_000, 2),
        ("app-2026-11-03.log.gz", 1_000_000_000, 3),
        ("app-2026-11-04.log.gz", 1_000_000_000, 4),
    ]
    plan = plan_log_prune(files, budget_bytes=3_000_000_000, max_age_days=14, now_day=5)
    assert [name for name, _ in plan.delete] == ["app-2026-11-01.log.gz"]
    assert plan.remaining_bytes == 3_000_000_000
    assert plan.over_budget is False


def test_log_prune_never_deletes_the_active_file() -> None:
    """正在写的那份不能删——删了进程仍持有句柄，空间不释放且日志丢失。"""
    files = [
        ("app.log", 4_000_000_000, 5),  # 活动文件，单份就超预算
    ]
    plan = plan_log_prune(
        files, budget_bytes=3_000_000_000, max_age_days=14, now_day=5, active={"app.log"}
    )
    assert plan.delete == []
    assert plan.over_budget is True  # 如实报告仍超预算，而不是假装达标


def test_log_prune_also_enforces_age() -> None:
    """即使没超总量，超过 14 天的也要删（J3 两个条件同时生效）。"""
    files = [
        ("old.log.gz", 10, 1),  # now=20，已过 19 天
        ("new.log.gz", 10, 19),
    ]
    plan = plan_log_prune(files, budget_bytes=3_000_000_000, max_age_days=14, now_day=20)
    assert [n for n, _ in plan.delete] == ["old.log.gz"]


def test_log_prune_under_budget_deletes_nothing() -> None:
    files = [("a.log.gz", 100, 1), ("b.log.gz", 100, 2)]
    plan = plan_log_prune(files, budget_bytes=3_000_000_000, max_age_days=14, now_day=3)
    assert plan.delete == []
    assert plan.over_budget is False


# ---------------------------------------------------------------------------
# J4 备份保留 3 份 + 5GB 配额
# ---------------------------------------------------------------------------


def test_backup_keeps_at_most_three() -> None:
    """份数上限是硬约束：五份小备份也要删到三份。"""
    files = [(f"db-{i}.sql.gz", 10, i) for i in range(1, 6)]
    plan = plan_backup_prune(files, keep=3, budget_bytes=5_000_000_000)
    assert [n for n, _ in plan.delete] == ["db-1.sql.gz", "db-2.sql.gz"]
    assert len(plan.keep) == 3


def test_backup_quota_can_cut_below_three() -> None:
    """配额优先于份数：三份大备份超 5GB 时，继续删到配额内。

    J4 说「写满宁可告警也不许挤爆数据盘」，所以配额是硬的。
    """
    files = [
        ("db-1.sql.gz", 3_000_000_000, 1),
        ("db-2.sql.gz", 3_000_000_000, 2),
        ("db-3.sql.gz", 3_000_000_000, 3),
    ]
    plan = plan_backup_prune(files, keep=3, budget_bytes=5_000_000_000)
    assert [n for n, _ in plan.delete] == ["db-1.sql.gz", "db-2.sql.gz"]
    assert plan.remaining_bytes == 3_000_000_000


def test_backup_never_deletes_the_last_one() -> None:
    """一份都不留等于没有备份。宁可超配额并告警，也要保住最新那份。"""
    files = [("db-1.sql.gz", 9_000_000_000, 1)]
    plan = plan_backup_prune(files, keep=3, budget_bytes=5_000_000_000)
    assert plan.delete == []
    assert plan.over_budget is True
    assert len(plan.keep) == 1


def test_backup_empty_is_not_an_error() -> None:
    plan = plan_backup_prune([], keep=3, budget_bytes=5_000_000_000)
    assert plan.delete == []
    assert plan.keep == []
    assert plan.over_budget is False
