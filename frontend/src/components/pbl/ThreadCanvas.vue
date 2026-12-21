<script lang="ts">
/**
 * ThreadCanvas 内的蛇形折返布局。
 *
 * 主线卡片在 DOM 里始终按逻辑顺序排列，这里只负责算它们在网格里的行列与连线路径，
 * 用纯函数表达，方便单测覆盖列数、蛇形坐标、端点与重排。
 */
export interface SnakeCell {
  row: number;
  col: number;
}
export interface SnakeLayout {
  columns: number;
  rows: number;
  cells: SnakeCell[];
}
export interface SnakeLinkSides {
  kind: "across" | "turn";
  exit: "left" | "right";
  entry: "left" | "right";
}
export interface SnakeBox {
  left: number;
  top: number;
  width: number;
  height: number;
}
export interface SnakePoint {
  x: number;
  y: number;
}
export interface SnakeLinkPath {
  start: SnakePoint;
  end: SnakePoint;
  control1: SnakePoint;
  control2: SnakePoint;
  d: string;
}

function maxSnakeColumns(width: number): number {
  if (width >= 1040) return 4;
  if (width >= 640) return 3;
  return 1;
}

/**
 * 按可用内容宽度和卡片数选列数：桌面最多 4 列，平板最多 3 列，手机 1 列。
 * 行数相同时优先让各行长度更均衡，所以 5 张卡在桌面排 3 列（3+2）而不是 4 列（4+1）。
 */
export function snakeColumns(count: number, width: number): number {
  if (count <= 0) return 1;
  const ceiling = Math.min(maxSnakeColumns(width), count);
  let best = 1;
  let bestRows = count;
  let bestSpread = 0;
  for (let cols = 1; cols <= ceiling; cols += 1) {
    const rows = Math.ceil(count / cols);
    const last = count - (rows - 1) * cols;
    const spread = cols - last;
    if (rows < bestRows || (rows === bestRows && spread < bestSpread)) {
      best = cols;
      bestRows = rows;
      bestSpread = spread;
    }
  }
  return best;
}

/** 第 index 张卡在蛇形序里的格子：偶数行从左到右，奇数行从右到左。 */
export function snakeCell(index: number, columns: number): SnakeCell {
  const cols = Math.max(1, Math.floor(columns));
  const row = Math.floor(index / cols);
  const offset = index % cols;
  return { row, col: row % 2 === 0 ? offset : cols - 1 - offset };
}

export function snakeLayout(count: number, width: number): SnakeLayout {
  const columns = snakeColumns(count, width);
  const rows = count > 0 ? Math.ceil(count / columns) : 0;
  const cells: SnakeCell[] = [];
  for (let index = 0; index < count; index += 1) cells.push(snakeCell(index, columns));
  return { columns, rows, cells };
}

/** 竖向思路轨：每张卡独占一行，不再按可用宽度折回。 */
export function columnLayout(count: number): SnakeLayout {
  const cells: SnakeCell[] = [];
  for (let index = 0; index < count; index += 1) cells.push({ row: index, col: 0 });
  return { columns: 1, rows: count, cells };
}

/**
 * 相邻两张卡从哪条边进出：行内横向走；行尾从该行最外侧的边向下弯成 U 形，
 * 下一行从同一侧进入后反向行进；只有一列时 U 形左右交替。
 */
export function snakeLinkSides(fromIndex: number, columns: number): SnakeLinkSides {
  const cols = Math.max(1, Math.floor(columns));
  const row = Math.floor(fromIndex / cols);
  const even = row % 2 === 0;
  if ((fromIndex + 1) % cols === 0) {
    const side = even ? "right" : "left";
    return { kind: "turn", exit: side, entry: side };
  }
  return even
    ? { kind: "across", exit: "right", entry: "left" }
    : { kind: "across", exit: "left", entry: "right" };
}

function linkAnchor(box: SnakeBox, side: "left" | "right"): SnakePoint {
  return {
    x: side === "right" ? box.left + box.width : box.left,
    y: box.top + box.height / 2,
  };
}

