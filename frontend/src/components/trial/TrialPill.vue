<script setup lang="ts">
/**
 * 试用期顶栏常驻倒计时药丸（v1.9 需求二）。
 *
 * 文案「试用 第3/7天 · 剩4天」，点击展开权益对比卡（试用有什么/激活有
 * 什么，自建库列为激活专属）+「购买激活码」按钮；剩余 ≤2 天高亮警示色。
 * 数据来自 access store（GET /api/v1/me/access），不前端推算。
 */
import { ref } from "vue";
import { NButton } from "naive-ui";

import PurchaseFlow from "@/components/auth/PurchaseFlow.vue";
import { useAccessStore } from "@/stores/access";
import { useAuthStore } from "@/stores/auth";

const access = useAccessStore();
const auth = useAuthStore();
const cardOpen = ref(false);
const purchaseOpen = ref(false);

async function onCodeAcquired(code: string): Promise<void> {
  const ok = await auth.redeemCode(code);
  if (ok) {
    access.onActivated();
    cardOpen.value = false;
  }
}
function onActivated(): void {
  access.onActivated();
  cardOpen.value = false;
}
</script>

<template>
  <div v-if="access.isTrial" class="tp-wrap">
    <button
      type="button"
      class="tp-pill"
      :class="{ 'tp-pill--warn': access.pillWarning }"
      data-test="trial-pill"
      @click="cardOpen = !cardOpen"
    >
      {{ access.pillText }}
    </button>
    <transition name="tp-fade">
      <div v-if="cardOpen" class="tp-card" data-test="trial-card">
        <h4 class="tp-card-title">试用权益对比</h4>
        <table class="tp-table">
          <thead>
            <tr><th>功能</th><th>试用</th><th>激活</th></tr>
          </thead>
          <tbody>
            <tr><td>官方知识库阅读/搜索/图谱</td><td>✓</td><td>✓</td></tr>
            <tr><td>AI 问答/命题/费曼</td><td>每日 {{ access.info?.ai_limit ?? 50 }} 次</td><td>不限</td></tr>
            <tr><td>画线批注/收藏/错题/学习地图</td><td>✓</td><td>✓</td></tr>
            <tr><td>自建库（上传 PDF/PPT 建库）</td><td class="tp-lock">激活专属</td><td>✓</td></tr>
          </tbody>
        </table>
        <n-button type="primary" size="small" block data-test="trial-card-buy" @click="purchaseOpen = true">
          购买激活码
        </n-button>
      </div>
    </transition>
    <PurchaseFlow v-model:open="purchaseOpen" :email="auth.user?.email ?? ''" force-afdian @acquired="onCodeAcquired" @activated="onActivated" />
  </div>
</template>

<style scoped>
.tp-wrap { position: relative; display: inline-flex; }
.tp-pill {
  display: inline-flex;
  align-items: center;
  padding: 3px 12px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--c-accent) 45%, transparent);
  background: color-mix(in srgb, var(--c-accent) 14%, transparent);
  color: var(--c-accent);
  font: inherit;
  font-size: var(--fs-xs);
  font-weight: 600;
  cursor: pointer;
  transition: background 200ms ease, transform 200ms ease;
}
.tp-pill:hover { background: color-mix(in srgb, var(--c-accent) 24%, transparent); transform: translateY(-1px); }
.tp-pill--warn {
  border-color: var(--c-warning, #b7791f);
  background: color-mix(in srgb, var(--c-warning, #b7791f) 18%, transparent);
  color: var(--c-warning, #b7791f);
}
.tp-card {
  position: absolute;
  top: calc(100% + 8px);
  right: 0;
  z-index: 300;
  width: min(340px, 86vw);
  padding: var(--sp-4);
  border-radius: 16px;
  background: var(--c-bg-elev);
  border: 1px solid var(--c-border);
  box-shadow: var(--shadow-2);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}
.tp-card-title { margin: 0; font-size: var(--fs-sm); font-weight: 700; }
.tp-table { width: 100%; border-collapse: collapse; font-size: var(--fs-xs); }
.tp-table th, .tp-table td { padding: 5px 6px; text-align: left; border-bottom: 1px solid var(--c-border); }
.tp-table th { color: var(--c-text-muted); font-weight: 600; }
.tp-lock { color: var(--c-warning, #b7791f); font-weight: 600; }
.tp-fade-enter-active, .tp-fade-leave-active { transition: opacity 180ms ease, transform 180ms ease; }
.tp-fade-enter-from, .tp-fade-leave-to { opacity: 0; transform: translateY(-4px); }
</style>
