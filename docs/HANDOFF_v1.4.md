# HANDOFF — v1.4 Credits 货币、订阅菜单、稳健性修复与渠道地基

完成时间：2026-11-24
站主指令：①先做队列隔离/超时/排队透出三项；②付费不降品质、不亏本；③三渠道预留后台开关即用；
④页数改 Credits 作为平台通用货币，对照关系写在「订阅」菜单，入口在自建库页与头像下拉；
⑤检查三渠道是否齐备、后台是否优化。

---

## 0. 先回答站主的两个检查问题

**三渠道齐备了吗？之前没有。** 上一轮只写了方案文档在等拍板，未落代码。核查证据：
`PaymentChannel` 只有 hupijiao/afdian（无 manual）、`PaymentOrderStatus` 无「待人工确认」、
`payment_orders` **无商品字段**（金额取单一 `hupijiao_price`，只能卖一种东西）。

**本轮已补齐地基**（见第 4 节），但**各渠道的实际下单/结算适配尚未接**——那需要站主先定价格。
现在的状态是：**地基就绪，填参数 + 接结算即可开卖**，不是"填参数就能用"。这点必须说清，不能夸大。

**后台优化了吗？之前没有，本轮做了**（见第 5 节）。

---

## 1. 三项稳健性修复（站主指定的 ①②③）

### ① 队列隔离 —— 修的是「全站无法登录」

低内存栈 worker **并发是 1**（比预估更糟）。自建库任务原先路由到 `import`，
一个 30 分钟的 PDF 构建会独占唯一子进程，`send_verification_code` 根本跑不了
→ **别人上传书时，所有人都收不到登录验证码**。

- `task_routes` 改为独立 `selfbuild` 队列。
- 基础栈新增 **`worker-selfbuild` 专职服务**（并发 1）；主 worker 的 `CELERY_QUEUES`
  显式剔除 selfbuild。
- entrypoint 默认队列含 selfbuild（单 worker 部署仍能消费，避免"路由到没人听的队列"）。
- 内存：主 worker 上限 288M→256M（不再跑 PDF），新 worker 256M。总天花板 1.5G→1.66G，
  空闲 RSS 只多约 71MB。
- **踩坑**：YAML 合并键**整体替换** environment，只写 CELERY_QUEUES 会丢掉 POSTGRES_HOST。
  基础栈用 `<<: *backend-env` 显式继承；低内存栈靠 compose 逐服务合并（跨文件锚点不可引用）。
  已有测试解析**合并后**配置断言两个 worker 的队列与数据库地址。

### ② 超时治理 —— 修的是「永远卡住」

- **根因**：httpx 的 `timeout=` 是**每 socket 操作**，不是总时长。上游每 50 秒滴一个字节
  就永不触发读超时 → 请求可以无限挂着还显得"活着"。
- 5 处上游调用（申请上传链接/上传/轮询/下载/模型）全部包 `asyncio.wait_for` 总上限。
- Celery `task_soft_time_limit=1500` / `task_time_limit=1680`；自建库单独放宽到 2700/3000。
- 软超时与任何崩溃都写 `_mark_aborted`，把任务标成**可重试的失败**，而不是留在 running。
- **看门狗** `reap_stale_parse_jobs` 每 10 分钟跑：硬杀/OOM/容器重启时没有 Python 处理器运行，
  行会永远 running（UI 死等、重试端点还拒绝）。阈值 60 分钟 > 硬时限 50 分钟，
  测试验证**不误杀正在跑的任务**。

### ③ 排队透出

- `queue_ahead`：**只数本人的**未完成任务（全站深度会泄漏他人在建多少书）。
- `upstream_degraded`：按**账号组**判断（同账号共享额度，按 token 求和会低估拥堵）。
- 前端：降级时明说「任务不会丢失，会自动继续，无需重复上传」；停滞 ≥5 分钟如实告知已等多久
  以及一小时后自动停止可重试。

---

## 2. Credits：平台通用货币

**为什么换**：页数只够一个功能用。第二个付费功能就要再加一个计数器、一个商品、一套退款规则，
用户面前出现三个互不相干的余额。Credits 把**买什么**与**花在哪**分开。

- 新表 `credit_accounts`（余额缓存）+ `credit_transactions`（**只追加**流水）。
- **不变量：余额 == 流水之和**，每次改动都有测试复核。
- **幂等**：`(user_id, ref_key)` 唯一。支付回调重复投递、解析重试重复提交，都撞唯一键而非二次扣费。
  解析用 `job:{id}:part:{index}`，这是"重试不重复计费"的技术保证。
