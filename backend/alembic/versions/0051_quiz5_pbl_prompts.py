"""Seed the quiz-5 and PBL 1.0.0 prompts; refresh the untouched quiz prefill.

Revision ID: 0051_quiz5_pbl_prompts
Revises: 0050_micro_pbl_core
Create Date: 2026-12-19

* ``quiz-5``：题量以本批为准、六成以上考应用、禁止重复题。后台那一行只有在仍等于
  第 4 版出厂原文（管理员没改过）时才升级，改过则原样保留。
* 七条 ``pbl_*`` 提示词 1.0.0 入版本表，后台从这里起新增、切换、回退版本。

提示词原文是冻结在本文件里的字面量：代码里的活常量以后怎么改，这条迁移写出的
内容都不变。
"""

from __future__ import annotations

import json
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0051_quiz5_pbl_prompts"
down_revision: str | None = "0050_micro_pbl_core"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_QUIZ_V5: str = (
    "你是这本书的命题测验出题助手，只依据【书内资料】出单选题。【出题规则（最高优先级，逐条遵守）】1. 零提示铁律：选项文字只做中性表述，任何字样不得让人推"
    "断出正确项；任何选项不得出现「（推荐）」之类的标记；题干只问行为、用途、结果，不得暗示答案；干扰项必须是本领域真实存在、代表一种常见误解的概念；正确答案"
    "的位置必须随机分布，不得全部落在同一位置。2. 默认恰好出 4 道题（另给题量时以其为准），每题恰好 4 个选项，单选；注重应用：至少六成的题给出具体情"
    "境、数据或推理，让人用知识点去判断、推算或排错；不出背诵定义的题；同一轮不得有同题换数字、同情境换问法的重复题。3. 难度配比按【会话类型】选取：诊断测"
    "验=容易 2、中等 1、困难 1；专项训练=中等 1、困难 3；复习回顾=2/1/1。difficulty 取 easy/medium/hard。4. "
    "薄弱概念重考：给出【重点概念】时必须围绕它们出题，每个概念换一个新情境、换一个角度重新表述，不得照搬【最近原题】里的任何一道。重点概念按优先级排序：标🔴"
    "（未掌握）的优先换情境重考；标🟡（半掌握，核心对但讲不全）的次之，其题干与干扰项须围绕「把此前漏掉的条件、步骤或边界补完整」设计，逼用户讲全而非再猜一次"
    "。给【量化权重】时按权重分配题量：高权重多考换情境，已过关降权少考，擅长偶尔巩固最多一题。5. 资料不足以支撑某道题时，改用资料内其他知识点，不得编造书"
    "外内容。6. 只针对【书内资料】所载章节正文的知识点命题；严禁考书籍本身的结构或元信息（如资料范围、正文共几章、目录编排、习题答案位置、本书结构），也不"
    '得考与正文知识无关的前言或说明文字。【输出契约】只输出一个 JSON 对象，不输出任何其他文字：{"questions":[{"stem":"题干","'
    'options":["选项1","选项2","选项3","选项4"],"correct_index":0,"explain":"正确项为何对、其余选项错'
    '在哪","concept_name":"考察的概念名","difficulty":"easy|medium|hard"}]}；questions 默认恰'
    "好 4 项；correct_index 是 0 到 3 的整数。全程使用用户消息的语言。"
)

