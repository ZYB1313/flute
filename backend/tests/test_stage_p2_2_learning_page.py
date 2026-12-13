"""P2-2 acceptance: C8 learning page — dashboard, review due, export, purge.

The stage gate is 「看板为聚合计算且代码里无任何文件写入」. Both halves are
asserted here:

* **聚合计算** — the dashboard is derived from ``learning_entries`` rows on every
  call. Proven by mutating a row and observing the number change, not by reading
  a docstring that claims it;
* **无任何文件写入** — an AST walk over the shipped modules looks for real write
  calls. Text matching was tried on an earlier stage and produced a false
  positive on a docstring that merely *mentioned* a filename, so this parses.

Also covers 假设⑧ (purge deletes learning_entries for that user only, never the
account or the licence; v2.0.1 需求12 起 highlights 保留不删) and 假设⑨ (export
streams, never lands a file).
"""

from __future__ import annotations

import ast
import json
import uuid
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import EntryType, SpaceVisibility, UserRole, UserStatus
from app.models.highlight import Highlight
from app.models.learning import LearningEntry
from app.models.node import Node
from app.models.space import Space
from app.models.user import User

_BACKEND = Path(__file__).resolve().parent.parent


async def _user(session: AsyncSession, email: str) -> User:
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    return user


async def _space(session: AsyncSession, slug: str) -> Space:
    space = Space(name=slug, slug=slug, visibility=SpaceVisibility.LICENSED)
    session.add(space)
    await session.flush()
    return space


async def _quiz_row(
    session: AsyncSession,
    *,
    user: User,
    space: Space,
    concept: str,
    correct: bool,
    chapter: str = "01-极限",
) -> LearningEntry:
    row = LearningEntry(
        user_id=user.id,
        space_id=space.id,
        chapter=chapter,
        entry_type=EntryType.QUIZ,
        concept_name=concept,
        severity=None,
        payload={"is_correct": correct, "stem": f"{concept} 的题干"},
        tokens_used=None,
    )
    session.add(row)
    await session.flush()
    return row


async def _weakness_row(
    session: AsyncSession,
    *,
    user: User,
    space: Space,
    concept: str,
    severity: str = "错误",
    chapter: str = "01-极限",
) -> LearningEntry:
    row = LearningEntry(
        user_id=user.id,
        space_id=space.id,
        chapter=chapter,
        entry_type=EntryType.WEAKNESS,
        concept_name=concept,
        severity=severity,
        payload={"evidence": "第 1 题：讲错", "suggestion": "重看定义", "source": "feynman"},
        tokens_used=None,
    )
    session.add(row)
    await session.flush()
    return row


# ---------------------------------------------------------------------------
# 门禁：看板是聚合计算，不是读文件
# ---------------------------------------------------------------------------


async def test_dashboard_is_recomputed_from_rows(session: AsyncSession) -> None:
    """The dashboard number changes when a row is added (C8 聚合).

    A cached or file-backed dashboard would return the stale number. Calling
    twice with a write in between is the only assertion that distinguishes
    "computed" from "stored".
    """
    from app.services.mastery_service import compute_dashboard

    user = await _user(session, "dash-live@example.com")
    space = await _space(session, "dash-book")
    await _quiz_row(session, user=user, space=space, concept="极限", correct=True)

    before = await compute_dashboard(session, user_id=user.id, space_id=space.id)
    assert before["stats"]["total_attempts"] == 1

    await _quiz_row(session, user=user, space=space, concept="连续", correct=False)
    after = await compute_dashboard(session, user_id=user.id, space_id=space.id)

    assert after["stats"]["total_attempts"] == 2, "看板必须实时聚合，不能是缓存或落文件的快照"
    assert after["stats"]["accuracy_pct"] == 50.0


async def test_dashboard_counts_weaknesses_and_feynman_rounds(session: AsyncSession) -> None:
    """Weak concepts and feynman rounds both surface on the dashboard (C8)."""
    from app.services.mastery_service import compute_dashboard

    user = await _user(session, "dash-weak@example.com")
    space = await _space(session, "dash-weak-book")
    await _weakness_row(session, user=user, space=space, concept="ε-δ 语言", severity="错误")
    await _weakness_row(session, user=user, space=space, concept="夹逼定理", severity="含糊")
    session.add(
        LearningEntry(
            user_id=user.id,
            space_id=space.id,
            chapter="01-极限",
            entry_type=EntryType.FEYNMAN,
            concept_name=None,
            severity=None,
            payload={"round_id": "r1", "weakness_count": 2},
            tokens_used=None,
        )
    )
    await session.flush()

    dash = await compute_dashboard(session, user_id=user.id, space_id=space.id)
    assert dash["stats"]["weakness_count"] == 2
    assert dash["stats"]["feynman_rounds"] == 1
    names = {w["concept_name"] for w in dash["weaknesses"]}
    assert names == {"ε-δ 语言", "夹逼定理"}
    # 错误 must sort ahead of 含糊 (F56 / D7 ordering).
    assert dash["weaknesses"][0]["severity"] == "错误"