- 默认 **1 页 = 10 Credits**（用 10 而非 1，将来别的功能可以定价低于一页而不用小数）；
  注册赠 15000 Credits（= 原 1500 页）；月上限 5000 Credits（= 原 500 页）。
- **页数变成派生视图**：`quota_view` 仍按页返回，v1.3 的页数契约与前端语义不变。
- 迁移 0024 把存量 `parse_quotas` 逐行折算并写开账流水；**旧表保留不删**（审计凭据 + 可降级）。

**实测折算**：真实账号 1500 授予/已用 2 页 → 14980 Credits（1498 页），余额=流水之和 ✓。

---

## 3. 订阅菜单（站主明确要求）

- 新页 `/subscription`：**Credits 余额 + 页数与 Credits 对照表 + 三档加量包 + 流水明细**。
- **对照表由后端下发**（`rate_table`），与计费读同一份配置 —— 看到的就是要扣的，不会漂移。
  有测试钉住"published rate == charged rate"。
- 永久功能（阅读/搜索/图谱/测验/费曼/看板）在表里明确标 **免费 0 Credits**，
  并写明「Credits 用尽也不影响任何已有功能」。这是用户敢再掏钱的前提。
- **两处入口**：自建库页「订阅」按钮 + 用户头像下拉「订阅与 Credits」。浏览器实测两处均通过。

---

## 4. 三渠道地基（本轮补齐的部分）

| 项 | 状态 |
|---|---|
| 订单商品维度 | ✅ 新增 `product_id` / `credits_amount` / `user_id` |
| manual 渠道 | ✅ 枚举 + CHECK 迁移（**订单表与回调表都改**） |
| 待人工确认状态 | ✅ `pending_manual`（区别于 pending，避免被日常清理误取消） |
| 商品目录配置化 | ✅ `shop_products`（JSON），后台改价加档不用发版 |
| 三渠道开关 | ✅ 走既有 site_config → PUBLIC_KEYS → /site/config → store → v-if |
| 自有码参数 | ✅ `manual_pay_qr_url` / `payee_name` / `notice` / `enabled` / `entry_visible` |
| **各渠道下单与结算适配** | ❌ **未接**，待站主定价后实施 |

**门禁抓到的真实遗漏**：`payment_callbacks.channel` 用的是同一个枚举，我最初只改了订单表，
枚举一致性门禁立刻报 `迁移缺少 ['manual']`。已补。**这正是那道门禁存在的意义。**

**爱发电买加油包要不要输邮箱**（站主问）：
- 买**激活码必须留**——那时用户还没账号，邮箱是唯一线索。
- 买**加油包可以不用**（已有账号）。但爱发电**不回传 URL 参数**，所以"专属链接自动匹配"
  技术上做不到。建议仍走填邮箱（自动到账、不用值守），并保留"站内先下单→付款→后台核销"兜底。
- `afdian_entry_visible` 只隐藏前台入口，**webhook 必须常挂**否则历史订单掉单。

---

## 5. 后台优化

**移除**：`periodic-git-sync` beat 条目。它每 6 小时无参调度 `run_git_sync`，而该任务必填
batch_id/space_id/git_url → **每次必然失败**，即每天产生 4 条失败任务。其注释自认 placeholder，
全后端无派发方。一个按时失败的占位比没有占位更糟：它训练运营忽略红色任务。

**保留并加注释说明**：`/admin/dashboard`、`/admin/views`、`/admin/health/report`、`/admin/ai/status`
虽然前端零调用，但它们是**管理员鉴权门禁与审计覆盖率的测试样本**
（`test_stage_p3_3_admin_gates.py` 的 endpoints 列表、`test_admin_audit_coverage.py`）。
删掉会让安全门禁失去覆盖 —— 用"界面没接"换掉"越权被拦住"的证明不值得。已在四个模块头部写明，
防后人误删。**这是对我上一轮"可安全清理"结论的修正。**

**新增**：
- `/admin/self-build/credits` 用户钱包一览；`/credits/{user_id}/grant` 赠额（写审计）。
- `/admin/self-build/economics` **成本护栏**：按**每页 token 预算上限**算最坏成本（不是平均值），
  给出每档毛利、低于 40% 底线标记、以及毛利为负时是否暂停新购。

