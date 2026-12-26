<script setup lang="ts">
/**
 * 后台校样里的互动实验预览（v3.9.0）。
 *
 * 读编辑器里的三幕 JSON，把每个 `sim` 步按学生看到的样子画出来，作者可以亲手调、
 * 一键填入参考参数看是否达标。这里用的是浏览器预览模型，**正式判定仍以「校验」时服务器
 * 的结果为准**；预览只是让作者不用保存、发布、再去学生端走一遍就能看到效果。
 */
import { computed, onMounted, ref } from "vue";

import { listPblSimModels, type PblSimModel } from "@/api/adminPbl";
import type { SimAnswer, SimGoal, SimParam, StepFace } from "@/api/pbl";
import { toApiError } from "@/api/client";
import SimLab from "@/components/pbl/sim/SimLab.vue";
import { goalMet, SIM_MODELS, simValues } from "@/sim";

const props = defineProps<{ contentJson: string }>();

const OPS: Record<string, string> = { "<=": "不超过", ">=": "不低于", "<": "小于", ">": "大于" };

const catalog = ref<PblSimModel[]>([]);
const loadError = ref("");

onMounted(async () => {
  try {
    catalog.value = (await listPblSimModels()).items;
  } catch (err) {
    loadError.value = toApiError(err).message;
  }
});

type Raw = Record<string, unknown>;
const num = (v: unknown, fallback = 0): number => {
  const n = Number(v);
  return Number.isFinite(n) ? n : fallback;
};
const str = (v: unknown): string => (typeof v === "string" ? v : "");

interface Preview {
  key: string;
  title: string;
  face: StepFace | null;
  problem: string;
  reference: Record<string, number>;
}

/** 三幕 JSON 里的全部 sim 步；解析失败返回 null（编辑器自己会提示 JSON 错误）。 */
const steps = computed<Raw[] | null>(() => {
  try {
    const parsed = JSON.parse(props.contentJson) as { steps?: unknown };
    const list = Array.isArray(parsed?.steps) ? (parsed.steps as unknown[]) : [];
    return list.filter((s): s is Raw => !!s && typeof s === "object" && (s as Raw).kind === "sim");
  } catch {
    return null;
  }
});

function buildFace(raw: Raw, index: number): Preview {
  const id = str(raw.id) || `sim${index + 1}`;
  const title = str(raw.title) || id;
  const model = catalog.value.find((m) => m.id === raw.model);
  const reference = Object.fromEntries(
    Object.entries((raw.reference as Raw) ?? {}).map(([k, v]) => [k, num(v)]),
  );
  if (!model || !SIM_MODELS[model.id]) {
    return {
      key: id,
      title,
      face: null,
      problem: `模型「${str(raw.model) || "（没写）"}」未注册。可用：${catalog.value.map((m) => m.id).join(" / ")}`,
      reference,
    };
  }
  const params: SimParam[] = (Array.isArray(raw.params) ? (raw.params as Raw[]) : []).flatMap((p) => {
    const spec = model.inputs.find((i) => i.id === p?.id);
    if (!spec) return [];
    const min = num(p.min, spec.low);
    const max = num(p.max, spec.high);
    return [
      {
        id: spec.id,
        label: str(p.label) || spec.label,
        unit: str(p.unit) || spec.unit,
        min,
        max,
        step: num(p.step, (max - min) / 100) || (max - min) / 100,
        start: num(p.start, spec.default),
      },
    ];
  });
  const goals: SimGoal[] = (Array.isArray(raw.goals) ? (raw.goals as Raw[]) : []).flatMap((g, k) => {
    const metric = model.metrics.find((m) => m.id === g?.metric);
    const op = str(g?.op) as SimGoal["op"];
    if (!metric || !OPS[op]) return [];
    const value = num(g.value);
    return [
      {
        id: str(g.id) || `g${k + 1}`,
        metric: metric.id,
        op,
        value,
        label: str(g.label) || `${metric.label}${OPS[op]} ${value}${metric.unit}`,
      },
    ];
  });
  const fixed = Object.fromEntries(Object.entries((raw.fixed as Raw) ?? {}).map(([k, v]) => [k, num(v)]));
  const problem = !params.length
    ? "没有可调的量（params 为空，或 id 不是这个模型的输入）。"
    : !goals.length
      ? "没有可用的达标条件（goals 为空，或 metric / op 写错）。"
      : "";
  return {
    key: id,
    title,
    reference,
    problem,
    face: problem
      ? null
      : {
          id,
          kind: "sim",
          title,
          prompt_md: str(raw.prompt_md),
          block_title: "",
          hint_levels: 0,
          model: model.id,
          fixed,
          params,
          goals,
          metrics: model.metrics,
          min_trials: Math.max(1, Math.round(num(raw.min_trials, 1))),
        },
  };
}

