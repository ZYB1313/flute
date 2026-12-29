<script setup lang="ts">
/**
 * 综合测试章节多选（v1.7 需求6 → v1.8 弹窗化）。
 *
 * 仅限正文（kind=md 且非元信息页，与后端 is_meta_page 同口径）；
 * 「一键选择」按钮（选前 20 章正文）；上限 20 章：选满后**未选章节灰化禁用**，
 * 已选章节仍可取消腾位再换选（不再静默截断）。
 *
 * v1.8：内嵌 180px 小卡片在平板/电脑上太小且把「开始」按钮挤出可视区，
 * 改为「触发器 + 页面中部弹窗」：弹窗 Teleport 到 body、放大入场
 * （prefers-reduced-motion 降级），列表占据弹窗主体可滚动。
 */
import { computed, onBeforeUnmount, ref, watch } from "vue";

import { bodyChapters } from "@/utils/metaPage";
import { useReaderStore } from "@/stores/reader";

const props = defineProps<{ modelValue: string[] }>();
const emit = defineEmits<{ (e: "update:modelValue", value: string[]): void }>();

const reader = useReaderStore();
const MAX_CHAPTERS = 20;

const options = computed(() => bodyChapters(reader.flatNodes));
const selected = computed(() => props.modelValue);
/** 选满上限：未选章节灰化，已选仍可取消。 */
const atLimit = computed(() => selected.value.length >= MAX_CHAPTERS);

const open = ref(false);

function toggle(title: string): void {
  if (selected.value.includes(title)) {
    emit("update:modelValue", selected.value.filter((t) => t !== title));
    return;
  }
  if (atLimit.value) return; // 灰化项双保险：键盘/程序触发也不放行
  emit("update:modelValue", [...selected.value, title]);
}

function selectAll(): void {
  emit("update:modelValue", options.value.slice(0, MAX_CHAPTERS));
}

function clear(): void {
  emit("update:modelValue", []);
}

function close(): void {
  open.value = false;
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === "Escape") close();
}

watch(open, (value) => {
  if (value) document.addEventListener("keydown", onKeydown);
  else document.removeEventListener("keydown", onKeydown);
});

onBeforeUnmount(() => document.removeEventListener("keydown", onKeydown));
</script>

<template>
  <div class="chapter-multi" data-test="chapter-multi">
    <div class="chapter-multi__head">
      <span class="chapter-multi__badge">综合组卷</span>
      <span class="chapter-multi__count">已选 {{ selected.length }} 章（≥2，≤{{ MAX_CHAPTERS }}）</span>
    </div>
    <div class="chapter-multi__actions">
      <button
        type="button"
        class="chapter-multi__open"
        data-test="chapter-multi-open"
        @click="open = true"
      >
        选择章节…
      </button>
      <button type="button" class="chapter-multi__all" data-test="chapter-select-all" @click="selectAll">
        一键选择
      </button>
      <button type="button" class="chapter-multi__clear" @click="clear">清空</button>
    </div>
    <p v-if="selected.length" class="chapter-multi__picked">
      {{ selected.slice(0, 3).join("、") }}{{ selected.length > 3 ? ` 等 ${selected.length} 章` : "" }}
    </p>

    <Teleport to="body">
      <div v-if="open" class="chapter-dialog__mask" @click.self="close">
        <div
          class="chapter-dialog"
          data-test="chapter-dialog"
          role="dialog"
          aria-modal="true"
          aria-label="选择正文章节"
        >
          <div class="chapter-dialog__head">
            <span class="chapter-multi__badge">综合组卷</span>
            <span class="chapter-multi__count">已选 {{ selected.length }} 章（≥2，≤{{ MAX_CHAPTERS }}）</span>
            <button type="button" class="chapter-dialog__close" aria-label="关闭章节选择" @click="close">
              ✕
            </button>
          </div>
          <div class="chapter-dialog__tools">
            <button type="button" class="chapter-multi__all" data-test="chapter-select-all" @click="selectAll">
              一键选择
            </button>
            <button type="button" class="chapter-multi__clear" @click="clear">清空</button>
            <span v-if="atLimit" class="chapter-dialog__limit">已达上限，取消已选章节后可换选</span>
          </div>
          <div class="chapter-dialog__list" role="group" aria-label="选择正文章节">
            <label
              v-for="title in options"
              :key="title"
              class="chapter-multi__item"
              :class="{ 'chapter-multi__item--off': atLimit && !selected.includes(title) }"
            >
              <input
                type="checkbox"
                :checked="selected.includes(title)"
                :disabled="atLimit && !selected.includes(title)"
                :data-test="`chapter-option-${title}`"
                @change="toggle(title)"
              />
              <span>{{ title }}</span>
            </label>
            <p v-if="options.length === 0" class="chapter-multi__empty">这本书还没有可选正文章节。</p>
          </div>
          <div class="chapter-dialog__foot">
            <button type="button" class="chapter-dialog__done" @click="close">完成</button>
          </div>
        </div>
      </div>
    </Teleport>
  </div>
