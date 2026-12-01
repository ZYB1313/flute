# HANDOFF v1.9 — 7 天免费试用 + 到期锁 + 赞助查询激活码

> 本次迭代所有产品决策按用户【决策记录】D1–D8 执行，未中途更改。
> 技术事实以仓库实地核对为准（第 0 步），与提示词假设的出入见「偏差说明」。

## 一、第 0 步现状核对（一页纸）

| 项 | 实地结论 |
|---|---|
| 技术栈 | **FastAPI 后端 + Vue3/Vite 前端 + PostgreSQL 16 + Redis + Celery**（不是文档里矛盾描述的 Vue/React 两说）。Alembic 迁移，head 原为 `0029_prompt_weights`。 |
| 目录 | `backend/app`（api/v1、services、models、tasks、core）、`backend/alembic/versions`、`frontend/src`、`deploy/`、`scripts/`、`docs/`。 |
| users 表 | 有 `role`/`status`，**无 credits 字段**（Credits 在 `credit_accounts` 懒创建），**无 trial 字段**（本次新增）。激活关联走 `licenses`（一人一证）+ `user_activations`（兑换台账）。 |
| 激活码表 | `activation_codes`（code_hash 只存哈希、code_encrypted Fernet 密文、kind 含 full/trial/internal、status、seats）；兑换台账 `user_activations`（唯一约束 NULLS NOT DISTINCT）。 |
| 注册链路 | `POST /api/v1/auth/register` → `services/auth.register_user`：**schema 层 activation_code 必填 + 服务层无条件 redeem_activation_code**（两处强校验）。验证码 purpose=register；滑块=阿里云验证码 2.0，仅在发码入口校验。 |
| 自建库入口 | 前端在 `HomeView.vue` 卡片列表**置顶加号卡**（不在侧栏）；后端 `api/v1/self_build.py` 全部 handler 自声明 CurrentUser。 |
| AI 统一入口 | 问答/命题/费曼三个 SSE 端点（`ai.py`/`quiz.py`/`feynman.py`，共用 `/ai` prefix 与网关依赖），限额挂在各 handler `ensure_available` 之后、开流之前。 |
| Redis 限流 | `core/ratelimit.py` Lua 固定窗口 + `core/cache.py incr/consume_nonce`，可直接复用。 |
| 时区 | compose 各服务 `TZ=Asia/Shanghai`、PGTZ 同；代码统一 timezone-aware UTC，Celery `timezone=Asia/Shanghai, enable_utc=True`。本次到期/每日计数按北京时间自然日，存储 UTC。 |
| 购买流程 | 虎皮椒 `services/hupijiao_service.py` + `api/v1/payments.py`（下单/轮询/回调）；`payment_service._settle_paid` 先 bind_code 再翻 PAID；前端 `PurchaseFlow.vue`（须知→勾选→二维码→欢迎动效+码回填）。爱发电 webhook 保留。 |
| 错误体系 | **数字码**（40311/40312/42901 本次新增），信封 `{code, msg, trace_id}`（字段是 **msg** 不是 message）。 |
| 部署手册 | 仓库无《部署手册 v3》，实际承担角色的是 **`docs/上线与运维手册.md` §8.5**（已上线网站更新到 GitHub 新版本，11 步流程）。 |

### 偏差说明（以仓库为准实现同等效果）
1. **错误码是数字体系**：需求写的 `ACCOUNT_EXPIRED / TRIAL_BLOCKED / AI_DAILY_LIMIT` 实现为数字码 **40311 / 40312 / 42901**，语义与前端分发完全一致；信封字段沿用仓库 `msg`（非 message）。
2. **无独立"兑换"端点**：原兑换=注册。本次新增 `POST /api/v1/auth/redeem`（已登录用户直接兑换），打通到期弹窗/查询浮窗的激活闭环；注册接口加 `mode` 字段分流试用与激活码。
3. **galaxy 背景实为 Lightfall WebGL 光流**：登录页三 Tab 沿用现有 Lightfall 背景与交叉淡化切换动画，未另造 galaxy。
4. **自建库加号在首页卡片置顶**（非侧栏）：锁图标与「激活后可用」文案加在该卡片上，点击跳试用锁落地页。
5. **《部署手册 v3》不存在**：部署注意事项按 `docs/上线与运维手册.md` §8.5 的实际步骤编号给出（见下）。
6. **chat 提问无按用户持久化记录**：新增 `ai_daily_usage` 表（每日计数台账）支撑价值回顾「向 AI 提问 N 次」与 Redis 故障回填。
7. **D3 逻辑删除**：highlights/learning_entries 原无 deleted_at，本次新增；读者查询统一经 `UserScopedRepository` 过滤，激活即清空标记恢复。

