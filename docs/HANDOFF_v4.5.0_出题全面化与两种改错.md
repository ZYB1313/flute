# HANDOFF — v4.5.0 出题全面化、作业/试卷题源、两种改错串联、书写过程与整页手写

完成时间：2026-12-30　迁移 head：`0058_solve_error_review`（新增 1 个迁移）　上一轮见 git `ea59efb`（v4.4.1）

## 1. 客户决策对照

| 决策 | 做法 | 主要文件 |
|---|---|---|
| 拍照录入先不做 | 没做 | — |
| AI 出题不全面要改掉 | 见第 2 节 | `solve/ai_problem.py` |
| 作业、往年卷、平板整页手写作为题源与判定 | 出题弹窗加「我的作业 / 试卷」「粘贴题目」；整页手写一次批改 | `GeneratePicker.vue`、`PageInkSheet.vue`、`solve/page.py` |
| 找 AI 造的错、改自己的错都保留，怎么学效果好 | 见第 3 节 | `solve/review.py`、`concept_perturb.py`、`CorrectView.vue` |
| 用笔迹犹豫和删改判定掌握程度 | 见第 4 节 | `composables/writingTrace.ts`、`solve/trace.py`、`MasteryCard.vue` |

## 2. 出题全面化

- **根因**：取材是「按路径取前 24 页里的前 4 页」，同一本书永远从开头几章出题。
- 现在扫描整本书，主考点取本人**当过主考点次数最少**的一页（并列随机），配一页：综合题取远的一页，其余取前一页。
  书里有习题页时取一段作「题型参考」。用过的页记进 `solve_problems.meta.source_node_ids`。
- 题型轮换（计算 / 证明 / 综合 / 应用建模），难度按「中档、基础、中档、提高」节奏轮换；学生也可以在弹窗里指定。
  请求里多一段【本次命题要求】，并列出最近出过的 6 道题，让模型换考点。
- 提示词删掉「尽量不用希腊字母」「key 步避开极限、半角倍角、嵌套分式」：判定层本来就支持；改为要求像期末、考研大题，
  不为好输入回避极限、级数、中值定理等，验证条件、分类讨论、写结论也要成步。
  **注意：后台若填过「自定义出题提示词」（`solve_system_prompt`），会覆盖内置角色段，这些改动不生效。**
- 改错题：抽取题都用过之后，未做完的那道照旧免费返回；都做完了改由 AI 出新题（以前一直返回同一道旧题）。

## 3. 两种改错怎么串

- **改自己的错是主线**：交卷时还错着的步骤照旧进错题本；新增「写错后当场改对」的那一步（`self_fixed`，一天后才提醒，
  免得当天刷屏）。为此 `step_submitted` 事件从本版起带写错的原式 `latex`，旧事件没有原式，不补。
- 订正后按 **1 天、3 天、7 天**提醒重做（三台阶从头来），三轮都自己做对算掌握；提前重做不算一轮；靠「AI 填写」订正的那轮
  不算，一天后再来。只排学生自己的错。
- **找茬题练辨别**：学生自己的错能对上某条造错规则时记下错因（`classify_own_error`，零模型）；出找茬题时优先造他最常犯、
  还没掌握的那类错。错题本顶部列「常犯的错」，可一键「来道同类找茬」；订正完的题也有「照这类错再来一道」。
- 修了一个旧问题：自己作答的快照只含写过的步骤，序号不一定从 1 连续，订正时按「下标 + 1」找参考步会对错步。
  现在按快照里那一步自己的序号（`_error_ordinal`）。

## 4. 书写过程与掌握度

- 前端每一步记：动笔前想了多久（从轮到这一步算起，切到后台的时间不算）、超过 8 秒的停顿次数、最长停顿、手写擦改笔数、
  键盘删除次数、整步清空重写次数。只记次数和时长，不记内容。没有任何输入时不上报。
