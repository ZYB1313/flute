<script setup lang="ts">
/**
 * 综合测试章节多选面板（v1.7 需求6，命题/费曼共用）。
 *
 * 仅限正文（kind=md 且非元信息页，与后端 is_meta_page 同口径）；
 * 「一键全选正文」按钮；上限 20 章（超出截断并提示）。
 * 视觉突出：独立强调色边框 + 「综合测试」徽标，与普通模式明显区分。
 */
import { computed } from "vue";

import { bodyChapters } from "@/utils/metaPage";
import { useReaderStore } from "@/stores/reader";

const props = defineProps<{ modelValue: string[] }>();
const emit = defineEmits<{ (e: "update:modelValue", value: string[]): void }>();

const reader = useReaderStore();
const MAX_CHAPTERS = 20;

const options = computed(() => bodyChapters(reader.flatNodes));
const selected = computed(() => props.modelValue);
const overLimit = computed(() => selected.value.length > MAX_CHAPTERS);

function toggle(title: string): void {
  const next = selected.value.includes(title)
    ? selected.value.filter((t) => t !== title)
    : [...selected.value, title];
  emit("update:modelValue", next.slice(0, MAX_CHAPTERS));
}

function selectAll(): void {
  emit("update:modelValue", options.value.slice(0, MAX_CHAPTERS));
}

function clear(): void {
  emit("update:modelValue", []);
}
</script>

<template>
  <div class="chapter-multi" data-test="chapter-multi">
    <div class="chapter-multi__head">
      <span class="chapter-multi__badge">综合测试</span>
      <span class="chapter-multi__count">已选 {{ selected.length }} 章（≥2，≤{{ MAX_CHAPTERS }}）</span>
      <button type="button" class="chapter-multi__all" data-test="chapter-select-all" @click="selectAll">
        一键全选正文
      </button>
      <button type="button" class="chapter-multi__clear" @click="clear">清空</button>
    </div>
    <p v-if="overLimit" class="chapter-multi__warn">最多 {{ MAX_CHAPTERS }} 章，超出已截断。</p>
    <div class="chapter-multi__list" role="group" aria-label="选择正文章节">
      <label v-for="title in options" :key="title" class="chapter-multi__item">
        <input
          type="checkbox"
          :checked="selected.includes(title)"
          :data-test="`chapter-option-${title}`"
          @change="toggle(title)"
        />
        <span>{{ title }}</span>
      </label>
      <p v-if="options.length === 0" class="chapter-multi__empty">这本书还没有可选正文章节。</p>
    </div>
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
.chapter-multi__all,
.chapter-multi__clear {
  margin-left: auto;
  border: 1px solid var(--c-border);
  background: var(--c-bg);
  color: var(--c-text);
  border-radius: 999px;
  padding: 3px 12px;
  font-size: 12px;
  cursor: pointer;
}
.chapter-multi__clear {
  margin-left: 0;
}
.chapter-multi__warn {
  margin: 0;
  font-size: 12px;
  color: var(--c-danger);
}
.chapter-multi__list {
  max-height: 180px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.chapter-multi__item {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--c-text);
  cursor: pointer;
  padding: 2px 4px;
  border-radius: 6px;
}
.chapter-multi__item:hover {
  background: var(--c-bg-hover);
}
.chapter-multi__empty {
  margin: 0;
  font-size: 12px;
  color: var(--c-text-muted);
}
</style>
