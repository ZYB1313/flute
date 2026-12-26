<script setup lang="ts">
/** 故障诊断（v4.0.0）：回放出毛病的配置 → 选原因 → 选修法；修法由服务器复算是否真的修好。 */
import { computed, ref } from "vue";

import type { StepFace } from "@/api/pbl";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import ScenePlayer from "@/components/pbl/sim/ScenePlayer.vue";
import { layerLabel } from "@/sim";

import CarriedNote from "./CarriedNote.vue";
import GoalList from "./GoalList.vue";

export interface DiagnoseAnswer {
  cause: string[];
  fix: string[];
}

const props = defineProps<{
  step: StepFace;
  modelValue: DiagnoseAnswer | null;
  replay?: Record<string, unknown> | null;
  wrong?: string[];
  disabled?: boolean;
}>();
const emit = defineEmits<{ "update:modelValue": [value: DiagnoseAnswer] }>();

const answer = computed<DiagnoseAnswer>(() => props.modelValue ?? { cause: [], fix: [] });
const layersOn = ref<string[]>([]);
const replayValues = computed(() => (props.replay?.values as Record<string, number> | undefined) ?? null);
const replayMetrics = computed(() => (props.replay?.metrics as Record<string, number> | undefined) ?? null);

function pick(key: "cause" | "fix", id: string): void {
  emit("update:modelValue", { ...answer.value, [key]: [id] });
}

function toggle(layer: string): void {
  layersOn.value = layersOn.value.includes(layer)
    ? layersOn.value.filter((l) => l !== layer)
    : [...layersOn.value, layer];
}
</script>

<template>
  <div class="vstep" data-test="pbl-diagnose">
    <CarriedNote :items="step.carried" />
    <p class="vstep__note">出毛病的配置回放：</p>
    <ScenePlayer
      :model="step.model ?? ''"
      :spec="step.spec"
      :fixed="step.fixed"
      :layers="layersOn"
      :goals="step.goals ?? []"
    >
      <template #bar>
        <span v-if="(step.layers ?? []).length" class="vstep__layers">
          辅助线：
          <button
            v-for="l in step.layers"
            :key="l"
            type="button"
            class="vstep__btn"
            :class="{ 'vstep__btn--on': layersOn.includes(l) }"
            :data-test="`pbl-layer-toggle-${l}`"
            @click="toggle(l)"
          >
            {{ layerLabel(step.model ?? "", l) }}
          </button>
        </span>
      </template>
    </ScenePlayer>
    <p class="vstep__note">修好的标准：</p>
    <GoalList :goals="step.goals ?? []" :metrics="replayMetrics" :specs="step.metrics" />
    <fieldset class="vstep__q" :disabled="disabled">
      <legend>① 原因</legend>
      <AiMarkdown :text="step.cause_prompt ?? ''" />
      <label
        v-for="o in step.causes ?? []"
        :key="o.id"
        class="vstep__opt"
        :class="{ 'vstep__opt--on': answer.cause.includes(o.id), 'vstep__opt--wrong': wrong?.includes(o.id) }"
      >
        <input type="radio" :name="`cause-${step.id}`" :checked="answer.cause.includes(o.id)" @change="pick('cause', o.id)" />
        <span>{{ o.text }}</span>
      </label>
    </fieldset>
    <fieldset class="vstep__q" :disabled="disabled">
      <legend>② 修法</legend>
      <AiMarkdown :text="step.fix_prompt ?? ''" />
      <label
        v-for="o in step.fixes ?? []"
        :key="o.id"
        class="vstep__opt"
        :class="{ 'vstep__opt--on': answer.fix.includes(o.id), 'vstep__opt--wrong': wrong?.includes(o.id) }"
      >
        <input type="radio" :name="`fix-${step.id}`" :checked="answer.fix.includes(o.id)" @change="pick('fix', o.id)" />
        <span>{{ o.text }}</span>
      </label>
    </fieldset>
    <template v-if="replayValues">
      <p class="vstep__note">按你选的修法，服务器重新跑出来的样子：</p>
      <ScenePlayer
        :model="step.model ?? ''"
        :spec="step.spec"
        :fixed="replayValues"
        :layers="layersOn"
        :goals="step.goals ?? []"
        autoplay
        data-test="pbl-diagnose-replay"
      />
    </template>
  </div>
</template>

<style scoped src="./steps.css"></style>
