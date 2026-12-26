<script setup lang="ts">
/**
 * 分镜讲解（v4.0.0）：在模型画面上一帧一帧讲一个过程。上一步 / 下一步 / 自动播放；帧与帧之间
 * 数值平滑过渡，过渡完自动回放一次过程。看完所有帧（并答对小问题，如果有）就算通过。
 */
import { computed, onBeforeUnmount, ref, watch } from "vue";

import type { StepFace, StoryFrame } from "@/api/pbl";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import ScenePlayer from "@/components/pbl/sim/ScenePlayer.vue";

export interface ExplainAnswer {
  seen: number;
  check?: string[];
}

const props = defineProps<{
  step: Pick<StepFace, "id" | "model" | "spec" | "fixed" | "frames" | "check">;
  modelValue: ExplainAnswer | null;
  wrong?: string[];
  disabled?: boolean;
}>();
const emit = defineEmits<{ "update:modelValue": [value: ExplainAnswer] }>();

const frames = computed<StoryFrame[]>(() => props.step.frames ?? []);
const now = ref(0);
const seen = ref(Math.max(1, props.modelValue?.seen ?? 1));
const picked = ref<string[]>([...(props.modelValue?.check ?? [])]);
const shown = ref<Record<string, number>>({ ...(frames.value[0]?.values ?? {}) });
const player = ref<InstanceType<typeof ScenePlayer> | null>(null);
const auto = ref(false);
let tween = 0;
let timer = 0;

const frame = computed(() => frames.value[now.value]);
const allSeen = computed(() => seen.value >= frames.value.length);

function emitAnswer(): void {
  emit("update:modelValue", {
    seen: seen.value,
    ...(props.step.check ? { check: [...picked.value] } : {}),
  });
}

function goto(index: number): void {
  if (index < 0 || index >= frames.value.length) return;
  const from = { ...shown.value };
  const to = frames.value[index].values;
  now.value = index;
  if (index + 1 > seen.value) {
    seen.value = index + 1;
    emitAnswer();
  }
  if (tween) cancelAnimationFrame(tween);
  const started = performance.now();
  const step = (t: number): void => {
    const k = Math.min(1, (t - started) / 500);
    const ease = k * (2 - k);
    const next: Record<string, number> = { ...to };
    for (const key of Object.keys(to)) {
      if (key in from) next[key] = from[key] + (to[key] - from[key]) * ease;
    }
    shown.value = next;
    if (k < 1) tween = requestAnimationFrame(step);
    else {
      tween = 0;
      player.value?.play?.();
    }
  };
  tween = requestAnimationFrame(step);
}

function toggleAuto(): void {
  auto.value = !auto.value;
  if (auto.value) schedule();
  else if (timer) window.clearTimeout(timer);
}

function schedule(): void {
  if (timer) window.clearTimeout(timer);
  if (!auto.value) return;
  timer = window.setTimeout(() => {
    if (now.value + 1 < frames.value.length) {
      goto(now.value + 1);
      schedule();
    } else auto.value = false;
  }, frame.value?.hold_ms ?? 4000);
}

function choose(id: string): void {
  if (props.disabled) return;
  const multi = props.step.check?.multi;
  picked.value = multi
    ? picked.value.includes(id)
      ? picked.value.filter((p) => p !== id)
      : [...picked.value, id]
    : [id];
  emitAnswer();
}

watch(
  () => props.step.id,
  () => {
    now.value = 0;
    seen.value = 1;
    picked.value = [];
    shown.value = { ...(frames.value[0]?.values ?? {}) };
  },
);

if (!props.modelValue) emitAnswer();

onBeforeUnmount(() => {
  if (tween) cancelAnimationFrame(tween);
  if (timer) window.clearTimeout(timer);
});
</script>

<template>
  <div class="vstep" data-test="pbl-explain">
    <ScenePlayer
      ref="player"
      :model="step.model ?? ''"
      :spec="step.spec"
      :fixed="step.fixed"
      :overrides="shown"
      :layers="frame?.layers ?? []"
      :show-controls="false"
    />
    <div class="vstep__caption" aria-live="polite" data-test="pbl-explain-caption">
      <AiMarkdown :key="now" :text="frame?.caption_md ?? ''" />
    </div>
    <div class="vstep__bar">
      <button type="button" class="vstep__btn" :disabled="now === 0" data-test="pbl-explain-prev" @click="goto(now - 1)">
        ◀ 上一步
      </button>
      <button
        type="button"
        class="vstep__btn"
        :disabled="now + 1 >= frames.length"
        data-test="pbl-explain-next"
        @click="goto(now + 1)"
      >
        下一步 ▶
      </button>
      <button type="button" class="vstep__btn" :class="{ 'vstep__btn--on': auto }" @click="toggleAuto">
        {{ auto ? "暂停" : "自动播放" }}
      </button>
      <button type="button" class="vstep__btn" @click="player?.play?.()">↻ 重看这一帧</button>
      <span class="vstep__dots" aria-label="分镜进度">
        <button
          v-for="(_f, k) in frames"
          :key="k"
          type="button"
          class="vstep__dot"
          :class="{ 'vstep__dot--seen': k < seen, 'vstep__dot--now': k === now }"
          :aria-label="`第 ${k + 1} 帧`"
          :disabled="k >= seen"
          @click="goto(k)"
        />
      </span>
      <span class="vstep__note">第 {{ now + 1 }} / {{ frames.length }} 帧</span>
    </div>
    <fieldset v-if="step.check && allSeen" class="vstep__q" :disabled="disabled" data-test="pbl-explain-check">
      <legend>看完了，小问题</legend>
      <AiMarkdown :text="step.check.prompt_md" />
      <label
        v-for="o in step.check.options"
        :key="o.id"
        class="vstep__opt"
        :class="{ 'vstep__opt--on': picked.includes(o.id), 'vstep__opt--wrong': wrong?.includes(o.id) }"
      >
        <input
          :type="step.check.multi ? 'checkbox' : 'radio'"
          :name="`explain-${step.id}`"
          :checked="picked.includes(o.id)"
          @change="choose(o.id)"
        />
        <span>{{ o.text }}</span>
      </label>
    </fieldset>
    <p v-else-if="!allSeen" class="vstep__note">把 {{ frames.length }} 帧都看完，才能检查这一步。</p>
  </div>
</template>

<style scoped src="./steps.css"></style>
