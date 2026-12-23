<script setup lang="ts">
/**
 * V3.5.0 改错纸条：找对错行 → 一张对折的纸条翻开，红笔圈出错误；
 * 改对之后 → 从中间撕开、碎成小片飘落，纸条就此消失。
 *
 * 碎片画在 body 层，能一路落到屏幕底部，不撑开页面、不挡点击。
 */
import { nextTick, onBeforeUnmount, ref, useTemplateRef, watch } from "vue";

import PaperFace from "@/components/solve/fx/PaperFace.vue";
import {
  canAnimate,
  deckle,
  fallFrames,
  seeded,
  tearPaper,
  type Shard,
} from "@/components/solve/fx/paperPhysics";

const props = defineProps<{ html: string; ordinal: number; torn: boolean }>();
const emit = defineEmits<{ torn: [] }>();

/** 从中间撕开需要的时间；勾在碎片散开时开始画。 */
const PART_MS = 380;

const random = seeded(props.html.length * 131 + props.ordinal * 7 + 1);
const outline = deckle(random);
const slip = ref<HTMLElement | null>(null);
const pieces = useTemplateRef<HTMLElement[]>("pieces");
/** 恢复进度时已经订正过：纸条早就撕了，不重演。 */
const gone = ref(props.torn);
const opened = ref(!canAnimate());
const shards = ref<Shard[]>([]);
const box = ref({ left: 0, top: 0, width: 0, height: 0 });
let alive = true;

watch(
  () => props.torn,
  async (torn) => {
    if (!torn) {
      gone.value = false;
      shards.value = [];
      return;
    }
    const rect = slip.value?.getBoundingClientRect();
    if (!rect || !canAnimate()) {
      gone.value = true;
      emit("torn");
      return;
    }
    box.value = { left: rect.left, top: rect.top, width: rect.width, height: rect.height };
    shards.value = tearPaper(rect.width < 480 ? 4 : 6, 3, random);
    gone.value = true;
    await nextTick();
    setTimeout(() => alive && emit("torn"), PART_MS + 120);
    const distance = window.innerHeight - rect.top + 80;
    const runs = (pieces.value ?? []).map((el, i) => {
      const { x, y } = shards.value[i]!;
      const side = x < 0.5 ? -1 : 1;
      const { frames, duration } = fallFrames(
        {
          vx: side * (40 + random() * 170) + (x - 0.5) * 160,
          vy: -(60 + random() * 260) * (1.2 - y),
          part: { x: side * (16 + (1 - y) * 14), angle: side * 3.2, ms: PART_MS + random() * 90 },
          distance,
        },
        random,
      );
      return el.animate(frames, { duration, fill: "forwards" }).finished.catch(() => undefined);
    });
    await Promise.all(runs);
    if (alive) shards.value = [];
  },
);

onBeforeUnmount(() => {
  alive = false;
});
</script>

<template>
  <div
    v-if="!gone"
    ref="slip"
    class="slip"
    :class="{ 'slip--folded': !opened }"
    data-test="error-slip"
  >
    <span class="slip__tape" aria-hidden="true" />
    <!-- 展开中：上半张不动，下半张绕中缝翻下来，背面是空白纸。 -->
    <template v-if="!opened">
      <div class="slip__half slip__half--top" aria-hidden="true">
        <PaperFace :html="html" :ordinal="ordinal" />
      </div>
      <div class="slip__flap" aria-hidden="true" @animationend.self="opened = true">
        <div class="slip__half slip__half--bottom"><PaperFace :html="html" :ordinal="ordinal" /></div>
        <div class="slip__back" />
      </div>
    </template>
    <div class="slip__sheet" :style="{ clipPath: outline }">
      <PaperFace :html="html" :ordinal="ordinal" circled />
    </div>
  </div>

  <Teleport to="body">
    <div
      v-if="shards.length"
      class="slip-shards"
      :style="{ left: `${box.left}px`, top: `${box.top}px`, width: `${box.width}px`, height: `${box.height}px` }"
      aria-hidden="true"
      data-test="slip-shards"
    >
      <div
        v-for="(shard, i) in shards"
        :key="i"
        ref="pieces"
        class="slip-shards__piece"
        :style="{ transformOrigin: `${shard.x * 100}% ${shard.y * 100}%` }"
      >
        <div class="slip-shards__fibre" :style="{ clipPath: shard.fibre }" />
        <div class="slip-shards__face" :style="{ clipPath: shard.outline }">
          <PaperFace :html="html" :ordinal="ordinal" circled />
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.slip {
  position: relative;
  margin: var(--sp-2) auto var(--sp-5);
  max-width: 560px;
  transform: rotate(-0.9deg);
  perspective: 1100px;
  filter: drop-shadow(0 1px 1px rgb(60 44 20 / 28%)) drop-shadow(0 10px 14px rgb(60 44 20 / 24%));
  animation: slip-drop 420ms cubic-bezier(0.2, 0.9, 0.3, 1.15) both;
}

