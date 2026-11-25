# HANDOFF v1.5 — 邀请码（可选）＋登录页单屏视觉重构

日期：2026-11-24。基线 v1.4（迁移 head 0024）。本轮 head **0025_invite_referral**。

## 1. 邀请码方案（落地版，源自 付费体系与渠道预留方案.md §7）

奖励一律 **Credits**（不发现金）：成本有界、把被邀请人留在产品内。

| 项 | 默认 | 配置键 |
|---|---|---|
| 被邀请人注册即得 | 2000 Credits（200 页） | `invite_invitee_credits` |
| 邀请人得（**仅当被邀请人首次成功解析**） | 2000 Credits | `invite_inviter_credits` |
| 邀请人累计封顶 | 20000 Credits | `invite_inviter_cap_credits` |
| 总开关 | 开 | `invite_enabled` |

- 邀请码＝用户自持可复用分享码（8 位、去易混字符），**懒生成**：首次打开邀请面板才铸码。
- 注册 `RegisterIn.invite_code` 为**可选**；空/未知/自引用一律 no-op，**绝不阻断注册**。
- 幂等：被邀请人 `ref_key=invite:invitee`；邀请人 `ref_key=invite:inviter:{invitee_id}`，
  且门槛「除本任务外无其他 success」＋「至少一个 success」，重试/重复投递不重复发奖。
- 首解析钩子在 `self_build_tasks` 置 `status=success` 后、commit 前调用
  `maybe_reward_inviter(exclude_job_id=job.id)`；best-effort，失败不回滚已完成建库。
- 邀请链接 `/login?invite=CODE`：登录页预填并切注册，减少流失。

### 新增/改动
- `models/user.py`：`invite_code`(unique,nullable,index)、`invited_by_id`(FK users SET NULL,index)。
- `models/credit.py`：三个 DEFAULT_INVITE_* 常量；`site_config.CONFIG_KEYS` 加 4 键。
- `services/invite_service.py`（新）：ensure/resolve/apply_at_registration/maybe_reward/overview。
- `api/v1/invite.py`（新）`GET /invite/overview`：**CurrentUser 是 AuthContext，须 session.get(User) 加载 ORM**（服务级测试不经过路由依赖，曾漏掉致 500，已加路由级测试）。
- `schemas/auth.py` RegisterIn +`invite_code`；`services/auth.register_user` +`invite_code`；路由透传。
- 迁移 `0025_invite_referral`（`sa.Uuid()`，与 0024 一致；**Guid 实例不可调用**）。
- 前端 `api/invite.ts`、`api/auth.register(...,invite_code)`、store、LoginView 邀请字段＋query 预填、
  SubscriptionView「我的邀请」面板（码/链接/已邀请/已转化/已得/复制）。

## 2. 登录页单屏视觉重构

- 结构改**双栏**：左 `.login__hero`（品牌＋特性清单＋公告＋购买＋激活码查询），右 `.login__card`（表单）。
- `.login` 改 `display:grid;place-items:center;overflow-y:auto`，去掉旧 150px 底部 padding；
  `.login__shell` 限宽 980、两列 5fr/6fr，整体限高保证平板/桌面单屏。
- 媒体查询：`max-width:860px` 单列（手机可滚、隐藏特性清单）；`max-height:700px` 压缩间距/隐藏 hint。
- 保留全部既有类名与 placeholder（测试按 placeholder 选择器），tabs/滑动指示/lookup 默认收起不变。
- 注册区新增「邀请码（可选）」输入。

## 3. 验证

- 后端容器全量 **1332 passed / 2 skipped**；15 项失败为已知容器缺 repo-root 脚本/部署文件环境项；
  `test_assets_v1_2` 全量顺序偶发、单跑通过（非本轮）。
- 邀请测试 8（含路由级）；0025 升/降/升演练可逆。
- 前端 **444 passed / 3 skipped**（42 文件）；typecheck/build 绿。
- 真实端到端（临时 dev 取码，验后还原 smtp）：demo 铸码 PM8EKA28；新账号带码注册成功，
  `invited_by_id` 绑定、钱包 17000（15000+2000）；demo 仍 15000（待其首解析才得奖，符合设计）。