- 后端分三档：流畅 / 有犹豫 / 很吃力（`trace.fluency`）。写对但有犹豫时，反馈气泡多一句「动笔前想了 40 秒、擦改了 6 处，还不算熟」。
- 「会了才省」里**很吃力**的那次写对不计入学会。
- 陪写首页「我的掌握度」按知识点（题目出自哪一页）和步骤类型汇总：写错 0 分，写对按流畅度 1 / 0.6 / 0.35，看过提示封顶 0.4，
  取每类最近 8 步的平均，≥0.8 熟练、≥0.5 会但不稳。`GET /api/v1/solve/mastery?space=<slug>`。
- **阈值是经验值，没有用真实学生数据校准**，拿到数据后要调。

## 5. 整页手写

- 作答面板里「整页手写，一次批改」：大画布写完整个解答 → 按行识别（手写识别仍按式子收费，规则未改）→ 可删行 →
  `POST /api/v1/solve/attempts/{id}/page`。
- 模型逐行判对错、找第一处错、判断每个关键步写在哪一行；模型说写出了关键步的那一行再用符号判定核对（只认「对」）。
  关键步结论写回各步，写对过的不改判。每道题最多整页批改 8 次，判定已含在题价里。模型失败返回 503，提示逐步提交。

## 6. 新端点与配置

- `POST /solve/spaces/{slug}/generate` 新增可选字段：`problem_type`、`difficulty`、`origin`（book / original / variant）、
  `source_node_id`、`source_text`（≤6000 字）、`source_pick`。题源不合格时 400，且不扣费、不调模型。
- `POST /solve/spaces/{slug}/corrections/generate` 可带同样的选项和 `target_rule`。
- `POST /solve/attempts/{id}/page`、`GET /solve/mastery`。
- `POST /solve/error-items/{id}/step3` 新增 `assisted`。`GET /solve/spaces/{slug}/error-items` 多返回 `review` 汇总。
- 迁移 `0058_solve_error_review`：`solve_error_items` 加 `error_rule`、`self_fixed`、`review_round`、`review_due_at` 和一个索引。

## 7. 部署须知

1. 重建前后端镜像，迁移到 `0058_solve_error_review`，`APP_VERSION=4.5.0`。
2. 后台若填过自定义出题提示词，要按新内置提示词的意思改一遍，否则第 2 节的提示词改动不生效。

## 8. 验证与未完成

- 只跑了相关用例，**未跑全量**（用户要求只跑必要测试）。
  - 后端通过：`test_solve_v450.py` 13 条（新增）；`test_solve_ai_v201` + `test_solve_v221` + `test_correct_restart_v212` +
    `test_solve_trial_quota` 61 条；`test_solve_v213` + `test_solve_restart_v220` + `test_solve_skip_v205` + `test_earned_v380` 35 条；
    `test_migration_model_parity` 3 条；`test_solve_ink_billing_v350` 5 条。
  - **没跑完**：`test_solve_core_v2`、`test_solve_v211`/`v212`、`test_solve_judge_v350` 在本机测试容器里会卡在符号判定那几条。
    用没改过的 v4.4.1 代码跑 `test_solve_core_v2` 同样卡在同一条，是本机环境原有问题，没查到根因；这几个文件要在服务器或干净环境补跑。
  - 前端：相关 11 个 spec 177 条 + 新增 `solve-v450.spec.ts` 7 条通过，`vue-tsc` 零错误。
  - **未跑 `npm run build`，未在浏览器和真 iPad 上看过新界面。**
- 有意改动的旧断言：`test_problem_role_steers_hard_input_away_from_key_steps` 改为 `test_problem_role_no_longer_avoids_core_content`。
- 未验证：真实模型出题的覆盖面与题型是否听话、整页批改的准确率、书写过程阈值是否合理。
- 未做：拍照录入（客户决定先不做）；手写识别仍按式子收费，整页写 8 行就是 8 次，是否改成按页收费需要客户定。
