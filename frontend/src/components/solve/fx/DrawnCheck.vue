<script setup lang="ts">
/** 一笔画出来的绿勾：圈先走一圈，勾再落笔，收尾时向外迸出短线。 */
withDefaults(defineProps<{ size?: number; rays?: boolean; still?: boolean }>(), {
  size: 96,
  rays: true,
  still: false,
});
const RAYS = Array.from({ length: 10 }, (_, i) => i * 36);
</script>

<template>
  <svg
    class="check"
    :class="{ 'check--still': still }"
    :width="size"
    :height="size"
    viewBox="0 0 120 120"
    role="img"
    aria-label="正确"
    data-test="drawn-check"
  >
    <g v-if="rays && !still" class="check__rays">
      <line v-for="angle in RAYS" :key="angle" x1="60" y1="9" x2="60" y2="1" :transform="`rotate(${angle} 60 60)`" pathLength="1" />
    </g>
    <circle class="check__fill" cx="60" cy="60" r="42" />
    <path class="check__ring" pathLength="1" d="M88 29C73 13 44 13 29 31 13 50 15 80 35 95c21 15 51 9 62-13 9-18 6-38-8-52" />
    <path class="check__tick" pathLength="1" d="M39 61c6 5 11 11 15 19 8-17 18-31 34-45" />
  </svg>
</template>

<style scoped>
.check {
  flex: none;
  overflow: visible;
}

.check__fill {
  fill: var(--co-answer-bg);
  transform-origin: 60px 60px;
  animation: check-fill 360ms 180ms cubic-bezier(0.2, 0.9, 0.3, 1.5) both;
}

.check__ring,
.check__tick,
.check__rays line {
  fill: none;
  stroke: var(--c-success);
  stroke-linecap: round;
  stroke-linejoin: round;
  stroke-dasharray: 1;
}

.check__ring {
  stroke-width: 4.5;
  animation: check-draw 460ms cubic-bezier(0.6, 0, 0.3, 1) both;
}

.check__tick {
  stroke-width: 10;
  animation: check-draw 340ms 380ms cubic-bezier(0.5, 0, 0.2, 1) both;
}

.check__rays line {
  stroke-width: 4;
  animation: check-ray 520ms 640ms ease-out both;
}

.check--still * {
  animation: none;
}

@keyframes check-draw {
  from {
    stroke-dashoffset: 1;
  }
  to {
    stroke-dashoffset: 0;
  }
}

@keyframes check-fill {
  from {
    opacity: 0;
    transform: scale(0.4);
  }
}

@keyframes check-ray {
  0% {
    stroke-dashoffset: 1;
    opacity: 1;
  }
  55% {
    stroke-dashoffset: 0;
    opacity: 1;
  }
  100% {
    stroke-dashoffset: -1;
    opacity: 0;
  }
}

@media (prefers-reduced-motion: reduce) {
  .check * {
    animation: none;
  }

  .check__rays {
    display: none;
  }
}
</style>
