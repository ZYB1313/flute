<script setup lang="ts">
/**
 * V3.5.0 平板手写板：写一行公式 → 点「识别」→ 认错的地方点一下就地修改 → 使用。
 *
 * * 按次收费，所以只在学生点按钮时识别；没认出来不扣费，修改不再收费；
 * * 见过手写笔之后忽略手指与手掌，避免误触；没有笔时手指也能写；
 * * 送出去的是裁好边的黑字白底小图，不含题目与个人信息；
 * * 一次写了几行（multi）：按行自动分成几个式子并编号，分错了圈一下就改；每个式子单独识别、
 *   单独计费，没动过的式子不会重复收费。
 */
import { computed, onBeforeUnmount, onMounted, ref } from "vue";

import { toApiError } from "@/api/client";
import { fetchSolveInkQuote, recognizeSolveInk, type SolveInkQuote } from "@/api/solve";
import TapFormulaEditor from "@/components/solve/TapFormulaEditor.vue";
import { inkAttemptId, inkIncludedLeft } from "@/composables/inkAllowance";
import { formulaRows } from "@/composables/formulaLines";
import { parseFormulaTree, renderFormulaTree } from "@/composables/formulaTree";
import {
  boxOf,
  groupStrokes,
  joinNearest,
  regroup,
  renumber,
  strokesUnder,
  type InkPoint as Point,
} from "@/composables/inkGroups";
import { renderTex } from "@/composables/tex";
import { emitTrace } from "@/composables/writingTrace";

const props = withDefaults(defineProps<{
  /** 允许一次写多个式子；关闭时整块板当一个式子。 */
  multi?: boolean;
  /** v4.5.0 整页手写：画布占满一页，用完的按钮文案改成「用这些行」。 */
  page?: boolean;
  useLabel?: string;
}>(), { multi: false, page: false, useLabel: "" });
const emit = defineEmits<{ use: [latex: string]; close: [] }>();

interface Read {
  id: number;
  /** 来自哪几笔；切开后的结果共用同一个值。 */
  from: string;
  latex: string;
  doubtful: boolean;
}

const canvas = ref<HTMLCanvasElement | null>(null);
const strokes = ref<Point[][]>([]);
const reads = ref<Read[]>([]);
/** 每一笔的编号与所属式子，和 strokes 逐位对应。 */
const ids = ref<number[]>([]);
const groups = ref<number[]>([]);
const grouping = ref(false);
/** 学生自己分过组：之后不再自动重分。 */
let manual = false;
let lasso: Point[] | null = null;
let serial = 0;
const busy = ref(false);
const message = ref<string | null>(null);

let drawing: { id: number; points: Point[] } | null = null;
let penSeen = false;
let round = 0;
let resize: ResizeObserver | null = null;

/** 识别之后又动过笔：结果还能用，但要更新就得再识别一次。 */
const stale = ref(false);
const quote = ref<SolveInkQuote | null>(null);

const latex = computed(() => reads.value.length > 0);
/** 每个式子包含的笔画下标。 */
const formulas = computed<number[][]>(() => {
  const out: number[][] = [];
  groups.value.forEach((g, i) => (out[g] ??= []).push(i));
  return out.filter(Boolean);
});
const keyOf = (items: number[]): string => items.map((i) => ids.value[i]).join(",");
/** 还没识别过的式子：只有这些要花钱。 */
const pending = computed(() =>
  formulas.value.filter((items) => !reads.value.some((r) => r.from === keyOf(items))),
);

/** v4.6.0：这道题还有含在题价里的识别次数（试用用完 3 次也能用）。 */
const includedLeft = computed(() => (inkAttemptId.value ? (inkIncludedLeft.value ?? null) : 0));

const canRecognize = computed(
  () =>
    pending.value.length > 0 &&
    !busy.value &&
    !grouping.value &&
    (quote.value?.trial_left !== 0 || (includedLeft.value ?? 0) > 0) &&
    quote.value?.enabled !== false,
);

