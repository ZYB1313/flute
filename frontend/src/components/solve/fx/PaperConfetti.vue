<script setup lang="ts">
/** 完成整题时撒一把彩纸屑：与撕纸条同一套物理，只放一次，放完自清。 */
import { nextTick, onBeforeUnmount, onMounted, ref, useTemplateRef } from "vue";

import { canAnimate, fallFrames, seeded } from "@/components/solve/fx/paperPhysics";

const props = withDefaults(defineProps<{ count?: number }>(), { count: 46 });

/** 书桌上的彩纸：低饱和，深浅色下都不刺眼。 */
const COLORS = ["#4cb782", "#6f9ff0", "#f2c464", "#e9927a", "#f6eeda", "#9d8be0"];
const bits = ref<{ color: string; width: number; height: number; round: boolean; side: number }[]>([]);
const nodes = useTemplateRef<HTMLElement[]>("nodes");
let alive = true;

onMounted(async () => {
  if (!canAnimate()) return;
  const random = seeded(Date.now());
  bits.value = Array.from({ length: props.count }, (_, i) => ({
    color: COLORS[i % COLORS.length]!,
    width: 6 + random() * 6,
    height: 9 + random() * 9,
    round: random() < 0.18,
    side: i % 2 === 0 ? -1 : 1,
  }));
  await nextTick();
  await Promise.all(
    (nodes.value ?? []).map((el, i) => {
      // 从左右两侧斜向上抛出，再飘落。
      const { frames, duration } = fallFrames(
        {
          vx: bits.value[i]!.side * (260 + random() * 900),
          vy: -(900 + random() * 900),
          distance: window.innerHeight * 0.5,
        },
        random,
      );
      return el
        .animate(frames, { duration, delay: random() * 160, fill: "both" })
        .finished.catch(() => undefined);
    }),
  );
  if (alive) bits.value = [];
});
onBeforeUnmount(() => {
  alive = false;
});
</script>

<template>
  <Teleport to="body">
    <div v-if="bits.length" class="paper-confetti" aria-hidden="true" data-test="paper-confetti">
      <i
        v-for="(bit, i) in bits"
        :key="i"
        ref="nodes"
        :style="{
          left: bit.side < 0 ? '102%' : '-2%',
          width: `${bit.width}px`,
          height: `${bit.round ? bit.width : bit.height}px`,
          background: bit.color,
          borderRadius: bit.round ? '50%' : '1px',
        }"
      />
    </div>
  </Teleport>
</template>

<style>
.paper-confetti {
  position: fixed;
  z-index: calc(var(--z-overlay) + 50);
  inset: 0;
  overflow: hidden;
  pointer-events: none;
}

.paper-confetti i {
  position: absolute;
  top: 62%;
  will-change: transform;
}
</style>
