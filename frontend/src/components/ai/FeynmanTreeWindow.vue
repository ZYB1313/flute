<script setup lang="ts">
/**
 * 学习中的对话树浮窗（v3.3.0）：宽屏悬浮在笔记区上方，拖标题栏移动、可收起；
 * ≤900 时盖满抽屉。内容由 FeynmanTree 负责，这里只管容器。
 */
import { computed, ref } from "vue";

const props = defineProps<{ title: string; cover?: boolean }>();
const emit = defineEmits<{ (e: "close"): void }>();

const MARGIN = 8;
const root = ref<HTMLElement | null>(null);
const at = ref<{ x: number; y: number } | null>(null);
let grab: { x: number; y: number } | null = null;

const style = computed(() =>
  props.cover || at.value === null
    ? {}
    : { left: `${at.value.x}px`, top: `${at.value.y}px`, right: "auto" },
);

function onDown(event: PointerEvent): void {
  if (props.cover || root.value === null || (event.target as HTMLElement).closest("button")) return;
  const rect = root.value.getBoundingClientRect();
  grab = { x: event.clientX - rect.left, y: event.clientY - rect.top };
  (event.currentTarget as HTMLElement).setPointerCapture?.(event.pointerId);
}

/** 始终留在视口内，标题栏不会被拖出屏幕够不着。 */
function onMove(event: PointerEvent): void {
  if (grab === null || root.value === null) return;
  const clamp = (value: number, size: number, limit: number): number =>
    Math.min(Math.max(value, MARGIN), Math.max(MARGIN, limit - size - MARGIN));
  at.value = {
    x: clamp(event.clientX - grab.x, root.value.offsetWidth, window.innerWidth),
    y: clamp(event.clientY - grab.y, root.value.offsetHeight, window.innerHeight),
  };
}

function onUp(): void {
  grab = null;
}
</script>

<template>
  <aside
    ref="root"
    class="ftree-window"
    :class="{ 'ftree-window--cover': cover }"
    :style="style"
    aria-label="对话树"
    data-test="tree-window"
  >
    <header
      class="ftree-window__head"
      data-test="tree-head"
      @pointerdown="onDown"
      @pointermove="onMove"
      @pointerup="onUp"
      @pointercancel="onUp"
    >
      <span class="ftree-window__title">对话树 · {{ title }}</span>
      <button
        type="button"
        class="ftree-window__close"
        data-test="tree-collapse"
        aria-label="收起对话树"
        @click="emit('close')"
      >
        收起
      </button>
    </header>
    <div class="ftree-window__body"><slot /></div>
  </aside>
</template>

<style scoped>
.ftree-window {
  position: fixed;
  top: 84px;
  right: calc(var(--w-ai-rail) + 12px);
  z-index: var(--z-drawer);
  width: min(340px, 40vw);
  max-height: 72vh;
  display: flex;
  flex-direction: column;
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  color: var(--c-text);
  box-shadow: var(--shadow-3);
}
.ftree-window--cover {
  position: absolute;
  inset: 0;
  width: auto;
  max-height: none;
  border: 0;
  border-radius: 0;
  box-shadow: none;
}
.ftree-window__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border-bottom: 1px solid var(--c-border);
  cursor: grab;
  touch-action: none;
  user-select: none;
}
.ftree-window--cover .ftree-window__head {
  cursor: default;
}
.ftree-window__title {
  overflow: hidden;
  font-size: var(--fs-sm);
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ftree-window__close {
  flex: none;
  min-height: 32px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: none;
  color: inherit;
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
}
.ftree-window__body {
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: var(--sp-3);
}
@media (pointer: coarse) {
  .ftree-window__close {
    min-width: 44px;
    min-height: 44px;
  }
}
</style>