const priceText = computed(() => {
  const q = quote.value;
  if (!q) return "";
  if (!q.enabled) return "手写识别尚未开通，可以先用键盘或口述输入。";
  const left = includedLeft.value;
  if (left !== null && left > 0) {
    return `这道题还有 ${left} 次手写识别含在题价里，不另扣；之后每次 ${q.price} Credits，没认出来不扣。`;
  }
  if (left === null && inkAttemptId.value) {
    return `每道题前几次手写识别含在题价里，不另扣；之后每次 ${q.price} Credits，没认出来不扣。`;
  }
  if (q.trial_left === 0) return "试用期的 3 次手写识别已用完，激活后可继续使用。";
  const trial = q.trial_left === null ? "" : `，试用还可用 ${q.trial_left} 次`;
  if (q.trial_left !== null && pending.value.length > q.trial_left) {
    return `一个式子算一次。试用还可用 ${q.trial_left} 次，这里有 ${pending.value.length} 个式子，只会识别前 ${q.trial_left} 个。`;
  }
  return `手写识别单独收费：${props.multi ? "每个式子成功" : "成功"}一次 ${q.price} Credits，没认出来不扣${trial}。余额 ${q.balance}。`;
});

function trace(ctx: CanvasRenderingContext2D, points: Point[], width: number): void {
  const [first, ...rest] = points;
  if (!first) return;
  ctx.lineWidth = width;
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  ctx.beginPath();
  ctx.moveTo(first.x, first.y);
  // 只点一下（小数点、乘点）也要留下痕迹。
  if (rest.length === 0) ctx.lineTo(first.x + 0.1, first.y);
  for (const p of rest) ctx.lineTo(p.x, p.y);
  ctx.stroke();
}

function redraw(): void {
  const el = canvas.value;
  const ctx = el?.getContext("2d");
  if (!el || !ctx) return;
  const ratio = window.devicePixelRatio || 1;
  const { width, height } = el.getBoundingClientRect();
  el.width = Math.round(width * ratio);
  el.height = Math.round(height * ratio);
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.strokeStyle = getComputedStyle(el).color;
  for (const points of strokes.value) trace(ctx, points, 3);
  if (formulas.value.length > 1 || grouping.value) outline(ctx, getComputedStyle(el).getPropertyValue("--c-accent"));
}

/** 给每个式子画上虚线框和编号，识别前就看得到会分成几个。 */
function outline(ctx: CanvasRenderingContext2D, accent: string): void {
  ctx.save();
  ctx.strokeStyle = accent || "#3b6ef5";
  ctx.fillStyle = ctx.strokeStyle;
  ctx.lineWidth = 1.5;
  ctx.font = "600 13px sans-serif";
  formulas.value.forEach((items, g) => {
    const box = boxOf(items.flatMap((i) => strokes.value[i]!));
    ctx.setLineDash([6, 4]);
    ctx.strokeRect(box.left - 8, box.top - 8, box.right - box.left + 16, box.bottom - box.top + 16);
    ctx.fillText(String(g + 1), Math.max(2, box.left - 22), box.top + 4);
  });
  ctx.restore();
}

/** 裁掉空白、统一成黑字白底，返回 PNG 的 data URL。 */
function snapshot(items: number[]): string | null {
  const own = items.map((i) => strokes.value[i]!);
  const all = own.flat();
  if (all.length === 0) return null;
  const xs = all.map((p) => p.x);
  const ys = all.map((p) => p.y);
  const pad = 16;
  const [left, top] = [Math.min(...xs) - pad, Math.min(...ys) - pad];
  const width = Math.max(...xs) - left + pad;
  const height = Math.max(...ys) - top + pad;
  const scale = Math.min(2, 1600 / width, 640 / height);
  const out = document.createElement("canvas");
  out.width = Math.ceil(width * scale);
  out.height = Math.ceil(height * scale);
  const ctx = out.getContext("2d");
  if (!ctx) return null;
  ctx.fillStyle = "#fff";
  ctx.fillRect(0, 0, out.width, out.height);
  ctx.strokeStyle = "#000";
  ctx.setTransform(scale, 0, 0, scale, -left * scale, -top * scale);
  for (const points of own) trace(ctx, points, 3);
  return out.toDataURL("image/png");
}

