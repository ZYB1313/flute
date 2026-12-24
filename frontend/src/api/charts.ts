/** Account-owned interactive learning charts (backend: /api/v1/ai/charts). */

import { BASE_URL, apiGet, apiPost } from "./client";
import { errorFromResponse, fetchSseWithRefresh } from "./aiStream";

export type ChartKind =
  | "concept_map"
  | "comparison_table"
  | "flowchart"
  | "function_plot"
  | "geometry"
  /** AI 写的 / 自己写的 HTML 模块，只在沙箱里运行。 */
  | "interactive_html"
  | "own_html";

export interface ChartKindOption {
  value: ChartKind;
  label: string;
}

export interface ChartTrial {
  limit: number;
  used: number;
  remaining: number;
}

export interface ChartMeta {
  enabled: boolean;
  price: number;
  kinds: ChartKindOption[];
  /** Lifetime AI-chart allowance for trial accounts; null for activated accounts. */
  trial: ChartTrial | null;
  /** 可交互模块单独定价；旧后端没有。 */
  interactive?: { enabled: boolean; price: number };
}

export interface ChartSummary {
  id: string;
  kind: ChartKind;
  kind_label: string;
  title: string;
  status: "generating" | "ready" | "failed";
  credits_cost: number;
  created_at: string | null;
  completed_at: string | null;
}

export interface ConceptMapSpec {
  title: string;
  summary: string;
  nodes: { id: string; label: string; detail: string }[];
  edges: { from: string; to: string; label: string }[];
}

export interface ComparisonSpec {
  title: string;
  summary: string;
  columns: string[];
  rows: { label: string; cells: string[] }[];
}

export interface FlowchartSpec {
  title: string;
  summary: string;
  steps: { title: string; detail: string; tip: string }[];
}

export interface FunctionPlotSpec {
  title: string;
  summary: string;
  expression: string;
  formula: string;
  x_label: string;
  y_label: string;
  x_min: number;
  x_max: number;
  y_min: number;
  y_max: number;
  parameter: {
    symbol: string;
    min: number;
    max: number;
    step: number;
    default: number;
  } | null;
  frames: { value: number | null; segments: [number, number][][] }[];
  marks: { x: number; label: string }[];
}

export interface GeometryElement {
  id: string;
  type: "point" | "segment" | "circle" | "polygon" | "angle";
  label: string;
  detail: string;
  x?: number;
  y?: number;
  from?: string;
  to?: string;
  dashed?: boolean;
  cx?: number;
  cy?: number;
  r?: number;
  points?: string[];
  vertex?: string;
}

export interface GeometrySpec {
  title: string;
  summary: string;
  elements: GeometryElement[];
  steps: { title: string; text: string; element_ids: string[] }[];
}

export interface HtmlSpec {
  title: string;
  html: string;
}

export type ChartSpec =
  | HtmlSpec
  | ConceptMapSpec
  | ComparisonSpec
  | FlowchartSpec
  | FunctionPlotSpec
  | GeometrySpec;

export interface ChartData extends ChartSummary {
  question: string;
  answer_markdown: string;
  spec: ChartSpec;
}

export interface CreateChartParams {
  kind: ChartKind;
  question: string;
  answer_markdown: string;
  signal?: AbortSignal;
}

export type ChartStreamEvent =
  | {
      type: "status";
      chartId: string;
      status: "generating";
      price: number;
      kind: ChartKind;
    }
  | { type: "progress"; text: string }
  | { type: "queued"; position: number | null }
  | { type: "done"; chart: ChartData }
  | { type: "error"; text: string; refunded: boolean };

export function fetchChartMeta(): Promise<ChartMeta> {
  return apiGet<ChartMeta>("/ai/charts/meta");
}

export function fetchMyCharts(limit = 30): Promise<ChartData[]> {
  return apiGet<ChartData[]>(`/ai/charts?limit=${limit}`);
}

export function saveOwnHtml(title: string, html: string): Promise<ChartData> {
  return apiPost<ChartData>("/ai/charts/own-html", { title, html });
}

export function fetchChart(chartId: string): Promise<ChartData> {
  return apiGet<ChartData>(`/ai/charts/${encodeURIComponent(chartId)}`);
}

function parseChartFrame(frame: string): ChartStreamEvent | null {
  const data = frame
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.startsWith("data:"))
    .map((line) => line.slice(5).trim())
    .join("\n");
  if (!data) return null;
  let raw: unknown;
  try {
    raw = JSON.parse(data);
  } catch {
    return null;
  }
  if (typeof raw !== "object" || raw === null) return null;
  const value = raw as Record<string, unknown>;
  if (value.type === "status" && typeof value.chart_id === "string") {
    return {
      type: "status",
      chartId: value.chart_id,
      status: "generating",
      price: typeof value.price === "number" ? value.price : 0,
      kind: value.kind as ChartKind,
    };
  }
  if (value.type === "progress" && typeof value.text === "string") {
    return { type: "progress", text: value.text };
  }
  if (value.type === "queued") {
    return {
      type: "queued",
      position: typeof value.position === "number" ? value.position : null,
    };
  }
  if (value.type === "done" && typeof value.chart === "object" && value.chart !== null) {
    return { type: "done", chart: value.chart as ChartData };
  }
  if (value.type === "error") {
    return {
      type: "error",
      text: typeof value.text === "string" ? value.text : "生图失败，请稍后重试",
      refunded: value.refunded === true,
    };
  }
  return null;
}

/** Stream a chart creation over SSE, preserving the server's human error text. */
export async function* streamCreateChart(
  params: CreateChartParams,
): AsyncGenerator<ChartStreamEvent> {
  const response = await fetchSseWithRefresh(`${BASE_URL}/ai/charts`, {
    method: "POST",
    credentials: "include",
    signal: params.signal,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      kind: params.kind,
      question: params.question,
      answer_markdown: params.answer_markdown,
    }),
  });
  if (!response.ok) throw await errorFromResponse(response);
  if (!(response.headers.get("content-type") ?? "").includes("text/event-stream")) {
    throw await errorFromResponse(response);
  }
  if (!response.body) throw new Error("连接中断，请稍后重试");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let cut = buffer.indexOf("\n\n");
      while (cut !== -1) {
        const frame = buffer.slice(0, cut);
        buffer = buffer.slice(cut + 2);
        const event = parseChartFrame(frame);
        if (event) yield event;
        cut = buffer.indexOf("\n\n");
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) {
      const event = parseChartFrame(buffer);
      if (event) yield event;
    }
  } finally {
    reader.releaseLock();
  }
}
