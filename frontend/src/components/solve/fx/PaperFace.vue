<script setup lang="ts">
/** 一张纸的正面：横格、红边线、纸纹、红笔圈。撕碎时每块碎片各渲染一份。 */
defineProps<{ html: string; ordinal: number; circled?: boolean }>();
</script>

<template>
  <div class="face">
    <span class="face__no">步骤 {{ ordinal }}</span>
    <span class="face__formula">
      <!-- 上层已用 KaTeX（trust:false）渲染。 -->
      <span v-html="html" />
      <svg v-if="circled" class="face__circle" viewBox="0 0 200 80" preserveAspectRatio="none" aria-hidden="true">
        <path
          pathLength="1"
          d="M31 17C70 3 150 1 181 22c22 17 6 43-40 50C94 79 26 76 11 52 0 31 34 12 92 8c22-1 47 0 66 5"
        />
      </svg>
    </span>
    <span v-if="circled" class="face__note">这一步错了</span>
  </div>
</template>

<style scoped>
/* 纸是实物：深浅色主题下都是同一张米白纸。 */
.face {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 132px;
  padding: 26px 22px 30px 62px;
  box-sizing: border-box;
  color: #37302a;
  background:
    url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='160' height='160'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.8' numOctaves='3'/%3E%3CfeColorMatrix values='0 0 0 0 .45 0 0 0 0 .36 0 0 0 0 .22 0 0 0 .16 0'/%3E%3C/filter%3E%3Crect width='160' height='160' filter='url(%23n)'/%3E%3C/svg%3E"),
    linear-gradient(180deg, transparent 49.4%, rgb(120 96 60 / 16%) 49.9%, rgb(255 255 255 / 65%) 50.5%, transparent 52%),
    linear-gradient(90deg, transparent 45px, rgb(205 92 82 / 50%) 45px 46.5px, transparent 46.5px),
    repeating-linear-gradient(180deg, transparent 0 25px, rgb(96 138 178 / 30%) 25px 26px),
    radial-gradient(120% 140% at 30% 20%, #fffdf5 0%, #f9f2e0 60%, #efe4c9 100%);
}

.face__no {
  position: absolute;
  top: 9px;
  left: 60px;
  font-size: 12px;
  color: #8b7d68;
}

.face__formula {
  position: relative;
  max-width: 100%;
  font-size: clamp(1.15rem, 3.6vw, 1.5rem);
}

.face__circle {
  position: absolute;
  inset: -14px -24px;
  width: calc(100% + 48px);
  height: calc(100% + 28px);
  overflow: visible;
}

.face__circle path {
  fill: none;
  stroke: #cf3f30;
  stroke-width: 2.6;
  stroke-linecap: round;
  vector-effect: non-scaling-stroke;
  stroke-dasharray: 1;
  opacity: 0.86;
}

.face__note {
  position: absolute;
  right: 18px;
  bottom: 8px;
  font-family: "Kaiti SC", STKaiti, KaiTi, serif;
  font-size: 17px;
  color: #cf3f30;
  transform: rotate(-4deg);
}
</style>
