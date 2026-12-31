<script setup lang="ts">
/**
 * v4.7.0：「未归属」学习数据。
 *
 * 知识库被删除后，你在里面的划线、学习记录、费曼和做题记录不会丢，而是暂存在这里。
 * 之后导入或打开内容相近的库，系统会自动接上；接不上的在这里看得到，也可以手动指定
 * 到某本库。没有未归属数据时整块不显示；接口失败也不打扰主页面，只是不显示。
 */
import { computed, onMounted, ref } from "vue";

import { assignDetachedSpace, listDetachedSpaces } from "@/api/content";
import { toApiError } from "@/api/client";
import type { DetachedSpaceOut, SpaceOut } from "@/api/types";
import { isNotesSlug } from "@/utils/noteText";

const props = defineProps<{
  /** 可以指定的目标库（调用方传入当前可见的库列表）。 */
  spaces: SpaceOut[];
}>();

const emit = defineEmits<{ (e: "assigned"): void }>();

const items = ref<DetachedSpaceOut[]>([]);
const loaded = ref(false);
const targets = ref<Record<string, string>>({});
const busy = ref<string | null>(null);
const messages = ref<Record<string, string>>({});
const errors = ref<Record<string, string>>({});

const options = computed(() => props.spaces.filter((s) => !isNotesSlug(s.slug)));

async function load(): Promise<void> {
  try {
    items.value = await listDetachedSpaces();
  } catch {
    items.value = [];
  } finally {
    loaded.value = true;
  }
}

function summary(item: DetachedSpaceOut): string {
  const c = item.counts;
  const parts: string[] = [];
  if (c.highlights) parts.push(`${c.highlights} 条划线`);
  if (c.learning) parts.push(`${c.learning} 条学习记录`);
  if (c.feynman) parts.push(`${c.feynman} 轮费曼`);
  if (c.attempts) parts.push(`${c.attempts} 次做题`);
  if (c.errors) parts.push(`${c.errors} 道错题`);
  return parts.join("、") || "少量记录";
}

function deletedDate(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : `${d.getMonth() + 1}月${d.getDate()}日删除`;
}

async function assign(item: DetachedSpaceOut): Promise<void> {
  const spaceId = targets.value[item.id];
  if (!spaceId || busy.value) return;
  busy.value = item.id;
  errors.value = { ...errors.value, [item.id]: "" };
  try {
    const out = await assignDetachedSpace(item.id, spaceId);
    const moved: string[] = [];
    if (out.learning) moved.push(`${out.learning} 条学习记录`);
    if (out.feynman) moved.push(`${out.feynman} 轮费曼`);
    if (out.highlights) moved.push(`${out.highlights} 条划线`);
    if (out.attempts) moved.push(`${out.attempts} 次做题`);
    if (out.errors) moved.push(`${out.errors} 道错题`);
    const target = props.spaces.find((s) => s.id === spaceId)?.name ?? "这本库";
    messages.value = {
      ...messages.value,
      [item.id]: moved.length
        ? `已把${moved.join("、")}放进「${target}」`
        : `「${target}」里没找到对应的内容，数据仍留在这里`,
    };
    await load();
    emit("assigned");
  } catch (err) {
    errors.value = { ...errors.value, [item.id]: toApiError(err).message };
  } finally {
    busy.value = null;
  }
}

onMounted(load);
defineExpose({ reload: load });
</script>

<template>
  <section
    v-if="loaded && items.length > 0"
    class="detached"
    aria-label="未归属的学习数据"
    data-test="detached-panel"
  >
    <h2 class="detached__title">未归属的学习数据</h2>
    <p class="detached__lead">
      这些知识库已经删除，你在里面留下的记录还在。导入或打开内容相近的库时会自动接上；也可以手动指定到某本库。
    </p>
    <article v-for="item in items" :key="item.id" class="detached__item" data-test="detached-item">
      <header class="detached__head">
        <strong class="detached__name">「{{ item.name }}」</strong>
        <span class="detached__meta">{{ deletedDate(item.deleted_at) }} · {{ summary(item) }}</span>
      </header>
      <p v-if="item.matched_space" class="detached__matched">
        已自动接到「{{ item.matched_space.name }}」，下面是那本库里没对上的部分。
      </p>
      <details v-if="item.highlights.length" class="detached__fold">
        <summary>查看未归属的划线（{{ item.counts.highlights }}）</summary>
        <ul class="detached__list">
          <li v-for="h in item.highlights" :key="h.id">
            <span class="detached__quote">{{ h.text }}</span>
            <span v-if="h.chapter" class="detached__chapter">{{ h.chapter }}</span>
            <span v-if="h.annotation" class="detached__note">批注：{{ h.annotation }}</span>
          </li>
        </ul>
      </details>
      <div class="detached__assign">
        <label class="detached__label" :for="`detached-target-${item.id}`">指定到</label>
        <select
          :id="`detached-target-${item.id}`"
          v-model="targets[item.id]"
          class="detached__select"
          data-test="detached-target"
        >
          <option value="" disabled>选择一本知识库</option>
          <option v-for="s in options" :key="s.id" :value="s.id">{{ s.name }}</option>
        </select>
        <button
          type="button"
          class="detached__btn"
          :disabled="!targets[item.id] || busy === item.id"
          data-test="detached-assign"
          @click="assign(item)"
        >
          {{ busy === item.id ? "正在指定" : "指定" }}
        </button>
      </div>
      <p v-if="messages[item.id]" class="detached__msg" role="status" data-test="detached-msg">
        {{ messages[item.id] }}
      </p>
      <p v-if="errors[item.id]" class="detached__err" role="alert" data-test="detached-error">
        {{ errors[item.id] }}
      </p>
    </article>
  </section>
</template>

<style scoped>
.detached {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-4);
  border: 1px solid var(--c-border);
  border-radius: 16px;
  background: var(--c-bg-elev);
}

.detached__title {
  margin: 0;
  font-size: var(--fs-md);
}

.detached__lead,
.detached__matched {
  margin: 0;
  font-size: var(--fs-sm);
  line-height: 1.6;
  color: var(--c-text-muted);
}

.detached__item {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding-top: var(--sp-2);
  border-top: 1px solid var(--c-border);
}

.detached__head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--sp-2);
}

.detached__name {
  overflow-wrap: anywhere;
}

.detached__meta {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.detached__fold summary {
  cursor: pointer;
  font-size: var(--fs-sm);
}

.detached__list {
  margin: var(--sp-2) 0 0;
  padding-left: var(--sp-4);
  font-size: var(--fs-sm);
  line-height: 1.6;
}

.detached__list li + li {
  margin-top: var(--sp-1);
}

.detached__quote {
  display: block;
}

.detached__chapter,
.detached__note {
  display: block;
  color: var(--c-text-muted);
}

.detached__assign {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.detached__label {
  font-size: var(--fs-sm);
}

.detached__select {
  flex: 1 1 180px;
  min-height: 40px;
  padding: 0 var(--sp-2);
  border: 1px solid var(--c-border);
  border-radius: 10px;
  background: var(--c-bg);
  color: var(--c-text);
  font: inherit;
}

.detached__btn {
  min-height: 40px;
  padding: 0 var(--sp-4);
  border: 0;
  border-radius: 10px;
  background: var(--c-accent);
  color: #fff;
  font: inherit;
  font-weight: 600;
  cursor: pointer;
}

.detached__btn:disabled {
  opacity: 0.55;
  cursor: default;
}

.detached__select:focus-visible,
.detached__btn:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 2px;
}

.detached__msg {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-success, var(--c-accent));
}

.detached__err {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-danger);
}
</style>
