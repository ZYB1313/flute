# HANDOFF v1.2.1 补充 — 老 .ppt 支持 / 多选按序建库 / 管理端可见用户文件与 AI 内容

> 本文是 `HANDOFF_v1.2.1_七项迭代.md` 的**续篇**，记录站主在七项之后追加的三件事。
> 版本仍 **1.2.1**；迁移 head 推进到 **0033_ai_content_admin**。
> 冲突裁决：以仓库实地核对为准；与早期 I20 纪律的冲突由**站主本轮明确改约**（见下）。

---

## 一、三项追加需求与落地

| # | 需求 | 结论 | 核心落点 |
|---|---|---|---|
| 5b | 老 .ppt 要支持，且实际测试跑通 | ✅ 纯 Python 解析真实 97-2003 二进制 | `ppt_legacy.py` + 真实 PowerPoint 夹具 |
| 5c | 上传可多选，按顺序整理成一个库 | ✅ 有序多文件批次 | `files_json` + 前端可排序列表 + 管线按序合并 |
| A | 管理后台可见用户自建库上传的文件 | ✅ 文件清单 + 签名下载原件 | `admin/self_build.py` 文件列 + sign/download |
| B | 管理后台可见各模式用户发给 AI 的内容，可下载 .md | ✅ 台账 + 查看 + 签名导出 | `ai_user_messages` 表 + `admin/ai_content.py` |

### 5b：老 .ppt 用纯 Python 解析，不引入 LibreOffice

**为什么不用 LibreOffice**：生产机 2GB/40GB 无头，为一个老格式装办公套件违背部署预算。
[MS-PPT] 记录流足够规整，`olefile` + `struct` 即可取出所需子集。

**实测驱动，不是猜规格**：用本机 Office 16 的 `SaveAs(格式1)` 生成**真实** .ppt
（OLE 魔数 `D0 CF 11 E0`），探针逐记录核对后才写解析器。关键实测结论：
- 文本在 `TextCharsAtom`(0x0FA0, UTF-16) / `TextBytesAtom`(0x0FA8, cp1252)；
- **PlaceholderAtom 首 4 字节在真实产物里是版式内占位符索引，不是 PlaceholderEnum 类型值**
  （实测标题=5/6、正文=8/16、备注=9，与官方枚举表对不上）。所以标题判定改用
  「每页第一个文本形状」（标题占位符恒最先写入，两页实测均如此），不依赖枚举值；
- 母版家具文本（「单击此处编辑母版…」）按前缀过滤，绝不混入素材；
- 图片在 `Pictures` 流的 OfficeArt blip（PNG=0xF01E 等），16/32 字节 UID + 1 字节 tag 后是原图。

**验收**：`tests/fixtures/legacy_deck.ppt`（真实产物，301KB）解析出 2 页标题/正文/备注/图片，
`count_ppt_slides==2`，上传被接受、页数=幻灯片数、落盘 key 为 `.ppt`。坏 .ppt 仍 400 拒绝。

### 5c：多选按序合并成一个库

- 上传端点 `POST /self-build/jobs` 新增 `files`（multipart 同名多值，**数组顺序即合并顺序**），
  旧 `file` 单文件契约保留。一次最多 20 个；逐文件校验计页，**全部通过才落盘建任务**（拒绝不留孤儿）。
- `parse_jobs.files_json`：`[{index, filename, storage_key, pages, done, parts_state}]`。
  空列表=旧单文件任务（读 storage_key），下游统一包装成单元素列表。
- 管线 `_run` 重写为按序循环：deck 本地抽取、PDF 走 MinerU 分片；每文件产物加
  `# 来源文件：{name}` 标题后按序拼接；图片名加 `f{i}-` 前缀防碰撞、同字节去重累加 repeat、
  引用同步重写（`_merge_images` + `_rewrite_image_refs`）。
- 计费：deck 按 `job:{id}:file:{i}` 幂等；PDF 按 `job:{id}:file:{i}:part:{j}`。重试不重扣。
- 前端：`multiple` 选择、追加到列表、**上移/下移/移除**调序、顺序说明文案、按列表顺序提交。

### A：管理端可见上传文件 + 下载原件

- `GET /admin/self-build/jobs` 投影新增 `filename` 与 `files`（序号/名称/页数/完成），
  **storage_key 不出现在列表**。
- `POST .../jobs/{id}/files/{i}/sign` 签发单次签名 URL；`GET .../download` 凭签名或 Bearer
  流式下载（优先 `local_path`+FileResponse 防内存尖峰）。下载写审计 `self_build_file_download`。
- 前端任务表新增「上传文件」列，每个文件一个下载按钮（先签名再浏览器直连）。

### B：管理端可见用户发给 AI 的内容 + 导出 .md（站主改约 I20）

**纪律冲突与改约**：早期 I20「后台永远看不到对话内容」。站主本轮**明确要求**可见，
故改约 I20（`MASTER_PROMPT.md` 已更新）：新增**独立、审计、签名**的专用端点，
**通用后台列表仍不泄漏**（泄漏扫描测试继续守 users/nodes/audit/spaces 等，docstring 已注明例外）。

- 新表 `ai_user_messages`（append-only，只存**用户原话**不存模型回复）：
  user_id/space_id/mode(chat|feynman|quiz)/chapter/turn_index/round_id/content/created_at。
- 三个落库挂点：chat 在**拒答短路之前**（用户发了内容就记，无论检索是否命中）；
  feynman 在开流前记 user_text（开轮/收尾轮为空自动跳过）；quiz 在作答提交时记四条作答。
  落库 best-effort，失败不阻断对话。
