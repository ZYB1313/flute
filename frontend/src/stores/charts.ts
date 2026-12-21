/**
 * AI charts: price metadata, background generation and persistent bubble notices.
 *
 * A generation lives here rather than in a message component: navigating away
 * from the note must not abort it. Completed notices stay until the learner
 * dismisses them or opens the saved chart.
 */
import { defineStore } from "pinia";
import { computed, ref } from "vue";

import {
  fetchChartMeta,
  streamCreateChart,
  type ChartData,
  type ChartKind,
  type ChartMeta,
} from "@/api/charts";
import { toApiError } from "@/api/client";

export interface ChartNotice {
  key: string;
  sourceKey: string;
  kind: ChartKind;
  kindLabel: string;
  status: "generating" | "success" | "error";
  message: string;
  chartId: string | null;
  title: string;
}

const KIND_LABELS: Record<ChartKind, string> = {
  concept_map: "概念关系图",
  comparison_table: "对比表",
  flowchart: "分步流程图",
  function_plot: "参数 / 函数图像",
  geometry: "几何探索",
};

/** Stable-enough identity for "this kind is already being made from this answer". */
export function chartSourceKey(kind: ChartKind, question: string, answer: string): string {
  const source = `${question}\u001f${answer}`;
  let hash = 2166136261;
  for (let i = 0; i < source.length; i += 1) {
    hash ^= source.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return `${kind}:${source.length}:${(hash >>> 0).toString(16)}`;
}

function notifyCreditsChanged(): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent("flute:credits-changed"));
  }
}

export const useChartStore = defineStore("charts", () => {
  const meta = ref<ChartMeta | null>(null);
  const metaLoading = ref(false);
  const notices = ref<ChartNotice[]>([]);
  const controllers = new Map<string, AbortController>();
  let metaPromise: Promise<void> | null = null;
  let sequence = 0;

  const price = computed(() => meta.value?.price ?? 0);
  const enabled = computed(() => meta.value?.enabled === true);

  async function loadMeta(): Promise<void> {
    if (meta.value) return;
    if (metaPromise) return metaPromise;
    metaLoading.value = true;
    metaPromise = fetchChartMeta()
      .then((value) => {
        meta.value = value;
      })
      .catch(() => {
        meta.value = null;
      })
      .finally(() => {
        metaPromise = null;
        metaLoading.value = false;
      });
    return metaPromise;
  }

  function isGenerating(sourceKey: string): boolean {
    return notices.value.some(
      (notice) => notice.status === "generating" && notice.sourceKey === sourceKey,
    );
  }

  function dismissNotice(key: string): void {
    controllers.get(key)?.abort();
    controllers.delete(key);
    notices.value = notices.value.filter((notice) => notice.key !== key);
  }

  async function generate(input: {
    kind: ChartKind;
    question: string;
    answer: string;
  }): Promise<void> {
    await loadMeta();
    if (!meta.value?.enabled) return;
    const sourceKey = chartSourceKey(input.kind, input.question, input.answer);
    if (isGenerating(sourceKey)) return;
    sequence += 1;
    const key = `chart-${Date.now()}-${sequence}`;
    const notice: ChartNotice = {
      key,
      sourceKey,
      kind: input.kind,
      kindLabel: KIND_LABELS[input.kind],
      status: "generating",
      message: "正在生图，可继续阅读，完成后会在这里通知你",
      chartId: null,
      title: KIND_LABELS[input.kind],
    };
    notices.value.push(notice);
    const controller = new AbortController();
    controllers.set(key, controller);
    const find = (): ChartNotice | undefined => notices.value.find((item) => item.key === key);
    try {
      for await (const event of streamCreateChart({
        kind: input.kind,
        question: input.question,
        answer_markdown: input.answer,
        signal: controller.signal,
      })) {
        const current = find();
        if (!current) break;
        if (event.type === "status") {
          current.chartId = event.chartId;
        } else if (event.type === "progress") {
          current.message = event.text;
        } else if (event.type === "queued") {
          current.message =
            event.position === null
              ? "正在排队生图…"
              : `前面还有约 ${event.position} 个请求，请稍候…`;
        } else if (event.type === "done") {
          const chart: ChartData = event.chart;
          current.status = "success";
          current.chartId = chart.id;
          current.title = chart.title;
          current.kindLabel = chart.kind_label;
          current.message = "生图完成，点击查看互动图解";
          notifyCreditsChanged();
        } else if (event.type === "error") {
          current.status = "error";
          current.message = event.refunded ? `${event.text}（Credits 已退回）` : event.text;
          notifyCreditsChanged();
        }
      }
      const current = find();
      if (current?.status === "generating") {
        current.status = "error";
        current.message = "连接中断，未能确认生图结果；未完成的生成会自动退回 Credits";
        notifyCreditsChanged();
      }
    } catch (err) {
      const current = find();
      if (current) {
        if (controller.signal.aborted) {
          current.status = "error";
          current.message = "已停止等待，未完成的生成会自动退回 Credits";
        } else {
          const message = toApiError(err).message;
          current.status = "error";
          current.message = `${message}`;
        }
        notifyCreditsChanged();
      }
    } finally {
      controllers.delete(key);
    }
  }

  function reset(): void {
    for (const controller of controllers.values()) controller.abort();
    controllers.clear();
    notices.value = [];
  }

  return {
    meta,
    metaLoading,
    notices,
    price,
    enabled,
    loadMeta,
    isGenerating,
    generate,
    dismissNotice,
    reset,
  };
});