/** 笔迹变了：作废尚未返回的识别；已有结果保留，学生可能只是多划了一笔。 */
function touched(): void {
  round += 1;
  busy.value = false;
  message.value = null;
  stale.value = latex.value;
}

/** 笔画增减后重新归组。 */
function setStrokes(next: Point[][], nextIds: number[], added?: Point[]): void {
  if (!props.multi) groups.value = next.map(() => 0);
  else if (!manual) groups.value = groupStrokes(next);
  else if (added) groups.value = joinNearest(groups.value, strokes.value, added);
  else groups.value = renumber(groups.value.slice(0, next.length), next);
  strokes.value = next;
  ids.value = nextIds;
}

function autoGroup(): void {
  touched();
  manual = false;
  groups.value = groupStrokes(strokes.value);
  redraw();
}

function mergeAll(): void {
  touched();
  manual = true;
  groups.value = strokes.value.map(() => 0);
  redraw();
}

function toggleGrouping(): void {
  grouping.value = !grouping.value;
  redraw();
}

async function recognize(): Promise<void> {
  if (!canRecognize.value) return;
  const mine = (round += 1);
  const todo = pending.value.map((items) => ({ items, from: keyOf(items) }));
  const order = formulas.value.map(keyOf);
  // 笔迹改过的式子，旧结果作废；没动过的保留（包括学生改过的地方）。
  let kept = reads.value.filter((r) => order.includes(r.from));
  let missed = 0;
  busy.value = true;
  message.value = null;
  try {
    for (const { items, from } of todo) {
      if (quote.value?.trial_left === 0 && (includedLeft.value ?? 0) <= 0) break;
      const image = snapshot(items);
      if (!image) continue;
      const out = await recognizeSolveInk(image);
      quote.value = out.quote;
      // 期间又动了笔：已经付费的结果仍然留下，剩下的不再识别。
      if (out.latex) {
        kept = [...kept, { id: (serial += 1), from, latex: out.latex, doubtful: out.doubtful }];
        reads.value = [...kept].sort((a, b) => order.indexOf(a.from) - order.indexOf(b.from));
      } else missed += 1;
      if (mine !== round) {
        stale.value = latex.value;
        return;
      }
    }
    stale.value = false;
    if (missed && todo.length === 1) message.value = "没认出来，这次不扣费。写大一点、清楚一点再试。";
    else if (missed) message.value = `有 ${missed} 个式子没认出来，不扣费。写清楚一点可以再识别。`;
  } catch (err) {
    if (mine === round) message.value = toApiError(err).message;
  } finally {
    if (mine === round) busy.value = false;
  }
}

function at(event: PointerEvent): Point {
  const box = canvas.value!.getBoundingClientRect();
  return { x: event.clientX - box.left, y: event.clientY - box.top };
}

function onDown(event: PointerEvent): void {
  if (event.pointerType === "pen") penSeen = true;
  if (drawing || (penSeen && event.pointerType === "touch") || event.button > 0) return;
  event.preventDefault();
  if (grouping.value) {
    canvas.value?.setPointerCapture?.(event.pointerId);
    lasso = [at(event)];
    drawing = { id: event.pointerId, points: lasso };
    return;
  }
  touched();
  canvas.value?.setPointerCapture?.(event.pointerId);
  drawing = { id: event.pointerId, points: [at(event)] };
}

