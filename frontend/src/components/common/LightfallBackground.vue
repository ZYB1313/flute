<script setup lang="ts">
/**
 * 登录页光流背景（Lightfall 的 Vue 封装）。
 *
 * 渲染引擎在 useLightfall.ts（用户提供的 WebGL 源码移植，着色器逐字保留）。
 * 本组件只负责：挂载 canvas、启动引擎、失败时回退 CSS 星空、卸载时释放。
 *
 * 回退策略：WebGL2 不可用或着色器编译失败的老设备，显示原来的纯 CSS 星空，
 * 登录页永远不会因为背景而白屏。
 */
import { onBeforeUnmount, onMounted, ref } from "vue";

import { startLightfall } from "@/composables/useLightfall";

const container = ref<HTMLElement | null>(null);
const canvas = ref<HTMLCanvasElement | null>(null);
/** WebGL 启动失败时置真，模板切到 CSS 星空回退。 */
const fallback = ref(false);

let stop: (() => void) | null = null;

onMounted(() => {
  if (!canvas.value || !container.value) return;
  stop = startLightfall(canvas.value, container.value, {
    // 深色底上的冷色光流：蓝/紫/青，与站点强调色同族。
    // 站主要求放慢流速、光粒子减半：speed 0.22→0.1，streakCount 5→2（向下取整的一半）。
    colors: ["#5b8cff", "#9b6bff", "#28b6d8", "#8ab4ff"],
    speed: 0.1,
    streakCount: 2,
    streakWidth: 0.9,
    streakLength: 1.1,
    glow: 1.05,
    density: 0.6,
    twinkle: 0.35,
    zoom: 3,
    backgroundGlow: 0.12,
    headGlow: 0.6,
    depth: 0.5,
    bloom: 0.4,
    opacity: 0.9,
    fade: 0.12,
    topColor: "#5b8cff",
  });
  if (!stop) fallback.value = true;
});

onBeforeUnmount(() => {
  stop?.();
  stop = null;
});
</script>

<template>
  <div ref="container" class="lightfall" aria-hidden="true">
    <canvas v-show="!fallback" ref="canvas" class="lightfall__canvas" />
    <!-- WebGL 不可用时的回退：与原登录页同款 CSS 星空。 -->
    <div v-if="fallback" class="lightfall__fallback">
      <span class="lightfall__stars lightfall__stars--far" />
      <span class="lightfall__stars lightfall__stars--mid" />
      <span class="lightfall__stars lightfall__stars--near" />
    </div>
  </div>
</template>

<style scoped>
.lightfall {
  position: absolute;
  inset: 0;
  overflow: hidden;
  /* 深空底色：光流是加色发光，必须落在深底上才好看。 */
  background: radial-gradient(120% 90% at 50% 0%, #101625 0%, #0a0e18 55%, #06080f 100%);
}

.lightfall__canvas {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  display: block;
}

.lightfall__fallback {
  position: absolute;
  inset: 0;
}

.lightfall__stars {
  position: absolute;
  inset: -50%;
  background-repeat: repeat;
  animation: lightfall-drift 120s linear infinite;
}

.lightfall__stars--far {
  background-image:
    radial-gradient(1px 1px at 20px 30px, rgba(255, 255, 255, 0.5), transparent),
    radial-gradient(1px 1px at 90px 140px, rgba(255, 255, 255, 0.35), transparent),
    radial-gradient(1px 1px at 160px 60px, rgba(255, 255, 255, 0.4), transparent);
  background-size: 220px 220px;
}

.lightfall__stars--mid {
  background-image:
    radial-gradient(1.5px 1.5px at 50px 80px, rgba(180, 200, 255, 0.6), transparent),
    radial-gradient(1.5px 1.5px at 180px 190px, rgba(255, 255, 255, 0.45), transparent);
  background-size: 300px 300px;
  animation-duration: 180s;
}

.lightfall__stars--near {
  background-image:
    radial-gradient(2px 2px at 110px 40px, rgba(160, 190, 255, 0.7), transparent),
    radial-gradient(2px 2px at 260px 220px, rgba(255, 255, 255, 0.55), transparent);
  background-size: 420px 420px;
  animation-duration: 240s;
}

@keyframes lightfall-drift {
  from {
    transform: translate3d(0, 0, 0);
  }
  to {
    transform: translate3d(-220px, -160px, 0);
  }
}

@media (prefers-reduced-motion: reduce) {
  .lightfall__stars {
    animation: none;
  }
}
</style>
