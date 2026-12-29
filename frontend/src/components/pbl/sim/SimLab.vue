<script setup lang="ts">
/**
 * 互动实验台（v3.9.0）：画面 + 滑块 + 实时达标清单 + 回放 + 实验记录。
 *
 * 这里算出的结果只是预览，「检查这一步」时服务器会用同一套公式复算并裁决。
 * 每次松开滑块（或在画面上拖完）记一组实验，形成学生自己的探索记录；点记录可以回到那组参数。
 */
import { computed, onBeforeUnmount, ref, watch } from "vue";

import type { SimAnswer, SimGoal, StepFace } from "@/api/pbl";
import { goalMet, layerLabel, modelFor, type SimResult, type SimValues } from "@/sim";

import AiMarkdown from "@/components/ai/AiMarkdown.vue";
import CarriedNote from "@/components/pbl/steps/CarriedNote.vue";

import { sceneFor } from "./scenes";

const props = defineProps<{
  step: StepFace;
  modelValue: SimAnswer | null;
  /** 服务器判定没达到的目标 id。 */
  wrong?: string[];
  disabled?: boolean;
}>();
const emit = defineEmits<{ "update:modelValue": [value: SimAnswer] }>();

const LOG_LIMIT = 24;

const params = computed(() => props.step.params ?? []);
const goals = computed<SimGoal[]>(() => props.step.goals ?? []);
const needTrials = computed(() => props.step.min_trials ?? 1);
const scene = computed(() => sceneFor(props.step.model));

function startValues(): SimValues {
  return Object.fromEntries(params.value.map((p) => [p.id, p.start]));
}

const values = ref<SimValues>({ ...startValues(), ...(props.modelValue?.values ?? {}) });
const trials = ref(props.modelValue?.trials ?? 0);
const log = ref<SimAnswer["log"]>([...(props.modelValue?.log ?? [])]);

watch(
  () => props.step.id,
  () => {
    values.value = { ...startValues(), ...(props.modelValue?.values ?? {}) };
    trials.value = props.modelValue?.trials ?? 0;
    log.value = [...(props.modelValue?.log ?? [])];
    stop();
  },
);

const sim = computed(() => modelFor(props.step.model, props.step.spec));
const full = computed(() => ({ ...(sim.value?.defaults ?? {}), ...(props.step.fixed ?? {}), ...values.value }));
const result = computed<SimResult<unknown> | null>(() => (sim.value ? sim.value.run(full.value) : null));

/* v4.0.0：辅助线开关与「先想后调」。 */
const layersOn = ref<string[]>([]);
function toggleLayer(id: string): void {
  layersOn.value = layersOn.value.includes(id) ? layersOn.value.filter((l) => l !== id) : [...layersOn.value, id];
}
const intent = ref<string[]>([...(props.modelValue?.intent ?? [])]);
const needIntent = computed(() => !!props.step.intent && !intent.value.length);
const intentPicked = computed(() => props.step.intent?.options.find((o) => o.id === intent.value[0]) ?? null);
function pickIntent(id: string): void {
  if (props.disabled) return;
  intent.value = [id];
  emit("update:modelValue", {
    values: { ...values.value },
    trials: trials.value,
    log: [...log.value],
    intent: [id],
  });
}

function metricLabel(id: string): { label: string; unit: string } {
  const spec = props.step.metrics?.find((m) => m.id === id);
  return { label: spec?.label ?? id, unit: spec?.unit ?? "" };
}

function fmt(value: number | undefined): string {
  if (value === undefined || !Number.isFinite(value)) return "—";
  if (Math.abs(value - Math.round(value)) < 1e-9 && Math.abs(value) < 1e9) return String(Math.round(value));
  const digits = Math.abs(value) >= 100 ? 1 : Math.abs(value) >= 1 ? 2 : 3;
  return String(Number(value.toFixed(digits)));
}

function goalOk(goal: SimGoal, metrics: Record<string, number> | undefined): boolean {
  const v = metrics?.[goal.metric];
  return v !== undefined && goalMet(goal.op, v, goal.value);
}

const allOk = computed(() => goals.value.every((g) => goalOk(g, result.value?.metrics)));
const goalMetrics = computed(() => new Set(goals.value.map((g) => g.metric)));
const otherMetrics = computed(() =>
  (props.step.metrics ?? []).filter((m) => !goalMetrics.value.has(m.id)),
);

