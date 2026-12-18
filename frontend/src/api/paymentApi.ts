/**
 * Manual QR payment endpoints for the buyer-facing purchase flow.
 *
 * These go through the reader's `http` instance, not `adminHttp`: ordering and
 * polling happen BEFORE a buyer has an account, so the requests must be
 * unauthenticated and must look anonymous on the wire. Routing them through the
 * admin client would attach an admin token to a public purchase.
 */
import { apiGet, apiPost } from "./client";
import type { CreateOrderOut, OrderStatusOut } from "./adminTypes";

/**
 * Create a pending payment order for an email address.
 *
 * The backend verifies the code was sent to this address before locking an
 * activation code and returning the site's static payment QR. The buyer scans
 * it in-app; the operator confirms receipt, after which polling shows the
 * order as paid and the licence bound to the buyer's email.
 *
 * Args:
 *   email: where the licence will be bound once payment is confirmed.
 *   code: the verification code sent to that address with purpose "purchase".
 *
 * Returns:
 *   Promise<CreateOrderOut>: the order number, amount and payment QR info.
 */
export function createOrder(email: string, code: string): Promise<CreateOrderOut> {
  return apiPost<CreateOrderOut>("/payments/orders", { email, code });
}

/**
 * Poll an order's status (read-only).
 *
 * Purely a status read: it never settles an order. Settlement happens only when
 * the operator confirms receipt in the admin console. Carries no activation
 * code — a paid order has already bound the licence to the buyer's email, so
 * the frontend shows "已开通，请登录" rather than a code to copy.
 *
 * Args:
 *   outTradeNo: the merchant order number returned by {@link createOrder}.
 *
 * Returns:
 *   Promise<OrderStatusOut>: the current status.
 */
export function getOrderStatus(outTradeNo: string): Promise<OrderStatusOut> {
  return apiGet<OrderStatusOut>(`/payments/orders/${encodeURIComponent(outTradeNo)}`);
}
