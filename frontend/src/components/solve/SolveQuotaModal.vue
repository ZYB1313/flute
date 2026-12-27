<script setup lang="ts">
/**
 * 刷题试用额度用完的购买弹窗（V2.0.0 补充需求）。
 *
 * 与自建库锁定页同一套交互：提示卡（额度已用完 + 购买激活码按钮 +
 * 稍后再说）→ PurchaseFlow（force-afdian，与自建库完全一致的赞助取码
 * 链路）。真正的锁在后端 40313，这里只是表现层。
 *
 * 激活成功：redeemCode → access.onActivated → store.onQuotaUnlocked，
 * 留在当前页继续刷题，不跳转（与注册页内嵌购买同理：付完钱别把用户
 * 甩到别的页面去）。
 */
import { ref } from "vue";
import { NButton } from "naive-ui";

import PurchaseFlow from "@/components/auth/PurchaseFlow.vue";
import { useAccessStore } from "@/stores/access";
import { useAuthStore } from "@/stores/auth";
import { useSolveStore } from "@/stores/solve";

const store = useSolveStore();
const auth = useAuthStore();
const access = useAccessStore();
const purchaseOpen = ref(false);

function later(): void {
  store.dismissQuotaModal();
}

function buy(): void {
  purchaseOpen.value = true;
}

async function onCodeAcquired(code: string): Promise<void> {
  const ok = await auth.redeemCode(code);
  if (ok) {
    access.onActivated();
    await store.onQuotaUnlocked();
  }
}
async function onActivated(): Promise<void> {
  access.onActivated();
  await store.onQuotaUnlocked();
}
</script>

<template>
  <transition name="sqm">
    <div
      v-if="store.quotaBlocked"
      class="sqm"
      role="dialog"
      aria-modal="true"
      aria-label="刷题试用额度已用完"
      data-test="solve-quota-modal"
    >
      <div class="sqm__backdrop" @click="later" />
      <div class="sqm__card">
        <span class="sqm__lock" aria-hidden="true">
          <svg viewBox="0 0 24 24" width="36" height="36" fill="none">
            <rect x="5" y="10.5" width="14" height="9.5" rx="2" stroke="currentColor" stroke-width="1.8" />
            <path d="M8 10.5V8a4 4 0 0 1 8 0v2.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" />
          </svg>
        </span>
        <h2 class="sqm__title">刷题试用额度已用完</h2>
        <p class="sqm__desc">
          试用账号的大题陪写与改错题各有 2 道免费额度。购买激活码解锁完整版后，
          两个模式可按页面标示的 Credits 定价继续生成，已练记录全部保留。
        </p>
        <n-button
          type="primary"
          size="large"
          block
          data-test="solve-quota-buy"
          @click="buy"
        >
          购买激活码解锁
        </n-button>
        <n-button secondary size="large" block data-test="solve-quota-later" @click="later">
          稍后再说
        </n-button>
      </div>
      <PurchaseFlow
        v-model:open="purchaseOpen"
        :email="auth.user?.email ?? ''"
        force-afdian
        @acquired="onCodeAcquired"
        @activated="onActivated"
      />
    </div>
  </transition>
</template>

<style scoped>
.sqm {
  position: fixed;
  inset: 0;
  z-index: 190;
  display: grid;
  place-items: center;
  padding: var(--sp-4);
}

.sqm__backdrop {
  position: absolute;
  inset: 0;
  background: rgba(4, 6, 12, 0.6);
  backdrop-filter: blur(4px);
}

.sqm__card {
  position: relative;
  width: min(440px, 100%);
  padding: var(--sp-6);
  border-radius: 22px;
  background: var(--c-bg-elev);
  border: 1px solid var(--c-border);
  box-shadow: var(--shadow-2);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  text-align: center;
}

.sqm__lock {
  color: var(--c-warning, #b7791f);
}

.sqm__title {
  margin: 0;
  font-size: var(--fs-lg);
  font-weight: 700;
}

.sqm__desc {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  line-height: 1.7;
}

.sqm-enter-active,
.sqm-leave-active {
  transition: opacity 240ms ease;
}

.sqm-enter-from,
.sqm-leave-to {
  opacity: 0;
}

@media (prefers-reduced-motion: reduce) {
  .sqm-enter-active,
  .sqm-leave-active {
    transition-duration: 1ms;
  }
}
</style>
