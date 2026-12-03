/**
 * Account access state store (v1.9).
 *
 * 前端一切试用/到期 UI 的唯一数据源是 GET /me/access（后端派生），
 * 禁止前端自行推算到期。本 store 缓存该接口结果，并暴露到期弹窗的
 * 开关状态：
 * - `expiredModalOpen`：到期常驻弹窗（不可 ESC/遮罩关闭）；
 * - `collapsedBar`：点「稍后再用」后收缩为底部常驻悬浮条（D8）。
 *
 * 刷新页面或重新进入主界面必再次弹出：store 不持久化 collapsed 状态，
 * 每次 boot 重新拉 access，expired 即重置弹窗为打开。
 */
import { defineStore } from "pinia";
import { computed, ref } from "vue";

import { fetchAccess, type AccessInfo } from "@/api/auth";

export const useAccessStore = defineStore("access", () => {
  const info = ref<AccessInfo | null>(null);
  const loading = ref(false);
  /** 到期弹窗是否展开（false 且 expired 时显示底部悬浮条）。 */
  const modalOpen = ref(false);
  /** 用户点过「稍后再用」：本次会话内收缩为悬浮条，刷新即重置。 */
  const collapsed = ref(false);

  const state = computed(() => info.value?.state ?? null);
  const isTrial = computed(() => state.value === "trial");
  const isExpired = computed(() => state.value === "expired");
  const isActivated = computed(() => state.value === "activated");

  /** 倒计时药丸文案：试用 第N/7天 · 剩M天。 */
  const pillText = computed(() => {
    if (!info.value || info.value.state !== "trial") return "";
    const { day_index, trial_days, days_left } = info.value;
    return `试用 第${day_index}/${trial_days}天 · 剩${days_left}天`;
  });
  /** 剩余 ≤2 天高亮警示。 */
  const pillWarning = computed(
    () => isTrial.value && (info.value?.days_left ?? 99) <= 2,
  );

  /** 拉取访问状态；expired 时按 D8 重置弹窗（刷新必再弹）。 */
  async function refresh(): Promise<void> {
    loading.value = true;
    try {
      // 接口异常时 data 可能为 null：兜底为 null，下游 computed 已全部 ?. 防护。
      info.value = (await fetchAccess()) ?? null;
      if (info.value?.state === "expired") {
        // 刷新/重新进入主界面：重置收缩态，弹窗必现。
        collapsed.value = false;
        modalOpen.value = true;
      } else {
        modalOpen.value = false;
        collapsed.value = false;
      }
    } catch {
      // 网络瞬时失败不清空已有状态，避免误判。
    } finally {
      loading.value = false;
    }
  }

  /** 业务接口收到 403 ACCOUNT_EXPIRED 时由拦截器调用。 */
  function onAccountExpired(): void {
    collapsed.value = false;
    modalOpen.value = true;
    if (info.value) {
      info.value = { ...info.value, state: "expired" };
    }
  }

  /** 「稍后再用」：收缩为底部悬浮条（D8）。 */
  function collapseModal(): void {
    modalOpen.value = false;
    collapsed.value = true;
  }

  /** 点悬浮条重开弹窗。 */
  function reopenModal(): void {
    collapsed.value = false;
    modalOpen.value = true;
  }

  /** 激活成功：弹窗/悬浮条立即消失，全功能恢复。 */
  function onActivated(): void {
    modalOpen.value = false;
    collapsed.value = false;
    void refresh();
  }

  function reset(): void {
    info.value = null;
    modalOpen.value = false;
    collapsed.value = false;
  }

  return {
    info, loading, modalOpen, collapsed,
    state, isTrial, isExpired, isActivated, pillText, pillWarning,
    refresh, onAccountExpired, collapseModal, reopenModal, onActivated, reset,
  };
});
