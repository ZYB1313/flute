<script setup lang="ts">
/**
 * 先算再验（v4.0.0）：只给数字框，提交前不预览；提交后用服务器的结果在画面里回放。
 */
import { computed } from "vue";

import type { StepFace } from "@/api/pbl";
import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import ScenePlayer from "@/components/pbl/sim/ScenePlayer.vue";

import CarriedNote from "./CarriedNote.vue";
import GoalList from "./GoalList.vue";

export interface CalcAnswer {
  values: Record<string, string>;
}

const props = defineProps<{
  step: StepFace;
  modelValue: CalcAnswer | null;
  replay?: Record<string, unknown> | null;
  wrong?: string[];
  disabled?: boolean;
}>();
const emit = defineEmits<{ "update:modelValue": [value: CalcAnswer] }>();

const values = computed(() => props.modelValue?.values ?? {});
const replayValues = computed(() => (props.replay?.values as Record<string, number> | undefined) ?? null);
const replayMetrics = computed(() => (props.replay?.metrics as Record<string, number> | undefined) ?? null);

function fill(id: string, event: Event): void {
  emit("update:modelValue", { values: { ...values.value, [id]: (event.target as HTMLInputElement).value } });
}
</script>

<template>
  <div class="vstep" data-test="pbl-calc-verify">
    <CarriedNote :items="step.carried" />
    <div v-if="step.formula_md" class="vstep__formula"><AiMarkdown :text="step.formula_md" /></div>
    <div class="vstep__fields">
      <label v-for="p in step.params ?? []" :key="p.id" class="vstep__field">
        <span>{{ p.label }}<small v-if="p.unit">（{{ p.unit }}）</small></span>
        <input
          type="text"
          inputmode="decimal"
          :value="values[p.id] ?? ''"
          :disabled="disabled"
          :placeholder="`${p.min} ~ ${p.max}`"
          :data-test="`pbl-calc-${p.id}`"
          @input="fill(p.id, $event)"
        />
      </label>
    </div>
    <section>
      <p class="vstep__note">达标条件（提交后由服务器把你的数带进模型跑）：</p>
      <GoalList :goals="step.goals ?? []" :metrics="replayMetrics" :specs="step.metrics" />
    </section>
    <ScenePlayer
      v-if="replayValues"
      :model="step.model ?? ''"
      :spec="step.spec"
      :fixed="step.fixed"
      :overrides="replayValues"
      :layers="step.layers ?? []"
      :goals="step.goals ?? []"
      autoplay
      data-test="pbl-calc-replay"
    />
    <p v-else class="vstep__note">先在纸上推导，再把算出的数填进来。这一步不能边调边看——要的是算，不是试。</p>
  </div>
</template>

<style scoped src="./steps.css"></style>
