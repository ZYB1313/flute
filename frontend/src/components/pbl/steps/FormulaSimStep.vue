<script setup lang="ts">
/**
 * 写公式驱动模型（v4.0.0）：学生写的式子替换模型的一部分（如云台控制律 u），在几种工况下都要
 * 达标。输入框下方实时显示解析结果（KaTeX）或中文错误；提交后用服务器结果回放每个工况。
 */
import { computed, ref } from "vue";

import type { StepFace } from "@/api/pbl";
import ScenePlayer from "@/components/pbl/sim/ScenePlayer.vue";
import { renderTex } from "@/composables/tex";
import { hookFrom, previewExpr } from "@/sim";

import GoalList from "./GoalList.vue";

export interface FormulaSimAnswer {
  exprs: string[];
}

const props = defineProps<{
  step: StepFace;
  modelValue: FormulaSimAnswer | null;
  replay?: Record<string, unknown> | null;
  wrong?: string[];
  disabled?: boolean;
}>();
const emit = defineEmits<{ "update:modelValue": [value: FormulaSimAnswer] }>();

const outputs = computed(() => props.step.outputs ?? ["u"]);
const names = computed(() => (props.step.variables ?? []).map((v) => v.name));
const exprs = computed(() => props.modelValue?.exprs ?? outputs.value.map(() => ""));
const focus = ref(0);
const inputs = ref<HTMLInputElement[]>([]);
const caseNow = ref(0);

const previews = computed(() =>
  exprs.value.map((t) => {
    const p = previewExpr(t, names.value);
    return {
      error: p.error,
      html: p.latex ? renderTex(p.latex, { throwOnError: false, output: "html", strict: false, trust: false }) : "",
    };
  }),
);
const rows = computed(
  () =>
    (props.replay?.cases as { id: string; label: string; metrics: Record<string, number>; failed: boolean }[] | undefined) ??
    null,
);
const hooks = computed(() => {
  if (!rows.value || !props.step.hook) return undefined;
  const { hook } = hookFrom(exprs.value, names.value);
  return hook ? { [props.step.hook]: hook } : undefined;
});
const chosenCase = computed(() => (props.step.cases ?? [])[caseNow.value]);

function setExpr(i: number, value: string): void {
  const next = [...exprs.value];
  next[i] = value;
  emit("update:modelValue", { exprs: next });
}

function insert(token: string): void {
  if (props.disabled) return;
  const i = focus.value;
  const el = inputs.value[i];
  const text = exprs.value[i] ?? "";
  const at = el?.selectionStart ?? text.length;
  const end = el?.selectionEnd ?? at;
  setExpr(i, text.slice(0, at) + token + text.slice(end));
  requestAnimationFrame(() => {
    el?.focus();
    el?.setSelectionRange(at + token.length, at + token.length);
  });
}

const OPS = ["+", "-", "*", "/", "^", "(", ")"];
</script>

<template>
  <div class="vstep" data-test="pbl-formula-sim">
    <p class="vstep__note">{{ step.hook_label }}。能用的变量：</p>
    <div class="vstep__bar" role="toolbar" aria-label="插入变量和符号">
      <button
        v-for="v in step.variables ?? []"
        :key="v.name"
        type="button"
        class="vstep__btn"
        :title="v.label"
        :disabled="disabled"
        :data-test="`pbl-formula-var-${v.name}`"
        @click="insert(v.name)"
      >
        {{ v.name }}<small class="vstep__note">　{{ v.label }}</small>
      </button>
    </div>
    <div class="vstep__bar">
      <button v-for="op in OPS" :key="op" type="button" class="vstep__btn" :disabled="disabled" @click="insert(op)">
        {{ op }}
      </button>
    </div>
    <div v-for="(name, i) in outputs" :key="name" class="vstep__field">
      <span>{{ outputs.length > 1 ? `${name} =` : step.prefix || `${name} =` }}</span>
      <input
        ref="inputs"
        type="text"
        spellcheck="false"
        autocomplete="off"
        :value="exprs[i]"
        :disabled="disabled"
        :placeholder="'例如 kp*e'"
        :data-test="`pbl-formula-input-${i}`"
        @focus="focus = i"
        @input="setExpr(i, ($event.target as HTMLInputElement).value)"
      />
      <div class="vstep__preview" aria-live="polite">
        <span v-if="previews[i].error" class="vstep__error">{{ previews[i].error }}</span>
        <!-- eslint-disable-next-line vue/no-v-html -- KaTeX 输出，来自本地解析的语法树 -->
        <span v-else v-html="previews[i].html" />
      </div>
    </div>
    <section>
      <p class="vstep__note">你的式子要在这些工况下都达标（提交后由服务器逐个跑）：</p>
      <div v-for="(c, k) in step.cases ?? []" :key="c.id" class="vstep__q">
        <strong>{{ c.label }}</strong>
        <GoalList
          :goals="c.goals"
          :metrics="rows ? rows[k]?.metrics : null"
          :specs="step.metrics"
        />
        <p v-if="rows && rows[k]?.failed" class="vstep__error">这个工况下你的式子算不出数。</p>
      </div>
    </section>
    <template v-if="rows && hooks && chosenCase">
      <div class="vstep__bar">
        <span class="vstep__note">回放工况：</span>
        <button
          v-for="(c, k) in step.cases ?? []"
          :key="c.id"
          type="button"
          class="vstep__btn"
          :class="{ 'vstep__btn--on': k === caseNow }"
          @click="caseNow = k"
        >
          {{ c.label }}
        </button>
      </div>
      <ScenePlayer
        :model="step.model ?? ''"
        :spec="step.spec"
        :fixed="{ ...step.fixed, ...chosenCase.fixed }"
        :hooks="hooks"
        :layers="step.layers ?? []"
        :goals="chosenCase.goals"
        autoplay
        data-test="pbl-formula-replay"
      />
    </template>
  </div>
</template>

<style scoped src="./steps.css"></style>
