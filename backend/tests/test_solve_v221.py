"""V2.2.1 开头引导修复（需求①⑤）：公式/Markdown 完整渲染 + 重进恢复。

钉住的行为：

* ``opening_lead_from_md`` 保留数学段（旧 ``step_prose_from_md`` 把公式整段
  剥掉，学生看到的引导全是空洞——截图缺陷①的根因）。
* generate(mode=solve) 的 opening_md 带公式定界符、长度 ≤400。
* 题目学生投影带 opening_md：重进（列表/最近）能恢复开头引导，不再丢失；
  V-F3 不回归——answer_md / first_error_idx / standard_reason 仍绝不外泄。
* 无解答散文时给静态审题引导（与 generate 同文案）。

跑真实迁移库（alembic head），夹具范式与 test_solve_core_v2 同构。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

import app.models  # noqa: F401 - registers every mapper on Base.metadata
from app.api.deps import get_user_context
from app.api.v1 import ai as ai_api
from app.api.v1 import solve as solve_api
from app.core.deps import get_db
from app.models.enums import SolveProblemStatus
from app.models.solve import SolveProblem, SolveRefStep
from app.services.solve_service import (
    opening_lead_for_steps,
    opening_lead_from_md,
    step_prose_from_md,
)
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_stage_p1_4_rag import (
    _auth_context,
    _grant_licence,
    _make_node,
    _make_space,
    _make_user,
)

_PREFIX = "kbsite_solve_v221"

_WIPED_TABLES = (
    "solve_events",
    "solve_steps",
    "solve_error_items",
    "solve_attempts",
    "solve_ref_steps",
    "solve_problems",
    "learning_entries",
    "highlights",
    "node_tags",
    "links",
    "node_contents",
    "node_versions",
    "nodes",
    "licenses",
    "tags",
    "audit_logs",
    "spaces",
    "users",
)


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    admin, name, url = build_migrated_url(_PREFIX)
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def session_factory(migrated_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine: AsyncEngine = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        yield async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture
async def db(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    from app.db.base import Base

    async with session_factory() as session:
        yield session
    async with session_factory() as cleanup:
        for name in _WIPED_TABLES:
            await cleanup.execute(delete(Base.metadata.tables[name]))
        await cleanup.commit()


@pytest.fixture(autouse=True)
def _bind_factory(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.db.session as db_session

    monkeypatch.setattr(db_session, "_session_factory", session_factory)


class _NoCallGateway:
    """列表/最近接口是零模型路径：任何调用都直接报错。"""

    def __init__(self) -> None:
        self.calls: list[Any] = []

    async def ensure_available(self, mode: Any) -> None:
        raise AssertionError("零模型路径不得触网关")

    async def stream(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        raise AssertionError("零模型路径不得触网关")
        yield  # pragma: no cover


def _app(
    gateway: object, session_factory: async_sessionmaker[AsyncSession], auth: Any
) -> FastAPI:
    from app.core.errors import register_exception_handlers

    application = FastAPI()
    register_exception_handlers(application)

    async def _override_user() -> Any:
        return auth

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    application.dependency_overrides[get_user_context] = _override_user
    application.dependency_overrides[get_db] = _override_db
    application.dependency_overrides[ai_api.get_gateway] = lambda: gateway
    application.include_router(solve_api.router, prefix="/api/v1")
    return application


def _client(application: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=application), base_url="http://test")


# ---------------------------------------------------------------------------
# 单元：引导提取保留数学段（缺陷①根因）
# ---------------------------------------------------------------------------

_ANSWER = (
    "因为 $0 < x < \\pi$，所以余弦函数在 $(0, \\pi)$ 上单调递减。"
    "使用半角公式 $\\cos\\frac{x}{2} = \\sqrt{\\frac{1+\\cos x}{2}}$ 得结论。"
)


def test_opening_lead_keeps_math() -> None:
    lead = opening_lead_from_md(_ANSWER)
    assert "$0 < x < \\pi$" in lead
    assert "$(0, \\pi)$" in lead
    assert "半角公式" in lead
    assert len(lead) <= 400
    # 正对照：旧函数确实把公式剥成空洞（缺陷①根因），新函数必须不同。
    prose = step_prose_from_md(_ANSWER)
    assert "$" not in prose
    assert lead != prose


def test_opening_lead_display_math_and_delimiters() -> None:
    lead = opening_lead_from_md("先审题 $$E = mc^2$$ 再代入 \\(a+b\\) 与 \\[c+d\\]。")
    assert "$$E = mc^2$$" in lead
    assert "\\(a+b\\)" in lead
    assert "\\[c+d\\]" in lead


def test_opening_lead_cap_on_complete_segment() -> None:
    # 上限截在完整数学段边界：绝不产出半个 $ 的残缺定界符。
    long_answer = "铺垫" * 150 + " 结论 $x+1$ 收尾"
    lead = opening_lead_from_md(long_answer)
    assert len(lead) <= 400
    assert lead.count("$") % 2 == 0


def test_opening_lead_empty_and_unclosed() -> None:
    assert opening_lead_from_md("") == ""
    assert opening_lead_from_md("   ") == ""
    # 未闭合定界符：原样保留不猜补（前端 KaTeX 兜底），不得抛异常。
    assert opening_lead_from_md("开头 $x+1") == "开头 $x+1"


def test_opening_lead_stops_before_first_key_step() -> None:
    """题干下的引导只保留第一个关键步之前的答案开头。"""
    answer = (
        "先把定义域写清楚：$t\\in[0,3]$，$\\cos t$ 单调递减。\n\n"
        "由半角公式得 $\\cos\\frac t2=\\sqrt{\\frac{1+\\cos t}{2}}$，"
        "代入得到目标式。" + "后续推导。" * 80
    )
    steps = [
        {"ordinal": 1, "kind": "routine", "step_md": "先把定义域写清楚"},
        {
            "ordinal": 2,
            "kind": "key",
            "step_md": "由半角公式得 $\\cos\\frac t2=\\sqrt{\\frac{1+\\cos t}{2}}$",
        },
        {"ordinal": 3, "kind": "key", "step_md": "最后取极限"},
    ]
    lead = opening_lead_for_steps(answer, steps)
    assert "先把定义域写清楚" in lead
    assert "半角公式" not in lead
    assert len(lead) <= 240
    assert lead.count("$") % 2 == 0
    # 没有可定位的关键步时，仍按长度上限截在完整片段边界。
    assert len(opening_lead_for_steps(answer, [])) <= 240


def test_key_steps_must_be_one_formula_or_one_sentence() -> None:
    """生成校验拦住把整段推导塞进一个关键步的输出。"""
    from app.services.solve import ai_problem

    base = {
        "title": "题",
        "statement_md": "题干",
        "steps": [
            {"ordinal": 1, "kind": "key", "step_md": "$x=1$"},
            {"ordinal": 2, "kind": "routine", "step_md": "代入并整理"},
        ],
        "solution_md": "由条件可得 $x=1$。",
        "alternative_hints": [],
    }
    ok = ai_problem._validate_payload(base)
    assert ok.steps[0]["kind"] == "key"
    for bad, needle in (
        ("先算第一项。再算第二项。", "一个式子或一句话"),
        ("第一步：移项\n第二步：合并", "一个式子或一句话"),
        ("很长的关键步" * 40, "180"),
    ):
        payload = {**base, "steps": [{**base["steps"][0], "step_md": bad}, base["steps"][1]]}
        with pytest.raises(ValueError, match=needle):
            ai_problem._validate_payload(payload)


# ---------------------------------------------------------------------------
# 集成：题目投影带引导（缺陷⑤重进恢复），V-F3 不回归
# ---------------------------------------------------------------------------


async def _seed_problem_with_answer(
    db: AsyncSession, *, space: Any, answer_md: str
) -> SolveProblem:
    node = await _make_node(
        db, space=space, path="练习/引导.md", title="引导练习", body="# 练习\n"
    )
    problem = SolveProblem(
        space_id=space.id,
        node_id=node.id,
        ordinal=1,
        title="半角公式大题",
        statement_md="求 $\\cos\\frac{x}{2}$。",
        answer_md=answer_md,
        status=SolveProblemStatus.PUBLISHED,
        first_error_idx=1,
    )
    db.add(problem)
    await db.flush()
    db.add(SolveRefStep(problem_id=problem.id, ordinal=1, step_md="得 $2x$", kind="key"))
    await db.commit()
    return problem


@pytest.mark.asyncio
async def test_problem_projection_carries_opening(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _make_user(db, email="v221-open@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="v221-open", name="书")
    # 长解答：引导只取开头完整片段，尾部结论不外泄。
    long_answer = _ANSWER + "后续推导略。" * 60 + "得结论 $x=1$。"
    await _seed_problem_with_answer(db, space=space, answer_md=long_answer)
    gateway = _NoCallGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.get(f"/api/v1/solve/spaces/{space.slug}/problems")
    assert resp.status_code == 200, resp.text
    problems = resp.json()["data"]["problems"]
    assert len(problems) == 1
    opening = problems[0]["opening_md"]
    assert "$0 < x < \\pi$" in opening
    assert "半角公式" in opening
    # V-F3 正对照：完整解答与判定依据仍绝不外泄。
    body = resp.text
    assert "answer_md" not in body
    assert "first_error_idx" not in body
    assert "standard_reason" not in body
    assert "得结论" not in body  # 引导只取开头，不夹带整段解答尾部


@pytest.mark.asyncio
async def test_problem_projection_opening_fallback(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _make_user(db, email="v221-fb@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="v221-fb", name="书")
    await _seed_problem_with_answer(db, space=space, answer_md="")
    gateway = _NoCallGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.get(f"/api/v1/solve/spaces/{space.slug}/problems")
    assert resp.status_code == 200, resp.text
    problems = resp.json()["data"]["problems"]
    assert problems[0]["opening_md"] == "先审题：把已知条件与所求写清楚，再决定第一步的方向。"


@pytest.mark.asyncio
async def test_recent_problems_carry_opening(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _make_user(db, email="v221-recent@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="v221-recent", name="书")
    await _seed_problem_with_answer(db, space=space, answer_md=_ANSWER)
    gateway = _NoCallGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.get("/api/v1/solve/recent")
    assert resp.status_code == 200, resp.text
    problems = resp.json()["data"]["problems"]
    assert len(problems) == 1
    assert "$0 < x < \\pi$" in problems[0]["opening_md"]


# ---------------------------------------------------------------------------
# V2.2.1 需求②：跨学科典型错误规则（六条新增，全部确定性、零模型）
# ---------------------------------------------------------------------------


def test_log_sum_split_rule() -> None:
    from app.services.solve.concept_perturb import perturb_step

    hit = perturb_step("化简 $\\ln(a+b)$", kind="key")
    assert hit is not None and hit.rule == "log_sum_split"
    assert hit.wrong_latex == "\\ln a + \\ln b"
    assert "对数" in hit.reason
    again = perturb_step("化简 $\\ln(a+b)$", kind="key")
    assert again is not None and again.wrong_latex == hit.wrong_latex
    # 反例：乘积的对数本来就能拆，不构成典型错误。
    assert perturb_step("化简 $\\ln(ab)$", kind="key") is None


def test_sqrt_sum_split_rule() -> None:
    from app.services.solve.concept_perturb import perturb_step

    hit = perturb_step("化简 $\\sqrt{a+b}$", kind="key")
    assert hit is not None and hit.rule == "sqrt_sum_split"
    assert hit.wrong_latex == "\\sqrt{a} + \\sqrt{b}"
    assert "根号" in hit.reason
    # 反例：无加号的根式不触发拆和（仍走既有 sqrt_drop 规则）。
    plain = perturb_step("要点：$\\sqrt{x}$", kind="key")
    assert plain is not None and plain.rule == "sqrt_drop"


def test_trig_sum_split_rule() -> None:
    from app.services.solve.concept_perturb import perturb_step

    hit = perturb_step("展开 $\\sin(a+b)$", kind="key")
    assert hit is not None and hit.rule == "trig_sum_split"
    assert hit.wrong_latex == "\\sin a + \\sin b"
    assert "三角" in hit.reason
    # 反例：无括号和的裸函数仍走既有 trig_swap。
    bare = perturb_step("公式：$\\sin x$", kind="key")
    assert bare is not None and bare.rule == "trig_swap"


def test_power_of_power_rule() -> None:
    from app.services.solve.concept_perturb import perturb_step

    hit = perturb_step("幂的乘方 $(a^m)^n$", kind="key")
    assert hit is not None and hit.rule == "power_of_power"
    assert hit.wrong_latex == "a^{m+n}"
    assert "指数" in hit.reason
    # 反例：单层指数不构成幂的乘方错误。
    assert perturb_step("计算 $a^m$", kind="key") is None


def test_fraction_add_rule() -> None:
    from app.services.solve.concept_perturb import perturb_step

    hit = perturb_step("通分 $\\frac{a}{b} + \\frac{c}{d}$", kind="key")
    assert hit is not None and hit.rule == "fraction_add"
    assert hit.wrong_latex == "\\frac{a+c}{b+d}"
    assert "分式" in hit.reason
    # 反例：单个分式仍走既有 fraction_swap，不被直加规则抢走。
    single = perturb_step("比值 $\\frac{a}{b}$", kind="key")
    assert single is not None and single.rule == "fraction_swap"


def test_chem_coefficient_drop_rule() -> None:
    from app.services.solve.concept_perturb import perturb_step

    hit = perturb_step("配平 $2H_2 + O_2 = 2H_2O$", kind="key")
    assert hit is not None and hit.rule == "chem_coefficient_drop"
    assert hit.wrong_latex == "H_2 + O_2 = 2H_2O"
    assert "系数" in hit.reason
    # 反例：无前置系数的方程式不动（纯数学等式也不触发）。
    assert perturb_step("反应 $H_2 + O_2 = H_2O$", kind="key") is None
    assert perturb_step("整理 $a + b = c$", kind="key") is None


# ---------------------------------------------------------------------------
# V2.2.1 需求②：每道改错题恰好一个典型错误步（两条命制路径都要钉）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_compose_error_steps_exactly_one() -> None:
    from app.services.solve import ai_problem

    steps = [
        {"ordinal": 1, "kind": "key", "step_md": "$a \\leq b$"},
        {"ordinal": 2, "kind": "key", "step_md": "$\\frac{a}{b}$"},
        {"ordinal": 3, "kind": "key", "step_md": "$\\sqrt{x}$"},
    ]
    snapshot, indices, reasons = ai_problem.compose_error_steps(steps)
    assert indices == [0]
    assert len(reasons) == 1
    assert sum(1 for s in snapshot if s["verdict"] == "incorrect") == 1
    # 正对照：其余可变异步保持 correct，不是被删掉了。
    assert len(snapshot) == 3
    assert snapshot[1]["verdict"] == "correct"
    assert snapshot[2]["verdict"] == "correct"


@pytest.mark.asyncio
async def test_auto_correction_exactly_one_error(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    from app.services.solve_service import create_auto_correction

    user = await _make_user(db, email="v221-corr@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="v221-corr", name="书")
    problem = await _seed_problem_with_answer(db, space=space, answer_md=_ANSWER)
    # 追加两个同样可变异的关键步：旧上限 2 会注入两处，新口径只许一处。
    db.add(SolveRefStep(problem_id=problem.id, ordinal=2, step_md="$a \\leq b$", kind="key"))
    db.add(SolveRefStep(problem_id=problem.id, ordinal=3, step_md="$\\frac{a}{b}$", kind="key"))
    await db.commit()
    from sqlalchemy import select

    ref_steps = list(
        (
            await db.execute(
                select(SolveRefStep)
                .where(SolveRefStep.problem_id == problem.id)
                .order_by(SolveRefStep.ordinal)
            )
        )
        .scalars()
        .all()
    )
    assert len(ref_steps) == 3
    item = await create_auto_correction(
        db, user_id=user.id, space_id=space.id, problem=problem, ref_steps=ref_steps
    )
    await db.commit()
    assert item is not None
    wrong = [s for s in item.wrong_steps if s["verdict"] == "incorrect"]
    assert len(wrong) == 1, "每道改错题恰好一个典型错误步"
    # 首步「得 $2x$」无概念锚点按设计跳过；第一处可变异步是下标 1。
    assert item.first_error_idx == 1
    assert wrong[0]["ordinal"] == 2
    assert len(item.wrong_steps) == 3
    assert item.wrong_steps[0]["verdict"] == "correct"
    assert item.wrong_steps[2]["verdict"] == "correct"


# ---------------------------------------------------------------------------
# V2.2.1 需求③：台阶三「AI 填写」——零模型返回参考步原式
# ---------------------------------------------------------------------------


async def _seed_error_item(
    db: AsyncSession,
    *,
    user: Any,
    space: Any,
    problem: SolveProblem,
    stage: Any,
    owner: Any = None,
) -> Any:
    from app.models.enums import SolveErrorStage
    from app.models.solve import SolveErrorItem

    item = SolveErrorItem(
        user_id=(owner or user).id,
        space_id=space.id,
        problem_id=problem.id,
        wrong_steps=[{"ordinal": 1, "latex": "x", "verdict": "incorrect"}],
        first_error_idx=0,
        standard_reason="服务端错因，绝不外泄",
        stage=stage if stage is not None else SolveErrorStage.EXPLAINED,
    )
    db.add(item)
    await db.commit()
    return item


@pytest.mark.asyncio
async def test_correct_assist_returns_reference_latex(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _make_user(db, email="v221-assist@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="v221-assist", name="书")
    problem = await _seed_problem_with_answer(db, space=space, answer_md=_ANSWER)
    item = await _seed_error_item(db, user=user, space=space, problem=problem, stage=None)
    gateway = _NoCallGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(f"/api/v1/solve/error-items/{item.id}/correct-assist")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    # 参考步「得 $2x$」的原式；只回公式，不泄下标/错因/整段解答。
    assert data["corrected_latex"] == "2x"
    assert "first_error_idx" not in resp.text
    assert "standard_reason" not in resp.text
    assert "服务端错因" not in resp.text
    assert gateway.calls == [], "AI 填写是零模型取参考式，绝不触网关"


@pytest.mark.asyncio
async def test_correct_assist_requires_first_two_stages(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    from app.models.enums import SolveErrorStage

    user = await _make_user(db, email="v221-assist-gate@example.com")
    await _grant_licence(db, user)
    space = await _make_space(db, slug="v221-assist-gate", name="书")
    problem = await _seed_problem_with_answer(db, space=space, answer_md=_ANSWER)
    item = await _seed_error_item(
        db, user=user, space=space, problem=problem, stage=SolveErrorStage.NONE
    )
    gateway = _NoCallGateway()
    async with _client(_app(gateway, session_factory, _auth_context(user))) as client:
        resp = await client.post(f"/api/v1/solve/error-items/{item.id}/correct-assist")
    assert resp.status_code == 400, resp.text


@pytest.mark.asyncio
async def test_correct_assist_foreign_item_404(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    owner = await _make_user(db, email="v221-assist-owner@example.com")
    intruder = await _make_user(db, email="v221-assist-intruder@example.com")
    await _grant_licence(db, owner)
    await _grant_licence(db, intruder)
    space = await _make_space(db, slug="v221-assist-own", name="书")
    problem = await _seed_problem_with_answer(db, space=space, answer_md=_ANSWER)
    item = await _seed_error_item(
        db, user=owner, space=space, problem=problem, stage=None, owner=owner
    )
    gateway = _NoCallGateway()
    async with _client(_app(gateway, session_factory, _auth_context(intruder))) as client:
        resp = await client.post(f"/api/v1/solve/error-items/{item.id}/correct-assist")
    assert resp.status_code == 404


def test_correct_assist_endpoint_is_mounted() -> None:
    from fastapi.routing import APIRoute

    from app.core.config import get_settings
    from app.main import create_app

    prefix = get_settings().api_prefix
    app = create_app()
    paths = {r.path for r in app.routes if isinstance(r, APIRoute)}
    assert f"{prefix}/solve/error-items/{{item_id}}/correct-assist" in paths


def test_problem_role_no_longer_avoids_core_content() -> None:
    """v4.5.0（客户决策：出题不全面要改掉）：不再为了好输入回避极限、希腊字母等
    核心内容；冗长纯计算仍放 routine 由 AI 补写。旧版 V2.2.1 的「key 步避开极限 /
    半角 / 嵌套分式」「尽量不使用希腊字母」有意删除。措辞不得撞测试替身分支关键词。"""
    from app.services.solve import ai_problem

    role = ai_problem._AI_PROBLEM_ROLE
    assert "不要为了好算或好输入而回避极限" in role
    assert "希腊字母" in role and "尽量不使用希腊字母" not in role
    assert "半角" not in role
    assert "【本次命题要求】" in role and "【题源】" in role
    assert "routine" in role
    # 正对照：既有学科纪律仍在，不是整段重写。
    assert "命题助教" in role
    assert "key 步必须恰好 1 到 3 个" in role
    assert "每一个 key 步只是一个式子或一句话" in role
    # 替身分支关键词避让：出题角色不得混入判分/提示通路的标记词。
    assert "阅卷助教" not in role
    assert "学习助教" not in role
