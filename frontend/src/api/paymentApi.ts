/**
 * Hupijiao payment endpoints for the buyer-facing purchase flow.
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
 * activation code and returning the gateway's QR / H5 URLs. The QR is valid for
 * only about five minutes, so the caller must show a countdown and offer a
 * refresh (which places a new order).
 *
 * Args:
 *   email: where the licence will be bound once payment is confirmed.
 *   code: the verification code sent to that address with purpose "purchase".
 *
 * Returns:
 *   Promise<CreateOrderOut>: the order number, amount and payment URLs.
 */
export function createOrder(email: string, code: string): Promise<CreateOrderOut> {
  return apiPost<CreateOrderOut>("/payments/orders", { email, code });
}

/**
 * Poll an order's status.
 *
 * The backend, on a still-pending order inside its window, asks the gateway
 * directly as a fallback for a callback that never arrived. Carries no
 * activation code — a paid order has already bound the licence to the buyer's
 * email, so the frontend shows "已开通，请登录" rather than a code to copy.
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