function onMove(event: PointerEvent): void {
  if (drawing?.id !== event.pointerId) return;
  const from = drawing.points.at(-1)!;
  // 手写笔一帧内会采很多点，合并事件里才有完整笔迹。
  const samples = event.getCoalescedEvents?.() ?? [];
  const added = (samples.length ? samples : [event]).map(at);
  drawing.points.push(...added);
  const ctx = canvas.value?.getContext("2d");
  if (ctx) {
    ctx.save();
    if (lasso) ctx.globalAlpha = 0.35;
    trace(ctx, [from, ...added], lasso ? 8 : 3);
    ctx.restore();
  }
}

function onUp(event: PointerEvent): void {
  if (drawing?.id !== event.pointerId) return;
  const { points } = drawing;
  drawing = null;
  if (lasso) {
    lasso = null;
    const picked = event.type === "pointercancel" ? [] : strokesUnder(points, strokes.value);
    if (picked.length) {
      touched();
      manual = true;
      groups.value = regroup(groups.value, picked, strokes.value);
    }
  } else if (event.type !== "pointercancel") {
    // 系统手势抢走触点时，这一笔不算数。
    setStrokes([...strokes.value, points], [...ids.value, (serial += 1)], points);
    // v4.5.0：书写过程（停顿、擦改）随这一步交上去，用来看掌握程度。
    emitTrace(canvas.value, { type: "stroke" });
  }
  redraw();
}

function undo(): void {
  if (strokes.value.length) emitTrace(canvas.value, { type: "erase", count: 1 });
  touched();
  setStrokes(strokes.value.slice(0, -1), ids.value.slice(0, -1));
  redraw();
}

/** 学生点「清空」：擦掉的笔画都算擦改。用完结果后的清空不算。 */
function wipe(): void {
  if (strokes.value.length) emitTrace(canvas.value, { type: "erase", count: strokes.value.length });
  clear();
}

function clear(): void {
  touched();
  manual = false;
  grouping.value = false;
  setStrokes([], []);
  reads.value = [];
  stale.value = false;
  redraw();
}

function use(): void {
  const lines = reads.value.map((r) => r.latex.trim()).filter(Boolean);
  if (!lines.length) return;
  // 一行一个式子，判分时逐个判定（见 formulaLines）。
  emit("use", lines.join("\n"));
  clear();
}

/** 把一个结果换成几个（切开、按行拆），或删掉。 */
function replaceRead(read: Read, parts: string[]): void {
  const at = reads.value.indexOf(read);
  if (at < 0) return;
  const next = parts.map((tex) => ({ ...read, id: (serial += 1), latex: tex }));
  reads.value = [...reads.value.slice(0, at), ...next, ...reads.value.slice(at + 1)];
}

/** 点选编辑器画得出来就用它；结构式或残缺的结果改用源码框加预览。 */
function tappable(tex: string): boolean {
  const tree = parseFormulaTree(tex);
  return tree !== null && renderFormulaTree(tree) !== null;
}

function preview(tex: string): string {
  return renderTex(tex, { displayMode: true, throwOnError: false, output: "html", strict: false, trust: false });
}

onMounted(() => {
  redraw();
  void fetchSolveInkQuote()
    .then((q) => (quote.value = q))
    .catch(() => undefined); // 拿不到价格不挡书写，扣费仍以后端为准。
  // 画布、识别结果和按钮要同时看得见，否则写完还得先滚动。
  canvas.value?.parentElement?.scrollIntoView?.({ block: "nearest" });
  if (typeof ResizeObserver !== "undefined" && canvas.value) {
    resize = new ResizeObserver(redraw);
    resize.observe(canvas.value);
  }
});
onBeforeUnmount(() => {
  round += 1;
  resize?.disconnect();
});
</script>

