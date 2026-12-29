<script setup lang="ts">
/**
 * 只看不调的实验画面（v4.0.0）：分镜动画、先算再验的回放、故障诊断、先猜再验都用它。
 *
 * 数值 = 模型默认值 → 作者的常量 `fixed` → 这一刻要看的 `overrides`。画面是浏览器预览，
 * 判题永远在服务器。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";

import type { SimGoal } from "@/api/pbl";
import { modelFor, type SimHooks, type SimResult, type SimValues } from "@/sim";

import { sceneFor } from "./scenes";

const props = withDefaults(
  defineProps<{
    model: string;
    spec?: unknown;
    fixed?: Record<string, number>;
    overrides?: Record<string, number>;
    layers?: string[];
    goals?: SimGoal[];
    hooks?: SimHooks;
    /** 数值一变就自动从头回放一次。 */
    autoplay?: boolean;
    showControls?: boolean;
  }>(),
  {
    spec: undefined,
    fixed: () => ({}),
    overrides: () => ({}),
    layers: () => [],
    goals: () => [],
    hooks: undefined,
    autoplay: false,
    showControls: true,
  },
);

const sim = computed(() => modelFor(props.model, props.spec));
const scene = computed(() => sceneFor(props.model));
const values = computed<SimValues>(() => ({
  ...(sim.value?.defaults ?? {}),
  ...props.fixed,
  ...props.overrides,
}));
const result = computed<SimResult<unknown> | null>(() =>
  sim.value ? sim.value.run(values.value, props.hooks) : null,
);


const playhead = ref(1);
const playing = ref(false);
let frame = 0;

function stop(): void {
  if (frame) cancelAnimationFrame(frame);
  frame = 0;
  playing.value = false;
  playhead.value = 1;
}

function play(): void {
  if (!scene.value || !result.value) return;
  if (frame) cancelAnimationFrame(frame);
  const seconds = Math.min(6, Math.max(1.2, scene.value.seconds(result.value, values.value)));
  const started = performance.now();
  playing.value = true;
  playhead.value = 0;
  const tick = (now: number): void => {
    const done = (now - started) / 1000 / seconds;
    playhead.value = Math.min(1, done);
    if (done < 1) frame = requestAnimationFrame(tick);
    else {
      frame = 0;
      playing.value = false;
    }
  };
  frame = requestAnimationFrame(tick);
}

watch(
  () => JSON.stringify([props.overrides, props.fixed, props.model]),
  () => {
    if (props.autoplay) play();
    else stop();
  },
);

defineExpose({ result, values, play, stop });

onMounted(() => {
  if (props.autoplay) play();
});

onBeforeUnmount(stop);
</script>

<template>
  <div class="player" data-test="pbl-scene-player">
    <component
      :is="scene.component"
      v-if="scene && result"
      :values="values"
      :result="result"
      :playhead="playhead"
      :editable="false"
      :goals="goals"
      :tunable="[]"
      :layers="layers"
      :spec="spec"
    />
    <p v-else class="player__missing">这个画面暂时打不开，请刷新页面再试。</p>
    <div v-if="showControls && scene && result" class="player__bar">
      <button type="button" class="player__btn" data-test="pbl-player-play" @click="playing ? stop() : play()">
        {{ playing ? "■ 停止" : "▶ 回放过程" }}
      </button>
      <slot name="bar" />
    </div>
  </div>
</template>

<style scoped>
.player {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}
.player__bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}
.player__btn {
  padding: 4px 12px;
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font-size: var(--fs-sm);
  cursor: pointer;
  box-shadow: var(--nm-raised-sm);
}

.player__btn:active:not(:disabled) {
  box-shadow: var(--nm-inset-sm);
}
.player__btn:hover {
  border-color: var(--c-accent);
}
.player__missing {
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}
</style>