/** 用相邻卡片的实际矩形算三次贝塞尔：行内横向衔接，行尾向通道外侧鼓出 U 形。 */
export function snakeLinkPath(
  from: SnakeBox,
  to: SnakeBox,
  sides: SnakeLinkSides,
  bend = 16,
): SnakeLinkPath {
  const start = linkAnchor(from, sides.exit);
  const end = linkAnchor(to, sides.entry);
  let control1: SnakePoint;
  let control2: SnakePoint;
  if (sides.kind === "turn") {
    const direction = sides.exit === "right" ? 1 : -1;
    control1 = { x: start.x + direction * bend, y: start.y };
    control2 = { x: end.x + direction * bend, y: end.y };
  } else {
    const middle = (end.x - start.x) / 2;
    control1 = { x: start.x + middle, y: start.y };
    control2 = { x: end.x - middle, y: end.y };
  }
  const n = (value: number): string => String(Math.round(value * 10) / 10);
  return {
    start,
    end,
    control1,
    control2,
    d: `M ${n(start.x)} ${n(start.y)} C ${n(control1.x)} ${n(control1.y)}, ${n(control2.x)} ${n(control2.y)}, ${n(end.x)} ${n(end.y)}`,
  };
}
</script>

<script setup lang="ts">
/**
 * 第二幕「理思路」画布：把卡片排成一条能走通的路。
 *
 * 操作有三套，结果完全一样：点卡片再点落点（触屏）、拖拽（鼠标）、每张卡自带的
 * 按钮（键盘与读屏）。没放的卡留在「备选」，觉得无关的放进「用不上」。
 *
 * 主线是蛇形折返网格：DOM 按逻辑顺序排列，列数随可用宽度与卡片数计算，奇数行反向，
 * 连线用的是相邻卡片经测量后的真实位置，所以换列、增删卡、字体加载后都能对齐。
 *
 * 画布不提示哪张是干扰项——服务端也没有告诉前端。标出来的卡（glow）来自判定结果
 * 或学生主动求助。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch, type CSSProperties } from "vue";

import type { ThreadCard, ThreadView } from "@/api/pbl";

const props = defineProps<{
  thread: ThreadView;
  placed: string[];
  excluded: string[];
  /** 判定指出的断点：第几张（0 起）前面接不上。 */
  at?: number | null;
  glow?: string | null;
  readonly?: boolean;
  /** snake = 原有的按宽折回；column = 强制竖向一列（第二幕右栏）。 */
  mode?: "snake" | "column";
}>();
const emit = defineEmits<{ change: [placed: string[], excluded: string[]] }>();

const held = ref<string | null>(null);
const over = ref<string | null>(null);
const canvasRef = ref<HTMLElement | null>(null);
const wrapRef = ref<HTMLElement | null>(null);
const flowRef = ref<HTMLElement | null>(null);

/** 拖动卡片时，靠近滚动容器上下边缘就按距离加速滚动。 */
let dragY: number | null = null;
let scrollFrame = 0;

function scrollParent(el: HTMLElement | null): HTMLElement | null {
  let node = el?.parentElement ?? null;
  while (node) {
    const style = getComputedStyle(node);
    const overflowY = style.overflowY;
    if (
      (overflowY === "auto" || overflowY === "scroll") &&
      node.scrollHeight > node.clientHeight + 1
    ) {
      return node;
    }
    node = node.parentElement;
  }
  return (document.scrollingElement as HTMLElement | null) ?? null;
}

function edgeTick(): void {
  scrollFrame = 0;
  if (dragY === null) return;
  const scroller = scrollParent(canvasRef.value);
  if (scroller) {
    if (scroller.scrollHeight <= scroller.clientHeight + 1) {
      dragY = null;
      return;
    }
    const rect = scroller.getBoundingClientRect();
    const edge = Math.min(112, Math.max(52, rect.height * 0.2));
    let dy = 0;
    if (dragY < rect.top + edge) {
      const strength = 1 - Math.max(0, dragY - rect.top) / edge;
      dy = -Math.max(4, Math.round(strength * 24));
    } else if (dragY > rect.bottom - edge) {
      const strength = 1 - Math.max(0, rect.bottom - dragY) / edge;
      dy = Math.max(4, Math.round(strength * 24));
    }
    if (dy) scroller.scrollTop += dy;
  }
  if (typeof window.requestAnimationFrame === "function") {
    scrollFrame = window.requestAnimationFrame(edgeTick);
  }
}

