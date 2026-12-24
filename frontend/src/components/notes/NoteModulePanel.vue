<script setup lang="ts">
/** 往笔记里放互动模块：用已有的，或者粘贴自己的 HTML（不收费）。 */
import { computed, onMounted, ref } from "vue";

import { fetchMyCharts, saveOwnHtml, type ChartData } from "@/api/charts";
import { toApiError } from "@/api/client";
import HtmlModule from "@/components/notes/HtmlModule.vue";
import { moduleBlock } from "@/utils/noteText";

const emit = defineEmits<{ insert: [text: string] }>();
const mine = ref<ChartData[]>([]);
const title = ref("");
const html = ref("");
const trying = ref(false);
const busy = ref(false);
const error = ref<string | null>(null);
const modules = computed(() => mine.value.filter((c) => c.kind === "interactive_html" || c.kind === "own_html"));

async function save(): Promise<void> {
  busy.value = true;
  error.value = null;
  try {
    const chart = await saveOwnHtml(title.value.trim(), html.value);
    mine.value = [chart, ...mine.value];
    emit("insert", moduleBlock(chart.id, chart.title));
    title.value = "";
    html.value = "";
    trying.value = false;
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    busy.value = false;
  }
}

onMounted(async () => {
  try {
    mine.value = await fetchMyCharts(60);
  } catch (err) {
    error.value = toApiError(err).message;
  }
});
</script>

<template>
  <section class="nmp" aria-label="互动模块">
    <p>
      让 AI 做：在「AI」里选中一段内容，先解释，再点「做成互动模块」。也可以把自己写的 HTML 放进来。
    </p>
    <p v-if="error" class="nmp__error" role="alert">{{ error }}</p>
    <ul v-if="modules.length">
      <li v-for="item in modules" :key="item.id">
        <span>{{ item.title }}<small>{{ item.kind_label }}</small></span>
        <button type="button" class="nmp__btn" @click="emit('insert', moduleBlock(item.id, item.title))">插入</button>
      </li>
    </ul>
    <label>名称<input v-model="title" type="text" maxlength="80" placeholder="不填就用网页标题" /></label>
    <label>
      HTML 代码
      <textarea
        v-model="html"
        rows="8"
        spellcheck="false"
        placeholder="<button onclick=&quot;…&quot;>点我</button>"
        data-test="own-html"
        @input="trying = false"
      />
    </label>
    <p class="nmp__hint">在隔离环境里运行，不能联网：样式和脚本都要写在代码里，图片用 data: 地址。</p>
    <div class="nmp__row">
      <button type="button" class="nmp__btn" :disabled="!html.trim()" @click="trying = !trying">
        {{ trying ? "收起试运行" : "试运行" }}
      </button>
      <button type="button" class="nmp__btn" :disabled="!html.trim() || busy" data-test="own-html-save" @click="save">
        {{ busy ? "保存中…" : "保存并插入" }}
      </button>
    </div>
    <HtmlModule v-if="trying" :html="html" title="试运行" />
  </section>
</template>

<style scoped>
.nmp {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  font-size: var(--fs-sm);
  color: var(--c-text);
}

.nmp p,
.nmp ul {
  margin: 0;
  padding: 0;
  list-style: none;
}

.nmp li {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  min-height: 48px;
  border-bottom: 1px solid var(--c-border);
}

.nmp small {
  display: block;
  color: var(--c-text-muted);
}

.nmp label {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  font-weight: 650;
}

.nmp input,
.nmp textarea {
  width: 100%;
  min-height: 40px;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--c-border-strong);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-weight: 400;
}

.nmp textarea {
  font-family: var(--font-mono, monospace);
}

.nmp__hint {
  color: var(--c-text-muted);
}

.nmp__row {
  display: flex;
  gap: var(--sp-2);
}

.nmp__btn {
  min-height: 38px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-accent);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-accent);
  font: inherit;
  cursor: pointer;
}

.nmp__btn:disabled {
  opacity: 0.5;
  cursor: default;
}

.nmp__error {
  color: var(--c-danger);
}
</style>
