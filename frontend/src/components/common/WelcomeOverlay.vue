<script setup lang="ts">
/**
 * 全屏欢迎动画。
 *
 * 触发时机（由 App.vue 控制）：
 *   - 新用户注册成功后的首次进入；
 *   - 本地环境下 demo@example.com 登录（方便站长反复预览）。
 *
 * 呈现：整页深色覆盖 → 第一行「欢迎来到Flute，」逐笔描边写出并填充 →
 * 第二行「Flute，探索AI时代新的学习」同样以笔画动画写出 → 停留片刻 →
 * 整层淡出，露出背后的页面。两行都是 StrokeText 笔画动画，字号收小以
 * 保证窄屏一行放得下。
 *
 * 性能（2GB 服务器约束）：动画全部是 SVG 属性 + CSS opacity，走合成器，
 * 不触发重排；无 canvas、无第三方库；淡出后立即卸载组件。
 * prefers-reduced-motion 时文字直接呈现、短暂停留后淡出。
 */
import { onBeforeUnmount, onMounted, ref } from "vue";

import StrokeText from "@/components/common/StrokeText.vue";

const emit = defineEmits<{ done: [] }>();

/** 阶段：draw 描边+填充进行中；hold 完成停留；leave 淡出。 */
const phase = ref<"draw" | "hold" | "leave">("draw");
/** 第一行完成后才挂载第二行，让它接着写，而不是两行同时抢注意力。 */
const secondLineVisible = ref(false);

let holdTimer: ReturnType<typeof setTimeout> | null = null;
let leaveTimer: ReturnType<typeof setTimeout> | null = null;
let safetyTimer: ReturnType<typeof setTimeout> | null = null;

/** 第一行写完并填充后：挂载第二行开始它的笔画动画。 */
function onFirstLineDone(): void {
  secondLineVisible.value = true;
}

/** 第二行也写完后：停留，然后淡出。整体节奏放慢，供读者看清。 */
function onSecondLineDone(): void {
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
  // 兜底：无论动画回调是否触发，25 秒后一定淡出，绝不永久挡屏。
  // 两行串行描边总时长约 12 秒，兜底必须留足余量。
  safetyTimer = setTimeout(() => {
    if (phase.value !== "leave") skip();
  }, 25000);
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
        :font-size="60"
        :font-weight="800"
        :letter-spacing="2"
        stroke-color="#8ab4ff"
        fill-color="#f2f6ff"
        :stroke-width="1.4"
        :draw-duration="2.8"
        :fill-delay="0.4"
        :stagger="0.12"
        shadow
        shadow-color="#5b8cff"
        @done="onFirstLineDone"
      />
      <div class="welcome__second">
        <StrokeText
          v-if="secondLineVisible"
          text="Flute，探索AI时代新的学习"
          :font-size="40"
          :font-weight="700"
          :letter-spacing="1"
          stroke-color="#9b6bff"
          fill-color="#e6ecfa"
          :stroke-width="1.2"
          :draw-duration="2.6"
          :fill-delay="0.4"
          :stagger="0.1"
          shadow
          shadow-color="#7c4dff"
          @done="onSecondLineDone"
        />
      </div>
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

/* 第二行容器：固定最小高度，避免第二行挂载时整块内容跳动。 */
.welcome__second {
  margin-top: var(--sp-5, 24px);
  min-height: 56px;
  display: flex;
  align-items: center;
  justify-content: center;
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
}
</style>
