# HANDOFF — v3.8.0 笔记完善与「会了才省」

完成时间：2026-12-25　迁移 head：`0056_notes_and_granularity`（本轮无迁移）　上一轮见 `HANDOFF_v3.7.0_笔记夹与一键清理.md`

## 1. 要求对照

| 要求 | 做法 | 主要文件 |
|---|---|---|
| 笔记：图片 | 粘贴、拖入或选文件；浏览器先缩到长边 1600（顺带去掉拍摄地点），单张 ≤5 MB，每人共 100 MB | `noteImage.ts`、`note_extra_service.add_image` |
| 笔记：历史版本 | 右栏「历史」：先看内容再恢复；恢复前的内容也留一版。每篇留 10 版 | `NoteHistory.vue`、`restore_version` |
| 笔记：回收站 | 恢复、彻底删除、清空；彻底删除时一并删掉没人再用的图片 | `NoteTrash.vue`、`_purge` |
| 笔记：查找 | 查全文并显示命中的那段（以前只查每篇前 160 字） | `find_notes`、`NoteShelf.vue` |
| 只写关键步加「会了才省」 | 见第 2 节 | `solve/earned.py`、`solve.py`、`stores/solve.ts` |

新增端点（前缀 `/api/v1/notes`）：`GET /search`、`GET|DELETE /trash`、`DELETE /trash/{id}`、`POST /images`、
`GET /{id}/versions`、`GET /{id}/versions/{vid}`、`POST /{id}/versions/{vid}/restore`。

## 2. 会了才省

- 同一类常规步（代入、化简、解方程、求导、积分、概率、单位换算），**独立做对 2 次**后 AI 才补写；之前由学生自己写。
- 「独立」= 没看过提示、没用「说动作」、没让 AI 写过。同一题的同一步只计一次；「从头重做」不清台账。
- 类型由 `step_skill` 按文字和记号判断，不调模型。**分不出类型的、难输入的（极限、多层分式、矩阵、超过 90 字符）不拦**，
  AI 照旧补写：出题提示词本来就把难输入的式子放进常规步，不能反过来要学生手输。
- 不会卡死：试写、点提示或跳过之后都能看示范，只是不计次数。没动手就要 AI 写，返回 409。
- 参考步骤栏默认展开，所以要自己写的步骤**服务端不下发参考写法**，写对后随判定补回。
- 练习步按**最后的结果式**核对。原来取第一个式子，「代入 $x=2$ 得 $y=5$」抄一句 `x=2` 就算对。其他步骤的取法没动。
- 台账是 `solve_events` 的 `step_earned` / `step_shown`，无新表。清空学习数据后重新计数。
- 后台「大题陪写 → 会了才省」可关闭或改次数（`solve_earn_enabled`、`solve_earn_times` 1–5）。

## 3. 需要站长知道

1. **试用账号只有 2 道陪写题**，很可能还没学会任何一类就用完，体验上会比以前多写几步。若影响转化，可把次数改为 1。
2. 图片与其他附件同在存储卷，每日备份会变大。

## 4. 部署须知

- 重建前后端镜像，`APP_VERSION=3.8.0`；迁移仍是 `0056`。nginx 无需改（全站上限 10 MB 已够）。

## 5. 验证与未完成

- 后端全量（分 4 份并行）：2282 passed / 4 failed，另有 PDF 用例单独跑 15 passed。
  - 2 条 `test_v201_backend_fixes`（`enable_thinking`）：旧有失败，未处理。
  - `test_trial_alias_and_domain_velocity`、`test_a_block_also_stops_a_different_address_from_the_same_ip`：只在并行时失败，
    两个文件单独连跑 3 次全过。相关代码本轮未动，推测是几份测试共用 Redis 计数，未查到具体哪条用例影响它。
- 全量开跑后又改了参考栏的补回逻辑，已重跑相关用例：后端陪写与笔记 137 条、前端 170 条、浏览器 12 条全过。
- 前端全量：1341 passed / 3 skipped；`vue-tsc` 零错误。**未跑 `npm run build`。**
- 旧用例改动 1 处：`test_reveal_returns_routine_window_only` 只验补写窗口，样例题第 2 步现在属于练习步，用例内关掉新规则，断言未动。
- 浏览器：`v380-notes-earned`（电脑、手机）通过，后端为内存替身。
- 未验证：真实模型出的题里各类步骤的占比与分类准确率；真机相册选图、iOS 粘贴图片；真实磁盘上的清理。
- 未做：整页手写转笔记、按遗忘规律提醒复习、笔记图片的单独管理页（用满 100 MB 时靠清空回收站腾空间）。