function startEdgeScroll(y: number): void {
  dragY = y;
  if (!scrollFrame && typeof window.requestAnimationFrame === "function") {
    scrollFrame = window.requestAnimationFrame(edgeTick);
  }
}

function endEdgeScroll(): void {
  dragY = null;
  if (scrollFrame && typeof window.cancelAnimationFrame === "function") {
    window.cancelAnimationFrame(scrollFrame);
  }
  scrollFrame = 0;
}

function onWindowDragOver(event: DragEvent): void {
  if (dragY === null) return;
  dragY = event.clientY;
}

const byId = computed(() => new Map(props.thread.cards.map((c) => [c.id, c])));
function cardsOf(ids: string[]): ThreadCard[] {
  return ids.flatMap((id) => byId.value.get(id) ?? []);
}
const line = computed(() => cardsOf(props.placed));
const aside = computed(() => cardsOf(props.excluded));
const tray = computed(() =>
  props.thread.cards.filter((c) => !props.placed.includes(c.id) && !props.excluded.includes(c.id)),
);
const whyOf = computed(() => new Map(props.thread.whys.map((w) => [w.id, w.why])));
const heldTitle = computed(() => (held.value ? byId.value.get(held.value)?.title : ""));
const broken = computed(() => (line.value.length > 0 ? (props.at ?? -1) : -1));

/* ---------------- 蛇形布局与连线 ---------------- */

const availableWidth = ref(0);
const vertical = computed(() => props.mode === "column");
const layout = computed(() =>
  vertical.value
    ? columnLayout(line.value.length)
    : snakeLayout(line.value.length, availableWidth.value),
);
const columns = computed(() => layout.value.columns);
const flowStyle = computed<CSSProperties>(() => ({
  gridTemplateColumns: `repeat(${columns.value}, minmax(0, 1fr))`,
}));
const links = ref<{ key: string; d: string; broken: boolean }[]>([]);

function cellStyle(cell: SnakeCell | undefined): CSSProperties {
  if (!cell) return {};
  return { gridColumn: String(cell.col + 1), gridRow: String(cell.row + 1) };
}

const tailCell = computed(() =>
  line.value.length ? snakeCell(line.value.length, columns.value) : null,
);
const tailStyle = computed<CSSProperties>(() =>
  tailCell.value ? cellStyle(tailCell.value) : { gridColumn: "1 / -1", gridRow: "1" },
);
const tailVisible = computed(
  () => held.value !== null || line.value.length === 0 || broken.value === line.value.length,
);

const linksSummary = computed(() => {
  const count = line.value.length;
  if (count < 2) return "";
  let text = `思路线共 ${count} 张卡，${vertical.value ? "按从上到下的顺序依次连线。" : "按蛇形顺序依次连线。"}`;
  const cut = broken.value;
  if (cut > 0 && cut < count) text += `第 ${cut + 1} 张前面接不上，入边用虚线标出。`;
  else if (cut === count) text += "最后一张后面还差一步。";
  return text;
});

let disposed = false;
let framePending = false;
let frame = 0;
let resizeObserver: ResizeObserver | null = null;
let fontSet: FontFaceSet | null = null;

/** 取相邻卡片实测矩形的中心边点重建 SVG 路径；任一张量不到尺寸时先不画。 */
function measureLinks(): void {
  if (disposed) return;
  const wrap = wrapRef.value;
  const count = line.value.length;
  if (!wrap || count < 2) {
    if (links.value.length) links.value = [];
    return;
  }
  const origin = wrap.getBoundingClientRect();
  const nodes = wrap.querySelectorAll<HTMLElement>(".canvas__card--placed");
  if (nodes.length !== count) {
    if (links.value.length) links.value = [];
    return;
  }
  const boxes: SnakeBox[] = [];
  nodes.forEach((node) => {
    const rect = node.getBoundingClientRect();
    boxes.push({
      left: rect.left - origin.left,
      top: rect.top - origin.top,
      width: rect.width,
      height: rect.height,
    });
  });
  if (boxes.some((box) => box.width < 1 || box.height < 1)) {
    if (links.value.length) links.value = [];
    return;
  }
  const next: { key: string; d: string; broken: boolean }[] = [];
  for (let index = 0; index < count - 1; index += 1) {
    const sides = snakeLinkSides(index, columns.value);
    const path = snakeLinkPath(boxes[index], boxes[index + 1], sides);
    next.push({
      key: `${line.value[index].id}->${line.value[index + 1].id}`,
      d: path.d,
      broken: broken.value === index + 1,
    });
  }
  links.value = next;
}