function publish(): void {
  emit("update:modelValue", {
    values: { ...values.value },
    trials: trials.value,
    log: [...log.value],
    ...(intent.value.length ? { intent: [...intent.value] } : {}),
  });
}

function set(id: string, raw: number): void {
  if (props.disabled) return;
  const spec = params.value.find((p) => p.id === id);
  if (!spec || !Number.isFinite(raw)) return;
  const snapped = Math.round((raw - spec.min) / spec.step) * spec.step + spec.min;
  const bounded = Math.min(spec.max, Math.max(spec.min, Number(snapped.toPrecision(12))));
  values.value = { ...values.value, [id]: bounded };
  publish();
}

/** 记一组实验：与上一组完全相同则不重复记。 */
function commit(): void {
  if (props.disabled) return;
  const last = log.value[log.value.length - 1];
  const same = last && params.value.every((p) => last.values[p.id] === values.value[p.id]);
  if (same) return;
  trials.value += 1;
  log.value = [...log.value, { values: { ...values.value }, ok: allOk.value }].slice(-LOG_LIMIT);
  publish();
}

function restore(entry: SimAnswer["log"][number]): void {
  if (props.disabled) return;
  values.value = { ...values.value, ...entry.values };
  publish();
}

function resetToStart(): void {
  values.value = startValues();
  publish();
}

function onRange(id: string, event: Event): void {
  set(id, Number((event.target as HTMLInputElement).value));
}

function onBox(id: string, event: Event): void {
  const input = event.target as HTMLInputElement;
  const value = Number(input.value.replace(/[，,]/g, "."));
  if (Number.isFinite(value)) {
    set(id, value);
    commit();
  }
  input.value = String(values.value[id]);
}

function decimals(step: number): number {
  const text = String(step);
  return text.includes(".") ? text.split(".")[1].length : 0;
}

/* ---------------- 回放 ---------------- */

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
  if (playing.value) {
    stop();
    return;
  }
  const seconds = Math.min(6, Math.max(1.2, scene.value.seconds(result.value, full.value)));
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

watch(values, () => {
  if (playing.value) stop();
});

onBeforeUnmount(stop);
</script>

