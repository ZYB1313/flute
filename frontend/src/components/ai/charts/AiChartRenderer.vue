<script setup lang="ts">
import { computed } from "vue";

import type {
  ChartKind,
  ChartSpec,
  ComparisonSpec,
  ConceptMapSpec,
  FlowchartSpec,
  FunctionPlotSpec,
  GeometrySpec,
  HtmlSpec,
} from "@/api/charts";

import HtmlModule from "@/components/notes/HtmlModule.vue";

import ComparisonTableChart from "./ComparisonTableChart.vue";
import ConceptMapChart from "./ConceptMapChart.vue";
import FlowchartChart from "./FlowchartChart.vue";
import FunctionPlotChart from "./FunctionPlotChart.vue";
import GeometryChart from "./GeometryChart.vue";

const props = defineProps<{
  kind: ChartKind;
  spec: ChartSpec;
  mini?: boolean;
  embedded?: boolean;
}>();

const LABELS: Record<ChartKind, string> = {
  concept_map: "概念关系图",
  comparison_table: "对比表",
  flowchart: "分步流程图",
  function_plot: "参数 / 函数图像",
  geometry: "几何探索",
  interactive_html: "可交互模块",
  own_html: "自己写的模块",
};

const title = computed(() => ("title" in props.spec ? props.spec.title : LABELS[props.kind]));
const summary = computed(() => ("summary" in props.spec ? props.spec.summary : ""));
const conceptSpec = computed(() => props.spec as ConceptMapSpec);
const comparisonSpec = computed(() => props.spec as ComparisonSpec);
const flowchartSpec = computed(() => props.spec as FlowchartSpec);
const functionSpec = computed(() => props.spec as FunctionPlotSpec);
const htmlSpec = computed(() => props.spec as HtmlSpec);
const geometrySpec = computed(() => props.spec as GeometrySpec);
</script>

<template>
  <article
    class="aic"
    :class="[`aic--${kind}`, { 'aic--mini': mini }]"
    :aria-label="mini ? `${title} 缩略图` : undefined"
  >
    <header v-if="!mini && !embedded" class="aic__head">
      <span class="aic__kind">{{ LABELS[kind] }}</span>
      <h3 class="aic__title">{{ title }}</h3>
      <p v-if="summary" class="aic__summary">{{ summary }}</p>
    </header>
    <p v-if="embedded && !mini && summary" class="aic__embedded-summary">{{ summary }}</p>
    <div class="aic__body">
      <ConceptMapChart v-if="kind === 'concept_map'" :spec="conceptSpec" :mini="mini" />
      <ComparisonTableChart
        v-else-if="kind === 'comparison_table'"
        :spec="comparisonSpec"
        :mini="mini"
      />
      <FlowchartChart
        v-else-if="kind === 'flowchart'"
        :spec="flowchartSpec"
        :mini="mini"
      />
      <FunctionPlotChart
        v-else-if="kind === 'function_plot'"
        :spec="functionSpec"
        :mini="mini"
      />
      <template v-else-if="kind === 'interactive_html' || kind === 'own_html'">
        <p v-if="mini" class="aic__html-mini">互动模块，打开后运行</p>
        <HtmlModule v-else :html="htmlSpec.html" :title="title" />
      </template>
      <GeometryChart v-else :spec="geometrySpec" :mini="mini" />
    </div>
  </article>
</template>

<style scoped>
.aic {
  container-type: inline-size;
  width: 100%;
  min-width: 0;
  padding: 16px;
  border: 1px solid var(--c-border);
  border-radius: 18px;
  background:
    linear-gradient(145deg, color-mix(in srgb, var(--c-accent) 5%, transparent), transparent 38%),
    var(--c-bg-elev);
  box-shadow: 0 8px 26px rgb(15 25 45 / 7%);
}

.aic__head {
  margin-bottom: 12px;
}

.aic__kind {
  display: inline-flex;
  align-items: center;
  min-height: 22px;
  padding: 1px 9px;
  border: 1px solid color-mix(in srgb, var(--c-accent) 30%, transparent);
  border-radius: 999px;
  background: var(--c-accent-soft);
  color: var(--c-accent);
  font-size: 11px;
  font-weight: 650;
  letter-spacing: 0.04em;
}

.aic__title {
  margin: 8px 0 0;
  color: var(--c-text);
  font-size: clamp(16px, 2.8cqi, 20px);
  font-weight: 680;
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.aic__summary {
  margin: 5px 0 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.aic__body {
  min-width: 0;
}

.aic__html-mini {
  display: grid;
  height: 100%;
  min-height: 90px;
  margin: 0;
  place-items: center;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.aic__embedded-summary {
  margin: 0 3px 12px;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.aic--mini {
  padding: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
  box-shadow: none;
  overflow: hidden;
  pointer-events: none;
}

.aic--mini .aic__body {
  height: 100%;
}

@container (max-width: 360px) {
  .aic {
    padding: 12px;
    border-radius: 15px;
  }
}
</style>