<template>
  <section class="ink" aria-label="手写公式" data-test="ink-pad">
    <canvas
      ref="canvas"
      class="ink__canvas"
      :class="{
        'ink__canvas--read': latex && !stale,
        'ink__canvas--grouping': grouping,
        'ink__canvas--page': page,
      }"
      data-test="ink-canvas"
      @pointerdown="onDown"
      @pointermove="onMove"
      @pointerup="onUp"
      @pointercancel="onUp"
      @touchstart.prevent
    />
    <div v-if="multi && strokes.length > 1" class="ink__groups" data-test="ink-groups">
      <p>
        {{
          grouping
            ? "把属于同一个式子的笔迹圈起来，或者从上面划过去，它们就归成一个式子。"
            : formulas.length > 1
              ? `看起来有 ${formulas.length} 个式子，会逐个识别。分得不对可以改。`
              : "写了不止一个式子？可以分开，逐个识别。"
        }}
      </p>
      <div class="ink__actions">
        <button
          type="button"
          class="ink__btn"
          :class="{ 'ink__btn--main': grouping }"
          :aria-pressed="grouping"
          :disabled="busy"
          data-test="ink-group"
          @click="toggleGrouping"
        >
          {{ grouping ? "分好了" : "圈出式子" }}
        </button>
        <button type="button" class="ink__btn" :disabled="busy" data-test="ink-group-auto" @click="autoGroup">
          按行自动分
        </button>
        <button
          v-if="formulas.length > 1"
          type="button"
          class="ink__btn"
          :disabled="busy"
          data-test="ink-group-one"
          @click="mergeAll"
        >
          合成一个
        </button>
      </div>
    </div>
    <div class="ink__result" aria-live="polite" data-test="ink-result">
      <div v-if="latex" class="ink__print">
        <p class="ink__tip" :class="{ 'ink__doubt': reads.some((r) => r.doubtful) }">
          {{ reads.some((r) => r.doubtful) ? "这次把握不大，请逐个核对；" : "" }}认错的地方点一下就能改，漏掉的用「补漏字」，都不再收费。
        </p>
        <div v-for="(read, i) in reads" :key="read.id" class="ink__read" data-test="ink-read">
          <div v-if="reads.length > 1" class="ink__read-head">
            <span>式子 {{ i + 1 }}</span>
            <button type="button" class="ink__btn ink__btn--small" @click="replaceRead(read, [])">不要这个</button>
          </div>
          <TapFormulaEditor
            v-if="tappable(read.latex)"
            v-model="read.latex"
            :ink="false"
            :splittable="multi"
            @split="replaceRead(read, $event)"
          />
          <template v-else>
            <!-- renderTex 产物：KaTeX 或自绘 SVG，源码片段都已转义。 -->
            <div class="ink__preview" data-test="ink-preview" v-html="preview(read.latex)" />
            <textarea
              v-model="read.latex"
              class="ink__source"
              rows="2"
              spellcheck="false"
              aria-label="识别出的源码，可以直接修改"
              data-test="ink-source"
            />
          </template>
          <button
            v-if="multi && formulaRows(read.latex).length"
            type="button"
            class="ink__btn"
            data-test="ink-rows"
            @click="replaceRead(read, formulaRows(read.latex))"
          >
            按行分成 {{ formulaRows(read.latex).length }} 个式子
          </button>
        </div>
      </div>
      <p v-if="busy" class="ink__busy">识别中<i /><i /><i /></p>
      <p v-else-if="message" role="alert">{{ message }}</p>
      <p v-else-if="stale">笔迹改过了，需要的话再识别一次。</p>
    </div>
    <div class="ink__actions">
      <button
        type="button"
        class="ink__btn"
        :class="{ 'ink__btn--main': !latex || stale }"
        :disabled="!canRecognize"
        data-test="ink-run"
        @click="recognize"
      >
        {{ latex && stale ? "重新识别" : "识别" }}{{ pending.length > 1 ? ` ${pending.length} 个式子` : ""
        }}{{ quote ? ` · ${quote.price * Math.max(1, pending.length)} Credits` : "" }}
      </button>
      <button
        v-if="latex"
        type="button"
        class="ink__btn ink__btn--main"
        :disabled="busy"
        data-test="ink-use"
        @click="use"
      >
        {{ useLabel || (reads.length > 1 ? `用这 ${reads.length} 个式子` : "用这个式子") }}
      </button>
      <button type="button" class="ink__btn" :disabled="!strokes.length" data-test="ink-undo" @click="undo">
        撤销一笔
      </button>
      <button type="button" class="ink__btn" :disabled="!strokes.length" data-test="ink-clear" @click="wipe">
        清空
      </button>
      <button type="button" class="ink__btn" data-test="ink-close" @click="emit('close')">收起</button>
    </div>
    <p class="ink__price" data-test="ink-price">{{ priceText }}</p>
  </section>