<template>
  <div class="sim" :class="{ 'sim--done': disabled }" data-test="pbl-sim">
    <CarriedNote :items="step.carried" />
    <div class="sim__stage">
      <component
        :is="scene.component"
        v-if="scene && result"
        :values="full"
        :result="result"
        :playhead="playhead"
        :editable="!disabled"
        :goals="goals"
        :tunable="params.map((p) => p.id)"
        :layers="layersOn"
        :spec="step.spec"
        @set="set"
        @commit="commit"
      />
      <p v-else class="sim__missing">这个实验的画面暂时打不开，请刷新页面再试。</p>
      <div class="sim__playbar">
        <button type="button" class="sim__btn" data-test="pbl-sim-play" @click="play">
          {{ playing ? "■ 停止" : "▶ 回放过程" }}
        </button>
        <button v-if="!disabled" type="button" class="sim__btn sim__btn--ghost" @click="resetToStart">
          ↺ 回到起始参数
        </button>
        <span class="sim__note">画面是实时预览，提交后由服务器复算判定。</span>
      </div>
      <div v-if="(step.layers ?? []).length" class="sim__layers" aria-label="辅助线">
        <span>辅助线：</span>
        <button
          v-for="l in step.layers"
          :key="l"
          type="button"
          class="sim__btn sim__btn--ghost"
          :class="{ 'sim__btn--on': layersOn.includes(l) }"
          :aria-pressed="layersOn.includes(l)"
          :data-test="`pbl-layer-toggle-${l}`"
          @click="toggleLayer(l)"
        >
          {{ layerLabel(step.model ?? "", l) }}
        </button>
      </div>
    </div>

    <div class="sim__side">
      <section v-if="step.intent" class="sim__intent" aria-label="先想后调" data-test="pbl-sim-intent">
        <h4>先想一想</h4>
        <AiMarkdown :text="step.intent.prompt_md" />
        <label
          v-for="o in step.intent.options"
          :key="o.id"
          class="sim__intentopt"
          :class="{ 'sim__intentopt--on': intent.includes(o.id) }"
        >
          <input
            type="radio"
            :name="`intent-${step.id}`"
            :checked="intent.includes(o.id)"
            :disabled="disabled"
            :data-test="`pbl-sim-intent-${o.id}`"
            @change="pickIntent(o.id)"
          />
          <span>{{ o.text }}</span>
        </label>
        <p v-if="intentPicked?.feedback" class="sim__note" :class="intentPicked.good ? 'sim__ok' : 'sim__no'">
          {{ intentPicked.feedback }}
        </p>
      </section>
      <section class="sim__knobs" :class="{ 'sim__knobs--locked': needIntent }" aria-label="可调参数">
        <h4>动手调{{ needIntent ? "（先回答上面的小问题）" : "" }}</h4>
        <div v-for="p in params" :key="p.id" class="sim__knob">
          <label :for="`sim-${step.id}-${p.id}`">
            <span>{{ p.label }}</span>
            <span class="sim__box">
              <input
                type="text"
                inputmode="decimal"
                :value="values[p.id]"
                :disabled="disabled || needIntent"
                :aria-label="`${p.label} 数值`"
                :data-test="`pbl-sim-box-${p.id}`"
                @change="onBox(p.id, $event)"
                @keydown.enter.prevent="($event.target as HTMLInputElement).blur()"
              />
              <small v-if="p.unit">{{ p.unit }}</small>
            </span>
          </label>
          <input
            :id="`sim-${step.id}-${p.id}`"
            type="range"
            :min="p.min"
            :max="p.max"
            :step="p.step"
            :value="values[p.id]"
            :disabled="disabled || needIntent"
            :data-test="`pbl-sim-range-${p.id}`"
            @input="onRange(p.id, $event)"
            @change="commit"
          />
          <div class="sim__scale">
            <span>{{ Number(p.min.toFixed(decimals(p.step))) }}</span>
            <span>{{ Number(p.max.toFixed(decimals(p.step))) }}</span>
          </div>
        </div>
      </section>

      <section class="sim__goals" aria-live="polite" aria-label="达标情况">
        <h4>{{ allOk ? "全部达标 ✓" : "达标条件" }}</h4>
        <ul>
          <li
            v-for="g in goals"
            :key="g.id"
            :class="{
              'sim__goal--ok': goalOk(g, result?.metrics),
              'sim__goal--flag': wrong?.includes(g.id),
            }"
            :data-test="`pbl-sim-goal-${g.id}`"
          >
            <span class="sim__mark" aria-hidden="true">{{ goalOk(g, result?.metrics) ? "✓" : "✗" }}</span>
            <span class="sim__goaltext">{{ g.label }}</span>
            <strong>{{ fmt(result?.metrics[g.metric]) }}{{ metricLabel(g.metric).unit }}</strong>
          </li>
        </ul>
        <dl v-if="otherMetrics.length" class="sim__others">
          <div v-for="m in otherMetrics" :key="m.id">
            <dt>{{ m.label }}</dt>
            <dd>{{ fmt(result?.metrics[m.id]) }}{{ m.unit }}</dd>
          </div>
        </dl>
      </section>

      <section class="sim__log" aria-label="实验记录">
        <h4>
          实验记录
          <small :class="{ 'sim__need--met': trials >= needTrials }" data-test="pbl-sim-trials">
            已试 {{ trials }} 组{{ needTrials > 1 ? `，至少 ${needTrials} 组` : "" }}
          </small>
        </h4>
        <p v-if="!log.length" class="sim__note">每次松开滑块会自动记一组。</p>
        <ol v-else>
          <li v-for="(entry, i) in [...log].reverse().slice(0, 8)" :key="trials - i">
            <button
              type="button"
              class="sim__entry"
              :disabled="disabled"
              :title="disabled ? '' : '回到这组参数'"
              @click="restore(entry)"
            >
              <span class="sim__entryno">#{{ trials - i }}</span>
              <span class="sim__entryvals">
                {{ params.map((p) => `${p.label.replace(/\s.*$/, "")} ${fmt(entry.values[p.id])}`).join(" · ") }}
              </span>
              <span :class="entry.ok ? 'sim__ok' : 'sim__no'">{{ entry.ok ? "达标" : "未达标" }}</span>
            </button>
          </li>
        </ol>
      </section>
    </div>
  </div>
</template>

