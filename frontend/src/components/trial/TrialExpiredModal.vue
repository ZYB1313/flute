<script setup lang="ts">
/**
 * 到期常驻弹窗（v1.9 需求四 / D8）。
 *
 * 硬性行为：无 × 关闭；点遮罩、ESC 均不消失；不可滚动穿透。
 * 内容自上而下：标题 → 价值回顾行（全 0 不显示）→ 主按钮「购买激活码」
 * （复用 PurchaseFlow）→ 醒目按钮「已赞助，查询激活码」→ 弱化「稍后再用」。
 *
 * 激活成功（购买回调/兑换/查询后激活）→ 弹窗立即消失，全功能恢复。
 * 数据全部来自 access store（GET /me/access），不前端推算。
 */
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { NButton } from "naive-ui";

import PurchaseFlow from "@/components/auth/PurchaseFlow.vue";
import SponsorLookupDialog from "@/components/trial/SponsorLookupDialog.vue";
import { useAccessStore } from "@/stores/access";
import { useAuthStore } from "@/stores/auth";

const access = useAccessStore();
const auth = useAuthStore();

const purchaseOpen = ref(false);
const lookupOpen = ref(false);

/** 价值回顾：数字从后端实时统计，全 0 整行不显示。 */
const recap = computed(() => {
  const s = access.info?.stats;
  if (!s) return null;
  if (s.lines === 0 && s.annotations === 0 && s.ai_asks === 0) return null;
  return s;
});
const recapText = computed(() => {
  const s = recap.value;
  if (!s) return "";
  const days = access.info?.trial_days ?? 7;
  return `这 ${days} 天，你画了 ${s.lines} 条线、留下 ${s.annotations} 条批注、向 AI 提问 ${s.ai_asks} 次`;
});

/** 购买成功拿到码：已登录到期用户直接兑换，闭环。 */
async function onCodeAcquired(code: string): Promise<void> {
  const ok = await auth.redeemCode(code);
  if (ok) access.onActivated();
}
/** 查询浮窗里激活成功。 */
function onLookupActivated(): void {
  access.onActivated();
}

/** ESC 不关闭（D8）：吞掉按键。遮罩点击同样不关闭（无 @click.self）。 */
function onKeydown(e: KeyboardEvent): void {
  if (e.key === "Escape") {
    e.stopPropagation();
    e.preventDefault();
  }
}
/** 锁滚动穿透。 */
onMounted(() => {
  document.addEventListener("keydown", onKeydown, true);
  document.body.style.overflow = "hidden";
});
onBeforeUnmount(() => {
  document.removeEventListener("keydown", onKeydown, true);
  document.body.style.overflow = "";
});
</script>

<template>
  <Teleport to="body">
    <div v-if="access.modalOpen && access.isExpired" class="tem-overlay" data-test="trial-expired-modal">
      <div class="tem-modal" role="dialog" aria-modal="true" aria-label="试用已结束">
        <h2 class="tem-title">你的 {{ access.info?.trial_days ?? 7 }} 天试用已结束</h2>
        <p v-if="recap" class="tem-recap" data-test="trial-recap">{{ recapText }}</p>
        <p class="tem-sub">
          购买激活码立即解锁完整版；已赞助的用户可凭订单号/邮箱查询已购激活码。
          <template v-if="access.info?.data_expires_at">
            学习数据保留至 {{ new Date(access.info.data_expires_at).toLocaleDateString("zh-CN") }}。
          </template>
        </p>
        <n-button type="primary" size="large" block data-test="trial-buy" @click="purchaseOpen = true">
          购买激活码
        </n-button>
        <button type="button" class="tem-lookup-btn" data-test="trial-lookup" @click="lookupOpen = true">
          已赞助，查询激活码
        </button>
        <button type="button" class="tem-later" data-test="trial-later" @click="access.collapseModal()">
          稍后再用
        </button>
      </div>
    </div>
  </Teleport>

  <PurchaseFlow v-model:open="purchaseOpen" :email="auth.user?.email ?? ''" force-afdian @acquired="onCodeAcquired" @activated="access.onActivated()" />
  <SponsorLookupDialog v-model:open="lookupOpen" @activated="onLookupActivated" />
</template>

<style scoped>
.tem-overlay {
  position: fixed;
  inset: 0;
  z-index: 1000;
  display: grid;
  place-items: center;
  padding: var(--sp-4);
  background: rgba(4, 6, 12, 0.62);
  backdrop-filter: blur(8px);
}
.tem-modal {
  width: min(440px, 100%);
  max-height: 86vh;
  overflow-y: auto;
  padding: var(--sp-5);
  border-radius: 22px;
  background: var(--c-bg-elev);
  border: 1px solid var(--c-border);
  box-shadow: var(--shadow-2);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}
.tem-title { margin: 0; font-size: var(--fs-lg); font-weight: 700; }
.tem-recap {
  margin: 0;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--r-md);
  background: color-mix(in srgb, var(--c-accent) 10%, transparent);
  color: var(--c-text);
  font-size: var(--fs-sm);
}
.tem-sub { margin: 0; font-size: var(--fs-sm); color: var(--c-text-muted); line-height: 1.6; }
/* 醒目查询按钮：与主按钮同级视觉权重，高对比描边 + 微动效。 */
.tem-lookup-btn {
  padding: 12px;
  border-radius: var(--r-md);
  border: 2px solid var(--c-accent);
  background: transparent;
  color: var(--c-accent);
  font: inherit;
  font-weight: 700;
  cursor: pointer;
  transition: background 200ms ease, transform 200ms ease;
  animation: tem-pulse 2.4s ease-in-out infinite;
}
.tem-lookup-btn:hover {
  background: color-mix(in srgb, var(--c-accent) 14%, transparent);
  transform: translateY(-1px);
}
@keyframes tem-pulse {
  0%, 100% { box-shadow: 0 0 0 0 color-mix(in srgb, var(--c-accent) 35%, transparent); }
  50% { box-shadow: 0 0 0 5px transparent; }
}
.tem-later {
  align-self: center;
  border: 0;
  background: none;
  color: var(--c-text-faint);
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
  text-decoration: underline;
}
@media (prefers-reduced-motion: reduce) {
  .tem-lookup-btn { animation: none; }
}
</style>