/** 可用宽度要扣掉网格左右给 U 形连线留的通道内边距。 */
function readAvailableWidth(): number {
  const el = flowRef.value;
  if (!el) return 0;
  const style = getComputedStyle(el);
  const inset = (parseFloat(style.paddingLeft) || 0) + (parseFloat(style.paddingRight) || 0);
  return Math.max(0, el.clientWidth - inset);
}

function refreshLayout(): void {
  if (disposed) return;
  const nextWidth = readAvailableWidth();
  if (Math.abs(nextWidth - availableWidth.value) > 0.5) availableWidth.value = nextWidth;
  void nextTick(() => {
    if (!disposed) measureLinks();
  });
}

function scheduleReflow(): void {
  if (disposed) return;
  if (typeof window.requestAnimationFrame !== "function") {
    refreshLayout();
    return;
  }
  if (framePending) return;
  framePending = true;
  frame = window.requestAnimationFrame(() => {
    framePending = false;
    frame = 0;
    refreshLayout();
  });
}

watch([line, columns, held, () => Boolean(props.readonly), () => props.mode], () => scheduleReflow(), {
  flush: "post",
});

function isPinned(id: string): boolean {
  return props.thread.pinned.includes(id);
}

function pick(id: string): void {
  if (props.readonly) return;
  held.value = held.value === id ? null : id;
}

/** 把卡放到思路线的第 index 个位置（从原位置抽出后再插入）。 */
function place(id: string, index: number): void {
  const from = props.placed.indexOf(id);
  const next = props.placed.filter((c) => c !== id);
  next.splice(from >= 0 && from < index ? index - 1 : index, 0, id);
  held.value = null;
  emit("change", next, props.excluded.filter((c) => c !== id));
}

function setAside(id: string): void {
  if (isPinned(id)) return;
  held.value = null;
  emit(
    "change",
    props.placed.filter((c) => c !== id),
    props.excluded.includes(id) ? props.excluded : [...props.excluded, id],
  );
}

function putBack(id: string): void {
  if (isPinned(id)) return;
  held.value = null;
  emit("change", props.placed.filter((c) => c !== id), props.excluded.filter((c) => c !== id));
}

function move(id: string, step: -1 | 1): void {
  const from = props.placed.indexOf(id);
  const to = from + step;
  if (to < 0 || to >= props.placed.length) return;
  const next = [...props.placed];
  [next[from], next[to]] = [next[to], next[from]];
  emit("change", next, props.excluded);
}

function onDragStart(event: DragEvent, id: string): void {
  held.value = id;
  startEdgeScroll(Number.isFinite(event.clientY) ? event.clientY : 0);
  event.dataTransfer?.setData("text/plain", id);
  if (event.dataTransfer) event.dataTransfer.effectAllowed = "move";
}

function onDrop(target: number | "aside" | "tray"): void {
  const id = held.value;
  over.value = null;
  endEdgeScroll();
  if (!id) return;
  if (target === "aside") setAside(id);
  else if (target === "tray") putBack(id);
  else place(id, target);
}

function onDragEnd(): void {
  held.value = null;
  endEdgeScroll();
}

onMounted(() => {
  window.addEventListener("dragover", onWindowDragOver);
  window.addEventListener("resize", scheduleReflow);
  const el = flowRef.value;
  if (el && typeof ResizeObserver !== "undefined") {
    resizeObserver = new ResizeObserver(() => scheduleReflow());
    resizeObserver.observe(el);
  }
  if (typeof document !== "undefined" && document.fonts) {
    fontSet = document.fonts;
    fontSet.addEventListener("loadingdone", scheduleReflow);
    void fontSet.ready
      .then(() => {
        if (!disposed) scheduleReflow();
      })
      .catch(() => undefined);
  }
  refreshLayout();
});