<style scoped>
.sim__layers {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}
.sim__btn--on {
  border-color: var(--c-accent) !important;
  color: var(--c-accent) !important;
}
.sim__intent {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--c-accent);
  border-radius: var(--r-md);
  font-size: var(--fs-sm);
}
.sim__intent h4,
.sim__intent p {
  margin: 0;
}
.sim__intentopt {
  display: flex;
  gap: 6px;
  align-items: flex-start;
  cursor: pointer;
}
.sim__intentopt--on {
  font-weight: 600;
}
.sim__knobs--locked {
  opacity: 0.55;
}
.sim {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  padding: var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  container-type: inline-size;
  box-shadow: var(--nm-raised);
}
.sim__stage {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  min-width: 0;
  container-type: inline-size;
}
.sim__playbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}
.sim__btn {
  padding: 5px 12px;
  border: 1px solid var(--c-accent);
  border-radius: var(--r-sm);
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-size: var(--fs-sm);
  cursor: pointer;
}
.sim__btn--ghost {
  border-color: var(--c-border-strong);
  background: transparent;
  color: var(--c-text-muted);
}
.sim__note {
  margin: 0;
  color: var(--c-text-faint);
  font-size: var(--fs-xs);
}
.sim__missing {
  color: var(--c-danger);
}
/* 画面在上、操作在下：课程页第三幕的栏宽只有六百来像素，左右并排会把曲线挤没。 */
.sim__side {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: var(--sp-3) var(--sp-4);
  min-width: 0;
}
.sim__log {
  grid-column: 1 / -1;
}
@container (max-width: 520px) {
  .sim__side {
    grid-template-columns: minmax(0, 1fr);
  }
}
.sim__side h4 {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-sm);
}
.sim__knob {
  margin-bottom: var(--sp-3);
}
.sim__knob label {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: var(--sp-2);
  font-size: var(--fs-sm);
}
.sim__box {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.sim__box input {
  width: 74px;
  padding: 2px 6px;
  border: 1px solid var(--c-border-strong);
  border-radius: var(--r-sm);
  background: var(--c-bg);
  color: var(--c-text);
  font-variant-numeric: tabular-nums;
  text-align: right;
}
.sim__box small {
  color: var(--c-text-muted);
}
.sim__knob input[type="range"] {
  width: 100%;
  margin: 6px 0 0;
  accent-color: var(--c-accent);
}
.sim__scale {
  display: flex;
  justify-content: space-between;
  color: var(--c-text-faint);
  font-size: 11px;
}
.sim__goals ul {
  margin: 0;
  padding: 0;
  list-style: none;
}
.sim__goals li {
  display: grid;
  grid-template-columns: 18px 1fr auto;
  align-items: center;
  gap: 6px;
  padding: 5px 8px;
  margin-bottom: 4px;
  border-radius: var(--r-sm);
  background: var(--co-danger-bg);
  color: var(--co-danger-title);
  font-size: var(--fs-sm);
}
.sim__goals li.sim__goal--ok {
  background: var(--co-answer-bg);
  color: var(--co-answer-title);
}
.sim__goals li.sim__goal--flag:not(.sim__goal--ok) {
  outline: 2px solid var(--co-danger-edge);
}
.sim__goals strong {
  font-variant-numeric: tabular-nums;
}
.sim__mark {
  font-weight: 700;
}
.sim__others {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 2px 10px;
  margin: var(--sp-2) 0 0;
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
}
.sim__others div {
  display: flex;
  justify-content: space-between;
  gap: 6px;
}
.sim__others dd {
  margin: 0;
  font-variant-numeric: tabular-nums;
}
.sim__log small {
  color: var(--c-warning);
  font-weight: 400;
}
.sim__log small.sim__need--met {
  color: var(--c-success);
}
.sim__log ol {
  margin: 0;
  padding: 0;
  list-style: none;
}
.sim__entry {
  display: grid;
  grid-template-columns: 30px 1fr auto;
  gap: 6px;
  width: 100%;
  padding: 3px 6px;
  border: 0;
  border-radius: var(--r-sm);
  background: transparent;
  color: var(--c-text);
  font-size: var(--fs-xs);
  text-align: left;
  cursor: pointer;
}
.sim__entry:hover:not(:disabled) {
  background: var(--c-bg-hover);
}
.sim__entry:disabled {
  cursor: default;
}
.sim__entryno {
  color: var(--c-text-faint);
}
.sim__entryvals {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.sim__ok {
  color: var(--c-success);
}
.sim__no {
  color: var(--c-text-faint);
}
</style>
