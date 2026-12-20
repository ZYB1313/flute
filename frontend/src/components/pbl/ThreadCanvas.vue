<script setup lang="ts">
/**
 * 第二幕「理思路」画布：把卡片排成一条能走通的路。
 *
 * 操作有三套，结果完全一样：点卡片再点落点（触屏）、拖拽（鼠标）、每张卡自带的
 * 按钮（键盘与读屏）。没放的卡留在「备选」，觉得无关的放进「用不上」。
 *
 * 画布不提示哪张是干扰项——服务端也没有告诉前端。标出来的卡（glow）来自判定结果
 * 或学生主动求助。
 */
import { computed, onBeforeUnmount, onMounted, ref } from "vue";

import type { ThreadCard, ThreadView } from "@/api/pbl";

const props = defineProps<{
  thread: ThreadView;
  placed: string[];
  excluded: string[];
  /** 判定指出的断点：第几张（0 起）前面接不上。 */
  at?: number | null;
  glow?: string | null;
  readonly?: boolean;
}>();
const emit = defineEmits<{ change: [placed: string[], excluded: string[]] }>();

const held = ref<string | null>(null);
const over = ref<string | null>(null);
const canvasRef = ref<HTMLElement | null>(null);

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

onMounted(() => window.addEventListener("dragover", onWindowDragOver));
onBeforeUnmount(() => {
  endEdgeScroll();
  window.removeEventListener("dragover", onWindowDragOver);
});
</script>

<template>
  <div
    ref="canvasRef"
    class="canvas"
    :class="{ 'canvas--holding': held, 'canvas--single': readonly && !aside.length }"
  >
    <p v-if="held" class="canvas__status" role="status">
      拿着「{{ heldTitle }}」，点一个落点放下，或再点它一次取消。
    </p>

    <section aria-label="思路线">
      <h3 class="canvas__title">我的思路</h3>
      <ol class="canvas__flow" data-test="pbl-thread-line">
        <template v-for="(card, index) in line" :key="card.id">
          <li class="canvas__slot-row">
            <button
              v-if="!readonly"
              type="button"
              class="canvas__slot"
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
          </li>
          <li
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
          </li>
        </template>
        <li v-if="!readonly" class="canvas__slot-row canvas__slot-row--end">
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
    </section>

    <div v-if="!readonly || aside.length" class="canvas__pools">
      <section
        v-if="!readonly"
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
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr);
  gap: var(--sp-5);
  padding: var(--sp-4);
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  background-color: var(--c-paper-bg);
  background-image: radial-gradient(circle, var(--c-paper-dot) 1.1px, transparent 1.2px);
  background-size: var(--paper-dot-gap-canvas) var(--paper-dot-gap-canvas);
}
.canvas--single {
  grid-template-columns: minmax(0, 1fr);
}
.canvas__status {
  position: sticky;
  top: 0;
  z-index: 2;
  grid-column: 1 / -1;
  margin: 0;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--r-sm);
  background: var(--c-project);
  color: var(--c-text-inverse);
  font-size: var(--fs-sm);
}
.canvas__title {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-sm);
  font-weight: 650;
}
.canvas__flow {
  margin: 0;
  padding: 0;
  list-style: none;
}
.canvas__slot-row {
  position: relative;
  min-height: 18px;
}
/* 装订线：把放好的卡串成一条路。 */
.canvas__slot-row:not(:first-child, .canvas__slot-row--end)::before {
  content: "";
  position: absolute;
  top: 0;
  bottom: 0;
  left: 27px;
  border-left: 2px solid var(--c-paper-rule);
}
.canvas__slot {
  position: relative;
  width: 100%;
  min-height: 18px;
  padding: 0 0 0 48px;
  border: 0;
  background: none;
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-sm);
  text-align: left;
}
.canvas__slot--empty {
  min-height: 72px;
  padding: var(--sp-3);
  border: 1px dashed var(--c-paper-rule);
  border-radius: var(--r-md);
  text-align: center;
}
.canvas__slot--broken {
  min-height: 32px;
  color: var(--co-notice-title);
  font-weight: 650;
}
.canvas--holding .canvas__slot {
  min-height: 44px;
  margin: var(--sp-1) 0;
  padding: var(--sp-2);
  border: 1px dashed var(--c-project);
  border-radius: var(--r-md);
  background: var(--c-project-soft);
  color: var(--c-project);
  text-align: center;
  cursor: pointer;
}
.canvas--holding .canvas__slot--over {
  border-style: solid;
}
.canvas__card {
  border: 1px solid var(--c-border-strong);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-1);
}
.canvas__pools .canvas__card + .canvas__card {
  margin-top: var(--sp-2);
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
  gap: var(--sp-3);
  width: 100%;
  min-height: 44px;
  padding: var(--sp-3);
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
  width: 28px;
  height: 28px;
  border-radius: 50%;
  background: var(--c-project);
  color: var(--c-text-inverse);
  font-size: var(--fs-sm);
  font-weight: 650;
  line-height: 28px;
  text-align: center;
}
.canvas__text {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.canvas__text small {
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.6;
}
.canvas__text em {
  color: var(--c-project);
  font-size: var(--fs-xs);
  font-style: normal;
}
.canvas__tools {
  display: flex;
  gap: var(--sp-1);
  padding: 0 var(--sp-2) var(--sp-2);
}
.canvas__card--placed .canvas__tools {
  padding-left: 52px;
}
.canvas__tools button {
  min-width: 36px;
  min-height: 32px;
  padding: 0 var(--sp-2);
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
  background: var(--c-bg);
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-sm);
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
  display: flex;
  flex-direction: column;
  gap: var(--sp-5);
}
.canvas__aside {
  padding-top: var(--sp-4);
  border-top: 1px dashed var(--c-paper-rule);
}
.canvas__aside--over {
  outline: 2px dashed var(--c-project);
  outline-offset: var(--sp-2);
}
.canvas__empty {
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}
@media (max-width: 900px) {
  .canvas {
    grid-template-columns: minmax(0, 1fr);
    padding: var(--sp-3);
  }
}
@media (pointer: coarse) {
  .canvas__tools button {
    min-width: 44px;
    min-height: 44px;
  }
}
</style>