## 二、变更文件清单

### 后端
| 路径 | 说明 |
|---|---|
| `backend/alembic/versions/0030_trial_access.py` | 新迁移：users 试用字段、两表 deleted_at、ai_daily_usage/sponsor_lookup 新表、审计 CHECK 放宽 8 动词、D7 存量补发（可重入、输出条数）。 |
| `backend/app/models/user.py` | 新增 trial_started_at/trial_end/trial_extended_by/trial_data_purged_at。 |
| `backend/app/models/enums.py` | 新增 SponsorCredentialType/SponsorLookupStatus 枚举 + 8 个审计动词。 |
| `backend/app/models/sponsor_lookup.py` | 新模型：凭据哈希对照表（只存哈希）。 |
| `backend/app/models/trial.py` | 新模型：ai_daily_usage 每日 AI 计数台账。 |
| `backend/app/models/highlight.py` / `learning.py` | 新增 deleted_at 逻辑删除列。 |
| `backend/app/models/__init__.py` | 注册新模型。 |
| `backend/app/models/site_config.py` | CONFIG_KEYS 追加试用/赞助/邮件模板键。 |
| `backend/app/core/errors.py` | 新增 40311/40312/42901 码与 AccountExpired/TrialBlocked 异常。 |
| `backend/app/core/config.py` | 新增 trial_* / sponsor / rate_limit_sponsor_lookup 环境变量。 |
| `backend/app/services/access_service.py` | **唯一判定 get_access** + check_access + bump_ai_usage + restore_trial_data + D1 到期计算。 |
| `backend/app/services/sponsor_service.py` | 赞助查询精确匹配/录入/导入/状态同步。 |
| `backend/app/services/auth.py` | register_trial_user（免码试用+D4 防滥用）、发码 trial 分支、redeem 后恢复数据+同步对照。 |
| `backend/app/services/config_service.py` | PUBLIC_KEYS 加 trial_enabled/trial_days + public_payload 默认值。 |
| `backend/app/services/email.py` | 试用提醒邮件模板 + DB 优先发送入口。 |
| `backend/app/services/isolation.py` | UserScopedRepository 统一过滤 deleted_at。 |
| `backend/app/api/deps.py` | get_user_context 挂访问守卫 + 白名单；新增 CurrentAccount（只鉴权不锁）。 |
| `backend/app/api/v1/auth.py` | register 按 mode 分流；新增 POST /auth/redeem。 |
| `backend/app/api/v1/me.py` | 新端点 GET /me/access。 |
| `backend/app/api/v1/sponsor.py` | 新端点 GET /sponsor/config、POST /sponsor/lookup（每日限流）。 |
| `backend/app/api/v1/router.py` | 挂载 me/sponsor。 |
| `backend/app/api/v1/ai.py` / `quiz.py` / `feynman.py` | 开流前 bump_ai_usage（D2 限额）。 |
| `backend/app/api/v1/self_build.py` | router 级依赖：试用态 403 TRIAL_BLOCKED。 |
| `backend/app/api/v1/admin/users.py` | 用户列表访问状态列+筛选；extend-trial；trial/funnel 漏斗。 |
| `backend/app/api/v1/admin/sponsor.py` | 赞助对照增删查+CSV 导入。 |
| `backend/app/api/v1/admin/router.py` | 挂载 sponsor。 |
| `backend/app/tasks/trial_tasks.py` | 每日提醒扫描 + 数据保留清理（分布式锁、去重）。 |
| `backend/app/tasks/mail_tasks.py` | send_trial_reminder 任务。 |
| `backend/app/tasks/celery_app.py` / `beat.py` | 注册 trial_tasks、路由 maintenance、beat 03:30/04:00。 |
| `backend/tests/test_trial_v19.py` | 12 项验收测试（D1/状态/限额/恢复/赞助/路由闭环）。 |