const previews = computed<Preview[]>(() => (steps.value ?? []).map(buildFace));

/** 本地自检：起始参数应当不达标，参考参数应当达标（与服务器校验同一规则）。 */
function check(face: StepFace, chosen: Record<string, number>): boolean {
  const model = SIM_MODELS[face.model ?? ""];
  const metrics = model.run(simValues(face.model ?? "", face.fixed, chosen)).metrics;
  return (face.goals ?? []).every((g) => goalMet(g.op, metrics[g.metric] ?? NaN, g.value));
}
function startOf(face: StepFace): Record<string, number> {
  return Object.fromEntries((face.params ?? []).map((p) => [p.id, p.start]));
}

/** 每个实验当前加载哪一组参数：remount 计数让 SimLab 重新读取。 */
const loaded = ref<Record<string, { answer: SimAnswer | null; n: number }>>({});
function load(p: Preview, which: "start" | "reference"): void {
  const prev = loaded.value[p.key]?.n ?? 0;
  const answer: SimAnswer | null =
    which === "start" ? null : { values: { ...p.reference }, trials: 0, log: [] };
  loaded.value = { ...loaded.value, [p.key]: { answer, n: prev + 1 } };
}
</script>

<template>
  <div class="pblx-simprev" data-test="pbl-sim-preview">
    <p v-if="loadError" class="pblx-notice pblx-notice--error" role="alert">模型目录没有加载：{{ loadError }}</p>
    <p v-else-if="steps === null" class="pblx-muted">三幕 JSON 还不能解析，改好后这里会显示互动实验。</p>
    <p v-else-if="!previews.length" class="pblx-muted">这个微项目没有互动实验（kind 为 sim 的步骤）。</p>
    <p v-else class="pblx-muted">
      下面是学生看到的实验台，可以直接调。预览用浏览器模型；正式判定以「校验」时服务器的结果为准。
    </p>

    <article v-for="p in previews" :key="p.key" class="pblx-simprev__item" :data-test="`pbl-sim-preview-${p.key}`">
      <header class="pblx-simprev__head">
        <strong>{{ p.key }} · {{ p.title }}</strong>
        <template v-if="p.face">
          <span
            class="pblx-badge"
            :class="check(p.face, startOf(p.face)) ? 'pblx-badge--bad' : 'pblx-badge--project'"
            data-test="pbl-sim-preview-start"
          >
            起始参数{{ check(p.face, startOf(p.face)) ? "已达标（学生不动手就能过）" : "未达标 ✓" }}
          </span>
          <span
            class="pblx-badge"
            :class="check(p.face, p.reference) ? 'pblx-badge--project' : 'pblx-badge--bad'"
            data-test="pbl-sim-preview-reference"
          >
            参考参数{{ check(p.face, p.reference) ? "达标 ✓" : "未达标（题目做不出来）" }}
          </span>
        </template>
      </header>
      <p v-if="p.problem" class="pblx-notice pblx-notice--warning">{{ p.problem }}</p>
      <template v-else-if="p.face">
        <div class="pblx-actions">
          <button type="button" class="pblx-btn" data-test="pbl-sim-preview-load-ref" @click="load(p, 'reference')">
            填入参考参数
          </button>
          <button type="button" class="pblx-btn pblx-btn--ghost" @click="load(p, 'start')">回到起始参数</button>
        </div>
        <SimLab
          :key="`${p.key}-${loaded[p.key]?.n ?? 0}-${JSON.stringify(p.face)}`"
          :step="p.face"
          :model-value="loaded[p.key]?.answer ?? null"
        />
      </template>
    </article>
  </div>
</template>

<style scoped>
.pblx-simprev {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.pblx-simprev__item {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 10px;
  border-top: 1px dashed var(--c-border);
}
.pblx-simprev__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
</style>