**护栏实测**：默认最坏成本 0.0087 元/页 → 三档毛利 56.1% / 47.5% / 41.8%，全部高于底线。
把 `mineru_cost_per_page` 设为 0.02（模拟 MinerU 收费）→ 三档全部标**亏本**且
`would_pause_new_sales=true`。**这就是"哪怕 MinerU 收费也不亏"的落地。** 验后已还原为 0。

---

## 6. 不降品质地不亏本（站主约束）

撤回上一轮"付费给精简转写"的建议。降本只靠工程：关思考模式（已实现）、图片只送存疑图（已实现）、
一次修复上限（已实现）、上下文缓存与分块调优（待实测）。

**新增的不亏本保险**：`selfbuild_token_budget_per_page`（默认 6000）——按页数给 token 预算上限，
使**单份任务最坏成本可计算**。正常书碰不到上限；异常膨胀的书才截断并如实告知。

---

## 7. 验证数字

- 后端全量：**1330 passed**（含新增 Credits 16 + 稳健性 18）。
- 前端全量：**442 passed / 3 skipped**（42 文件）；typecheck exit 0；build exit 0。
- ruff：本轮新增/改动文件全过（既有 7 项 S324/S104/S105 与本轮无关）。
- 迁移：0001→0024 全链 + 降回 0023 + 再升级均通过；存量折算与"余额=流水之和"实测成立。
- 部署：备份 → build → migrate(0023→0024) → up -d（含新 worker-selfbuild）。
- 浏览器：头像菜单订阅项、订阅页余额 14980、对照表 1 页=10 Credits、两行免费、三档加量包、
  自建库页订阅按钮与 Credits 余额 —— **全部通过**。

---

## 8. 站主拍板后的落地（同日第二轮）

站主回复：「确认。接受。A。自由收款码那个先再议。删除无用接口。移除。」逐项对应：

| 指令 | 落地 |
|---|---|
| 确认（三档价格） | 商品目录默认即 5000/9.9、12000/19.9、20000/29.9 Credits，无需改 |
| 接受（成本护栏） | 线上 `selfbuild_pause_on_negative_margin=true`；当前未触发暂停，三档毛利 56.1/47.5/41.8% |
| A（爱发电填邮箱自动到账） | webhook 按「邮箱+精确金额」匹配挂起的加油包订单自动入账；人工绑定邮箱也走同一匹配 |
| 自有收款码再议 | manual 渠道枚举/参数保留，下单端点明确拒绝 manual，前端不画入口 |
| 删除无用接口 | 见第 9 节 |
| 移除（git 失效调度） | 上一轮已移除 `periodic-git-sync` |

### 加油包结算（新 `app/services/shop_service.py`）

- **与激活码流分离**：licence 锁码绑邮箱；加油包不锁码、给**已登录账号**加余额。共用订单表、
  回调日志、签名/金额校验与幂等纪律，但各自结算函数。
- **分流判据是 `credits_amount > 0`，不是 `product_id`**：licence 订单默认
  `product_id="licence"`，用 product_id 真值判断会把每张 licence 误路由（e2e 测试当场抓到）。
- **幂等**：`grant(ref_key=out_trade_no)` + 订单 `FOR UPDATE` 锁翻 PAID。回调重投、轮询竞态都只入账一次。
- **价格冻结**：下单时从目录读价并固化到订单行，后续改价不影响在途订单。
- **爱发电匹配保守**：同邮箱同金额**恰好一张**挂起单才自动入账；两张同价视为歧义，挂起待人工，
  绝不自动结错单。平台 re-query 已保证邮箱/金额来自平台而非请求体，伪造 remark 无法redirect。
- 端点：`POST /shop/orders`（会话鉴权，无需邮箱验证码）、`GET /shop/orders/{no}`（仅限本人订单，
  虎皮椒带回调兜底查询）。前端 `TopupDialog.vue` + 订阅页购买按钮。

### 购买声明改写

`PurchaseFlow.vue` 须知「一、关于激活码」补 Credits 与永久授权边界（避免买家误以为授权含建库），
「二、激活期限」补加量包永不过期/不追溯。

---

## 9. 删除四个零调用 admin 接口（站主明确指令）

删除 `dashboard` / `health` / `ai_status` / `views` 四个路由模块 + 死 `dashboard_service` +
死 `admin_dashboard` schema。**安全覆盖不缩水**，置换而非移除：