.slip__tape {
  position: absolute;
  z-index: 3;
  top: -11px;
  left: 50%;
  width: 92px;
  height: 24px;
  transform: translateX(-50%) rotate(1.6deg);
  background: linear-gradient(90deg, rgb(238 214 140 / 78%), rgb(250 233 176 / 62%) 45%, rgb(236 208 128 / 78%));
  clip-path: polygon(0 0, 3% 18%, 0 36%, 3% 54%, 0 72%, 3% 100%, 97% 100%, 100% 80%, 97% 60%, 100% 40%, 97% 20%, 100% 0);
}

.slip--folded .slip__sheet {
  visibility: hidden;
}

.slip__half {
  position: absolute;
  inset: 0;
}

.slip__half--top {
  clip-path: inset(0 0 50% 0);
}

.slip__half--bottom {
  clip-path: inset(50% 0 0 0);
  backface-visibility: hidden;
}

.slip__flap {
  position: absolute;
  z-index: 2;
  inset: 0;
  transform-origin: 50% 50%;
  transform-style: preserve-3d;
  animation: slip-unfold 620ms 260ms cubic-bezier(0.45, 0.05, 0.25, 1) both;
}

.slip__back {
  position: absolute;
  inset: 50% 0 0;
  transform: rotateX(180deg);
  backface-visibility: hidden;
  background: linear-gradient(0deg, #e9ddc1, #f6eeda);
}

/* 纸摊平后，红笔才圈上去。 */
.slip__sheet :deep(.face__circle path) {
  animation: slip-circle 520ms 160ms cubic-bezier(0.5, 0, 0.3, 1) both;
}

.slip__sheet :deep(.face__note) {
  animation: slip-note 260ms 620ms ease-out both;
}

.slip--folded .slip__sheet :deep(*) {
  animation: none;
}

@keyframes slip-drop {
  from {
    opacity: 0;
    transform: translateY(-34px) rotate(-5deg) scale(1.04);
  }
}

@keyframes slip-unfold {
  from {
    transform: rotateX(178deg);
  }
  78% {
    transform: rotateX(-7deg);
  }
  to {
    transform: rotateX(0);
  }
}

@keyframes slip-circle {
  from {
    stroke-dashoffset: 1;
  }
  to {
    stroke-dashoffset: 0;
  }
}

@keyframes slip-note {
  from {
    opacity: 0;
    transform: rotate(-4deg) translateY(6px);
  }
}

@media (prefers-reduced-motion: reduce) {
  .slip,
  .slip__sheet :deep(.face__circle path),
  .slip__sheet :deep(.face__note) {
    animation: none;
  }
}
</style>

<style>
/* 碎片在 body 层，样式不能依赖组件作用域外的祖先。 */
.slip-shards {
  position: fixed;
  z-index: calc(var(--z-overlay) + 50);
  pointer-events: none;
}

.slip-shards__piece {
  position: absolute;
  inset: 0;
  will-change: transform;
  filter: drop-shadow(0 3px 3px rgb(60 44 20 / 26%));
}

.slip-shards__fibre,
.slip-shards__face {
  position: absolute;
  inset: 0;
}

.slip-shards__fibre {
  background: #fffef9;
}

.slip-shards__face > .face {
  height: 100%;
}
</style>
