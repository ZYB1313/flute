"""Generate the v4.0.0 robotics lessons (Gimbal PID ×3, Ballistics ×3) into robotics_v2_pack.json.

深化规划 v2 的试点：两个主题各拆成「看懂 → 算出 → 实战」三节。新课单独成包（v3.9.0 的
robotics_pack.json 原样保留）：老的 robot-gimbal-pid / robot-ballistics 仍在库里（学习者可能
有运行记录），本包装载时把 path-robot-aim / path-robot-chassis 改为引用新课，老课从路径里换下。
装载本包前需先装载「机器人互动课」（路径里引用了那 6 节老课）。

所有物理参数都是**教学示意值**，不代表任何赛事的官方数字。改完本文件后重跑::

    PYTHONPATH=backend backend/.venv/Scripts/python.exe backend/app/content/pbl/authoring/robotics_v2.py

脚本会先用 ``validate_micro`` 自检，零错误零警告才写文件。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve()
V1_PACK = HERE.parents[1] / "robotics_pack.json"
PACK = HERE.parents[1] / "robotics_v2_pack.json"
sys.path.insert(0, str(HERE.parents[4]))

SOURCE = "robomaster-univ"
SUBJECT = "机器人工程"
NOTE = "（文中所有参数均为教学示意值。）"


def src(ref: str) -> dict[str, str]:
    return {"code": SOURCE, "ref": ref}


def hints(*items: str) -> list[str]:
    assert len(items) == 4
    return list(items)


# ---------------------------------------------------------------------------
# 云台 PID ①：看懂
# ---------------------------------------------------------------------------

PID_1: dict[str, Any] = {
    "code": "robot-pid-1-see",
    "title": "云台为什么会抖",
    "hook": "同一个云台，Kp 翻一倍，曲线就从「慢吞吞」变成「来回晃」。",
    "question": "P 和 D 两项各自让云台怎么动？怎样搭配才能又快又稳？",
    "scenario_md": (
        "步兵机器人的云台要转到右侧 **30°** 的目标。电控同学小林先只用了比例项：Kp 小的时候云台"
        "慢吞吞，0.5 秒还没到；Kp 调大以后，云台**冲过头再晃回来**，还是停不稳。\n\n"
        "队长说：「云台就像一个挂在弹簧上的门——P 是弹簧，D 是门上的阻尼器。」\n\n"
        "这一节先别急着算，**看懂**两项各自在干什么：先看动画，再预测，最后亲手调到"
        "「超调 ≤ 10%、0.3 秒内停稳」。" + NOTE
    ),
    "subject": SUBJECT,
    "dimension": "compute",
    "difficulty": "intro",
    "lang": "zh",
    "minutes": 20,
    "tags": ["云台", "PID", "自动控制", "动画讲解"],
    "source": src("步兵机器人云台的瞄准与控制（技术方向，示意参数）"),
    "knowledge": [
        {
            "name": "比例控制",
            "brief": "按误差出力：差得越多，推得越狠。像弹簧，把云台往目标拉。",
            "recall_q": "只加大 Kp，云台会怎样？",
            "recall_a": "转得更快，但冲过头更多、晃得更厉害——弹簧更硬了，却没有阻尼。",
        },
        {
            "name": "微分阻尼",
            "brief": "按转速反向出力：转得越快，刹得越狠。像阻尼器，吸收多余的动能。",
            "recall_q": "云台来回晃，为什么加 D 有用？",
            "recall_a": "D 项和转速成正比、方向相反，快冲到目标时提前刹车，晃动就被吸收了。",
        },
    ],
    "thread": {
        "intro": "从「看见抖」到「调得又快又稳」，要经过哪几步？",
        "blocks": [
            {"id": "see", "title": "看清 P、D 各自的作用", "detail": "动画里拆开看两项输出",
             "knowledge": "比例控制", "ask": "不知道每一项在干什么，调参靠什么？"},
            {"id": "guess", "title": "预测加大 Kp 的后果", "detail": "先画出你心里的曲线",
             "knowledge": "比例控制", "ask": "动手之前，你能说出会发生什么吗？"},
            {"id": "tune", "title": "先 P 后 D 调到达标", "detail": "超调 ≤ 10%，0.3 s 内停稳",
             "knowledge": "微分阻尼", "ask": "先动哪个旋钮？为什么？"},
            {"id": "name", "title": "说清是谁造成了超调", "detail": "把现象和项对上号",
             "knowledge": "微分阻尼", "ask": "冲过头，该怪弹簧太硬还是阻尼太小？"},
        ],
        "decoys": [
            {"id": "motor", "title": "换一个更大的电机", "detail": "力气大就不晃",
             "ask": "力气更大，冲过头是更轻还是更猛？",
             "why": "超调来自缺少阻尼，换大电机只会冲得更猛。"},
        ],
    },
    "steps": [
        {
            "id": "s1", "block": "see", "kind": "explain", "title": "动画：弹簧和阻尼器",
            "prompt_md": "一帧一帧看：只有 P 时云台怎么动？加了 D 以后哪里变了？下方的曲线把 P、D 两项的输出拆开画出来了。",
            "model": "gimbal_pid",
            "fixed": {"ki": 0, "load": 0, "target_deg": 30, "duration": 1},
            "frames": [
                {"caption_md": "**只有 P，Kp = 10**：误差大时推得狠，越接近目标推得越轻——像一根软弹簧，慢慢拉过去。",
                 "values": {"kp": 10, "kd": 0}, "layers": ["error_arrow", "pid_terms"], "hold_ms": 5000},
                {"caption_md": "**Kp 加到 40**：弹簧变硬，一开始猛冲，到了目标还带着速度——冲过头了。",
                 "values": {"kp": 40}, "layers": ["error_arrow", "pid_terms"], "hold_ms": 5000},
                {"caption_md": "看红线 **D 项 = −Kd·ω**：现在 Kd = 0，它一直是 0，没人刹车。",
                 "values": {"kd": 0}, "layers": ["pid_terms"], "hold_ms": 4000},
                {"caption_md": "**加上 Kd = 1.5**：转得越快，D 项反向推得越狠，云台在到达前就被提前刹住。",
                 "values": {"kd": 1.5}, "layers": ["pid_terms"], "hold_ms": 6000},
                {"caption_md": "结果：同样的 Kp，超调从约 40% 降到约 5%，0.3 秒内停稳。**P 管快，D 管稳。**",
                 "values": {}, "layers": ["error_arrow"], "hold_ms": 5000},
            ],
            "check": {
                "prompt_md": "动画里，真正让云台「提前刹车」的是哪一项？",
                "options": [
                    {"text": "D 项：它和转速成正比、方向相反", "correct": True},
                    {"text": "P 项：快到目标时误差变小，自然就停了",
                     "feedback": "P 项确实变小了，但云台还带着速度。是什么在吸收这个速度？"},
                    {"text": "电机自己的摩擦", "feedback": "动画里 Kd = 0 时同样有摩擦，云台还是冲过头了。"},
                ],
            },
            "hints": hints(
                "回到第 3 帧：红线一直贴着 0 说明了什么？",
                "对比第 2 帧和第 4 帧：唯一改的是哪个旋钮？",
                "门上的阻尼器是在门「动得快」时出力，还是在「离关上还远」时出力？",
                "D 项 = −Kd·ω，ω 是转速：转得越快，反向的力越大。",
            ),
            "success_md": "对。**P 像弹簧，D 像阻尼器**——这是后面所有调参的出发点。",
        },
        {
            "id": "s2", "block": "guess", "kind": "predict", "title": "预测：Kp 翻倍",
            "prompt_md": "现在 Kp = 20、Kd = 0。如果把 Kp **翻倍到 40**，云台角度曲线会变成什么样？拖动 4 个点画出你的预测，再看真实结果。",
            "model": "gimbal_pid", "mode": "curve",
            "fixed": {"kp": 20, "kd": 0, "ki": 0, "load": 0, "target_deg": 30, "duration": 1},
            "change": {"kp": 40}, "curve_x": [0.05, 0.1, 0.2, 0.4],
            "keywords": [["超调", "冲过头", "冲得更", "晃", "过冲"], ["比例", "Kp", "弹簧", "出力", "推得", "力气"]],
            "sample": "Kp 翻倍相当于弹簧变硬，误差相同时出力翻倍，云台冲得更快；但没有阻尼吸收多出来的速度，所以冲过头更多、晃得更久。",
            "placeholder": "Kp 翻倍以后，曲线变成这样，是因为……",
            "hints": hints(
                "Kp 翻倍，开头那一下推力会怎样变？",
                "推得更狠 → 到目标时速度更大还是更小？",
                "把弹簧换硬一倍，挂着的门放手后会怎样？",
                "开头上升更陡；到 30° 时速度更大，又没有阻尼，所以冲得更高、晃得更久。",
            ),
            "success_md": "预测和解释都记下了。**Kp 越大越快，也越容易冲过头**——光靠 P 解决不了晃。",
        },
        {
            "id": "s3", "block": "tune", "kind": "sim", "title": "动手调：又快又稳",
            "prompt_md": "目标 30°，有线缆拖拽。调 Kp 和 Kd，让超调 ≤ 10%、调节时间 ≤ 0.3 秒。打开「P/I/D 三项输出」辅助线，看每次调整改变了哪一项。",
            "model": "gimbal_pid",
            "fixed": {"ki": 0, "target_deg": 30, "load": 20, "duration": 1},
            "params": [
                {"id": "kp", "min": 0, "max": 120, "step": 1, "start": 5},
                {"id": "kd", "min": 0, "max": 5, "step": 0.05, "start": 0},
            ],
            "goals": [
                {"metric": "overshoot_pct", "op": "<=", "value": 10, "ask": "冲过头了：哪一项负责刹车？"},
                {"metric": "settle_s", "op": "<=", "value": 0.3, "ask": "还是太慢：哪一项负责「推得够狠」？"},
            ],
            "reference": {"kp": 40, "kd": 1.5},
            "min_trials": 3,
            "layers": ["pid_terms", "error_arrow"],
            "intent": {
                "prompt_md": "动手前先想：现在 Kp = 5、Kd = 0，云台慢吞吞的。你打算**先动哪个**？",
                "options": [
                    {"text": "先加大 Kp，让它转得够快；冲过头了再加 Kd", "correct": True,
                     "feedback": "好思路：先解决「慢」，再解决「晃」。"},
                    {"text": "先加大 Kd", "correct": False,
                     "feedback": "现在还没冲过头，阻尼加了只会更慢。试试看就知道。"},
                    {"text": "两个一起随便拧", "correct": False,
                     "feedback": "两个一起动，你就分不清是哪个起了作用。一次只动一个。"},
                ],
            },
            "hints": hints(
                "先只动 Kp：它让云台变快还是变慢？",
                "Kp 大到开始冲过头时，停下来换 Kd。",
                "弹簧够硬了，再给门装阻尼器。",
                "Kp 到 40 左右、Kd 从 0 往上加到 1.5 左右试试。",
            ),
            "success_md": "达标！注意你的顺序：**先 P 后 D**。",
        },
        {
            "id": "s4", "block": "name", "kind": "choice", "title": "谁造成了超调",
            "prompt_md": "回顾你的实验：只加大哪一项、不动其他，最容易让超调变大？",
            "options": [
                {"text": "比例 Kp", "correct": True},
                {"text": "微分 Kd", "feedback": "实验里加 Kd 时超调是变大还是变小了？"},
                {"text": "两项一样", "feedback": "动画第 2 帧和第 4 帧里，两项的作用方向一样吗？"},
            ],
            "hints": hints(
                "回看实验记录：哪几组超调最大？",
                "那几组的 Kp 和 Kd 各是多少？",
                "弹簧越硬、阻尼越小，门越会来回摆。",
                "Kp 大而 Kd 小的那几组超调最大。",
            ),
            "success_md": "对：**Kp 推得狠却不管刹车**，D 才是刹车。下一节我们不靠试，直接算出 Kp 和 Kd。",
        },
    ],
    "delivery": {
        "prompt": "用一两句话告诉队友：P 和 D 各管什么？调的顺序为什么是先 P 后 D？",
        "keywords": [["比例", "Kp", "P", "弹簧", "快"], ["微分", "Kd", "D", "阻尼", "刹车", "稳", "超调"]],
        "sample": "P 像弹簧，按误差出力，决定转得快不快；D 像阻尼器，按转速反向出力，压住超调。先加 P 解决慢，冲过头了再加 D 解决晃。",
    },
    "demo_md": (
        "**相似题**：电梯门关得太猛、会反弹。\n\n"
        "1. 关门力（像 P）越大，门越快，但到位时速度也越大。\n"
        "2. 加一个按速度出力的缓冲器（像 D），快到位时自动减速。\n"
        "3. 先调到够快，再加缓冲直到不反弹。\n\n> 回到云台：现在卡在快还是稳？"
    ),
}

# ---------------------------------------------------------------------------
# 云台 PID ②：算出
# ---------------------------------------------------------------------------

PID_2: dict[str, Any] = {
    "code": "robot-pid-2-calc",
    "title": "用算的，不用试的",
    "hook": "知道阻尼比 ζ，就能一次算出 Kp 和 Kd，而不是拧一百次旋钮。",
    "question": "怎样从「想要的超调和调节时间」反推出 Kp 和 Kd？",
    "scenario_md": (
        "上一节你靠试凑调好了云台。可换一台新云台（电机时间常数不同），又得从头试。\n\n"
        "队里的控制组学长说：云台加上 PD 控制，正好是一个**二阶系统**：\n\n"
        "$$\\tau\\ddot\\theta + (1+K_d)\\dot\\theta + K_p\\theta = K_p\\theta_{目标}$$\n\n"
        "对照标准形式，**固有频率** $\\omega_n=\\sqrt{K_p/\\tau}$，**阻尼比** "
        "$\\zeta=\\dfrac{1+K_d}{2\\sqrt{K_p\\tau}}$。ζ ≈ 0.7 时超调约 5%，调节时间约 $4/(\\zeta\\omega_n)$。\n\n"
        "这一节：先学会算 ζ，再按要求算出 Kp、Kd，最后**自己写出控制律**交给模型跑。" + NOTE
    ),
    "subject": SUBJECT,
    "dimension": "compute",
    "difficulty": "standard",
    "lang": "zh",
    "minutes": 28,
    "tags": ["云台", "PID", "二阶系统", "阻尼比"],
    "source": src("步兵机器人云台的瞄准与控制（技术方向，示意参数）"),
    "knowledge": [
        {
            "name": "二阶系统",
            "brief": "惯性 + 阻尼 + 回复力的系统，响应由固有频率 ωn 和阻尼比 ζ 决定。",
            "recall_q": "ζ 太小、正好、太大，响应各是什么样？",
            "recall_a": "ζ 小：超调大、来回晃；ζ ≈ 0.7：略有超调、最快停稳；ζ 大：不超调但慢吞吞。",
        },
        {
            "name": "PD 参数整定",
            "brief": "由 ζ 和 ωn 反推：Kp = ωn²·τ，Kd = 2ζωnτ − 1。",
            "recall_q": "要求 ζ = 0.7、调节时间 0.25 s、τ = 0.08 s，Kp、Kd 是多少？",
            "recall_a": "ζωn = 4/0.25 = 16，ωn ≈ 22.9；Kp = ωn²τ ≈ 41.8，Kd = 2·16·0.08 − 1 ≈ 1.56。",
        },
    ],
    "thread": {
        "intro": "从「想要什么样的响应」到「写出控制律」，要经过哪几步？",
        "blocks": [
            {"id": "map", "title": "把云台对上二阶系统", "detail": "找出 ωn 和 ζ 的表达式",
             "knowledge": "二阶系统", "ask": "τ、Kp、Kd 分别对应二阶系统里的什么？"},
            {"id": "zeta", "title": "会算阻尼比 ζ", "detail": "代数练习",
             "knowledge": "二阶系统", "ask": "ζ 由哪几个量决定？"},
            {"id": "back", "title": "由指标反推 Kp、Kd", "detail": "ζ = 0.7，ts ≤ 0.3 s",
             "knowledge": "PD 参数整定", "ask": "调节时间先定了谁？"},
            {"id": "law", "title": "写出控制律 u", "detail": "让模型用你的式子跑",
             "knowledge": "PD 参数整定", "ask": "u 里要有哪几项？各用什么变量？"},
        ],
        "decoys": [
            {"id": "max", "title": "Kp、Kd 都拉到最大", "detail": "越大越快",
             "ask": "ζ 会跟着变成多少？", "why": "Kp 太大 ζ 会变小，系统更晃；必须按 ζ 配比。"},
        ],
    },
    "steps": [
        {
            "id": "s1", "block": "map", "kind": "explain", "title": "动画：ζ 从小到大",
            "prompt_md": "保持 ωn 不变，只改阻尼比 ζ（通过 Kd）。看曲线怎么从「来回晃」变成「慢吞吞」。",
            "model": "gimbal_pid",
            "fixed": {"ki": 0, "load": 0, "target_deg": 30, "duration": 1, "kp": 41.8},
            "frames": [
                {"caption_md": "**Kd = 0 → ζ ≈ 0.27**：阻尼太小，超调约 40%。", "values": {"kd": 0},
                 "layers": ["pid_terms"], "hold_ms": 4500},
                {"caption_md": "**Kd = 0.8 → ζ ≈ 0.49**：好一些，还是冲过头约 17%。", "values": {"kd": 0.8},
                 "layers": ["pid_terms"], "hold_ms": 4500},
                {"caption_md": "**Kd = 1.56 → ζ ≈ 0.70**：超调约 5%，最快停稳。", "values": {"kd": 1.56},
                 "layers": ["pid_terms"], "hold_ms": 5000},
                {"caption_md": "**Kd = 4 → ζ ≈ 1.36**：不超调了，但慢吞吞。ζ 不是越大越好。", "values": {"kd": 4},
                 "layers": ["pid_terms"], "hold_ms": 5000},
            ],
            "check": {
                "prompt_md": "要「略有超调但最快停稳」，ζ 应该取多少附近？",
                "options": [
                    {"text": "0.7 左右", "correct": True},
                    {"text": "越大越好", "feedback": "最后一帧 ζ = 1.36 时，停稳快吗？"},
                    {"text": "0.3 左右", "feedback": "第一帧 ζ ≈ 0.27 时超调多少？"},
                ],
            },
            "hints": hints("每一帧只改了哪个量？", "看超调和停稳时间随 ζ 怎么变。",
                           "门的阻尼太小会摆，太大又关得慢。", "ζ ≈ 0.7 是快与稳的平衡点。"),
            "success_md": "对。**ζ ≈ 0.7** 是工程上最常用的目标。",
        },
        {
            "id": "s2", "block": "zeta", "kind": "numeric", "title": "算一个 ζ",
            "prompt_md": "电机时间常数 τ = 0.08 s，现在 Kp = 20、Kd = 0.5。用 $\\zeta=\\dfrac{1+K_d}{2\\sqrt{K_p\\tau}}$ 算出阻尼比（保留两位小数）。",
            "fields": [{"id": "zeta", "label": "阻尼比 ζ", "answer": 0.593, "tol": 0.02, "tol_type": "rel",
                        "traps": [{"value": 0.198, "ask": "分子是 1 + Kd，不是 Kd。再算一次？"}]}],
            "hints": hints("先算分母里的 Kp·τ。", "√(20 × 0.08) = √1.6 ≈ 1.265。",
                           "分子 1 + Kd = 1.5。", "ζ = 1.5 ÷ (2 × 1.265) ≈ 0.59。"),
            "success_md": "ζ ≈ 0.59，比 0.7 小一点，所以会有一点超调。",
        },
        {
            "id": "s3", "block": "back", "kind": "calc_verify", "title": "先算再验：Kp 与 Kd",
            "prompt_md": "要求：**ζ = 0.7**，调节时间 **≤ 0.3 s**（按 $t_s\\approx 4/(\\zeta\\omega_n)$，留点余量取 0.25 s 来算）。τ = 0.08 s，没有负载。算出 Kp 和 Kd 填进去——**提交前没有预览**，提交后服务器把你的数带进模型跑。",
            "model": "gimbal_pid",
            "fixed": {"ki": 0, "load": 0, "target_deg": 30, "duration": 1, "tau": 0.08},
            "params": [{"id": "kp", "min": 0, "max": 120}, {"id": "kd", "min": 0, "max": 10}],
            "goals": [
                {"metric": "overshoot_pct", "op": "<=", "value": 8, "ask": "超调偏大：ζ 是不是算小了？检查 Kd 的公式。"},
                {"metric": "settle_s", "op": "<=", "value": 0.3, "ask": "太慢：ζωn 够大吗？"},
            ],
            "reference": {"kp": 41.8, "kd": 1.56},
            "formula_md": "$\\zeta\\omega_n = 4/t_s$，$\\omega_n = (\\zeta\\omega_n)/\\zeta$，$K_p=\\omega_n^2\\tau$，$K_d = 2\\zeta\\omega_n\\tau-1$",
            "layers": ["pid_terms"],
            "hints": hints(
                "调节时间先定下了 ζωn：ζωn = 4 ÷ 0.25 = ？",
                "有了 ζωn 和 ζ，ωn = ζωn ÷ ζ。",
                "就像先定了「每秒衰减多快」，再定「振得多快」。",
                "ζωn = 16，ωn ≈ 22.9；Kp = 22.9² × 0.08 ≈ 41.8；Kd = 2 × 16 × 0.08 − 1 ≈ 1.56。",
            ),
            "success_md": "算出来就达标——这就是**用算的，不用试的**。",
        },
        {
            "id": "s4", "block": "law", "kind": "formula_sim", "title": "写出控制律",
            "prompt_md": "现在把控制器交给你写。用误差 e、误差积分 ie、角速度 w 和参数 Kp、Ki、Kd 写出输出 u。模型会在三种工况下用你的式子跑：目标 30°、目标 60°、以及有较大负载（这时 Ki = 30）。",
            "model": "gimbal_pid", "hook": "control_law",
            "fixed": {"kp": 41.8, "kd": 1.56, "ki": 0, "tau": 0.08, "duration": 1},
            "variables": ["e", "ie", "w", "kp", "ki", "kd"],
            "prefix": "u =",
            "cases": [
                {"label": "目标 30°", "fixed": {"target_deg": 30, "load": 0},
                 "goals": [{"metric": "overshoot_pct", "op": "<=", "value": 8},
                           {"metric": "settle_s", "op": "<=", "value": 0.3}]},
                {"label": "目标 60°", "fixed": {"target_deg": 60, "load": 0},
                 "goals": [{"metric": "overshoot_pct", "op": "<=", "value": 8},
                           {"metric": "settle_s", "op": "<=", "value": 0.3}]},
                {"label": "大负载 + Ki = 30", "fixed": {"target_deg": 30, "load": 60, "ki": 30, "duration": 1.5},
                 "goals": [{"metric": "steady_err_deg", "op": "<=", "value": 0.3,
                            "ask": "停下来还差一截：哪一项能把残留误差补上？"},
                           {"metric": "overshoot_pct", "op": "<=", "value": 8}]},
            ],
            "reference_expr": "kp*e + ki*ie - kd*w",
            "layers": ["pid_terms"],
            "hints": hints(
                "上一节动画里，P、I、D 三项各是什么？",
                "P 项和误差成正比；D 项和转速成正比、方向相反。",
                "弹簧（kp·e）+ 慢慢累积的推力（ki·ie）+ 阻尼器（−kd·w）。",
                "u = kp*e + ki*ie − kd*w。注意 D 项的符号。",
            ),
            "success_md": "三种工况全部达标——你写的就是真实云台里跑的那条控制律。",
        },
        {
            "id": "s5", "block": "law", "kind": "calc_verify", "title": "挑战：选一个 Ki",
            "optional": True,
            "prompt_md": "负载加到 60°/s，Kp、Kd 不变。选一个 Ki，让稳态误差 ≤ 0.3°，同时超调 ≤ 6%、调节时间 ≤ 0.3 s。Ki 太小补不上，太大又会把超调带回来。",
            "model": "gimbal_pid",
            "fixed": {"kp": 41.8, "kd": 1.56, "load": 60, "target_deg": 30, "duration": 1.5},
            "params": [{"id": "ki", "min": 0, "max": 120}],
            "goals": [
                {"metric": "steady_err_deg", "op": "<=", "value": 0.3, "ask": "还差一截：Ki 是不是太小了？"},
                {"metric": "overshoot_pct", "op": "<=", "value": 6, "ask": "超调回来了：Ki 是不是太大了？"},
                {"metric": "settle_s", "op": "<=", "value": 0.3},
            ],
            "reference": {"ki": 25},
            "formula_md": "经验：Ki 取 Kp 的一半左右起步，再按稳态误差和超调微调。",
            "hints": hints("Ki 从 0 开始，稳态误差是多少？", "Ki 越大补得越快，但也越容易超调。",
                           "像慢慢加水：加太快会溢出来。", "试试 20~30 之间的值。"),
            "success_md": "挑战完成：**积分要加，但要克制**。",
        },
    ],
    "delivery": {
        "prompt": "用一两句话说明：你是怎么从「超调和调节时间的要求」算出 Kp 和 Kd 的？",
        "keywords": [["阻尼比", "ζ", "zeta", "0.7"], ["固有频率", "ωn", "调节时间", "4/"], ["Kp", "Kd", "τ"]],
        "sample": "先由调节时间 ts ≈ 4/(ζωn) 定出 ζωn，再由 ζ = 0.7 得到 ωn，最后 Kp = ωn²τ、Kd = 2ζωnτ − 1。",
    },
    "demo_md": (
        "**相似题**：机械臂关节 τ = 0.1 s，要求 ζ = 0.7、ts = 0.4 s。\n\n"
        "1. ζωn = 4 / 0.4 = 10，ωn = 10 / 0.7 ≈ 14.3。\n"
        "2. Kp = 14.3² × 0.1 ≈ 20.4。\n3. Kd = 2 × 10 × 0.1 − 1 = 1。\n\n> 换成你的云台，哪个数先定？"
    ),
}

# ---------------------------------------------------------------------------
# 云台 PID ③：实战
# ---------------------------------------------------------------------------

PID_3: dict[str, Any] = {
    "code": "robot-pid-3-real",
    "title": "真实电机的坑",
    "hook": "公式里的 τ 是多少？说明书上没写，只能从实测数据里拟合出来。",
    "question": "怎样从实测数据拟合出电机参数，再用它整定 PID，并识别「输出饱和 + 积分累积」的故障？",
    "scenario_md": (
        "新电机到货了，说明书上没写时间常数 τ。小林给电机一个恒定指令，用陀螺仪记下了转速随时间的"
        "变化——数据带着噪声。\n\n"
        "接下来三件事：**① 从数据拟合出 τ；② 用你拟合的 τ 算出 Kp、Kd；③ 排查一次真实故障**：大角度"
        "转向时电机出力被限幅，积分却还在累积，云台冲过头很久才停。" + NOTE
    ),
    "subject": SUBJECT,
    "dimension": "verify",
    "difficulty": "challenge",
    "lang": "zh",
    "minutes": 30,
    "tags": ["云台", "系统辨识", "拟合", "积分饱和"],
    "source": src("步兵机器人云台的电机辨识与调试（技术方向，示意参数）"),
    "knowledge": [
        {
            "name": "一阶系统辨识",
            "brief": "恒定输入下转速按 ω(t) = K(1 − e^(−t/τ)) 上升；τ 是升到终值约 63% 的时间。",
            "recall_q": "从阶跃数据怎么粗估 τ？",
            "recall_a": "找转速升到终值 63% 的那个时刻，就是 τ 的估计值。",
        },
        {
            "name": "积分饱和",
            "brief": "输出被限幅时误差还在，积分继续累积；等误差反向时，积分要很久才「还清」，造成大超调。",
            "recall_q": "积分饱和最直接的修法是什么？",
            "recall_a": "限制积分（输出饱和时停止积分、或给积分限幅），或者在大误差阶段干脆不积分。",
        },
    ],
    "thread": {
        "intro": "从「拿到一台新电机」到「调好并排除故障」，要经过哪几步？",
        "blocks": [
            {"id": "fit", "title": "从实测数据拟合 τ", "detail": "曲线贴住数据点",
             "knowledge": "一阶系统辨识", "ask": "τ 在曲线上对应什么特征？"},
            {"id": "calc", "title": "用拟合的 τ 整定", "detail": "ζ = 0.7，ts ≤ 0.4 s",
             "knowledge": "一阶系统辨识", "ask": "上一节的公式里，τ 出现在哪？"},
            {"id": "diag", "title": "排查饱和与积分累积", "detail": "看回放找原因",
             "knowledge": "积分饱和", "ask": "出力顶到上限时，积分在干什么？"},
            {"id": "fix", "title": "调出抗饱和的参数", "detail": "大角度也不冲过头",
             "knowledge": "积分饱和", "ask": "哪个参数最该克制？"},
        ],
        "decoys": [
            {"id": "manual", "title": "照抄说明书的典型值", "detail": "省得测",
             "ask": "说明书上有这台电机的 τ 吗？", "why": "τ 随负载、机构变化，必须实测。"},
        ],
    },
    "steps": [
        {
            "id": "s1", "block": "fit", "kind": "fit", "title": "拟合电机时间常数",
            "prompt_md": "图上是实测转速（带噪声）。拖动 K 和 τ，让曲线 $\\omega(t)=K(1-e^{-t/\\tau})$ 贴住数据点。提示：先调 K 对准末端，再调 τ 对准上升段。",
            "target": "K*(1-exp(-t/tau))", "x": "t", "x_label": "时间 t / s", "y_label": "转速 ω / (°/s)",
            "params": [
                {"id": "K", "label": "终值 K", "unit": "°/s", "min": 0, "max": 600, "step": 5, "start": 150},
                {"id": "tau", "label": "时间常数 τ", "unit": "s", "min": 0.01, "max": 0.3, "step": 0.002, "start": 0.03},
            ],
            "truth": {"K": 300, "tau": 0.12},
            "noise": 6, "seed": 7,
            "samples": [0.02, 0.04, 0.06, 0.08, 0.1, 0.12, 0.15, 0.18, 0.22, 0.26, 0.3, 0.36, 0.42, 0.5],
            "tolerance": {"rel": 0.1},
            "save_as": {"tau": "tau"},
            "hints": hints(
                "曲线最后趋向的那个值由谁决定？",
                "先让 K 对上末端的平台，再调 τ。",
                "τ 是升到终值约 63% 的时间。",
                "末端大约 300，升到 190 左右（63%）的时刻大约是 0.12 s。",
            ),
            "success_md": "τ 拟合出来了，它会带进下一步的计算里。",
        },
        {
            "id": "s2", "block": "calc", "kind": "calc_verify", "title": "用你的 τ 整定",
            "prompt_md": "用**你刚拟合出的 τ**（已经代入下面的模型），要求 ζ = 0.7、调节时间 ≤ 0.4 s（按 0.3 s 来算留余量），算出 Kp、Kd。",
            "model": "gimbal_pid",
            "fixed": {"ki": 0, "load": 0, "target_deg": 30, "duration": 1, "tau": {"from": "tau", "default": 0.12}},
            "params": [{"id": "kp", "min": 0, "max": 120}, {"id": "kd", "min": 0, "max": 10}],
            "goals": [
                {"metric": "overshoot_pct", "op": "<=", "value": 8, "ask": "超调偏大：检查 Kd 的式子里 τ 用对了吗？"},
                {"metric": "settle_s", "op": "<=", "value": 0.4},
            ],
            "reference": {"kp": 43.3, "kd": 2.2},
            "formula_md": "$\\zeta\\omega_n = 4/t_s$，$K_p=\\omega_n^2\\tau$，$K_d=2\\zeta\\omega_n\\tau-1$（τ 用你拟合的值）",
            "hints": hints("ζωn = 4 ÷ 0.3 ≈ ？", "ωn = ζωn ÷ 0.7。", "和上一节一样，只是 τ 换成了你测的。",
                           "τ ≈ 0.12 时：ζωn ≈ 13.3，ωn ≈ 19，Kp ≈ 43，Kd ≈ 2.2。"),
            "success_md": "用实测参数算出来的 PID，一次就达标。",
        },
        {
            "id": "s3", "block": "diag", "kind": "diagnose", "title": "故障诊断：大角度冲过头",
            "prompt_md": "目标 90° 的大角度转向，电机输出上限只有 250°/s。看回放：云台冲过头，将近 1 秒才停稳。打开「输出饱和」辅助线看看控制器输出。",
            "model": "gimbal_pid",
            "fixed": {"kp": 60, "ki": 120, "kd": 1, "u_max": 250, "tau": 0.12, "target_deg": 90, "load": 20, "duration": 2},
            "cause_prompt": "毛病最可能出在哪？",
            "causes": [
                {"text": "输出顶到上限时积分还在累积，误差反向后要很久才「还清」", "correct": True},
                {"text": "Kp 太小，推力不够", "feedback": "输出已经顶到上限了，Kp 再大也推不动更多。"},
                {"text": "陀螺仪噪声太大", "feedback": "回放里曲线是平滑的大幅超调，不是毛刺。"},
            ],
            "fix_prompt": "选一个修法，服务器会按你的修法重新跑：",
            "fixes": [
                {"text": "大误差阶段先关掉积分（Ki = 0），只靠 PD 转过去", "apply": {"ki": 0}},
                {"text": "把 Kp 加倍到 120", "apply": {"kp": 120}, "feedback": "推力早就饱和了，加倍也推不动。"},
                {"text": "把 Kd 加到 3", "apply": {"kd": 3}, "feedback": "超调压住了，但积分还在累积，停稳时间更长。"},
            ],
            "goals": [
                {"metric": "overshoot_pct", "op": "<=", "value": 6},
                {"metric": "settle_s", "op": "<=", "value": 0.7},
                {"metric": "steady_err_deg", "op": "<=", "value": 0.5},
            ],
            "layers": ["saturation", "pid_terms"],
            "hints": hints(
                "打开辅助线：前半段的输出 u 在什么位置？",
                "u 顶在上限的那段时间里，误差一直很大——积分在干什么？",
                "像借钱：一直借（累积），要还很久。",
                "输出饱和 + 积分累积 = 积分饱和；大误差阶段别积分。",
            ),
            "success_md": "这就是**积分饱和**——真实机器人上最常见的坑之一。",
        },
        {
            "id": "s4", "block": "fix", "kind": "sim", "title": "挑战：抗饱和的参数",
            "optional": True,
            "prompt_md": "还是 90° 大角度、输出上限 250°/s、有负载。只调 Ki 和 Kd，做到超调 ≤ 5%、0.6 s 内停稳、稳态误差 ≤ 0.5°。",
            "model": "gimbal_pid",
            "fixed": {"kp": 60, "u_max": 250, "tau": 0.12, "target_deg": 90, "load": 20, "duration": 2},
            "params": [
                {"id": "ki", "min": 0, "max": 120, "step": 1, "start": 120},
                {"id": "kd", "min": 0, "max": 5, "step": 0.05, "start": 1},
            ],
            "goals": [
                {"metric": "overshoot_pct", "op": "<=", "value": 5},
                {"metric": "settle_s", "op": "<=", "value": 0.6},
                {"metric": "steady_err_deg", "op": "<=", "value": 0.5},
            ],
            "reference": {"ki": 0, "kd": 2.5},
            "layers": ["saturation"],
            "hints": hints("Ki 先降下来，看超调怎么变。", "大角度饱和时积分帮倒忙；剩下的超调靠谁压？",
                           "关掉积分以后，阻尼要补上。", "Ki 降到 0 附近、Kd 加到 2.5 左右试试。"),
            "success_md": "挑战完成：**大角度时积分要克制**。",
        },
    ],
    "delivery": {
        "prompt": "用一两句话告诉新队员：拿到一台新电机，调云台 PID 的流程是什么？要防哪个坑？",
        "keywords": [["拟合", "实测", "辨识", "τ", "时间常数"], ["ζ", "阻尼比", "算", "Kp", "Kd"], ["饱和", "积分", "限幅"]],
        "sample": "先给阶跃指令、用实测数据拟合出时间常数 τ，再按 ζ = 0.7 和调节时间算出 Kp、Kd；大角度时注意输出饱和下的积分累积，要限制积分。",
    },
    "demo_md": (
        "**相似题**：新的摩擦轮电机要辨识。\n\n1. 给恒定电压，记录转速。\n2. 用 K(1 − e^(−t/τ)) 拟合，得 τ。\n"
        "3. 按指标算 PI 参数。\n4. 连发时检查输出是否饱和、积分是否累积。\n\n> 你的数据里，63% 在哪？"
    ),
}

# ---------------------------------------------------------------------------
# 弹道 ①：看懂
# ---------------------------------------------------------------------------

DROP_MODEL = "g/2*((exp(k*x)-1)/(k*v0))^2"

BALL_1: dict[str, Any] = {
    "code": "robot-ball-1-see",
    "title": "子弹为什么会下坠",
    "hook": "枪口明明对准了装甲板中心，6 米外的弹丸却打低了一个巴掌。",
    "question": "弹丸飞行中为什么会下坠？空气阻力让它多掉了多少？",
    "scenario_md": (
        "步兵机器人在 **6 米**外对着装甲板中心水平开火（出膛速度 25 m/s），弹丸却总是落在装甲板"
        "下沿以下。\n\n"
        "视觉组说瞄准没问题，电控组说云台很稳。那问题出在哪里？\n\n"
        "这一节先看懂弹丸怎么飞：速度怎么分解、重力怎么拉它下坠、空气阻力又改变了什么，"
        "最后亲手把抬枪角调到 6 米外命中。" + NOTE
    ),
    "subject": SUBJECT,
    "dimension": "compute",
    "difficulty": "intro",
    "lang": "zh",
    "minutes": 20,
    "tags": ["弹道", "抛体运动", "空气阻力", "动画讲解"],
    "source": src("步兵机器人弹丸的弹道补偿（技术方向，示意参数）"),
    "knowledge": [
        {
            "name": "平抛运动",
            "brief": "水平方向匀速、竖直方向自由落体，两者互不干扰。下坠 = ½gt²，t = 距离 ÷ 水平速度。",
            "recall_q": "水平射出，6 米外下坠多少由什么决定？",
            "recall_a": "由飞行时间决定：t = 6 ÷ 水平速度，下坠 = ½gt²。",
        },
        {
            "name": "空气阻力",
            "brief": "阻力和速度平方成正比、方向与速度相反，让弹丸越飞越慢，飞行时间变长、下坠更多。",
            "recall_q": "有阻力时，同样距离的下坠变多还是变少？",
            "recall_a": "变多：水平速度被拖慢，飞行时间变长，重力拉的时间更久。",
        },
    ],
    "thread": {
        "intro": "从「打低了」到「抬枪命中」，要经过哪几步？",
        "blocks": [
            {"id": "see", "title": "把速度拆成水平和竖直", "detail": "动画看分解",
             "knowledge": "平抛运动", "ask": "重力只影响哪个方向？"},
            {"id": "time", "title": "算出飞行时间和下坠", "detail": "先不考虑阻力",
             "knowledge": "平抛运动", "ask": "下坠只和什么有关？"},
            {"id": "drag", "title": "看阻力让下坠变多", "detail": "预测再验证",
             "knowledge": "空气阻力", "ask": "阻力改变了哪个分量？"},
            {"id": "aim", "title": "调抬枪角命中", "detail": "6 米外误差 ≤ 5 cm",
             "knowledge": "空气阻力", "ask": "抬多少才够？"},
        ],
        "decoys": [
            {"id": "faster", "title": "瞄准装甲板上沿", "detail": "目测补偿",
             "ask": "换个距离还管用吗？", "why": "下坠随距离变化，目测补偿换个距离就失效。"},
        ],
    },
    "steps": [
        {
            "id": "s1", "block": "see", "kind": "explain", "title": "动画：弹丸怎么飞",
            "prompt_md": "看弹丸的速度怎么分成水平和竖直两部分，以及空气阻力的方向。",
            "model": "ballistics",
            "fixed": {"v0": 25, "distance": 6, "target_h": 0},
            "frames": [
                {"caption_md": "**水平射出、没有阻力**：水平速度不变，竖直方向从 0 开始被重力越拉越快。",
                 "values": {"pitch_deg": 0, "k_drag": 0}, "layers": ["velocity_triangle"], "hold_ms": 5000},
                {"caption_md": "6 米外已经下坠约 **28 cm**——这就是「打低了」。",
                 "values": {}, "layers": ["velocity_triangle"], "hold_ms": 4000},
                {"caption_md": "**加上空气阻力**：阻力总是和速度方向相反，把弹丸往回拖。",
                 "values": {"k_drag": 0.02}, "layers": ["drag_vector", "vacuum_path"], "hold_ms": 5000},
                {"caption_md": "虚线是没有阻力的弹道：有阻力时飞得更慢、**掉得更多**（约 31 cm）。",
                 "values": {}, "layers": ["vacuum_path"], "hold_ms": 5000},
                {"caption_md": "**抬枪约 2.9°**：让弹丸先往上飞一点，下坠刚好抵消，命中中心。",
                 "values": {"pitch_deg": 2.94}, "layers": ["vacuum_path", "velocity_triangle"], "hold_ms": 5000},
            ],
            "check": {
                "prompt_md": "重力改变的是速度的哪个分量？",
                "options": [
                    {"text": "只改竖直分量", "correct": True},
                    {"text": "水平和竖直都改", "feedback": "第 1 帧没有阻力时，水平箭头变过吗？"},
                    {"text": "只改水平分量", "feedback": "重力的方向是竖直向下的。"},
                ],
            },
            "hints": hints("看第 1 帧的两个箭头，哪个在变？", "重力朝哪个方向？",
                           "水平扔出的球，水平方向有人推它吗？", "重力竖直向下，只改竖直分量。"),
            "success_md": "对。**水平管「多久到」，竖直管「掉多少」**。",
        },
        {
            "id": "s2", "block": "time", "kind": "numeric", "title": "算下坠",
            "prompt_md": "先不考虑空气阻力：出膛速度 25 m/s 水平射出，目标在 6 m 外。弹丸到达时下坠了多少厘米？（g = 9.8 m/s²）",
            "fields": [{"id": "drop", "label": "下坠", "unit": "cm", "answer": 28.2, "tol": 0.04, "tol_type": "rel",
                        "traps": [{"value": 0.282, "ask": "单位是厘米哦，0.282 米是多少厘米？"},
                                  {"value": 56.4, "ask": "下坠是 ½gt²，别忘了 ½。"}]}],
            "hints": hints("先算飞行时间 t。", "t = 6 ÷ 25 = 0.24 s。", "竖直方向就是自由落体。",
                           "下坠 = ½ × 9.8 × 0.24² ≈ 0.282 m = 28.2 cm。"),
            "success_md": "28 cm——比装甲板半高（约 6 cm）大得多，必须补偿。",
        },
        {
            "id": "s3", "block": "drag", "kind": "predict", "title": "预测：有阻力会怎样",
            "prompt_md": "同样水平射出 6 m，现在加上空气阻力（k = 0.02）。下坠会怎样？",
            "model": "ballistics", "mode": "choice", "observe": "miss_cm",
            "fixed": {"pitch_deg": 0, "v0": 25, "distance": 6, "target_h": 0, "k_drag": 0},
            "change": {"k_drag": 0.02},
            "options": [
                {"text": "下坠变多：落点更低", "correct": True},
                {"text": "下坠变少：阻力托着弹丸", "feedback": "阻力和速度方向相反，主要是往回拖，而不是往上托。"},
                {"text": "不变：阻力是水平的，不影响竖直", "feedback": "阻力不直接改竖直方向，但它改了飞行时间。"},
            ],
            "keywords": [["飞行时间", "时间变长", "更慢", "减速", "拖慢"], ["下坠", "重力", "掉得", "更低"]],
            "sample": "阻力把水平速度拖慢，飞到 6 m 要更长时间，重力拉的时间更久，所以下坠更多。",
            "placeholder": "有阻力时落点会这样，是因为……",
            "layers": ["vacuum_path", "drag_vector"],
            "hints": hints("阻力让水平速度变快还是变慢？", "水平速度变慢 → 飞到 6 m 的时间？",
                           "跑步时逆风，跑完同样距离要更久。", "时间更长，重力拉得更久，下坠更多。"),
            "success_md": "关键在**飞行时间**：阻力不直接把弹丸往下拉，而是让重力拉得更久。",
        },
        {
            "id": "s4", "block": "aim", "kind": "sim", "title": "动手调：6 米命中",
            "prompt_md": "有空气阻力（k = 0.02），目标 6 m、和枪口同高。调抬枪角，让落点偏差 ≤ 5 cm。可以直接拖动枪口。",
            "model": "ballistics",
            "fixed": {"v0": 25, "distance": 6, "target_h": 0, "k_drag": 0.02},
            "params": [{"id": "pitch_deg", "min": -2, "max": 10, "step": 0.05, "start": 0}],
            "goals": [{"metric": "abs_miss_cm", "op": "<=", "value": 5, "ask": "偏高还是偏低？往哪边调？"}],
            "reference": {"pitch_deg": 2.95},
            "min_trials": 2,
            "layers": ["vacuum_path", "velocity_triangle"],
            "hints": hints("现在偏低多少？", "抬高枪口，弹丸先往上飞。", "像投篮：远了要抛得高一点。",
                           "3° 左右试试。"),
            "success_md": "命中！下一节我们**算出**这个角度，而不是试出来。",
        },
    ],
    "delivery": {
        "prompt": "用一两句话告诉队友：弹丸为什么打低？空气阻力让情况变好还是变坏？",
        "keywords": [["重力", "下坠", "½gt", "自由落体"], ["飞行时间", "时间"], ["阻力", "更慢", "更多"]],
        "sample": "弹丸飞行中一直被重力往下拉，下坠 = ½gt²；空气阻力把弹丸拖慢，飞行时间变长，下坠更多，所以要抬高枪口补偿。",
    },
    "demo_md": (
        "**相似题**：篮球水平抛出 3 m、速度 6 m/s。\n\n1. t = 3 ÷ 6 = 0.5 s。\n2. 下坠 = ½ × 9.8 × 0.25 ≈ 1.2 m。\n"
        "3. 所以投篮要往上抛。\n\n> 回到弹丸：你的 t 是多少？"
    ),
}

# ---------------------------------------------------------------------------
# 弹道 ②：算出
# ---------------------------------------------------------------------------

BALL_2: dict[str, Any] = {
    "code": "robot-ball-2-calc",
    "title": "算出抬枪角",
    "hook": "目标在 8 米外的高台上，试凑太慢——用公式一次算出来。",
    "question": "怎样用抛体公式算出抬枪角？空气阻力要补多少？",
    "scenario_md": (
        "目标在 **8 m** 外，比枪口高 **0.5 m**，出膛速度 25 m/s。\n\n"
        "没有阻力时，弹道满足 $y = x\\tan\\theta - \\dfrac{g x^2}{2v_0^2}(1+\\tan^2\\theta)$。令 x = 8、y = 0.5，"
        "这就是关于 $\\tan\\theta$ 的一元二次方程。\n\n"
        "有阻力时没有这么干净的公式，但可以估算：水平方向 $x(t)=\\dfrac{\\ln(1+k v_0 t)}{k}$，"
        "反过来飞到 x 的时间 $t=\\dfrac{e^{kx}-1}{k v_0}$。" + NOTE
    ),
    "subject": SUBJECT,
    "dimension": "compute",
    "difficulty": "standard",
    "lang": "zh",
    "minutes": 28,
    "tags": ["弹道", "抛体运动", "一元二次方程"],
    "source": src("步兵机器人弹丸的弹道补偿（技术方向，示意参数）"),
    "knowledge": [
        {
            "name": "抛体方程",
            "brief": "y = x·tanθ − g x²(1 + tan²θ)/(2v0²)，给定 x、y 解 tanθ（取较小的根）。",
            "recall_q": "解出两个 tanθ 时取哪一个？",
            "recall_a": "取较小的那个：平射弹道，飞行时间短、受扰动小。",
        },
        {
            "name": "阻力下的飞行时间",
            "brief": "二次阻力、近似水平飞行时，t = (e^(kx) − 1)/(k v0)，比真空的 x/v0 更长。",
            "recall_q": "k = 0.02、x = 8 m、v0 = 25 m/s，飞行时间多长？",
            "recall_a": "t = (e^0.16 − 1)/(0.02 × 25) ≈ 0.347 s，比真空的 0.32 s 长。",
        },
    ],
    "thread": {
        "intro": "从「知道距离和高度」到「命中高台目标」，要经过哪几步？",
        "blocks": [
            {"id": "eq", "title": "写出真空弹道方程", "detail": "y 关于 x 和 θ",
             "knowledge": "抛体方程", "ask": "未知数是谁？"},
            {"id": "solve", "title": "解出真空抬枪角", "detail": "一元二次方程",
             "knowledge": "抛体方程", "ask": "两个根取哪个？"},
            {"id": "time", "title": "估出阻力下的飞行时间", "detail": "比真空长多少",
             "knowledge": "阻力下的飞行时间", "ask": "时间变长，下坠多多少？"},
            {"id": "hit", "title": "带阻力命中高台", "detail": "偏差 ≤ 3 cm",
             "knowledge": "阻力下的飞行时间", "ask": "比真空角多抬多少？"},
        ],
        "decoys": [
            {"id": "big", "title": "取较大的那个根", "detail": "吊射更保险",
             "ask": "飞行时间会变成多少？", "why": "吊射飞行时间长，受阻力和目标移动影响大得多。"},
        ],
    },
    "steps": [
        {
            "id": "s1", "block": "eq", "kind": "explain", "title": "动画：抬枪角与落点",
            "prompt_md": "看抬枪角从 0° 慢慢增大时，8 m 处的落点怎么变；虚线是没有阻力的情况。",
            "model": "ballistics",
            "fixed": {"v0": 25, "distance": 8, "target_h": 0.5, "k_drag": 0.02},
            "frames": [
                {"caption_md": "**θ = 0°**：落点比高台低了一大截。", "values": {"pitch_deg": 0},
                 "layers": ["vacuum_path"], "hold_ms": 4000},
                {"caption_md": "**θ = 4°**：抬高了，还是不够。", "values": {"pitch_deg": 4},
                 "layers": ["vacuum_path"], "hold_ms": 4000},
                {"caption_md": "**θ ≈ 7.2°**：真空（虚线）刚好命中——这就是方程的解。", "values": {"pitch_deg": 7.2},
                 "layers": ["vacuum_path"], "hold_ms": 5000},
                {"caption_md": "但实线（有阻力）还是低了几厘米：**阻力要额外补一点**。", "values": {},
                 "layers": ["vacuum_path", "drag_vector"], "hold_ms": 5000},
            ],
            "hints": hints("每一帧改的是什么？", "看虚线和实线在 8 m 处的差距。", "阻力让弹丸飞得更久。",
                           "真空角之上再多抬一点。"),
            "success_md": "先算真空角，再补阻力——这就是下面两步。",
        },
        {
            "id": "s2", "block": "solve", "kind": "calc_verify", "title": "先算再验：真空抬枪角",
            "prompt_md": "先假设**没有空气阻力**（模型里 k = 0）。x = 8 m，y = 0.5 m，v0 = 25 m/s。解方程算出抬枪角 θ（度）。",
            "model": "ballistics",
            "fixed": {"v0": 25, "distance": 8, "target_h": 0.5, "k_drag": 0},
            "params": [{"id": "pitch_deg", "min": -10, "max": 30}],
            "goals": [{"metric": "abs_miss_cm", "op": "<=", "value": 3, "ask": "检查二次方程的系数：A = g x²/(2v0²) 是多少？"}],
            "reference": {"pitch_deg": 7.2},
            "formula_md": "令 $T=\\tan\\theta$，$A=\\dfrac{g x^2}{2v_0^2}$：$A T^2 - xT + (A+y) = 0$，$T=\\dfrac{x-\\sqrt{x^2-4A(A+y)}}{2A}$",
            "layers": ["vacuum_path"],
            "hints": hints("先算 A = 9.8 × 64 ÷ (2 × 625)。", "A ≈ 0.502；方程 0.502T² − 8T + 1.002 = 0。",
                           "取较小的根。", "T ≈ 0.126，θ = arctan(0.126) ≈ 7.2°。"),
            "success_md": "真空角算出来了：约 **7.2°**。",
        },
        {
            "id": "s3", "block": "time", "kind": "numeric", "title": "阻力下的飞行时间",
            "prompt_md": "现在考虑阻力 k = 0.02（1/m）。用 $t=\\dfrac{e^{kx}-1}{k v_0}$ 估算飞到 8 m 的时间（秒，保留三位）。",
            "fields": [{"id": "t", "label": "飞行时间", "unit": "s", "answer": 0.347, "tol": 0.03, "tol_type": "rel",
                        "traps": [{"value": 0.32, "ask": "这是没有阻力时的 x/v0。阻力会让它变长还是变短？"}]}],
            "hints": hints("kx = 0.02 × 8 = 0.16。", "e^0.16 ≈ 1.1735。", "分母 k·v0 = 0.5。",
                           "t = 0.1735 ÷ 0.5 ≈ 0.347 s。"),
            "success_md": "0.347 s，比真空长约 8%：下坠也就多了约 17%（因为下坠 ∝ t²）。",
        },
        {
            "id": "s4", "block": "hit", "kind": "sim", "title": "带阻力命中高台",
            "prompt_md": "有阻力（k = 0.02），目标 8 m、高 0.5 m。从你的真空角出发，调到落点偏差 ≤ 3 cm。",
            "model": "ballistics",
            "fixed": {"v0": 25, "distance": 8, "target_h": 0.5, "k_drag": 0.02},
            "params": [{"id": "pitch_deg", "min": 0, "max": 15, "step": 0.02, "start": 0}],
            "goals": [{"metric": "abs_miss_cm", "op": "<=", "value": 3}],
            "reference": {"pitch_deg": 7.63},
            "layers": ["vacuum_path", "drag_vector"],
            "hints": hints("先设到你算的 7.2°，看偏多少。", "偏低就再抬一点。",
                           "阻力让下坠多了约 17%，角度也大约要多补一点。", "7.6° 左右。"),
            "success_md": "命中。**真空公式给出起点，阻力修正补上最后几厘米。**",
        },
    ],
    "delivery": {
        "prompt": "用一两句话说明：你是怎么算出抬枪角的？阻力修正为什么必要？",
        "keywords": [["方程", "tan", "二次", "公式"], ["阻力", "飞行时间", "更久", "多抬"]],
        "sample": "先用真空抛体方程解出 tanθ，得到约 7.2°；阻力让飞行时间变长、下坠更多，所以要在真空角上再多抬约 0.4°。",
    },
    "demo_md": (
        "**相似题**：10 m 外、同高目标，v0 = 20 m/s。\n\n1. A = 9.8 × 100 ÷ 800 ≈ 1.225。\n"
        "2. 1.225T² − 10T + 1.225 = 0，较小根 T ≈ 0.124。\n3. θ ≈ 7.1°，再按阻力多抬一点。\n\n> 你的 A 是多少？"
    ),
}

# ---------------------------------------------------------------------------
# 弹道 ③：实战
# ---------------------------------------------------------------------------

BALL_3: dict[str, Any] = {
    "code": "robot-ball-3-real",
    "title": "用落点数据校准阻力",
    "hook": "阻力系数 k 没人告诉你——只能从靶纸上的落点里反推出来。",
    "question": "怎样从落点数据拟合出阻力系数，用它算出抬枪角，并识别弹速波动带来的误差？",
    "scenario_md": (
        "上一节的 k = 0.02 是假设的。真实弹丸的 k 要实测：队员在 2~10 m 的不同距离**水平射击**，"
        "记下每个距离的下坠量（测量有误差）。\n\n"
        "有阻力、近似水平飞行时，下坠 $\\;d(x)=\\dfrac{g}{2}\\left(\\dfrac{e^{kx}-1}{k v_0}\\right)^2$。\n\n"
        "接下来：**① 拟合出 k；② 用你的 k 算 9 m 的抬枪角；③ 排查一次「打低了」的故障**。" + NOTE
    ),
    "subject": SUBJECT,
    "dimension": "verify",
    "difficulty": "challenge",
    "lang": "zh",
    "minutes": 30,
    "tags": ["弹道", "拟合", "阻力系数", "误差分析"],
    "source": src("步兵机器人弹丸的弹道标定（技术方向，示意参数）"),
    "knowledge": [
        {
            "name": "参数标定",
            "brief": "模型形式已知、参数未知时，调参数让模型曲线贴住实测数据（最小化误差）。",
            "recall_q": "为什么要在多个距离上测，而不是只测一个？",
            "recall_a": "多个距离能看出曲线的「弯曲程度」，k 才定得准，单点误差也能被平均掉。",
        },
        {
            "name": "弹速波动",
            "brief": "出膛速度不稳时，同样的抬枪角落点会上下散布；远距离尤其明显，因为下坠 ∝ 1/v0²。",
            "recall_q": "实测弹速比标定值低，落点会偏高还是偏低？",
            "recall_a": "偏低：速度低 → 飞行时间长 → 下坠多。",
        },
    ],
    "thread": {
        "intro": "从「靶纸上的落点」到「远距离稳定命中」，要经过哪几步？",
        "blocks": [
            {"id": "fit", "title": "从落点数据拟合 k", "detail": "曲线贴住数据",
             "knowledge": "参数标定", "ask": "k 改变曲线的哪一部分？"},
            {"id": "calc", "title": "用你的 k 算 9 m 抬枪角", "detail": "近似也要够准",
             "knowledge": "参数标定", "ask": "下坠量和抬枪角是什么关系？"},
            {"id": "diag", "title": "排查打低的原因", "detail": "看回放、选原因和修法",
             "knowledge": "弹速波动", "ask": "什么变了，落点就会整体偏低？"},
            {"id": "worst", "title": "照顾最慢的那一发", "detail": "最坏情况也命中",
             "knowledge": "弹速波动", "ask": "弹速有波动时，按哪个速度算？"},
        ],
        "decoys": [
            {"id": "one", "title": "只在 6 m 测一发就定 k", "detail": "省时间",
             "ask": "一发的测量误差有多大？", "why": "单点测量误差会直接变成 k 的误差，远距离就打偏了。"},
        ],
    },
    "steps": [
        {
            "id": "s1", "block": "fit", "kind": "fit", "title": "拟合阻力系数 k",
            "prompt_md": "图上是 2~10 m 的实测下坠（带测量误差）。拖动 k，让曲线 $d(x)=\\dfrac{g}{2}\\left(\\dfrac{e^{kx}-1}{k v_0}\\right)^2$ 贴住数据。v0 = 25 m/s。",
            "target": DROP_MODEL, "x": "x", "x_label": "距离 x / m", "y_label": "下坠 d / m",
            "constants": {"g": 9.8, "v0": 25},
            "params": [{"id": "k", "label": "阻力系数 k", "unit": "1/m", "min": 0.001, "max": 0.1, "step": 0.0005, "start": 0.001}],
            "truth": {"k": 0.03},
            "noise": 0.006, "seed": 11,
            "samples": [2, 3, 4, 5, 6, 7, 8, 9, 10],
            "tolerance": {"rel": 0.15},
            "save_as": "k",
            "hints": hints("k 很小时，曲线接近什么？", "看远处（8~10 m）的点：曲线在它们下面还是上面？",
                           "k 越大，远处弯得越厉害。", "k 在 0.03 附近试试。"),
            "success_md": "k 拟合出来了，下一步就用它。",
        },
        {
            "id": "s2", "block": "calc", "kind": "calc_verify", "title": "用你的 k 算 9 m 抬枪角",
            "prompt_md": "目标 9 m、和枪口同高，模型里已经代入了**你拟合的 k**。用拟合式算出 9 m 处的下坠，再估出抬枪角：$\\theta\\approx\\arctan\\dfrac{d(9)}{9}$。填入角度（度）。",
            "model": "ballistics",
            "fixed": {"v0": 25, "distance": 9, "target_h": 0, "k_drag": {"from": "k", "default": 0.03}},
            "params": [{"id": "pitch_deg", "min": -10, "max": 30}],
            "goals": [{"metric": "abs_miss_cm", "op": "<=", "value": 6, "ask": "检查 d(9)：e^(9k) 算对了吗？"}],
            "reference": {"pitch_deg": 4.91},
            "formula_md": "$d(9)=\\dfrac{g}{2}\\left(\\dfrac{e^{9k}-1}{k v_0}\\right)^2$，$\\theta\\approx\\arctan\\dfrac{d(9)}{9}$",
            "hints": hints("先算 9k。", "k = 0.03 时 e^0.27 ≈ 1.31，t ≈ 0.413 s。", "d ≈ ½ × 9.8 × 0.413² ≈ 0.84 m。",
                           "θ ≈ arctan(0.84 ÷ 9) ≈ 5.3°（近似会略偏大，在误差范围内）。"),
            "success_md": "近似算法也能命中：工程上「够准」就是好方法。",
        },
        {
            "id": "s3", "block": "diag", "kind": "diagnose", "title": "故障诊断：比赛中打低了",
            "prompt_md": "比赛中按标定（v0 = 25 m/s）算好了 9 m 的抬枪角 4.91°，可弹丸整体落低了 20 多厘米。裁判系统显示：这几发实际弹速只有 22 m/s 左右。",
            "model": "ballistics",
            "fixed": {"v0": 22, "distance": 9, "target_h": 0, "k_drag": 0.03, "pitch_deg": 4.91},
            "cause_prompt": "最可能的原因是？",
            "causes": [
                {"text": "实际弹速比标定的 25 m/s 低，飞行时间变长、下坠更多", "correct": True},
                {"text": "阻力系数 k 拟合错了", "feedback": "k 偏差 15% 只会差几厘米；这里差了 20 多厘米，而且裁判系统显示弹速变了。"},
                {"text": "云台没转到 4.91°", "feedback": "云台角度可以从编码器读出来，没问题。"},
            ],
            "fix_prompt": "选一个修法，服务器按它重新跑：",
            "fixes": [
                {"text": "按实测弹速 22 m/s 重新算，抬枪角改为 6.37°", "apply": {"pitch_deg": 6.37}},
                {"text": "抬枪角多加 0.5°（改为 5.41°）", "apply": {"pitch_deg": 5.41},
                 "feedback": "方向对了，但补得不够：下坠 ∝ 1/v0²，速度低 12%，下坠多了约 25%。"},
                {"text": "反而压低到 4.4°", "apply": {"pitch_deg": 4.4}, "feedback": "已经打低了，再压低只会更低。"},
            ],
            "goals": [{"metric": "abs_miss_cm", "op": "<=", "value": 4}],
            "layers": ["vacuum_path"],
            "hints": hints("落点是整体偏低，还是忽高忽低？", "什么量变小会让飞行时间变长？",
                           "下坠 ∝ t²，t ∝ 1/v0。", "弹速从 25 降到 22，要按 22 重新算角度。"),
            "success_md": "弹速一变，抬枪角就得跟着变——所以真实系统会**实时读弹速**来补偿。",
        },
        {
            "id": "s4", "block": "worst", "kind": "sim", "title": "挑战：照顾最慢的那一发",
            "optional": True,
            "prompt_md": "弹速在 23.5~25 m/s 之间波动。先保证**最慢的那一发**也能命中 8 m 外同高目标：v0 固定为 23.5 m/s，调抬枪角，让偏差 ≤ 3 cm。",
            "model": "ballistics",
            "fixed": {"v0": 23.5, "distance": 8, "target_h": 0, "k_drag": 0.03},
            "params": [{"id": "pitch_deg", "min": 0, "max": 12, "step": 0.02, "start": 3}],
            "goals": [{"metric": "abs_miss_cm", "op": "<=", "value": 3}],
            "reference": {"pitch_deg": 4.67},
            "hints": hints("v0 变小，角度要变大还是变小？", "从 4° 往上试。", "最慢的那发掉得最多。", "4.6° 左右。"),
            "success_md": "想一想：按最慢弹速瞄准时，最快那一发会偏高多少？这就是**弹速一致性**为什么重要。",
        },
    ],
    "delivery": {
        "prompt": "用一两句话告诉队友：弹道补偿要标定什么？比赛中还要盯住哪个量？",
        "keywords": [["拟合", "标定", "实测", "k", "阻力系数"], ["弹速", "速度", "v0", "波动"], ["重新算", "补偿", "抬枪角"]],
        "sample": "先在多个距离测下坠、拟合出阻力系数 k，再按距离算抬枪角；比赛中要实时读弹速，弹速变了就按实测弹速重新算角度。",
    },
    "demo_md": (
        "**相似题**：飞镖下坠标定。\n\n1. 在 2、4、6 m 测下坠。\n2. 用同样的式子拟合 k。\n3. 用 k 算任意距离的补偿。\n\n"
        "> 你的数据里，哪几个点最能定出 k？"
    ),
}

NEW_MICROS = [PID_1, PID_2, PID_3, BALL_1, BALL_2, BALL_3]

NEW_PATHS = [
    {
        "code": "path-robot-pid",
        "title": "云台 PID：看懂、算出、实战",
        "published": True,
        "ordinal": 12,
        "intro": "从看懂 P、D 各自在干什么，到用阻尼比一次算出参数，再到拟合真实电机、排查积分饱和。三节课，把云台控制真正吃透。",
        "items": ["robot-pid-1-see", "robot-pid-2-calc", "robot-pid-3-real"],
    },
    {
        "code": "path-robot-ball",
        "title": "弹道补偿：看懂、算出、实战",
        "published": True,
        "ordinal": 13,
        "intro": "从弹丸为什么下坠，到用抛体方程算出抬枪角，再到从落点数据标定阻力、识别弹速波动。三节课，把弹道补偿做成可计算的工程。",
        "items": ["robot-ball-1-see", "robot-ball-2-calc", "robot-ball-3-real"],
    },
]

REPLACE_IN_PATHS = {"robot-gimbal-pid": "robot-pid-1-see", "robot-ballistics": "robot-ball-1-see"}


def build(v1: dict[str, Any]) -> dict[str, Any]:
    """The v2 pack: the six new lessons, two new paths, and the v1 paths re-pointed at them."""
    updated = []
    for path in v1["paths"]:
        updated.append({**path, "items": [REPLACE_IN_PATHS.get(c, c) for c in path["items"]]})
    return {
        "format": v1["format"],
        "sources": v1["sources"],
        "micros": NEW_MICROS,
        "paths": updated + NEW_PATHS,
    }


def main() -> None:
    """Validate and write."""
    from app.services.pbl.schema import validate_micro, validate_path

    out = build(json.loads(V1_PACK.read_text(encoding="utf-8")))
    failed = False
    for raw in NEW_MICROS:
        _draft, report = validate_micro(raw)
        for line in report.errors:
            print(f"[错误] {raw['code']} {line}")
            failed = True
        for line in report.warnings:
            print(f"[警告] {raw['code']} {line}")
            failed = True
        if len(raw["scenario_md"]) > 700:
            print(f"[警告] {raw['code']} 情境 {len(raw['scenario_md'])} 字，超过 700")
            failed = True
    for path in out["paths"]:
        _norm, report = validate_path(path)
        for line in report.errors:
            print(f"[错误] {path['code']} {line}")
            failed = True
    if failed:
        raise SystemExit("自检没通过，未写文件")
    PACK.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"写入 {len(NEW_MICROS)} 节新课 → {PACK.name}（{len(out['paths'])} 条路径）")


if __name__ == "__main__":
    main()