- `describe_status` 纯函数迁入 `services/ai_gateway/routing.py`（它本就依赖该模块），
  网关「Key 填错实时可见失败计数」「不泄漏 Key/base_url」门禁继续直接测函数。
- 视图撤销的**审计逻辑下沉 `view_service.admin_revoke_view_share`**（自有动词、token 只记前缀），
  审计测试改服务层调用，安全不变量保住。
- 泄漏扫描与 403 门禁的端点样本换成现存的 `self-build/credits`、`self-build/economics` 等。
- `health_service` 四个子查询保留（解析管线链接缺陷逻辑共享其语义），只删死复合 `get_health_report`。
- 角色守卫测试**动态枚举活路由**，自动适应删除，无需改。

**修正上一轮结论**：上一轮说这四个接口「是测试样本不能删」——本轮按站主指令删除，但把样本
置换到现存端点/服务层，覆盖不减。前端零调用已核实。

---

## 10. 验证数字（第二轮）

- 后端容器内全量：**1319 passed / 2 skipped**（含新增 `test_shop_topup_v1_4.py` 11 条）；
  支付/爱发电/credits 回归 **90 passed**。15 项失败均为**容器缺 repo-root 脚本/部署文件**的环境
  问题（`scripts/seed_test_users.py`、`deploy/*.yml`、`entrypoint.sh` 不在 `/app` 布局里），
  主机静态检查通过，与本轮改动无关。
- 前端：**444 passed / 3 skipped**（42 文件）；typecheck exit 0；订阅页 11 passed（含护栏暂停、购买按钮两条新测试）。
- **真实端到端**（demo 账号，临时 dev 取码验后还原 smtp）：订阅总览余额 15000/护栏未暂停/三档价格正确；
  爱发电下单 CR 订单 pending、匹配邮箱金额正确；订单状态查询正确；manual 渠道明确拒绝。验证订单已清。
- ruff：本轮改动文件全过。
- 护栏实测：`sales_paused=False`，三档毛利 56.1/47.5/41.8%。

---

## 10b. 重复来源排重（站主附图反馈，第三轮小修）

**形态**：MinerU 分片 zip 可能同时含「书名.md」与 `full.md` 两份覆盖同一全书的重排转写
（纯文本量 8.35 万 vs 8.37 万、图片引用均 445）；或单文件内部整书拼接两遍。

**风险**：旧 `merge_mineru_zips` 拼接所有 `.md` → 整书翻倍进建库模型、图片引用翻倍污染
S21「重复≥3 判装饰」漏斗误丢真图。

**修复**（`self_build_service.py`）：
- `_md_signature`（纯文本量/图片引用/标题）+ `_is_duplicate_source`（量比≥0.8 且引用重合≥0.9
  或标题重合≥0.8）判同书；`_select_primary_sources` 每组留主来源（书名优先于 generic 聚合名，
  generic 名只做 tie-break，**不凭文件名推断内容** S16），其余登记排除。
- `_internal_duplicate_halves`：单文件标题序列整段镜像（≥4 标题、偶数、体量相近）→ 截首半。
- 图片重复计数只统计**主来源**引用，排除份不抬高 repeat。
- 排除记录写 `job.report_json["duplicate_sources_excluded"]` + 日志，留痕可抽查。
- 对照表新增 S18a；指南「要等多久」补一句自动排重说明。

**验证**：pipeline 32 passed（含 4 条新测试：双来源排除/不同章节负对照/内部重复/真实重复正对照）；
容器内线上 worker 探针：chapter1 count=1、excluded=full.md、image repeats=[1,1]。
备份 `backups-local/kbsite-pre-v14dup-20261124-055119.dump`。

---

## 11. 遗留

- 邀请推广：本轮不做，思路见 `付费体系与渠道预留方案.md` 第七节。
- 自有收款码（manual）：站主「再议」，地基保留，下单端点暂拒。
- v1.1~v1.4 改动**均未提交 git**。
- 备份：`backups-local/kbsite-pre-v14-20261124-032920.dump`（第一轮）、
  `backups-local/kbsite-pre-v14pay-20261124-052639.dump`（第二轮支付接入前）。
- 容器内跑测试需 `docker exec -w /app kbsite-app pytest`（主机直连 Docker bridge IP 不可达，
  信号灯超时）；repo-root 脚本类测试在容器内必失败，属布局问题。