onBeforeUnmount(() => {
  disposed = true;
  endEdgeScroll();
  window.removeEventListener("dragover", onWindowDragOver);
  window.removeEventListener("resize", scheduleReflow);
  if (framePending && typeof window.cancelAnimationFrame === "function") {
    window.cancelAnimationFrame(frame);
  }
  framePending = false;
  frame = 0;
  resizeObserver?.disconnect();
  resizeObserver = null;
  fontSet?.removeEventListener("loadingdone", scheduleReflow);
  fontSet = null;
});
</script>

<template>
  <div
    ref="canvasRef"
    class="canvas"
    :class="{
      'canvas--holding': held,
      'canvas--single': readonly && !aside.length,
      'canvas--rail': mode === 'column',
    }"
  >
    <p v-if="held" class="canvas__status" role="status">
      拿着「{{ heldTitle }}」，点一个落点放下，或再点它一次取消。
    </p>

    <section class="canvas__line" aria-label="思路线">
      <h3 class="canvas__title">我的思路</h3>
      <div ref="wrapRef" class="canvas__flow-wrap">
        <svg class="canvas__links" aria-hidden="true" focusable="false">
          <path
            v-for="link in links"
            :key="link.key"
            class="canvas__link"
            :class="{ 'canvas__link--broken': link.broken }"
            :d="link.d"
          />
        </svg>
        <ol
          ref="flowRef"
          class="canvas__flow"
          data-test="pbl-thread-line"
          :style="flowStyle"
        >
          <li
            v-for="(card, index) in line"
            :key="card.id"
            class="canvas__step"
            :data-row="layout.cells[index]?.row"
            :data-col="layout.cells[index]?.col"
            :style="cellStyle(layout.cells[index])"
          >
            <button
              v-if="!readonly"
              type="button"
              class="canvas__slot canvas__slot--before"
              :class="{
                'canvas__slot--over': over === `s${index}`,
                'canvas__slot--broken': broken === index,
              }"
              :disabled="!held"
              :data-test="`pbl-slot-${index}`"
              :aria-label="`放在第 ${index + 1} 位`"
              @click="held && place(held, index)"
              @dragover.prevent="over = `s${index}`"
              @dragleave="over = null"
              @drop.prevent="onDrop(index)"
            >
              {{ held ? "放在这里" : broken === index ? "这里接不上" : "" }}
            </button>
            <article
              class="canvas__card canvas__card--placed"
              :class="{
                'canvas__card--held': held === card.id,
                'canvas__card--glow': glow === card.id,
              }"
              :draggable="!readonly"
              :data-test="`pbl-placed-${card.id}`"
              @dragstart="onDragStart($event, card.id)"
              @dragend="onDragEnd"
            >
              <component
                :is="readonly ? 'div' : 'button'"
                :type="readonly ? undefined : 'button'"
                class="canvas__face"
                @click="pick(card.id)"
              >
                <span class="canvas__no">{{ index + 1 }}</span>
                <span class="canvas__text">
                  <strong>{{ card.title }}</strong>
                  <small>{{ card.detail }}</small>
                  <em v-if="isPinned(card.id)">提示帮你落定的</em>
                </span>
              </component>
              <span v-if="!readonly" class="canvas__tools">
                <button
                  type="button"
                  :disabled="index === 0"
                  :aria-label="`把「${card.title}」往前移`"
                  @click="move(card.id, -1)"
                >
                  ↑
                </button>
                <button
                  type="button"
                  :disabled="index === line.length - 1"
                  :aria-label="`把「${card.title}」往后移`"
                  @click="move(card.id, 1)"
                >
                  ↓
                </button>
                <button
                  v-if="!isPinned(card.id)"
                  type="button"
                  :aria-label="`把「${card.title}」放回备选`"
                  @click="putBack(card.id)"
                >
                  取下
                </button>
              </span>
            </article>
          </li>
          <li
            v-if="!readonly"
            class="canvas__step canvas__step--tail"
            :class="{ 'is-visible': tailVisible, 'canvas__step--empty': line.length === 0 }"
            :style="tailStyle"
          >
            <button
              type="button"
              class="canvas__slot"
              :class="{
                'canvas__slot--over': over === 'end',
                'canvas__slot--empty': line.length === 0,
                'canvas__slot--broken': broken === line.length,
              }"
              :disabled="!held"
              data-test="pbl-slot-end"
              aria-label="接在最后"
              @click="held && place(held, line.length)"
              @dragover.prevent="over = 'end'"
              @dragleave="over = null"
              @drop.prevent="onDrop(line.length)"
            >
              <template v-if="held">放在这里</template>
              <template v-else-if="line.length === 0">挑一张卡，作为思路的第一步</template>
              <template v-else-if="broken === line.length">后面还差一步</template>
            </button>
          </li>
        </ol>
        <p class="canvas__sr" data-test="pbl-thread-links">{{ linksSummary }}</p>
      </div>
    </section>

    <div v-if="!readonly || aside.length" class="canvas__pools">
      <section
        v-if="!readonly"
        class="canvas__tray"
        aria-label="备选卡片"
        @dragover.prevent="over = 'tray'"
        @drop.prevent="onDrop('tray')"
      >
        <h3 class="canvas__title">备选卡片</h3>
        <p v-if="tray.length === 0" class="canvas__empty">每张卡都有去处了。</p>
        <article
          v-for="card in tray"
          :key="card.id"
          class="canvas__card"
          :class="{
            'canvas__card--held': held === card.id,
            'canvas__card--glow': glow === card.id,
          }"
          draggable="true"
          :data-test="`pbl-tray-${card.id}`"
          @dragstart="onDragStart($event, card.id)"
          @dragend="onDragEnd"
        >
          <button type="button" class="canvas__face" @click="pick(card.id)">
            <span class="canvas__text">
              <strong>{{ card.title }}</strong>
              <small>{{ card.detail }}</small>
            </span>
          </button>
          <span class="canvas__tools">
            <button
              type="button"
              :data-test="`pbl-append-${card.id}`"
              :aria-label="`把「${card.title}」接在思路后面`"
              @click="place(card.id, placed.length)"
            >
              接在后面
            </button>
            <button
              type="button"
              :data-test="`pbl-aside-${card.id}`"
              :aria-label="`「${card.title}」用不上`"
              @click="setAside(card.id)"
            >
              用不上
            </button>
          </span>
        </article>
      </section>

      <section
        class="canvas__aside"
        :class="{ 'canvas__aside--over': over === 'aside' }"
        aria-label="用不上的卡片"
        @dragover.prevent="over = 'aside'"
        @dragleave="over = null"
        @drop.prevent="onDrop('aside')"
      >
        <h3 class="canvas__title">用不上</h3>
        <p v-if="aside.length === 0" class="canvas__empty">
          有些卡看着有道理，这个问题其实不需要它。
        </p>
        <article
          v-for="card in aside"
          :key="card.id"
          class="canvas__card"
          :class="{ 'canvas__card--glow': glow === card.id }"
        >
          <div class="canvas__face">
            <span class="canvas__text">
              <strong>{{ card.title }}</strong>
              <small>{{ whyOf.get(card.id) || card.detail }}</small>
            </span>
          </div>
          <span v-if="!readonly" class="canvas__tools">
            <button type="button" :aria-label="`把「${card.title}」拿回来`" @click="putBack(card.id)">
              拿回来
            </button>
          </span>
        </article>
      </section>
    </div>
  </div>
