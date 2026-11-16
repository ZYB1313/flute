<script setup lang="ts">
/**
 * 全屏欢迎动画。
 *
 * 触发时机（由 App.vue 控制）：
 *   - 新用户注册成功后的首次进入；
 *   - 本地开发环境下 demo@example.com 登录（方便站长反复预览）。
 *
 * 呈现：整页深色覆盖 → 描边文字逐笔写出「欢迎来到Flute，」→ 擦除填充 →
 * 第二行浮现 → 停留片刻 → 整层淡出，露出背后的页面。
 *
 * 性能（2GB 服务器约束）：动画全部是 SVG 属性 + CSS opacity/transform，
 * 走合成器，不触发重排；无 canvas、无第三方库；淡出后立即卸载组件。
 * prefers-reduced-motion 时文字直接呈现、短暂停留后淡出。
 */
import { onBeforeUnmount, onMounted, ref } from "vue";

import StrokeText from "@/components/common/StrokeText.vue";

const emit = defineEmits<{ done: [] }>();

/** 阶段：draw 描边+填充进行中；hold 完成停留；leave 淡出。 */
const phase = ref<"draw" | "hold" | "leave">("draw");
const secondLineVisible = ref(false);

let holdTimer: ReturnType<typeof setTimeout> | null = null;
let leaveTimer: ReturnType<typeof setTimeout> | null = null;
let safetyTimer: ReturnType<typeof setTimeout> | null = null;

/** 第一行写完并填充后：浮现第二行，停留，然后淡出。整体节奏放慢，供读者看清。 */
function onFirstLineDone(): void {
  secondLineVisible.value = true;
  phase.value = "hold";
  holdTimer = setTimeout(() => {
    phase.value = "leave";
    leaveTimer = setTimeout(() => emit("done"), 1400);
  }, 2600);
}

/** 点击任意处可跳过动画（不想等的用户不应被锁住）。 */
function skip(): void {
  if (phase.value === "leave") return;
  phase.value = "leave";
  if (holdTimer) clearTimeout(holdTimer);
  leaveTimer = setTimeout(() => emit("done"), 700);
}

onMounted(() => {
  // 兜底：无论动画回调是否触发，20 秒后一定淡出，绝不永久挡屏。
  safetyTimer = setTimeout(() => {
    if (phase.value !== "leave") skip();
  }, 20000);
});

onBeforeUnmount(() => {
  if (holdTimer) clearTimeout(holdTimer);
  if (leaveTimer) clearTimeout(leaveTimer);
  if (safetyTimer) clearTimeout(safetyTimer);
});
</script>

<template>
  <div
    class="welcome"
    :class="{ 'welcome--leave': phase === 'leave' }"
    role="dialog"
    aria-label="欢迎"
    @click="skip"
  >
    <div class="welcome__glow" aria-hidden="true" />
    <div class="welcome__center">
      <StrokeText
        text="欢迎来到Flute，"
        :font-size="88"
        :font-weight="800"
        :letter-spacing="2"
        stroke-color="#8ab4ff"
        fill-color="#f2f6ff"
        :stroke-width="1.6"
        :draw-duration="2.8"
        :fill-delay="0.4"
        :stagger="0.12"
        shadow
        shadow-color="#5b8cff"
        @done="onFirstLineDone"
      />
      <p class="welcome__sub" :class="{ 'welcome__sub--in': secondLineVisible }">
        我们一起探索AI时代新的学习。
      </p>
    </div>
    <p class="welcome__hint">轻点任意处继续</p>
  </div>
</template>

<style scoped>
.welcome {
  position: fixed;
  inset: 0;
  z-index: 9999;
  display: flex;
  align-items: center;
  justify-content: center;
  background: radial-gradient(120% 90% at 50% 0%, #101625 0%, #0a0e18 55%, #06080f 100%);
  cursor: pointer;
  opacity: 1;
  transition: opacity 1400ms ease;
}

.welcome--leave {
  opacity: 0;
  pointer-events: none;
}

/* 顶部一团冷色光晕，呼应登录页光流，让深色底不死黑。 */
.welcome__glow {
  position: absolute;
  inset: 0;
  background:
    radial-gradient(42% 30% at 50% 0%, rgba(91, 140, 255, 0.16), transparent 70%),
    radial-gradient(30% 22% at 78% 82%, rgba(155, 107, 255, 0.1), transparent 70%);
  pointer-events: none;
}

.welcome__center {
  position: relative;
  width: min(92vw, 860px);
  text-align: center;
}

.welcome__sub {
  margin: var(--sp-5, 24px) 0 0;
  font-size: clamp(18px, 3.4vw, 30px);
  letter-spacing: 0.14em;
  color: rgba(226, 233, 248, 0.92);
  opacity: 0;
  transform: translateY(14px);
  transition:
    opacity 1200ms ease,
    transform 1200ms cubic-bezier(0.22, 1, 0.36, 1);
}

.welcome__sub--in {
  opacity: 1;
  transform: translateY(0);
}

.welcome__hint {
  position: absolute;
  bottom: var(--sp-5, 24px);
  left: 50%;
  transform: translateX(-50%);
  margin: 0;
  font-size: var(--fs-xs, 12px);
  letter-spacing: 0.2em;
  color: rgba(160, 174, 200, 0.5);
}

@media (prefers-reduced-motion: reduce) {
  .welcome {
    transition-duration: 200ms;
  }
  .welcome__sub {
    transition-duration: 200ms;
  }
}
</style>