### 前端
| 路径 | 说明 |
|---|---|
| `frontend/src/api/auth.ts` | registerTrial/redeemCode/fetchAccess + AccessInfo 类型。 |
| `frontend/src/api/types.ts` | CodePurpose 加 trial。 |
| `frontend/src/api/client.ts` | ErrCode 加 40311/40312/42901；拦截器按 ACCOUNT_EXPIRED 弹弹窗。 |
| `frontend/src/api/sponsor.ts` | 赞助查询接口。 |
| `frontend/src/api/adminConsole.ts` / `adminConsoleTypes.ts` | 状态筛选/延长试用/漏斗 + 用户行试用字段。 |
| `frontend/src/api/adminSponsor.ts` | 管理端赞助对照接口。 |
| `frontend/src/api/adminTypes.ts` | PublicSiteConfig 加 trial_enabled/trial_days。 |
| `frontend/src/stores/access.ts` | 访问状态 store（弹窗/悬浮条开关，刷新必重弹）。 |
| `frontend/src/stores/auth.ts` | registerTrial/redeemCode 动作。 |
| `frontend/src/views/LoginView.vue` | 三 Tab（登录/免费试用/激活码）+ 试用注册分支 + 三列滑动指示条。 |
| `frontend/src/components/trial/TrialExpiredModal.vue` | 到期常驻弹窗（无×/ESC/遮罩不关、锁滚动、价值回顾、购买+查询+稍后）。 |
| `frontend/src/components/trial/SponsorLookupDialog.vue` | 赞助查询浮窗（命中→码+复制+立即激活闭环）。 |
| `frontend/src/components/trial/TrialFloatingBar.vue` | 底部悬浮条「账号已到期 · 去激活」。 |
| `frontend/src/components/trial/TrialPill.vue` | 顶栏倒计时药丸+权益对比卡（≤2天警示）。 |
| `frontend/src/views/SelfBuildLockedView.vue` | 自建库试用锁落地页。 |
| `frontend/src/views/HomeView.vue` | 自建库卡试用态锁图标+「激活后可用」，点击跳锁页。 |
| `frontend/src/components/layout/AppHeader.vue` | 挂载 TrialPill。 |
| `frontend/src/components/auth/PurchaseFlow.vue` | 须知新增「试用账号激活后立即解锁完整版，试用剩余天数不另作补偿」。 |
| `frontend/src/App.vue` | 挂载到期弹窗/悬浮条，会话确认后拉 access。 |
| `frontend/src/router/index.ts` | 新增 self-build-locked、admin-sponsor 路由。 |
| `frontend/src/views/admin/AdminUsersView.vue` | 漏斗卡+状态筛选+访问状态列+延长试用。 |
| `frontend/src/views/admin/AdminSponsorView.vue` | 赞助发码管理页。 |
| `frontend/src/views/admin/AdminLayout.vue` | 菜单加「赞助发码」。 |
| `frontend/src/views/admin/AdminConfigView.vue` | 试用参数+邮件模板配置分组。 |
| `frontend/src/__tests__/*` | 修正三 Tab 选择器、补 NSelect/新 API mock。 |

### 脚本/配置
| 路径 | 说明 |
|---|---|
| `scripts/accept_trial_v19.py` | 一键验收脚本（PASS/FAIL 行，自动清理测试账号）。 |
| `.env.example` | 新增试用/赞助变量段。 |

## 三、关键设计取舍
- **后端是唯一的锁**：访问守卫挂在 `get_user_context`（所有 CurrentUser 业务接口自动受锁），白名单端点用 `CurrentAccount`（只鉴权不锁）或公开。前端弹窗/隐藏只是表现层。
- **派生状态不新增手工字段**：get_access 由 trial_* + licence 派生；管理员恒 activated、REVOKED 恒 expired、总开关关闭时试用短路为 expired。
- **trial_started_at 不可改写**：只在注册/迁移写入；延长试用只顺延 trial_end。
- **AI 限额热路径 Redis + 持久化台账**：Redis 按北京自然日 TTL，ai_daily_usage 落库供跨天统计与故障回填；超限在 SSE 200 之前抛 429，流一旦开始不中途掐断（边界7）。
- **凭据只存哈希**：sponsor_lookup 与激活码同一 SHA-256 原语，查询精确匹配，未命中统一文案不暗示存在；状态由码真实状态派生同步。
- **D3 逻辑删除优先**：deleted_at 标记 + 仓储统一过滤；激活清空标记恢复；物理清理留后台开关。
- **定时任务幂等 + 分布式锁**：consume_nonce 锁防多实例重复，去重标记防重发，单 worker 兼容。