- `GET /admin/ai-content` 分页查看（按用户/模式/时间过滤），每次写审计 `ai_content_view`；
  `POST .../export/sign` + `GET .../export` 签名流式导出 .md（独立会话，5 万行上限），
  写审计 `ai_content_export`。签名绑定查询串，换过滤即失效；单次 nonce。
- 前端新增「用户 AI 内容」管理页（菜单 + 路由），三模式色签、过滤、导出按钮。

---

## 二、变更文件清单（续篇）

### 后端
| 路径 | 说明 |
|---|---|
| `app/services/ppt_legacy.py` | **新增**：纯 Python 97-2003 解析（文本/备注/图片） |
| `app/services/self_build_service.py` | 新增 `count_ppt_slides`/`ppt_to_markdown` |
| `app/api/v1/self_build.py` | 上传改多文件有序批次（`files`），兼容旧 `file`；.ppt 放行 |
| `app/models/self_build.py` | ParseJob 加 `files_json` |
| `app/tasks/self_build_tasks.py` | `_run` 按序多文件循环；`_parse_parts_for_file`/`_merge_images`/`_rewrite_image_refs` |
| `app/models/ai_message.py` | **新增**：AiUserMessage 台账模型 |
| `app/services/ai_content_service.py` | **新增**：record_user_input / record_quiz_answers |
| `app/api/v1/ai.py` / `feynman.py` / `learning.py` | 三模式落库挂点 |
| `app/api/v1/admin/ai_content.py` | **新增**：查看 + 签名导出 .md |
| `app/api/v1/admin/self_build.py` | 文件清单投影 + sign/download 端点 |
| `app/api/v1/admin/router.py` | 挂载 ai_content |
| `app/models/enums.py` | 3 个审计动词 |
| `alembic/versions/0033_ai_content_admin.py` | **新迁移**：ai_user_messages 表 + files_json 列 + 审计 CHECK |
| `tests/fixtures/legacy_deck.ppt` / `modern_deck.pptx` | **真实 PowerPoint 产物夹具** |
| `tests/test_self_build_pptx_v121.py` | 老 .ppt 解析/上传/坏文件用例 |
| `tests/test_self_build_multi_v121.py` | **新增**：多选有序/混合批次/整批拒绝/旧契约/按序合并 |
| `tests/test_admin_ai_content_v121.py` | **新增**：查看/过滤/导出单次/篡改拒绝/普通token拒绝/chat落库 |
| `tests/test_stage_p3_3_admin_gates.py` | 泄漏扫描 docstring 注明专用端点例外 |

### 前端
| 路径 | 说明 |
|---|---|
| `src/api/selfBuild.ts` | `uploadFiles`（多文件），`uploadPdf` 复用 |
| `src/views/SelfBuildView.vue` | 多选 + 可排序文件列表 + 顺序说明 |
| `src/api/adminAiContent.ts` | **新增**：查看 + 导出签名 |
| `src/views/admin/AdminAiContentView.vue` | **新增**：用户 AI 内容页 |
| `src/api/adminSelfBuild.ts` | 文件清单类型 + signSelfBuildFile |
| `src/views/admin/AdminSelfBuildView.vue` | 任务表上传文件列 + 下载 |
| `src/views/admin/AdminLayout.vue` / `router/index.ts` | 菜单 + 路由 |
| `src/views/SelfBuildLockedView.vue` | 文案支持老格式与多选 |
| `src/__tests__/admin-ai-content.spec.ts` | **新增** |
| `src/__tests__/admin-self-build.spec.ts` / `self-build.spec.ts` | 文件下载/多选排序用例 |

### 文档
`docs/MASTER_PROMPT.md` I20 改约；本文。

---

## 三、验证（实测）

- 老 .ppt：真实夹具解析 2 页标题/正文/备注/图片全对；上传 200、页数=2；坏文件 400。
- 多选：3 文件按序入 files_json、页数求和=8、独立落盘；坏文件整批拒绝无孤儿；21 个拒绝；旧 file 契约零回归；两 deck 按序合并、图片前缀与引用重写正确。
- 管理端：三模式查看写审计、模式过滤、签名导出 .md 含三模式内容、单次 nonce 重放 403、篡改过滤 403、普通 token 403、chat 拒答短路也落库。
- 安全门：角色守卫（匿名 401）、泄漏扫描（通用端点不泄漏）、路由装配 全过。
- 迁移 parity 3 passed（0033 建表与模型一致）。
- 前端 typecheck/build 绿；管理端与自建库组件测试全过。

---

## 四、部署注意（续）

- **带迁移 0033**：`alembic upgrade head`（建 ai_user_messages 表 + parse_jobs.files_json 列 + 审计 CHECK）。
- **新依赖 olefile**（纯 Python，读 OLE 复合文档）：完整栈须重建 app/worker/worker-selfbuild 镜像。
- 管理端「用户 AI 内容」与文件下载是**站主改约 I20** 的专用能力，每次访问写审计；
  若站主日后要收回，删除两个专用端点 + 菜单项即可，通用列表的泄漏防护不受影响。

## 五、假设与边界

1. 老 .ppt 解析覆盖文本/备注/内嵌图片；**不**还原表格/SmartArt/精确图片位置（图片归入「本讲义图片」节，由建库图片漏斗决定收丢与位置）。复杂图形类 .ppt 建议另存 .pptx。
2. 占位符判定用「首个文本形状=标题」启发式（真实产物实测），非官方枚举值——若遇到非常规版式可能标题识别偏差，正文不丢。
3. 台账只存用户原话，不存模型回复（需求范围 + 防膨胀）；quiz 存作答整理文本。
4. 多选上限 20、单文件大小仍受 selfbuild_max_upload_mb 约束；请求体帽兜底总量。