</template>

<style scoped>
.canvas {
  display: flex;
  flex-direction: column;
  /* 第二幕里它是 .micro__main 的 flex 子项：有剩余高度时由米色纸面吃掉。 */
  flex: 1 0 auto;
  gap: var(--sp-3);
  min-width: 0;
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  background-color: var(--c-paper-bg);
  background-image: radial-gradient(circle, var(--c-paper-dot) 1.1px, transparent 1.2px);
  background-size: var(--paper-dot-gap-canvas) var(--paper-dot-gap-canvas);
}
.canvas__status {
  position: sticky;
  top: 0;
  z-index: 2;
  margin: 0;
  padding: var(--sp-1) var(--sp-3);
  border-radius: var(--r-sm);
  background: var(--c-project);
  color: var(--c-text-inverse);
  font-size: var(--fs-xs);
  line-height: 1.5;
}
.canvas__title {
  margin: 0 0 6px;
  font-size: var(--fs-sm);
  font-weight: 650;
}
.canvas__line {
  min-width: 0;
}
.canvas__flow-wrap {
  position: relative;
  min-width: 0;
}
.canvas__links {
  position: absolute;
  inset: 0;
  z-index: 0;
  width: 100%;
  height: 100%;
  overflow: visible;
  pointer-events: none;
}
.canvas__link {
  fill: none;
  stroke: var(--c-project);
  stroke-width: 2;
  stroke-linecap: round;
  opacity: 0.55;
}
.canvas__link--broken {
  stroke: var(--co-notice-title);
  stroke-dasharray: 5 4;
  opacity: 0.9;
}
.canvas__flow {
  position: relative;
  z-index: 1;
  display: grid;
  grid-template-columns: repeat(1, minmax(0, 1fr));
  gap: 20px 22px;
  margin: 0;
  /* 左右留 16px 通道，让行尾的 U 形连线从网格外侧绕到下一行。 */
  padding: 4px 16px 2px;
  list-style: none;
}
.canvas__step {
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.canvas__step .canvas__card--placed {
  flex: 1 1 auto;
}
.canvas__step--tail {
  display: none;
}
.canvas__step--tail.is-visible {
  display: flex;
}
.canvas__slot {
  display: none;
  align-items: center;
  justify-content: center;
  width: 100%;
  font: inherit;
  font-size: var(--fs-xs);
  text-align: center;
  cursor: pointer;
}
.canvas__slot--broken,
.canvas__slot--empty {
  display: flex;
}
.canvas__slot--broken {
  min-height: 22px;
  margin: 0 0 4px;
  padding: 0 4px;
  border: 0;
  background: none;
  color: var(--co-notice-title);
  font-weight: 650;
  line-height: 1.35;
}
.canvas__slot--empty {
  min-height: 60px;
  padding: 10px 12px;
  border: 1px dashed var(--c-paper-rule);
  border-radius: var(--r-md);
  background: transparent;
  color: var(--c-text-muted);
  line-height: 1.45;
}
.canvas--holding .canvas__slot {
  display: flex;
  min-height: 44px;
  margin: 0 0 4px;
  padding: 4px 8px;
  border: 1px dashed var(--c-project);
  border-radius: var(--r-md);
  background: var(--c-project-soft);
  color: var(--c-project);
  font-weight: 400;
  line-height: 1.35;
}
.canvas--holding .canvas__slot--over {
  border-style: solid;
  box-shadow: inset 0 0 0 1px var(--c-project);
}
.canvas__card {
  display: flex;
  flex-direction: column;
  min-width: 0;
  border: 1px solid var(--c-border-strong);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-1);
}
.canvas__card--held {
  border-color: var(--c-project);
  box-shadow: 0 0 0 2px var(--c-project);
}
.canvas__card--glow {
  border-color: var(--co-notice-edge);
  background: var(--co-notice-bg);
}
.canvas__face {
  display: flex;
  align-items: flex-start;
  gap: var(--sp-2);
  width: 100%;
  min-height: 44px;
  padding: 8px 10px;
  border: 0;
  background: none;
  color: inherit;
  font: inherit;
  text-align: left;
}
button.canvas__face {
  cursor: grab;
}
.canvas__no {
  flex: none;
  width: 24px;
  height: 24px;
  border-radius: 50%;
  background: var(--c-project);
  color: var(--c-text-inverse);
  font-size: var(--fs-xs);
  font-weight: 650;
  line-height: 24px;
  text-align: center;
}
.canvas__text {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
  overflow-wrap: anywhere;
}
.canvas__text strong {
  font-size: 14px;
  font-weight: 650;
  line-height: 1.35;
}
.canvas__text small {
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  line-height: 1.45;
}
.canvas__text em {
  color: var(--c-project);
  font-size: 11px;
  font-style: normal;
  line-height: 1.35;
}
.canvas__tools {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-1);
  margin-top: auto;
  padding: 0 8px 6px;
}
.canvas__card--placed .canvas__tools {
  padding-left: 42px;
}
.canvas__tools button {
  min-width: 34px;
  min-height: 30px;
  padding: 0 7px;
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
  background: var(--c-bg);
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-xs);
  line-height: 1.2;
  cursor: pointer;
}
.canvas__tools button:hover:not(:disabled) {
  border-color: var(--c-project);
  color: var(--c-project);
}
.canvas__tools button:disabled {
  opacity: 0.4;
  cursor: default;
}
.canvas__pools {
  display: grid;
  grid-template-columns: minmax(0, 1.45fr) minmax(0, 1fr);
  align-items: start;
  gap: var(--sp-3);
  min-width: 0;
}
.canvas__tray {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 220px), 1fr));
  align-content: start;
  align-items: stretch;
  gap: var(--sp-2);
  min-width: 0;
}
.canvas__aside {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 180px), 1fr));
  align-content: start;
  align-items: stretch;
  gap: var(--sp-2);
  min-width: 0;
}
.canvas__tray > .canvas__title,
.canvas__tray > .canvas__empty,
.canvas__aside > .canvas__title,
.canvas__aside > .canvas__empty {
  grid-column: 1 / -1;
}
.canvas__aside--over {
  outline: 2px dashed var(--c-project);
  outline-offset: var(--sp-1);
}
.canvas__empty {
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  line-height: 1.45;
}
.canvas__sr {
  position: absolute;
  width: 1px;
  height: 1px;
  margin: -1px;
  padding: 0;
  overflow: hidden;
  clip: rect(0 0 0 0);
  clip-path: inset(50%);
  white-space: nowrap;
  border: 0;
}
@media (max-width: 900px) {
  .canvas {
    padding: 8px;
  }
  .canvas__pools {
    grid-template-columns: minmax(0, 1fr);
  }
  .canvas__aside {
    padding-top: var(--sp-2);
    border-top: 1px dashed var(--c-paper-rule);
  }
}
@media (max-width: 640px) {
  .canvas__flow {
    gap: 16px 16px;
  }
}
@media (pointer: coarse), (any-pointer: coarse), (max-width: 1080px) {
  .canvas__tools button {
    min-width: 44px;
    min-height: 44px;
  }
}