## 四、数据库迁移执行命令 + .env 新增变量

### 迁移（一次性容器，服务不停）
```bash
# 备份后（见部署第3步），用一次性容器跑迁移：
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.lowmem.yml run --rm app migrate
# 或进容器手动：
docker exec kbsite-app /opt/venv/bin/python -m alembic upgrade head
```
迁移可重入（跑两遍不重复补发），D7 存量补发条数会打印并写审计。回退：`alembic downgrade -1`（删新表/新列、还原 CHECK，不动业务数据）。

### .env 新增变量（含义见 .env.example 注释）
`TRIAL_ENABLED`（总开关/回滚）、`TRIAL_DAYS`（默认7）、`TRIAL_AI_DAILY_LIMIT`（默认50）、`TRIAL_IP_REGISTER_LIMIT`（默认3）、`TRIAL_EMAIL_DOMAIN_BLACKLIST`（CSV）、`SPONSOR_LOOKUP_CREDENTIAL_TYPE`（order_no|email）、`RATE_LIMIT_SPONSOR_LOOKUP`（5/day）、`TRIAL_DATA_PHYSICAL_PURGE`（默认false）、`TRIAL_MAIL_DOMAIN`（www.flutekb.cn）。
后台 site_config 同名键优先于 env（trial_enabled/trial_days/trial_ai_daily_limit/trial_ip_register_limit/trial_email_domain_blacklist/sponsor_lookup_credential_type/trial_data_physical_purge/trial_mail_*_template）。

## 五、部署注意事项（带迁移的更新）

按 `docs/上线与运维手册.md` **§8.5**（仓库实际部署流程，即提示词所称《部署手册 v3》第二节）：
- **第 3 步备份后**：确认 `bash scripts/backup.sh` 产出 dump 并拷出服务器。
- **第 5 步重建镜像后、第 6 步**：本迭代**带迁移**，第 6 步「升级数据库结构」必须执行 `alembic upgrade head`（0030）。建议用一次性容器 `docker compose run --rm app migrate`，失败不影响运行栈。
- **第 8 步验证后**：补一条试用字段抽查 SQL：
```sql
-- 存量补发核对：非管理员、无 licence 的账号应有 trial 起点；管理员/已激活保持 NULL
SELECT
  count(*) FILTER (WHERE trial_started_at IS NOT NULL) AS backfilled,
  count(*) FILTER (WHERE role='admin' AND trial_started_at IS NOT NULL) AS admin_should_be_0,
  count(*) FILTER (WHERE id IN (SELECT user_id FROM licenses) AND trial_started_at IS NOT NULL) AS licensed_should_be_0
FROM users WHERE status <> 'deleted';
-- 新表存在性
SELECT table_name FROM information_schema.tables WHERE table_name IN ('ai_daily_usage','sponsor_lookup');
```
- 完整栈不挂载 app/，改后端代码**必须重建镜像**；重建后 `docker restart kbsite-nginx` 刷新上游缓存。
- 邮件提醒依赖 SMTP 配置正确（后台 mail_backend=smtp）；验证期可临时 dev，验后还原。

## 六、回滚方式
1. **配置总开关**：后台或 env 设 `TRIAL_ENABLED=false` → 后端整体退回「必须激活码」旧逻辑：试用注册入口拒绝、试用中账号视为到期、派生状态短路；前端试用 Tab 隐藏（公开配置 trial_enabled=false）。**回滚不动数据**。
2. **迁移回退**：`alembic downgrade -1` 删新表/新列、还原审计 CHECK（若已写入新审计动词会失败，需先清理或保留）。
3. 老激活用户与管理员行为零变化（trial 字段保持 NULL，不进到期弹窗流）。

