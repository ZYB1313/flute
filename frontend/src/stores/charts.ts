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
  interactive_html: "可交互模块",
  own_html: "自己写的模块",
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

/** The server may already include a refund note; never append it twice. */
function refundMessage(text: string, refunded: boolean): string {
  if (!refunded || text.includes("已退回")) return text;
  return `${text}（Credits 已退回）`;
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

  /**
   * Load price/kind/trial metadata. `force` refetches even when cached, while
   * an in-flight request is always shared so forced refreshes cannot pile up.
   */
  async function loadMeta(force = false): Promise<void> {
    if (meta.value && !force) return;
    if (metaPromise) return metaPromise;
    metaLoading.value = true;
    metaPromise = fetchChartMeta()
      .then((value) => {
        meta.value = value;
      })
      .catch(() => {
        // Keep the last known metadata if a background refresh fails; the
        // initial load simply stays null so the card can explain the failure.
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
  }): Promise<ChartData | null> {
    await loadMeta();
    const open = input.kind === "interactive_html" ? meta.value?.interactive?.enabled : meta.value?.enabled;
    if (!open) return null;
    let made: ChartData | null = null;
    const sourceKey = chartSourceKey(input.kind, input.question, input.answer);
    if (isGenerating(sourceKey)) return null;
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
          made = chart;
          current.status = "success";
          current.chartId = chart.id;
          current.title = chart.title;
          current.kindLabel = chart.kind_label;
          current.message = "生图完成，点击查看互动图解";
          notifyCreditsChanged();
        } else if (event.type === "error") {
          current.status = "error";
          current.message = refundMessage(event.text, event.refunded);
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
      // Generation (including failures/refunds) can change trial quota and
      // credits; always pull the server's latest view after it settles.
      await loadMeta(true);
    }
    return made;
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