</template>

<style scoped>
.ink {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.ink__canvas {
  width: 100%;
  height: clamp(180px, 30vh, 280px);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  cursor: crosshair;
  /* 笔迹不能变成页面滚动，也不触发长按选字。 */
  touch-action: none;
  user-select: none;
  -webkit-user-select: none;
  -webkit-touch-callout: none;
  box-shadow: var(--nm-raised);
}

.ink__canvas--page {
  height: clamp(360px, 62vh, 900px);
}

.ink__canvas--grouping {
  border-style: dashed;
  border-color: var(--c-accent);
}

.ink__groups {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.ink__groups p {
  margin: 0;
}

.ink__read {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: var(--sp-2);
}

.ink__read + .ink__read {
  margin-top: var(--sp-3);
  padding-top: var(--sp-3);
  border-top: 1px solid var(--c-border);
}

.ink__read-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-weight: 650;
  color: var(--c-text);
}

.ink__preview {
  overflow-x: auto;
  padding: var(--sp-3);
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  color: var(--c-text);
  text-align: center;
  box-shadow: var(--nm-inset-sm);
}

.ink__source {
  width: 100%;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font-family: var(--font-mono, monospace);
  font-size: 1rem;
  box-shadow: var(--nm-raised);
}

.ink__result {
  min-height: 44px;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.ink__result p {
  margin: 0;
}

.ink__result .ink__doubt {
  color: var(--co-notice-title);
}

/* 识别完成：手写墨迹淡下去，印刷体从墨迹处浮上来。 */
.ink__canvas--read {
  opacity: 0.45;
  transition: opacity 320ms ease;
}

.ink__print {
  animation: ink-print 460ms cubic-bezier(0.2, 0.8, 0.3, 1) both;
}

.ink__tip {
  margin-bottom: var(--sp-2) !important;
}

.ink__busy i {
  display: inline-block;
  width: 5px;
  height: 5px;
  margin-left: 4px;
  border-radius: 50%;
  background: var(--c-accent);
  animation: ink-dot 900ms infinite ease-in-out;
}

.ink__busy i:nth-child(2) {
  animation-delay: 120ms;
}

.ink__busy i:nth-child(3) {
  animation-delay: 240ms;
}

.ink__price {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

@keyframes ink-print {
  from {
    opacity: 0;
    filter: blur(6px);
    transform: translateY(-18px);
  }
}

@keyframes ink-dot {
  40% {
    transform: translateY(-5px);
  }
}

@media (prefers-reduced-motion: reduce) {
  .ink__print,
  .ink__busy i {
    animation: none;
  }
}

.ink__actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.ink__btn {
  min-height: 44px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
  box-shadow: var(--nm-raised-sm);
}

.ink__btn:active:not(:disabled) {
  box-shadow: var(--nm-inset-sm);
}

.ink__btn--small {
  min-height: 32px;
}

.ink__btn--main {
  border-color: var(--c-accent);
  color: var(--c-accent);
}

.ink__btn:disabled {
  opacity: 0.5;
  cursor: default;
}
</style>