## 七、人工验收清单（前端，照单点）

1. **登录页三 Tab**：打开 /login，应见「登录 / 7 天免费试用 / 激活码」三 Tab，滑动指示条随点击平移，Lightfall 背景与交叉淡化动画正常。
2. **试用注册**：点「7 天免费试用」→ 输邮箱 → 滑块 → 获取验证码 → 填码 →「开始免费试用」→ 直接进主界面，顶栏出现「试用 第1/7天 · 剩6天」药丸。
3. **药丸权益卡**：点药丸 → 展开权益对比卡（自建库标「激活专属」）+「购买激活码」按钮；把系统时间调到剩 ≤2 天（或后台改 trial_end）药丸变警示色。
4. **自建库锁**：首页置顶「自建库」卡显示锁图标+「激活后可用」，点击进试用锁落地页（效果示意+「购买激活码解锁」+返回），**不是 toast**。
5. **AI 限额**：试用态连续 AI 提问到第 51 次 → 提示「今日试用额度已用完（50 次）…」。
6. **到期弹窗**：把账号 trial_end 改到过去（后台延长试用无法回退，用 DB 或等自然到期）→ 刷新主界面 → 常驻弹窗「你的 7 天试用已结束」，点遮罩/ESC 不关闭，无×；价值回顾行有数字（全 0 不显示）。
7. **稍后再用**：点弹窗「稍后再用」→ 收缩为底部悬浮条「账号已到期 · 去激活」，点它重开弹窗；刷新页面弹窗必再弹。
8. **购买闭环**：弹窗点「购买激活码」→ 须知含「试用账号激活后立即解锁完整版，试用剩余天数不另作补偿」→ 勾选 → 二维码 → 支付成功 → 欢迎动效+码展示 → 自动兑换 → 弹窗消失、全功能恢复。
9. **赞助查询闭环**：弹窗点「已赞助，查询激活码」→ 输订单号/邮箱 → 命中显示码+复制+「立即激活」→ 点激活 → 弹窗流闭环；已兑换凭据提示「已使用」；乱填提示「未查询到记录…」。
10. **管理后台**：用户管理页见漏斗卡+访问状态列+状态筛选+「延长试用」；赞助发码页可录入/导入 CSV/删除（列表只显示哈希前8位）；站点配置页有「免费试用」「试用提醒邮件」分组。

## 八、一键验收脚本
```bash
ACCEPT_ADMIN_PASSWORD='<管理员口令>' python scripts/accept_trial_v19.py
# 可选：ACCEPT_BASE_URL（默认 http://127.0.0.1:80）、ACCEPT_SPACE_SLUG（在线复核 AI 限额）
```
需 MAIL_BACKEND=dev（验证码回显）。脚本自造账号/码/对照行，结束自动清理，只输出 PASS/FAIL 行，全 PASS 退出码 0。

## 九、假设清单（一次性提出）
1. **AI 限额在线验收**需真实可用书 slug（ACCEPT_SPACE_SLUG）与可用 AI 通道；服务层测试已覆盖「第51次429」，脚本在无 slug 时以测试覆盖代替在线复核。
2. **赞助查询凭据类型**默认 order_no；若站主实际用邮箱凭据，后台改 sponsor_lookup_credential_type=email 即可，表结构不绑定平台。
3. **爱发电主页 URL** 存后台 afdian_home_url（生产库已有值），邮件与购买入口直接读它；仓库代码无硬编码 URL。
4. **D7 补发起点**取迁移运行日（北京时间 00:00），到期按 D1 顺延 7 天；管理员与已有 licence 账号不补。
5. **物理清理默认关**：超 30 天数据只逻辑删除（可恢复），站主确认后才开 trial_data_physical_purge 真删。
6. **邮件提醒扫描**按北京自然日判定「到期前1天/到期当天」，每日 03:30 跑；若部署服务器时区非 Asia/Shanghai，Celery 已设 timezone=Asia/Shanghai，crontab 按该时区解释。
7. **既有 mypy 9 项类型债**（system_status/hupijiao_service 等）未动，本次新增文件通过 ruff 与 py_compile；make lint 若含 mypy 仍会因既有债红，非本次回归。
