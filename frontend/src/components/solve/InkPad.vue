<script setup lang="ts">
/**
 * V3.5.0 平板手写板：写一行公式 → 点「识别」→ 认错的地方点一下就地修改 → 使用。
 *
 * * 按次收费，所以只在学生点按钮时识别；没认出来不扣费，修改不再收费；
 * * 见过手写笔之后忽略手指与手掌，避免误触；没有笔时手指也能写；
 * * 送出去的是裁好边的黑字白底小图，不含题目与个人信息。
 */
import { computed, onBeforeUnmount, onMounted, ref } from "vue";

import { toApiError } from "@/api/client";
import { fetchSolveInkQuote, recognizeSolveInk, type SolveInkQuote } from "@/api/solve";
import TapFormulaEditor from "@/components/solve/TapFormulaEditor.vue";

const emit = defineEmits<{ use: [latex: string]; close: [] }>();

interface Point {
  x: number;
  y: number;
}

const canvas = ref<HTMLCanvasElement | null>(null);
const strokes = ref<Point[][]>([]);
const latex = ref("");
const doubtful = ref(false);
const busy = ref(false);
const message = ref<string | null>(null);

let drawing: { id: number; points: Point[] } | null = null;
let penSeen = false;
let round = 0;
let resize: ResizeObserver | null = null;

/** 识别之后又动过笔：结果还能用，但要更新就得再识别一次。 */
const stale = ref(false);
const quote = ref<SolveInkQuote | null>(null);

const canRecognize = computed(
  () =>
    strokes.value.length > 0 &&
    !busy.value &&
    (!latex.value || stale.value) &&
    quote.value?.trial_left !== 0 &&
    quote.value?.enabled !== false,
);

const priceText = computed(() => {
  const q = quote.value;
  if (!q) return "";
  if (!q.enabled) return "手写识别尚未开通，可以先用键盘或口述输入。";
  if (q.trial_left === 0) return "试用期的 3 次手写识别已用完，激活后可继续使用。";
  const trial = q.trial_left === null ? "" : `，试用还可用 ${q.trial_left} 次`;
  return `手写识别单独收费，不含在题价里：成功一次 ${q.price} Credits，没认出来不扣${trial}。余额 ${q.balance}。`;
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
}

/** 裁掉空白、统一成黑字白底，返回 PNG 的 data URL。 */
function snapshot(): string | null {
  const all = strokes.value.flat();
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
  for (const points of strokes.value) trace(ctx, points, 3);
  return out.toDataURL("image/png");
}

/** 笔迹变了：作废尚未返回的识别；已有结果保留，学生可能只是多划了一笔。 */
function touched(): void {
  round += 1;
  busy.value = false;
  message.value = null;
  stale.value = latex.value !== "";
}

async function recognize(): Promise<void> {
  const image = canRecognize.value ? snapshot() : null;
  if (!image) return;
  const mine = (round += 1);
  busy.value = true;
  message.value = null;
  try {
    const out = await recognizeSolveInk(image);
    quote.value = out.quote;
    if (mine !== round) return;
    if (out.latex) {
      latex.value = out.latex;
      doubtful.value = out.doubtful;
      stale.value = false;
    } else message.value = "没认出来，这次不扣费。写大一点、清楚一点再试。";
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
  if (ctx) trace(ctx, [from, ...added], 3);
}

function onUp(event: PointerEvent): void {
  if (drawing?.id !== event.pointerId) return;
  const { points } = drawing;
  drawing = null;
  // 系统手势抢走触点时，这一笔不算数。
  if (event.type !== "pointercancel") strokes.value = [...strokes.value, points];
  redraw();
}

function undo(): void {
  touched();
  strokes.value = strokes.value.slice(0, -1);
  redraw();
}

function clear(): void {
  touched();
  strokes.value = [];
  latex.value = "";
  stale.value = false;
  redraw();
}

function use(): void {
  if (!latex.value) return;
  emit("use", latex.value);
  clear();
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
      :class="{ 'ink__canvas--read': latex && !stale }"
      data-test="ink-canvas"
      @pointerdown="onDown"
      @pointermove="onMove"
      @pointerup="onUp"
      @pointercancel="onUp"
      @touchstart.prevent
    />
    <div class="ink__result" aria-live="polite" data-test="ink-result">
      <div v-if="latex" class="ink__print">
        <p class="ink__tip" :class="{ 'ink__doubt': doubtful }">
          {{ doubtful ? "这次把握不大，请逐个核对；" : "" }}认错的地方点一下就能改，不再收费。
        </p>
        <TapFormulaEditor v-model="latex" :ink="false" />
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
        {{ latex && stale ? "重新识别" : "识别" }}{{ quote ? ` · ${quote.price} Credits` : "" }}
      </button>
      <button
        v-if="latex"
        type="button"
        class="ink__btn ink__btn--main"
        :disabled="busy"
        data-test="ink-use"
        @click="use"
      >
        用这个式子
      </button>
      <button type="button" class="ink__btn" :disabled="!strokes.length" data-test="ink-undo" @click="undo">
        撤销一笔
      </button>
      <button type="button" class="ink__btn" :disabled="!strokes.length" data-test="ink-clear" @click="clear">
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
  border: 1px solid var(--c-border-strong);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  cursor: crosshair;
  /* 笔迹不能变成页面滚动，也不触发长按选字。 */
  touch-action: none;
  user-select: none;
  -webkit-user-select: none;
  -webkit-touch-callout: none;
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
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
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