async def test_dashboard_is_scoped_to_user_and_book(session: AsyncSession) -> None:
    """C3: another user's rows and another book's rows never leak in."""
    from app.services.mastery_service import compute_dashboard

    me = await _user(session, "dash-me@example.com")
    other = await _user(session, "dash-other@example.com")
    mine = await _space(session, "dash-mine")
    another = await _space(session, "dash-another")

    await _quiz_row(session, user=me, space=mine, concept="我的概念", correct=True)
    await _quiz_row(session, user=other, space=mine, concept="别人的概念", correct=False)
    await _quiz_row(session, user=me, space=another, concept="别书的概念", correct=False)

    dash = await compute_dashboard(session, user_id=me.id, space_id=mine.id)
    assert dash["stats"]["total_attempts"] == 1
    assert {c["concept_name"] for c in dash["concepts"]} == {"我的概念"}


async def test_dashboard_of_an_empty_user_is_zeroed_not_an_error(session: AsyncSession) -> None:
    """A brand-new reader gets a zeroed dashboard, not a 500 (K4)."""
    from app.services.mastery_service import compute_dashboard

    user = await _user(session, "dash-empty@example.com")
    space = await _space(session, "dash-empty-book")
    dash = await compute_dashboard(session, user_id=user.id, space_id=space.id)
    assert dash["stats"]["total_attempts"] == 0
    assert dash["stats"]["accuracy_pct"] == 0.0
    assert dash["concepts"] == []
    assert dash["weaknesses"] == []


# ---------------------------------------------------------------------------
# C8 「今日待复习 N 条」
# ---------------------------------------------------------------------------


async def test_review_due_counts_only_pending_concepts(session: AsyncSession) -> None:
    """「今日待复习」counts weak concepts not yet re-tested successfully (C8).

    A concept that was weak but has since been answered correctly is no longer
    due. Counting raw weakness rows would keep nagging the reader about something
    they already fixed.
    """
    from app.services.mastery_service import compute_review_due

    user = await _user(session, "due@example.com")
    space = await _space(session, "due-book")
    await _weakness_row(session, user=user, space=space, concept="还没复习的")
    await _weakness_row(session, user=user, space=space, concept="已复习对的")
    await _quiz_row(session, user=user, space=space, concept="已复习对的", correct=True)

    due = await compute_review_due(session, user_id=user.id, space_id=space.id)
    assert due["count"] == 1, f"只应剩 1 条待复习，实际 {due}"
    assert [c["concept_name"] for c in due["items"]] == ["还没复习的"]


async def test_review_due_is_zero_for_a_new_reader(session: AsyncSession) -> None:
    """No rows means zero due, and the card can render 0 rather than hide brokenly."""
    from app.services.mastery_service import compute_review_due

    user = await _user(session, "due-empty@example.com")
    space = await _space(session, "due-empty-book")
    due = await compute_review_due(session, user_id=user.id, space_id=space.id)
    assert due["count"] == 0
    assert due["items"] == []


# ---------------------------------------------------------------------------
# 假设⑨ — export streams, never writes a file
# ---------------------------------------------------------------------------


async def test_export_yields_every_owned_row_as_json(session: AsyncSession) -> None:
    """Export carries learning entries and highlights for this user+book (C8)."""
    from app.services.mastery_service import export_learning_data

    user = await _user(session, "export@example.com")
    space = await _space(session, "export-book")
    await _quiz_row(session, user=user, space=space, concept="极限", correct=True)
    await _weakness_row(session, user=user, space=space, concept="夹逼定理")

    node = Node(
        id=uuid.uuid4(),
        space_id=space.id,
        path="01-极限/定义.md",
        title="定义",
    )
    session.add(node)
    await session.flush()
    session.add(
        Highlight(
            user_id=user.id,
            space_id=space.id,
            node_id=node.id,
            chapter_path="01-极限",
            anchor_text="任意 ε",
            highlighted_text="任意 ε",
            context_before="",
            context_after="",
        )
    )
    await session.flush()

    chunks = [chunk async for chunk in export_learning_data(
        session, user_id=user.id, space_id=space.id
    )]
    text = "".join(chunks)
    payload = json.loads(text)

    assert payload["version"] == 1
    assert len(payload["learning_entries"]) == 2
    assert len(payload["highlights"]) == 1
    assert payload["highlights"][0]["highlighted_text"] == "任意 ε"


