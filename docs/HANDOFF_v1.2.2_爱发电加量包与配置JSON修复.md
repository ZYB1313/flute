# HANDOFF v1.2.2 · 爱发电加量包通道打通 + 后台 JSON 配置修复（2026-12-03）

> 站主诉求：① 后台试用/提醒邮件/加量包字段不会填；② 加量包走爱发电（已上架三档、
> 收集邮箱），要求跳转后主站快速刷新、购买完必须显示购买结果。
> 配套站主读物：`docs/后台配置填写指南_v1.2.2.md`。**无迁移、无新增依赖。**

## 1. 调查结论（改前现状）

- 后端爱发电匹配入账（邮箱+精确金额、恰好一笔 pending）一直在；webhook 常挂、
  签名回查、bind-email 人工兜底齐全。
- **前端硬阻断**：SubscriptionView `anyChannel` 只认 hupijiao、TopupDialog 渠道硬编码
  hupijiao → 只开爱发电时横幅不消、按钮禁用（v1.6 需求16 遗留）。
- **无轮询兜底**：GET /shop/orders/{no} 的 fallback 只查虎皮椒；webhook 丢失=永远 pending。
- **掉单隐患**：afdian 订单复用虎皮椒 10 分钟 TTL；cancel_stale_orders 24h 一刀切取消。
- **配置静默无效**：黑名单/邮件模板 textarea 提交字符串，后端只认 list/dict → 填了不生效。
- 无「我的订单」端点 → 关窗/刷新后订单号丢失，无法恢复轮询/展示结果。

## 2. 改动

后端：
- `api/v1/shop.py`：新增 `GET /shop/my-orders`（本人最近 10 笔加量包订单）；
  `GET /shop/orders/{no}` 对 afdian pending 单调用 `poll_settle_topup` 兜底结算。
- `services/afdian_service.py`：新增 `poll_settle_topup`（拉平台第 1 页订单，
  已支付+邮箱+精确金额匹配 → match_afdian_topup；平台 outage 不破坏轮询）。
- `services/shop_service.py`：afdian 订单 TTL=24h（虎皮椒口径不变）。
- `tasks/maintenance_tasks.py`：cancel_stale_orders 豁免 AFDIAN 渠道。
- `services/config_service.py`：`_JSON_VALUE_KEYS` + `_coerce_json_value`，
  字符串提交解析为 JSON（非法 JSON 报 400），set_config/set_many 均应用。

前端：
- `api/shop.ts`：`fetchMyTopupOrders` + `MyTopupOrder`。
- `SubscriptionView.vue`：anyChannel 纳入 afdian；渠道展示不再滤 afdian；
  新增「最近一笔订单」面板（已到账/待付款/已取消）+ 待付订单 4s 恢复轮询
  （挂载/到账后同步，付完自动刷余额停轮）。
- `TopupDialog.vue`：渠道可选爱发电；afdian 步骤页展示匹配邮箱/金额+「去爱发电支付」
  （window.open）+3s 轮询（上限 30 分钟）+超时提示；done 面板补订单号/渠道。

测试：`tests/test_shop_afdian_v122.py` 9 条（JSON 兼容 4、TTL/清理豁免 2、
兜底结算正反 2、my-orders 鉴权与归属 1）。

## 3. 验证

- 后端：新 9 条 + shop_topup/config/afdian_webhook/afdian_service 共 **103 passed**；
  ruff 本轮文件全绿（afdian_service 的 S324 为 HEAD 既有告警，未动）。
- 前端：subscription + self-build **40 passed**；typecheck / build 绿。

## 4. 部署与配置

- 按 v5 手册重建 app/worker 镜像（后端不挂载）。
- 后台按《后台配置填写指南_v1.2.2.md》第三节填爱发电六键 + 平台三对齐
  （同价 9.90/19.90/29.90、收集邮箱字段名、webhook URL）。
- 同 IP 试用注册上限从 100 改回 3；赞助查询凭据类型选 email。

## 5. 已知边界

- 匹配仍要求「恰好一笔同邮箱同金额 pending」；直逛爱发电下单（主站无 pending 单）
  仍走铸激活码路径，需站长 bind-email 人工处理——本轮不做 plan_id 映射（超范围）。
- 兜底只拉平台第 1 页（50 单）；极老订单靠 webhook/人工 sync。
