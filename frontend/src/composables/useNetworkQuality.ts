/**
 * 弱网判定（K5：弱网下流式失败退回一次性渲染）。
 *
 * 只用浏览器自报的事实，不编造数字
 * --------------------------------
 * 依据三个信号：`navigator.onLine`、`connection.saveData`、
 * `connection.effectiveType`。**不**自己测 RTT、不猜带宽、不设秒数阈值 ——
 * A5 已经明令禁止编造百分比与秒数，同一条纪律在这里同样适用。
 *
 * `effectiveType` 是浏览器按近期真实吞吐给出的等效网络类型（'2g'/'3g'/'4g'），
 * 比我们自己在应用层数包更可靠，也不需要额外流量。
 *
 * 不支持时按「不弱」处理
 * --------------------
 * Safari 与部分桌面浏览器没有 `navigator.connection`。此时返回 false，
 * 保留逐字流式体验；降级是优化，不能因为读不到信息就把所有人的体验降下去。
 * 真正的兜底是 store 里那条「本轮发生过连接层失败 → 改用缓冲渲染」，
 * 它与浏览器能力无关，任何环境都生效。
 */

/** Network Information API 的最小子集（各浏览器实现字段不齐）。 */
interface NetworkInformationLike {
  effectiveType?: string;
  saveData?: boolean;
}

function connection(): NetworkInformationLike | null {
  if (typeof navigator === "undefined") return null;
  const nav = navigator as Navigator & { connection?: NetworkInformationLike };
  return nav.connection ?? null;
}

/**
 * 当前是否处于弱网。
 *
 * Returns:
 *   boolean: 离线、省流量模式、或等效网络类型为 2g/3g/slow-2g 时为 true。
 */
export function isWeakNetwork(): boolean {
  if (typeof navigator !== "undefined" && navigator.onLine === false) return true;
  const info = connection();
  if (!info) return false;
  if (info.saveData === true) return true;
  const type = (info.effectiveType ?? "").toLowerCase();
  return type === "slow-2g" || type === "2g" || type === "3g";
}