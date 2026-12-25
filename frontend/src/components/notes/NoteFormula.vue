<script setup lang="ts">
/** 笔记里的公式输入：与大题陪写同一个编辑器——中文口述、符号、手写、点哪改哪都在。 */
import { nextTick, onMounted, ref } from "vue";

import LatexStepEditor from "@/components/solve/LatexStepEditor.vue";

const props = defineProps<{ tex: string; block: boolean; ink: boolean; replacing: boolean }>();
const emit = defineEmits<{ insert: [tex: string, block: boolean]; close: [] }>();

const value = ref(props.tex);
const editor = ref<InstanceType<typeof LatexStepEditor> | null>(null);
const root = ref<HTMLElement | null>(null);

onMounted(() => {
  if (props.ink) editor.value?.openInk();
  else void nextTick(() => root.value?.querySelector("textarea")?.focus());
});
defineExpose({ openInk: () => editor.value?.openInk() });
</script>

<template>
  <section ref="root" class="nf" aria-label="输入公式" data-test="note-formula" @keydown.esc="emit('close')">
    <LatexStepEditor
      ref="editor"
      v-model="value"
      tidy
      desktop-ink
      placeholder="写公式，或用中文说：x平方加1分之1。也可以点「手写」"
    />
    <div class="nf__row">
      <button
        type="button"
        class="note-btn"
        :class="{ 'note-btn--main': !block }"
        :disabled="!value.trim()"
        data-test="note-formula-inline"
        @click="emit('insert', value.trim(), false)"
      >
        {{ replacing ? "替换，放在文字中间" : "插入到文字中间" }}
      </button>
      <button
        type="button"
        class="note-btn"
        :class="{ 'note-btn--main': block }"
        :disabled="!value.trim()"
        data-test="note-formula-block"
        @click="emit('insert', value.trim(), true)"
      >
        {{ replacing ? "替换，单独一行" : "单独一行" }}
      </button>
      <button type="button" class="note-btn" data-test="note-formula-close" @click="emit('close')">取消</button>
    </div>
  </section>
</template>

<style scoped>
.nf {
  display: flex;
  flex: none;
  flex-direction: column;
  gap: var(--sp-3);
  max-height: 62vh;
  padding: var(--sp-3) var(--sp-5);
  overflow-y: auto;
  border-bottom: 1px solid var(--c-border);
  background: var(--c-bg);
}

/* 手写板很高，插入按钮要一直看得到。 */
.nf__row {
  position: sticky;
  bottom: calc(-1 * var(--sp-3));
  z-index: 1;
  margin-bottom: calc(-1 * var(--sp-3));
  padding: var(--sp-2) 0 var(--sp-3);
  background: var(--c-bg);
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

/* 陪写里这几个开关是淡的，笔记里要一眼看得出能点。 */
.nf :deep(.solve-editor--tidy .solve-editor__panel-toggle) {
  min-height: 36px;
  border-color: var(--c-border-strong);
  background: var(--c-bg-elev);
  color: var(--c-text);
}

.nf :deep(.solve-editor--tidy .solve-editor__panel-toggle[aria-pressed="true"]) {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
  color: var(--c-accent);
}

@media (max-width: 1180px) {
  .nf {
    padding: var(--sp-3) var(--sp-4);
  }
}
</style>
