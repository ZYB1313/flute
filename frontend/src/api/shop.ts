/**
 * 订阅（v1.4）：Credits 余额、费率对照表、加量包目录。
 *
 * 费率表为什么由后端下发
 * --------------------
 * 站主要求把「页数与 Credits 的对照关系」写在订阅页里。若前端硬编码，展示就会与
 * 实际扣费的费率漂移 —— 付费产品里这是最糟的一类 bug。所以对照表来自后端，
 * 与计费读同一份配置：**看到的就是要扣的**。
 */

import { apiGet, apiPost } from "./client";

/** 钱包视图（同时给出 Credits 与页数两种口径）。 */
export interface WalletView {
  balance: number;
  granted_total: number;
  spent_total: number;
  month_spent: number;
  month_cap: number;
  month_remaining: number;
  credits_per_page: number;
  pages_remaining: number;
  pages_month_remaining: number;
}

/** 一条费率说明。 */
export interface RateRow {
  feature: string;
  label: string;
  unit: string;
  credits: number;
  note: string;
}

/** 一个可购买套餐。 */
export interface Product {
  id: string;
  label: string;
  credits: number;
  price: string;
  highlight: boolean;
  channels: string[];
  /** 后端折算：约等于多少页。 */
  pages: number;
  /** 每 100 页单价，便于诚实比价。 */
  price_per_100_pages: number;
}

/** 自有收款码渠道的展示信息。 */
export interface ManualPayInfo {
  qr_url: string;
  payee_name: string;
  notice: string;
}

/** 订阅总览。 */
export interface ShopOverview {
  wallet: WalletView;
  rates: RateRow[];
  products: Product[];
  channels: { afdian: boolean; manual: boolean };
  manual: ManualPayInfo;
  notice: string;
  /** 成本护栏是否已暂停新购。 */
  sales_paused: boolean;
  /** 爱发电作者主页（afdian 渠道下单后跳转）。 */
  afdian_home_url: string;
  /** v2.4.0：每周主动取消待支付收款码订单的次数。 */
  cancel_quota: CancelQuota;
}

export interface CancelQuota {
  limit: number;
  used: number;
  remaining: number;
  week_start: string;
  reset_at: string;
  timezone: string;
}

export interface CancelPreview {
  out_trade_no: string;
  status: string;
  channel: string;
  credits: number;
  amount: string;
  title: string;
  can_cancel: boolean;
  already_cancelled: boolean;
  blocked_reason: string | null;
  will_consume_quota: boolean;
  requires_manual_review: boolean;
  cancel_quota: CancelQuota;
}

export interface CancelOrderOut {
  out_trade_no: string;
  status: string;
  cancelled_at: string | null;
  already_cancelled: boolean;
  cancel_quota: CancelQuota;
}

/** 创建加量包订单的返回。 */
export interface TopupOrderOut {
  out_trade_no: string;
  status: string;
  amount: string;
  credits: number;
  channel: string;
  /** 收款码：站点静态收款二维码图片地址。 */
  qr_url?: string;
  /** 收款码：收款方名称与付款提示。 */
  payee_name?: string;
  notice?: string;
  /** 爱发电：作者主页与必须填写的邮箱/金额。 */
  afdian_home_url?: string;
  match_email?: string;
  match_amount?: string;
  expires_at?: string | null;
}

/** 加量包订单状态。 */
export interface TopupStatusOut {
  out_trade_no: string;
  status: string;
  credits: number;
  channel: string;
}

/** 一条流水。 */
export interface CreditTx {
  delta: number;
  balance_after: number;
  reason: string;
  detail: Record<string, unknown>;
  created_at: string | null;
}

/** 流水原因的中文名。 */
export const TX_LABELS: Record<string, string> = {
  signup_grant: "注册赠送",
  purchase: "购买加量包",
  parse_spend: "PDF 建库消耗",
  admin_grant: "平台赠额",
  migration_seed: "额度换算",
  refund: "退款",
  pbl_l4_demo: "微项目相似题示范",
  pbl_path_review: "学习路径结项评审",
  ai_chart_spend: "AI 生图演示",
  solve_practice_spend: "大题陪写 · AI 出题",
  solve_correction_spend: "改错题 · AI 命制",
  solve_ink_spend: "手写公式识别",
  solve_free_use: "大题陪写 · 今日免费题",
  solve_pass_use: "大题陪写 · 通行证用题",
  solve_pass_spend: "考试季通行证",
  solve_appeal_refund: "申诉成功退回",
  welfare_grant: "站点福利领取",
};

export function fetchShopOverview(): Promise<ShopOverview> {
  return apiGet<ShopOverview>("/shop/overview");
}

export function fetchCreditTransactions(): Promise<CreditTx[]> {
  return apiGet<CreditTx[]>("/shop/transactions");
}

/**
 * 为当前账号创建加量包订单。
 *
 * 与激活码购买不同：加量包绑定已登录账号，由会话鉴权，无需邮箱验证码。
 * 收款码返回站点静态二维码供站内扫码，到账由站长确认后轮询自动更新；
 * 爱发电返回作者主页与必须填写的邮箱/金额。
 */
export function createTopupOrder(
  productId: string,
  channel: string,
): Promise<TopupOrderOut> {
  return apiPost<TopupOrderOut>("/shop/orders", {
    product_id: productId,
    channel,
  });
}

/** 查询加量包订单状态（仅限本人订单）。 */
export function getTopupStatus(outTradeNo: string): Promise<TopupStatusOut> {
  return apiGet<TopupStatusOut>(`/shop/orders/${encodeURIComponent(outTradeNo)}`);
}

/** 本人最近一笔加量包订单（供刷新后恢复轮询 / 展示购买结果）。 */
export interface MyTopupOrder {
  out_trade_no: string;
  status: string;
  credits: number;
  channel: string;
  amount: string;
  product_id: string;
  created_at: string | null;
  paid_at: string | null;
  cancelled_at: string | null;
  expires_at: string | null;
  can_cancel: boolean;
}

/** 我的最近加量包订单，新到旧，最多 10 条。 */
export function fetchMyTopupOrders(): Promise<MyTopupOrder[]> {
  return apiGet<MyTopupOrder[]>("/shop/my-orders");
}

/** 取消前读取最新资格与本周剩余次数（只读，不扣次数）。 */
export function previewCancelTopup(outTradeNo: string): Promise<CancelPreview> {
  return apiGet<CancelPreview>(
    `/shop/orders/${encodeURIComponent(outTradeNo)}/cancel-preview`,
  );
}

/** 取消本人待支付的收款码加量包订单；服务端原子扣每周次数。 */
export function cancelTopupOrder(outTradeNo: string): Promise<CancelOrderOut> {
  return apiPost<CancelOrderOut>(
    `/shop/orders/${encodeURIComponent(outTradeNo)}/cancel`,
    {},
  );
}