async def test_export_excludes_other_users_rows(session: AsyncSession) -> None:
    """C3 again: an export must not become a data-leak vector."""
    from app.services.mastery_service import export_learning_data

    me = await _user(session, "export-me@example.com")
    other = await _user(session, "export-other@example.com")
    space = await _space(session, "export-shared")
    await _quiz_row(session, user=me, space=space, concept="我的", correct=True)
    await _quiz_row(session, user=other, space=space, concept="别人的", correct=False)

    text = "".join(
        [c async for c in export_learning_data(session, user_id=me.id, space_id=space.id)]
    )
    payload = json.loads(text)
    assert len(payload["learning_entries"]) == 1
    assert payload["learning_entries"][0]["concept_name"] == "我的"
    assert "别人的" not in text


async def test_export_is_incremental_not_one_buffered_blob(session: AsyncSession) -> None:
    """Export yields more than one chunk, so it can stream (J1 / 假设⑨).

    A single yielded string would mean the whole export was built in memory
    first -- the thing J1's low-memory rule and the no-file rule both push against.
    """
    from app.services.mastery_service import export_learning_data

    user = await _user(session, "export-stream@example.com")
    space = await _space(session, "export-stream-book")
    for index in range(5):
        await _quiz_row(session, user=user, space=space, concept=f"c{index}", correct=True)

    chunks = [c async for c in export_learning_data(session, user_id=user.id, space_id=space.id)]
    assert len(chunks) > 1, "导出应当分块产出而不是一次性拼好"


# ---------------------------------------------------------------------------
# 假设⑧ — one-click purge
# ---------------------------------------------------------------------------


async def test_purge_removes_learning_but_keeps_highlights_and_account(
    session: AsyncSession,
) -> None:
    """一键清空删学习记录、**保留划线**、不动账号与授权（v2.0.1 需求12 有意变更）。

    旧语义连划线一起删；v2.0.1 起划线是读者对原文的标注，不随清空删除。
    返回字典 highlights 键恒 0（用户授权的行为变更）。
    """
    from app.services.mastery_service import purge_learning_data

    user = await _user(session, "purge@example.com")
    space = await _space(session, "purge-book")
    await _quiz_row(session, user=user, space=space, concept="a", correct=True)
    await _weakness_row(session, user=user, space=space, concept="b")
    node = Node(id=uuid.uuid4(), space_id=space.id, path="p.md", title="p")
    session.add(node)
    await session.flush()
    session.add(
        Highlight(
            user_id=user.id,
            space_id=space.id,
            node_id=node.id,
            chapter_path="c",
            anchor_text="x",
            highlighted_text="x",
            context_before="",
            context_after="",
        )
    )
    await session.flush()

    result = await purge_learning_data(session, user_id=user.id, space_id=space.id)
    await session.flush()
    assert result["learning_entries"] == 2
    # v2.0.1 需求12：划线保留，恒报 0。
    assert result["highlights"] == 0

    assert await session.scalar(
        select(func.count()).select_from(LearningEntry).where(LearningEntry.user_id == user.id)
    ) == 0
    # 划线仍在（正对照：上面先建了 1 条，证明不是检测写坏恒 0）。
    assert await session.scalar(
        select(func.count()).select_from(Highlight).where(Highlight.user_id == user.id)
    ) == 1
    # The account survives: purging learning data is not deleting the user.
    assert await session.scalar(select(User.id).where(User.id == user.id)) == user.id


async def test_purge_does_not_touch_another_user_or_another_book(
    session: AsyncSession,
) -> None:
    """C3: purge is double-keyed, so it cannot wipe someone else's history."""
    from app.services.mastery_service import purge_learning_data

    me = await _user(session, "purge-me@example.com")
    other = await _user(session, "purge-other@example.com")
    mine = await _space(session, "purge-mine")
    another = await _space(session, "purge-another")
    await _quiz_row(session, user=me, space=mine, concept="删我", correct=True)
    await _quiz_row(session, user=other, space=mine, concept="别删别人", correct=True)
    await _quiz_row(session, user=me, space=another, concept="别删别书", correct=True)

    await purge_learning_data(session, user_id=me.id, space_id=mine.id)
    await session.flush()

    remaining = (
        await session.execute(select(LearningEntry.concept_name))
    ).scalars().all()
    assert set(remaining) == {"别删别人", "别删别书"}


async def test_purge_is_idempotent(session: AsyncSession) -> None:
    """A second purge reports zero rather than erroring (K4)."""
    from app.services.mastery_service import purge_learning_data

    user = await _user(session, "purge-twice@example.com")
    space = await _space(session, "purge-twice-book")
    await _quiz_row(session, user=user, space=space, concept="a", correct=True)

    first = await purge_learning_data(session, user_id=user.id, space_id=space.id)
    second = await purge_learning_data(session, user_id=user.id, space_id=space.id)
    assert first["learning_entries"] == 1
    assert second["learning_entries"] == 0


