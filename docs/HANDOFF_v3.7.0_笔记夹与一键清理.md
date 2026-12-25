# HANDOFF — v3.7.0 笔记夹、笔记里的公式输入、后台一键清理

完成时间：2026-12-25　迁移 head：`0056_notes_and_granularity`（本轮无迁移）　上一轮见 `HANDOFF_v3.6.0_我的笔记与Excel建库.md`

## 1. 要求对照

| 要求 | 做法 | 主要文件 |
|---|---|---|
| 可点的地方要有明显的按钮形状 | 笔记里所有按钮共用一套样式：有底色、有边框，触屏上高 44px；主要操作用主色填底 | `styles/notes.css` |
| 每人默认有笔记夹，可在里面建文件夹 | 进「我的笔记」先看到笔记夹；可新建、改名、移动、删除文件夹，最多 5 层；笔记可移动 | `NoteShelf.vue`、`FolderPicker.vue`、`note_folder_service.py` |
| 管理笔记的文件格式 | 见第 2 节 | — |
| 首页「自建库」旁有「我的笔记」 | 紧挨自建库的同尺寸卡片，所有账号都有；书架里不再重复列出笔记这本书 | `HomeView.vue` |
| 写笔记时能用公式输入器和手写 | 「公式」「手写公式」两个按钮，用的就是大题陪写那个编辑器；另有标题、加粗、列表 | `NoteFormula.vue`、`utils/noteFormula.ts` |
| 后台一键清理无用文件 | 「系统状态 → 释放空间」：先检查、看清单，再确认清理 | `scripts/disk_cleaner.sh`、`disk_cleanup.py`、`DiskCleanup.vue` |

## 2. 笔记的文件格式

- 一篇笔记 = 一个 Markdown 文件（`文件夹/子文件夹/标题.md`），公式是 LaTeX，互动模块是 `flute-module` 代码块。
  与导入的书同一种结构，所以图谱、搜索、问答、命题、阅读页目录都直接可用。
- 文件夹是真实的目录节点（`Node(kind=folder)`）。**笔记标题仍在整本里唯一**，移动笔记或改文件夹名不影响 `[[链接]]`。
- 链接解析不再匹配文件夹（`parse_pipeline._resolve_link_target`）：以前文件夹与文档同名时，链接会因「重名」失效。
- **删除文件夹不删笔记**，里面的内容移到上一级；已删除、还能撤销的笔记也一并改挂，不会被级联删掉。

## 3. 一键清理

**为什么不是后台直接删**：占空间的旧备份和 Docker 构建缓存都在宿主机上，容器碰不到。把 `docker.sock` 挂给网站，
等于网站被攻破就丢整台服务器，**以后也不要这样改**。现在的做法是后台在共享卷 `/data/storage/.ops` 放一张申请，
宿主机的 `disk_cleaner.sh` 每分钟取一次；申请只认「编号 + 检查/清理 + 时间」，要做的事写死在脚本里。

| 清理 | 口径（照《Flute项目服务器清理指南_v1》） |
|---|---|
| `/opt/backups` 旧备份 | 数据库、附件各留最新 3 份，配置留 10 份。删前先用 `pg_restore --list` 确认最新一份读得出来，否则一份都不删 |
| Docker 构建缓存 | `docker builder prune -f`；正在构建时跳过 |
| 悬空镜像 | `docker image prune -f`，只清 `<none>` |
| 系统日志 | 留 200 MB |

不碰：数据卷、证书、在用镜像、`/opt/backups/stray`。清完自动复核数据库、证书、网站，结果显示在后台；每次清理写审计。

**需要在服务器上装一次**（root；没装时后台会显示这行命令）：

```bash
cd /opt/mywebsite && bash scripts/disk_cleaner.sh --install
```

脚本会复制到 `/usr/local/lib/kbsite/` 再定时执行，**以后 `disk_cleaner.sh` 或 `prune_server_backups.sh` 有改动，要重新执行一次安装**。

## 4. 部署须知

- 重建前后端镜像，`APP_VERSION=3.7.0`；从 v3.5.x 直接升上来还要迁移到 `0056`（见上一份 HANDOFF）。

## 5. 验证与未完成

- 后端全量（分 4 份）：2274 passed / 10 failed。
  - 7 条 `test_ai_gateway_api`：v3.6.0 给 `retrieve_passages` 加了 `match_titles`，测试替身没跟上（上一轮全量开跑后才改，漏掉了）。
    已补替身参数、断言未动，该文件 21 条全过。
  - 2 条 `test_v201_backend_fixes`（`enable_thinking`）：旧有失败，未处理。
  - 1 条 `test_gate_3_first_byte_timeout`：单跑仍失败。本机新建一个 httpx 客户端就要 5～7 秒，超过用例 4 秒上限；网关代码自 v3.5.1 未改。换台机器或 CI 上再确认。
  - 全量开跑后新增的清理、文件夹用例另跑通过；`disk_cleaner.sh` 的用例需要 Linux，在后端镜像里跑通过（Windows 上跳过）。
- 前端全量 1331 passed / 3 skipped；`vue-tsc` 零错误，生产构建通过。
- 浏览器：新增 `v370-note-folders`（电脑、平板、手机）、`v370-disk-cleanup`（电脑、手机）通过；笔记、手写、陪写、手机滑动等原有 9 条通过。
- 未验证：生产服务器上的真实清理（只在 Linux 容器里用假 `docker` 跑过脚本）；真 iPad 手写手感；真实 SimpleTex 识别。
- 笔记里的手写识别与大题陪写同价、共用试用的 3 次；手写板的两句提示去掉了「分开判定」「不含在题价里」，两处通用。