- 浏览器：750×670 视口 scrollHeight==innerHeight（单屏无滚动）；注册标签出现邀请码字段。
- 备份 `backups-local/kbsite-pre-v15-20261124-072947.dump`。

## 3b. 邀请说明按钮＋订阅须知＋iOS 液态玻璃（站主附图反馈）

- 登录页激活码标签行加「邀请说明」玻璃胶囊按钮，展开「邀请规则」面板（5 条：双向赠币/
  首解析门槛/封顶/可复用与链接/永久功能免费）。数字来自**公开配置**（`public_payload`
  追加 invite_* 默认值，未登录可读），不硬编码。
- 订阅页「我的邀请」加醒目「邀请须知」强调色块，同口径文案。
- 登录页 iOS 液态玻璃：卡片 `backdrop-filter: blur(28px) saturate(1.6)`、半透明白渐变底、
  镜面高光描边＋顶部斜向光泽 `::before`、26px 圆角、外投影；输入/次按钮/tabs/特性清单统一玻璃化。
- 测试：login-email-empty +2（按钮默认收起/展开含数字）、subscription +1（须知醒目）。
  前端 447 passed；浏览器确认按钮、规则面板、磨砂玻璃观感。

## 3c. 站主复核修正（浮窗位置／严格单屏／头像邀请入口）

- **邀请说明按钮移到「邀请码（可选）」标签旁**（不再在激活码旁）；点击为**固定浮窗**
  （Teleport body＋遮罩＋玻璃面板＋「知道了」），不再是内联下拉，不占登录页高度。
- **登录页严格禁滚**：`.login{overflow:hidden}`；卡片/字段间距压缩；max-height:760/620 与
  max-width:860 媒体查询牺牲次要块保表单。浏览器实测两标签 scrollHeight==innerHeight==670、
  overflowY=hidden，无滚动条。
- **头像下拉新增「邀请他人」** → `components/invite/InviteDialog.vue`：醒目大号邀请码、
  **绑定邮箱**（当前登录账号，奖励计入该账号）、复制码/链接、战绩、「邀请说明」二层浮窗。
  watch(open,{immediate:true}) 覆盖挂载即开。
- 测试：login-email-empty 改浮窗断言＋按钮位置断言；新增 invite-dialog.spec 3 条。
  前端 450 passed / 3 skipped；typecheck/build 绿。浏览器登录 demo 实测头像→邀请他人→
  码 PM8EKA28＋绑定邮箱＋说明浮窗全通过。smtp 已还原。

## 3d. 液态交叉淡化＋平滑头像菜单＋醒目积分徽标（站主复核）

- **登录/注册切换改交叉淡化**：去掉水平滑入与方向变量；新旧内容叠放同格
  （`.login__mode-inner{display:grid}` 子项 `grid-area:1/1`），旧淡出+微放大、新淡入+微缩小，
  配合外层 grid-rows 高度连续过渡＝「内容溶解切换」。
- **头像菜单改自绘平滑面板**（弃 NDropdown 瞬时弹出）：grid-rows 0fr↔1fr + 透明度/缩放过渡，
  长度变化连续；外部点击/Esc 关闭；保留 userMenuOptions/onUserMenu 以保测试。
- **醒目积分余额徽标两处**：AppHeader 头像旁（`data-test=header-credits`，fetchShopOverview
  取 wallet.balance，watch auth.user.id 加载）与 SelfBuildView 头部（`data-test=sb-credits`），
  点击均跳 subscription（余额/明细/订阅/须知页）。
- 测试：subscription.spec +2（徽标跳转+菜单开合、自建库徽标源码），vue-router/naive mock 改
  部分 mock 补 createRouter/NAvatar。前端全量绿、build 绿。
- 浏览器自动化本轮因远端 WS 连接中断未能复核（非网站问题）；UI 由组件测试覆盖。

## 4. 遗留
- v1.1~v1.5 改动**均未提交 git**。
- 邀请奖励额度/封顶可后台调；如需「邀请榜/里程碑/折扣券」见方案 §7，本轮未做。