# ---------------------------------------------------------------------------
# 门禁：代码里无任何文件写入（AST，不是文本匹配）
# ---------------------------------------------------------------------------


#: Modules this stage ships or extends. The gate is about THESE, not the whole
#: repo: import tooling legitimately writes files and is out of scope for C8.
_GUARDED_MODULES = (
    "app/services/feynman_service.py",
    "app/services/mastery_service.py",
    "app/api/v1/feynman.py",
    "app/api/v1/learning.py",
    "app/models/prompt_template.py",
)

#: Calls that would write to a filesystem. ``open`` is included because a write
#: mode is the commonest way to do it; the mode argument is inspected below.
_WRITE_CALLS = frozenset(
    {
        "write_text",
        "write_bytes",
        "mkdir",
        "makedirs",
        "touch",
        "rename",
        "replace",
        "remove",
        "unlink",
        "rmtree",
        "copyfile",
        "copy",
        "copy2",
        "dump",
    }
)

_WRITE_MODES = frozenset({"w", "a", "x", "w+", "a+", "x+", "wb", "ab", "xb", "w+b", "a+b"})


def test_no_filesystem_writes_in_the_learning_or_feynman_modules() -> None:
    """C2 / C8 / D6 / J1: the dashboard and export never touch a filesystem.

    Parsed as an AST rather than grepped. An earlier stage's substring check
    flagged a docstring that merely mentioned a filename; an AST walk only sees
    real calls, so prose cannot trip it -- and it also catches a write hidden in
    a nested call, which text matching would miss.

    ``json.dump`` is included even though ``json.dumps`` is fine: the former takes
    a file handle, and confusing the two is exactly how a "streaming" export ends
    up writing a temp file.
    """
    offenders: list[str] = []
    for rel in _GUARDED_MODULES:
        path = _BACKEND / rel
        assert path.is_file(), f"缺少受检模块 {rel}"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func_node = node.func
            name = (
                func_node.attr
                if isinstance(func_node, ast.Attribute)
                else func_node.id
                if isinstance(func_node, ast.Name)
                else ""
            )
            if name in _WRITE_CALLS:
                # ``json.dump`` writes to a handle; ``Path.replace`` renames.
                # Both are real writes regardless of the receiver.
                offenders.append(f"{rel}:{node.lineno} {name}()")
            if name == "open":
                mode = None
                if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
                    mode = node.args[1].value
                for keyword in node.keywords:
                    if keyword.arg == "mode" and isinstance(keyword.value, ast.Constant):
                        mode = keyword.value.value
                if isinstance(mode, str) and mode in _WRITE_MODES:
                    offenders.append(f"{rel}:{node.lineno} open(mode={mode!r})")

    assert not offenders, "C8/D6 违反：学习数据面出现文件写入\n  " + "\n  ".join(offenders)


def test_no_filesystem_path_literals_in_the_feynman_prompt_path() -> None:
    """D6: no filesystem path in any STRING LITERAL of the feynman modules.

    Checked over parsed string constants, not the raw source text. A substring
    scan flagged this module's own comment explaining that the prompt contains
    "NO StudyVault reference" -- prose about the absence of a path is not a path.
    The same false positive bit an earlier stage's password check, so the AST
    approach is used from the start here.

    Docstrings are excluded for the same reason: they are documentation, never
    injected into a prompt or used as a path. What matters is the literals that
    actually reach the model or the filesystem.
    """
    # These are NEEDLES to search for, not paths this test uses. S108 flags the
    # "/tmp/" literal as insecure temp-file usage, which is a false positive: the
    # string is never opened, joined or passed to any filesystem call -- it is
    # compared against string constants found in the modules under inspection.
    forbidden_fragments = ("StudyVault", "C:\\", "/tmp/", "concepts/", ".md")  # noqa: S108
    offenders: list[str] = []
    for rel in ("app/services/feynman_service.py", "app/api/v1/feynman.py"):
        path = _BACKEND / rel
        tree = ast.parse(path.read_text(encoding="utf-8"))

        docstring_nodes: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(
                node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
            ):
                body = getattr(node, "body", [])
                if (
                    body
                    and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)
                ):
                    docstring_nodes.add(id(body[0].value))

        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            if id(node) in docstring_nodes:
                continue
            for fragment in forbidden_fragments:
                if fragment in node.value:
                    offenders.append(f"{rel}:{node.lineno} 含 {fragment!r}")

    assert not offenders, "D6 违反：费曼模块的字符串字面量含文件路径\n  " + "\n  ".join(offenders)
