/**
 * v4.5.0 书写过程记录：一步是怎么写出来的。
 *
 * 记动笔前想了多久、写的过程中停顿几次、最长停多久、擦改几次（手写的撤销 / 清空，
 * 键盘的退格删除）、整步清空重写几次。提交时随这一步一起交给后端，用来估计掌握程度，
 * 不影响对错。只记次数和时长，不记写了什么。
 *
 * 页面切到后台的时间不算（切出去查资料、接电话都不该算作犹豫）。
 */

export interface StepTrace {
  think_ms: number;
  active_ms: number;
  pauses: number;
  longest_pause_ms: number;
  erases: number;
  strokes: number;
  keys: number;
  deletes: number;
  rewrites: number;
  source: "ink" | "keyboard" | "mixed" | "voice" | "page" | "none";
}

/** 超过这么久没动笔算一次停顿。 */
export const PAUSE_MS = 8_000;

export type TraceInput = "stroke" | "key" | "voice";

export interface WritingTracer {
  /** 这一步开始可以写了（计时起点）。 */
  start(): void;
  input(kind: TraceInput): void;
  /** 擦掉了几笔 / 删掉了几个字。 */
  erase(count?: number): void;
  delete(): void;
  /** 整步清空重写。 */
  rewrite(): void;
  /** 没有任何输入时返回 undefined（不猜）。 */
  snapshot(source?: StepTrace["source"]): StepTrace | undefined;
  reset(): void;
  dispose(): void;
}

export function createWritingTracer(
  now: () => number = () => performance.now(),
  { armed = true }: { armed?: boolean } = {},
): WritingTracer {
  /** 计时起点；null = 还没轮到这一步，此时第一次落笔算作立刻动笔。 */
  let started: number | null = armed ? now() : null;
  let first: number | null = null;
  let last: number | null = null;
  let pauses = 0;
  let longest = 0;
  let erases = 0;
  let strokes = 0;
  let keys = 0;
  let deletes = 0;
  let rewrites = 0;
  let voice = false;
  let hiddenSince: number | null = null;

  /** 切到后台的那段时间整体后移，不算进思考和停顿。 */
  function onVisibility(): void {
    if (typeof document === "undefined") return;
    if (document.hidden) {
      hiddenSince = now();
    } else if (hiddenSince !== null) {
      const away = now() - hiddenSince;
      hiddenSince = null;
      if (first === null && started !== null) started += away;
      else if (last !== null) last += away;
    }
  }
  if (typeof document !== "undefined") document.addEventListener("visibilitychange", onVisibility);

  function touch(): void {
    const t = now();
    if (first === null) first = t;
    if (last !== null) {
      const gap = t - last;
      if (gap >= PAUSE_MS) pauses += 1;
      if (gap > longest) longest = gap;
    }
    last = t;
  }

  return {
    start() {
      if (first === null) started = now();
    },
    input(kind) {
      touch();
      if (kind === "stroke") strokes += 1;
      else if (kind === "key") keys += 1;
      else voice = true;
    },
    erase(count = 1) {
      touch();
      erases += Math.max(0, count);
    },
    delete() {
      touch();
      deletes += 1;
    },
    rewrite() {
      rewrites += 1;
    },
    snapshot(source) {
      if (first === null || strokes + keys === 0) return undefined;
      const end = now();
      const kind: StepTrace["source"] =
        source ?? (voice ? "voice" : strokes && keys ? "mixed" : strokes ? "ink" : "keyboard");
      return {
        think_ms: started === null ? 0 : Math.max(0, Math.round(first - started)),
        active_ms: Math.max(0, Math.round(end - first)),
        pauses,
        longest_pause_ms: Math.round(longest >= PAUSE_MS ? longest : 0),
        erases,
        strokes,
        keys,
        deletes,
        rewrites,
        source: kind,
      };
    },
    reset() {
      started = armed ? now() : null;
      first = null;
      last = null;
      pauses = longest = erases = strokes = keys = deletes = rewrites = 0;
      voice = false;
    },
    dispose() {
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", onVisibility);
      }
    },
  };
}

/** InkPad 往外报笔迹事件用的 DOM 事件名（冒泡到作答框，不用层层转发）。 */
export const TRACE_EVENT = "writing-trace";

export interface TraceEventDetail {
  type: "stroke" | "erase";
  count?: number;
}

export function emitTrace(el: Element | null | undefined, detail: TraceEventDetail): void {
  el?.dispatchEvent(new CustomEvent<TraceEventDetail>(TRACE_EVENT, { bubbles: true, detail }));
}
