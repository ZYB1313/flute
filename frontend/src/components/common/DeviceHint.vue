<script setup lang="ts">
/**
 * 手机打开时的设备建议（v4.1.1）：居中、可关闭，推荐用平板或电脑。
 *
 * 每次打开网站提示一次（sessionStorage），勾选「不再提示」后永久关闭。官网首页
 * public/home/index.template.html 里有同款弹窗，两处共用同一个键，不会连弹两次。
 */
import { nextTick, onMounted, ref } from "vue";

import { DEVICE_HINT_KEY, isPhone } from "@/utils/device";

const open = ref(false);
const never = ref(false);
const okBtn = ref<HTMLButtonElement | null>(null);

function seen(): boolean {
  try {
    return (
      sessionStorage.getItem(DEVICE_HINT_KEY) !== null ||
      localStorage.getItem(DEVICE_HINT_KEY) !== null
    );
  } catch {
    return false;
  }
}

onMounted(async () => {
  if (!isPhone() || seen()) return;
  open.value = true;
  await nextTick();
  okBtn.value?.focus();
});

function close(): void {
  open.value = false;
  try {
    (never.value ? localStorage : sessionStorage).setItem(DEVICE_HINT_KEY, "1");
  } catch {
    // 隐私模式写不进：本次已关闭，下次打开再提示一次。
  }
}
</script>

<template>
  <Teleport to="body">
    <transition name="dvh">
      <div
        v-if="open"
        class="dvh"
        data-test="device-hint"
        @click.self="close"
        @keydown.esc="close"
      >
        <div class="dvh__card" role="dialog" aria-modal="true" aria-labelledby="dvh-title">
          <button type="button" class="dvh__x" aria-label="关闭" @click="close">
            <svg viewBox="0 0 16 16" width="16" height="16" fill="none" aria-hidden="true">
              <path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" />
            </svg>
          </button>
          <!-- 手机长成平板：用动画直接说明「换大屏」。 -->
          <svg class="dvh__art" viewBox="0 0 160 96" aria-hidden="true" fill="none">
            <rect class="dvh__screen" x="62" y="18" width="36" height="60" rx="7" />
            <path class="dvh__line" d="M70 34h20M70 44h20M70 54h12" />
          </svg>
          <h2 id="dvh-title" class="dvh__title">推荐用平板或电脑打开</h2>
          <p class="dvh__text">手写公式、看图谱和写大题需要大一点的屏幕。手机上也可以继续使用。</p>
          <button ref="okBtn" type="button" class="dvh__ok" data-test="device-hint-ok" @click="close">
            继续用手机浏览
          </button>
          <label class="dvh__never"><input v-model="never" type="checkbox" /> 不再提示</label>
        </div>
      </div>
    </transition>
  </Teleport>
</template>

<style scoped>
.dvh {
  position: fixed;
  inset: 0;
  z-index: 1200;
  display: grid;
  place-items: center;
  padding: var(--sp-5);
  background: rgba(4, 6, 12, 0.55);
}
.dvh__card {
  position: relative;
  width: min(330px, 100%);
  max-height: 100%;
  overflow-y: auto;
  padding: var(--sp-5);
  border-radius: 22px;
  background: var(--c-bg-elev);
  color: var(--c-text);
  text-align: center;
  box-shadow: var(--shadow-2);
}
.dvh__x {
  position: absolute;
  top: 4px;
  right: 4px;
  display: grid;
  place-items: center;
  width: 44px;
  height: 44px;
  border: 0;
  background: none;
  color: var(--c-text-muted);
  cursor: pointer;
}
.dvh__art { width: 160px; height: 96px; }
.dvh__screen {
  stroke: var(--c-accent);
  stroke-width: 3;
  fill: var(--c-accent-soft);
  transform-box: fill-box;
  transform-origin: center;
  animation: dvh-grow 900ms 260ms cubic-bezier(0.3, 1.5, 0.5, 1) both;
}
.dvh__line { stroke: var(--c-accent); stroke-width: 3; stroke-linecap: round; }
@keyframes dvh-grow {
  from { x: 62px; width: 36px; }
  to { x: 32px; width: 96px; }
}
.dvh__title { margin: var(--sp-2) 0 0; font-size: var(--fs-lg); }
.dvh__text { margin: var(--sp-2) 0 var(--sp-4); font-size: var(--fs-sm); line-height: 1.7; color: var(--c-text-muted); }
.dvh__ok {
  width: 100%;
  min-height: 46px;
  border: 0;
  border-radius: 14px;
  background: var(--c-accent);
  color: #fff;
  font: inherit;
  font-weight: 600;
  cursor: pointer;
}
.dvh__never {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 44px;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}
.dvh-enter-active, .dvh-leave-active { transition: opacity 220ms ease; }
.dvh-enter-active .dvh__card { transition: transform 420ms cubic-bezier(0.3, 1.35, 0.45, 1); }
.dvh-enter-from, .dvh-leave-to { opacity: 0; }
.dvh-enter-from .dvh__card { transform: translateY(28px) scale(0.92); }
@media (prefers-reduced-motion: reduce) {
  .dvh__screen { animation-duration: 1ms; animation-delay: 0ms; }
  .dvh-enter-active .dvh__card { transition: none; }
}
</style>