/**
 * 第二幕「理思路」的两栏画布：左栏备选卡一张一行，右栏思路卡竖向排开。
 * 断点看的是 .micro--thread .micro__layout 的容器宽度（见 PblMicroView），
 * 不是窗口宽度，所以滚动条、页面留白不会把两栏判错。
 */
@container (min-width: 640px) {
  .canvas--rail {
    flex-direction: row;
    flex-wrap: wrap;
    align-items: flex-start;
    column-gap: var(--sp-3);
    row-gap: var(--sp-2);
  }
  .canvas--rail > .canvas__status {
    flex: 0 0 100%;
  }
  .canvas--rail > .canvas__pools {
    order: 1;
    flex: 0 0 clamp(216px, 26%, 300px);
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
    min-width: 0;
  }
  .canvas--rail > .canvas__line {
    order: 2;
    flex: 1 1 0;
    min-width: 0;
  }
  .canvas--rail > .canvas__pools .canvas__tray,
  .canvas--rail > .canvas__pools .canvas__aside {
    grid-template-columns: minmax(0, 1fr);
  }
  .canvas--rail > .canvas__pools .canvas__aside {
    padding-top: var(--sp-2);
    border-top: 1px dashed var(--c-paper-rule);
  }
  .canvas--rail .canvas__title {
    margin-bottom: 4px;
  }
  .canvas--rail .canvas__flow {
    gap: var(--sp-2);
    padding-top: 2px;
    padding-bottom: 2px;
  }
  /* 思路卡：操作键挪到右侧同一行，不再每张卡下面多占一条工具栏。 */
  .canvas--rail .canvas__card--placed {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
  }
  .canvas--rail .canvas__card--placed .canvas__face {
    min-width: 0;
    min-height: 40px;
    padding: 6px 8px;
  }
  .canvas--rail .canvas__card--placed .canvas__no {
    width: 22px;
    height: 22px;
    line-height: 22px;
  }
  .canvas--rail .canvas__card--placed .canvas__tools {
    flex-wrap: nowrap;
    align-self: center;
    margin-top: 0;
    padding: 0 6px 0 0;
  }
  .canvas--rail .canvas__card--placed .canvas__tools button {
    padding: 0 6px;
  }
  .canvas--rail .canvas__pools .canvas__face {
    padding: 6px 8px;
  }
  .canvas--rail .canvas__pools .canvas__tools {
    padding: 0 6px 4px;
  }
}
</style>
