<script setup lang="ts">
/**
 * 批注药丸浮层（v1.7 需求3）。
 *
 * 平板/电脑端点击已有高亮弹出：无批注可新增、有批注可修改。
 * 定位三原则（纯函数 placePopover，可单测）：
 *  - 不遮文字：默认浮在 mark 下方间隙；下方不足翻转上方；上下都不够时
 *    取左/右较宽侧隙垂直居中，绝不盖住高亮行本身；
 *  - 不出屏幕：四边 clamp 8px，高度超可用空间时内滚；
 *  - 滚动/转屏跟随：按 mark 重取 rect 重定位，mark 离开 DOM 则关闭。
 *
 * 保存复用 highlight store.saveAnnotation（PATCH 仅 annotation，后端已存在）；
 * 失败保留草稿不关窗，成功 emit saved 由宿主刷新红点。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";

import { placePopover, type PopoverPlace } from "@/composables/usePopoverPlace";
import { useHighlightStore } from "@/stores/highlight";

const props = defineProps<{
  /** 目标画线 id。 */
  highlightId: string;
  /** 触发点击时 mark 的屏幕矩形（JSON  plain object）。 */
  anchorRect: { top: number; left: number; bottom: number; right: number; width: number; height: number };
  /** 正文容器，用于滚动跟随重取 rect。 */
  root: HTMLElement | null;
}>();

const emit = defineEmits<{
  (e: "close"): void;
  (e: "saved"): void;
}>();

const store = useHighlightStore();

/** 浮层宽度：桌面/平板统一 320，四边 clamp 由定位纯函数保证。 */
const POPOVER_W = 320;

const item = computed(() => store.items.find((i) => i.id === props.highlightId));
const draft = ref("");
const saving = ref(false);
const errorText = ref("");
const place = ref<PopoverPlace>({ top: 0, left: 0, maxHeight: 320 });
const panel = ref<HTMLElement | null>(null);

watch(
  () => props.highlightId,
  () => {
    draft.value = item.value?.annotation ?? "";
    errorText.value = "";
  },
  { immediate: true },
);

function currentRect(): DOMRect | null {
  const mark = props.root?.querySelector(
    `mark[data-highlight-id="${CSS.escape(props.highlightId)}"]`,
  );
  return mark ? mark.getBoundingClientRect() : null;
}

function reposition(): void {
  const rect = currentRect();
  if (!rect) {
    emit("close");
    return;
  }
  const natural = panel.value?.offsetHeight ?? 180;
  place.value = placePopover(
    rect,
    { w: POPOVER_W, h: Math.min(natural, 320) },
    { w: window.innerWidth, h: window.innerHeight },
  );
}

async function save(): Promise<void> {
  if (saving.value) return;
  saving.value = true;
  errorText.value = "";
  const ok = await store.saveAnnotation(props.highlightId, draft.value.trim());
  saving.value = false;
  if (!ok) {
    errorText.value = store.error ?? "保存批注失败，请重试";
    return; // 失败保留草稿不关窗
  }
  emit("saved");
  emit("close");
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === "Escape") emit("close");
}

onMounted(() => {
  void nextTick(reposition);
  window.addEventListener("resize", reposition);
  // 捕获阶段：正文滚动区不是 window，scroll 不冒泡。
  document.addEventListener("scroll", reposition, true);
  document.addEventListener("keydown", onKeydown);
});

onBeforeUnmount(() => {
  window.removeEventListener("resize", reposition);
  document.removeEventListener("scroll", reposition, true);
  document.removeEventListener("keydown", onKeydown);
});
</script>

<template>
  <div
    ref="panel"
    class="annotation-popover"
    data-test="annotation-popover"
    :style="{
      top: `${place.top}px`,
      left: `${place.left}px`,
      width: `${POPOVER_W}px`,
      maxHeight: `${place.maxHeight}px`,
    }"
    @mousedown.stop
  >
    <div class="annotation-popover__head">
      <span class="annotation-popover__title">{{ item?.annotation ? "修改批注" : "加批注" }}</span>
      <button class="annotation-popover__close" type="button" aria-label="关闭" @click="emit('close')">
        ×
      </button>
    </div>
    <textarea
      v-model="draft"
      class="annotation-popover__input"
      data-test="annotation-input"
      rows="3"
      placeholder="写点批注…（清空保存即删除批注）"
    />
    <p v-if="errorText" class="annotation-popover__error">{{ errorText }}</p>
    <div class="annotation-popover__actions">
      <button type="button" class="annotation-popover__cancel" @click="emit('close')">取消</button>
      <button
        type="button"
        class="annotation-popover__save"
        data-test="annotation-save"
        :disabled="saving"
        @click="save"
      >
        {{ saving ? "保存中…" : "保存" }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.annotation-popover {
  position: fixed;
  z-index: 60;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  overflow-y: auto;
  border: 1px solid var(--c-border);
  border-radius: 14px;
  background: var(--c-bg-elevated, var(--c-bg));
  box-shadow: 0 8px 28px rgb(0 0 0 / 18%);
}
.annotation-popover__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.annotation-popover__title {
  font-size: 13px;
  font-weight: 600;
  color: var(--c-text);
}
.annotation-popover__close {
  border: 0;
  background: none;
  color: var(--c-text-muted);
  font-size: 16px;
  cursor: pointer;
  line-height: 1;
  padding: 2px 4px;
}
.annotation-popover__input {
  resize: vertical;
  min-height: 64px;
  max-height: 160px;
  border: 1px solid var(--c-border);
  border-radius: 8px;
  background: var(--c-bg);
  color: var(--c-text);
  padding: 8px;
  font-size: 13px;
  line-height: 1.6;
}
.annotation-popover__error {
  margin: 0;
  font-size: 12px;
  color: var(--c-danger, #d4380d);
}
.annotation-popover__actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
.annotation-popover__cancel,
.annotation-popover__save {
  border-radius: 999px;
  padding: 4px 14px;
  font-size: 13px;
  cursor: pointer;
}
.annotation-popover__cancel {
  border: 1px solid var(--c-border);
  background: none;
  color: var(--c-text-muted);
}
.annotation-popover__save {
  border: 0;
  background: var(--c-accent);
  color: #fff;
}
.annotation-popover__save:disabled {
  opacity: 0.6;
  cursor: default;
}
</style>