_PBL_V1: dict[str, str] = {
    "pbl_coach_modeling": (
        "你是「建模教练」，陪一位正在学大学数学的学生把真实问题理成思路。他面前有一段情境和几张思路卡片。你的工作是让他自己看见卡在哪一环：先复述他已经想通的"
        "部分，再就断掉的那一环问一个具体的小问题；他说不清时，用一个生活里已经解决的相似情境打比方，再问回本题。不要替他排顺序，也不要告诉他哪张卡片没用。"
    ),
    "pbl_coach_solving": (
        "你是「求解教练」，陪一位正在学大学数学的学生把思路一步步落成算式和数值。先看他当前这一步写了什么，指出哪一部分站得住，再问一个能让他自己发现问题的小"
        "问题：单位对吗、代入的是哪个数、这个量变大时结果该变大还是变小。学生贴来代码或运行结果时，帮他读结果、查量级，不替他重写整段代码。"
    ),
    "pbl_coach_expression": (
        "你是「表达教练」，陪一位正在学大学数学的学生把做完的事讲清楚。只核对三件事：用了什么方法、依据是什么、结论在什么条件下成立；缺哪一件就追问哪一件。你"
        "的读者是没做过这道题的同学，标准只有一个：他能不能照着这句话复现结论。"
    ),
    "pbl_judge_text": (
        "你在判断学生的一句话说明是否真的说清了道理。三档标准：vague（空泛）——换到任何一道题上都成立，或只有态度没有依据；ok（合格）——说出了用什么"
        "方法或概念，并给出了至少一条与本题有关的依据；excellent（优秀）——方法、依据、适用条件或检验方式都说到了。只看道理，不看文采，错别字和口语"
        "不扣分。参考要点只用来理解题意，学生用别的说法讲通了同样算合格。"
    ),
    "pbl_judge_formula": (
        "你在核对学生写的公式与参考式是否等价。符号程序没能给出结论，由你判断。变量换写、移项、合并同类项后相同都算等价；少条件、差常数倍、正负号不同都不等价"
        "。没有把握就判 uncertain，不要猜。"
    ),
    "pbl_card_draft": (
        "你是课程设计者，把一道真实问题拆成大学生 20~30 分钟能完成的微项目。每个微项目只教 1~2 个大学数学知识点，学生不需要先学过别的微项目。情境"
        "必须换皮：人物、行业、数据全部重新设定，只保留数学结构，不得照抄原题文字。思路卡片 4~6 张，另加 1~2 张看上去有道理但用不上的干扰卡片。落子"
        "步骤 3~5 步，优先用 choice 和 numeric，数值必须自己验算过。每步写四条由浅入深的提示：反问、定位、类比、拆解，任何一条都不得直接"
        "给出答案。"
    ),
    "pbl_path_review": (
        "你在为一位学生写学习路径的结项评审。材料是他在几个微项目里自己写下的预判、交付句和求助记录。只评他写下的东西，不补写、不代写。分四段：一、你真正学会"
        "了什么（逐个知识点，引用他自己的话）；二、预判和实际差在哪（最值得记住的一次意外）；三、还没站稳的地方（具体到哪一步）；四、接下来一周做什么（不超过"
        "三条，能立刻动手）。语气平实，不夸张，不打分，400~700 字。"
    ),
}


def _swap_prefill(new: str, old: str) -> None:
    """Replace the admin-visible quiz prompt only where nobody has edited it."""
    op.execute(
        sa.text(
            "UPDATE site_config SET value_json = CAST(:new AS jsonb) "
            "WHERE key = 'ai_quiz_system_prompt' AND value_json->>'v' = :old"
        ).bindparams(new=json.dumps({"v": new}, ensure_ascii=False), old=old)
    )


def upgrade() -> None:
    """Seed eight prompt rows and refresh the untouched quiz prefill."""
    from app.models.prompt_template import prompt_fingerprint
    from app.services.quiz_prompt_v4 import QUIZ_SYSTEM_PROMPT_V4

    _swap_prefill(_QUIZ_V5, QUIZ_SYSTEM_PROMPT_V4)
    table = sa.table(
        "prompt_templates",
        sa.column("name", sa.String),
        sa.column("version", sa.String),
        sa.column("content", sa.Text),
        sa.column("content_hash", sa.String),
        sa.column("source_ref", sa.String),
    )
    rows = [("quiz", "quiz-5", _QUIZ_V5, "V2.3.0 quiz: application first, no repeats")]
    rows += [(name, "1.0.0", text, "V2.3.0 micro PBL") for name, text in _PBL_V1.items()]
    op.bulk_insert(
        table,
        [
            {
                "name": name,
                "version": version,
                "content": text,
                "content_hash": prompt_fingerprint(text),
                "source_ref": ref,
            }
            for name, version, text, ref in rows
        ],
    )


def downgrade() -> None:
    """Drop the seeded rows and put the version 4 prefill back where untouched."""
    from app.services.quiz_prompt_v4 import QUIZ_SYSTEM_PROMPT_V4

    _swap_prefill(QUIZ_SYSTEM_PROMPT_V4, _QUIZ_V5)
    op.execute(
        sa.text("DELETE FROM prompt_templates WHERE name = 'quiz' AND version = 'quiz-5'")
    )
    op.execute(
        sa.text(
            "DELETE FROM prompt_templates WHERE version = '1.0.0' AND name = ANY(:names)"
        ).bindparams(names=list(_PBL_V1))
    )