</template>

<style scoped>
.chapter-multi {
  border: 1.5px solid var(--c-accent);
  border-radius: 10px;
  padding: 10px;
  background: var(--c-accent-soft);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.chapter-multi__head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.chapter-multi__badge {
  background: var(--c-accent);
  color: #fff;
  border-radius: 999px;
  padding: 2px 10px;
  font-size: 12px;
  font-weight: 600;
}
.chapter-multi__count {
  font-size: 12px;
  color: var(--c-text-muted);
}
.chapter-multi__actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.chapter-multi__open {
  flex: 1;
  min-height: 36px;
  border: 1px solid var(--c-accent);
  background: var(--c-bg);
  color: var(--c-accent);
  border-radius: 8px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}
.chapter-multi__all,
.chapter-multi__clear {
  border: 1px solid var(--c-border);
  background: var(--c-bg);
  color: var(--c-text);
  border-radius: 999px;
  padding: 3px 12px;
  font-size: 12px;
  cursor: pointer;
}
.chapter-multi__picked {
  margin: 0;
  font-size: 12px;
  color: var(--c-text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.chapter-multi__item {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--c-text);
  cursor: pointer;
  padding: 6px 8px;
  border-radius: 6px;
}
.chapter-multi__item:hover {
  background: var(--c-bg-hover);
}
/* 选满 20 章后未选章节灰化（仍可取消已选腾位）。 */
.chapter-multi__item--off {
  color: var(--c-text-faint);
  cursor: not-allowed;
  opacity: 0.55;
}
.chapter-multi__item--off:hover {
  background: none;
}
.chapter-multi__empty {
  margin: 0;
  font-size: 12px;
  color: var(--c-text-muted);
}

/* 页面中部弹窗：遮罩 + 放大入场（v1.8）。 */
.chapter-dialog__mask {
  position: fixed;
  inset: 0;
  z-index: 400;
  display: grid;
  place-items: center;
  padding: var(--sp-4);
  background: rgb(0 0 0 / 45%);
  backdrop-filter: blur(4px);
  -webkit-backdrop-filter: blur(4px);
}
.chapter-dialog {
  width: min(680px, 94vw);
  max-height: min(72vh, 640px);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  padding: var(--sp-4);
  background: var(--c-bg-elev);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  box-shadow: 0 18px 48px rgb(0 0 0 / 22%);
  animation: chapter-dialog-pop 260ms cubic-bezier(0.22, 1, 0.36, 1);
}
@keyframes chapter-dialog-pop {
  from {
    opacity: 0;
    transform: scale(0.92) translateY(10px);
  }
  to {
    opacity: 1;
    transform: scale(1) translateY(0);
  }
}
.chapter-dialog__head {
  display: flex;
  align-items: center;
  gap: 8px;
}
.chapter-dialog__close {
  margin-left: auto;
  width: 36px;
  height: 36px;
  border: 1px solid transparent;
  border-radius: var(--r-sm);
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  cursor: pointer;
  box-shadow: var(--nm-inset-sm);
}
.chapter-dialog__tools {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.chapter-dialog__limit {
  font-size: 12px;
  color: var(--c-warning);
}
.chapter-dialog__list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding-right: 4px;
}
.chapter-dialog__foot {
  display: flex;
  justify-content: flex-end;
}
.chapter-dialog__done {
  min-height: 40px;
  padding: 0 var(--sp-5);
  border: none;
  border-radius: var(--r-sm);
  background: var(--c-accent);
  color: #fff;
  font-weight: 600;
  cursor: pointer;
}

@media (pointer: coarse) {
  .chapter-multi__item {
    min-height: 44px;
  }
  .chapter-multi__open,
  .chapter-dialog__done {
    min-height: 44px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .chapter-dialog {
    animation: none;
  }
}
</style>
