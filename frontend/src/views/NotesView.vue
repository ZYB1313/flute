<script setup lang="ts">
/**
 * 我的笔记：左边列表，中间写，右边 AI / 关联 / 模块。
 *
 * 笔记在后端是读者自己的一本私有书，所以写好的内容自动出现在图谱、搜索、问答和命题里；
 * 这里只负责写。窄屏一次只显示一栏。
 */
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRouter } from "vue-router";

import { toApiError } from "@/api/client";
import {
  createNote,
  deleteNote,
  listNotes,
  restoreNote,
  type LinkTarget,
  type NoteListItem,
} from "@/api/notes";
import NoteAiPanel from "@/components/notes/NoteAiPanel.vue";
import NoteLinkPanel from "@/components/notes/NoteLinkPanel.vue";
import NoteModulePanel from "@/components/notes/NoteModulePanel.vue";
import NotePreview from "@/components/notes/NotePreview.vue";
import { useNoteEditor } from "@/composables/useNoteEditor";
import { useViewport } from "@/composables/useViewport";
import { useReaderStore } from "@/stores/reader";
import { addLink, insertAfter, selectedText } from "@/utils/noteText";

const props = defineProps<{ noteId?: string }>();
const router = useRouter();
const { isCompact } = useViewport();

const slug = ref<string | null>(null);
const notes = ref<NoteListItem[]>([]);
const loading = ref(true);
const error = ref<string | null>(null);
const filter = ref("");
const mode = ref<"write" | "both" | "read">(isCompact.value ? "write" : "both");
const tab = ref<"ai" | "links" | "modules">("ai");
const panelOpen = ref(!isCompact.value);
const selection = ref("");
const removed = ref<{ id: string; title: string } | null>(null);
const area = ref<HTMLTextAreaElement | null>(null);
const preview = ref<InstanceType<typeof NotePreview> | null>(null);
const titleBox = ref<HTMLInputElement | null>(null);

const reader = useReaderStore();
const editor = useNoteEditor((saved) => {
  slug.value = saved.slug;
  reader.forgetSpace(saved.slug);
  const row = notes.value.find((n) => n.id === saved.id);
  if (!row) return;
  Object.assign(row, { title: saved.title, excerpt: saved.body.slice(0, 160), updated_at: saved.updated_at });
});
const { note, title, body, status } = editor;

const titles = computed(() => new Map(notes.value.map((n) => [n.title.toLowerCase(), n.id])));
const shown = computed(() => {
  const q = filter.value.trim().toLowerCase();
  return q ? notes.value.filter((n) => `${n.title} ${n.excerpt}`.toLowerCase().includes(q)) : notes.value;
});
const STATUS = { saved: "已保存", dirty: "未保存", saving: "保存中…", failed: "保存失败", conflict: "别处改过了" };
const count = computed(() => body.value.replace(/\s/g, "").length);

async function refresh(): Promise<void> {
  try {
    const data = await listNotes();
    // 第一篇笔记会新建「我的笔记」这本书，首页和图谱的书目要跟上。
    if (data.slug && !reader.spaces.some((s) => s.slug === data.slug)) void reader.loadSpaces();
    reader.forgetSpace(data.slug);
    slug.value = data.slug;
    notes.value = data.notes;
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

async function load(id: string | undefined): Promise<void> {
  selection.value = "";
  error.value = null;
  if (!id) {
    editor.close();
    return;
  }
  try {
    await editor.open(id);
  } catch (err) {
    editor.close();
    error.value = toApiError(err).message;
  }
}

function go(id: string | null): void {
  void router.push({ name: "notes", params: id ? { noteId: id } : {} });
}

async function add(name = "", text = ""): Promise<void> {
  error.value = null;
  try {
    // 先存好正在写的：新建后其他笔记里的链接会在服务端重新接上。
    await editor.flush();
    const made = await createNote(name, text);
    await refresh();
    await router.push({ name: "notes", params: { noteId: made.id } });
    if (!name) void nextTick(() => titleBox.value?.select());
  } catch (err) {
    error.value = toApiError(err).message;
  }
}

async function remove(): Promise<void> {
  const current = note.value;
  if (!current) return;
  try {
    await editor.flush();
    await deleteNote(current.id);
    removed.value = { id: current.id, title: current.title };
    editor.close();
    await refresh();
    go(null);
  } catch (err) {
    error.value = toApiError(err).message;
  }
}

async function undoRemove(): Promise<void> {
  if (!removed.value) return;
  try {
    const back = await restoreNote(removed.value.id);
    removed.value = null;
    await refresh();
    go(back.id);
  } catch (err) {
    error.value = toApiError(err).message;
  }
}

function insert(text: string, after = ""): void {
  body.value = insertAfter(body.value, after || selection.value, text);
}

async function link(target: LinkTarget): Promise<void> {
  body.value = addLink(body.value, target);
  // 立刻保存：图谱和反链马上生效，建议列表随之刷新。
  await editor.flush();
}

function onAreaSelect(): void {
  const el = area.value;
  if (el) selection.value = el.value.slice(el.selectionStart, el.selectionEnd).trim();
}

function onPreviewSelect(): void {
  const root = preview.value?.root;
  if (root) selection.value = selectedText(root);
}

function download(): void {
  const url = URL.createObjectURL(new Blob([body.value], { type: "text/markdown;charset=utf-8" }));
  const a = Object.assign(document.createElement("a"), { href: url, download: `${title.value || "笔记"}.md` });
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function resolveConflict(mine: boolean): Promise<void> {
  try {
    if (mine) await editor.keepMine();
    else await editor.takeTheirs();
    await refresh();
  } catch (err) {
    error.value = toApiError(err).message;
  }
}

/** 离开前保存；没存上时内容仍在本机草稿里，下次打开会接着写。 */
async function beforeLeave(): Promise<void> {
  if (note.value) await editor.flush();
}
onBeforeRouteLeave(beforeLeave);
onBeforeRouteUpdate(beforeLeave);

watch(() => props.noteId, (id) => void load(id));
onMounted(() => {
  void refresh();
  void load(props.noteId);
});
</script>

<template>
  <div class="notes" :class="{ 'notes--open': note, 'notes--panel': note && panelOpen }">
    <aside class="notes__list">
      <div class="notes__list-head">
        <h1>我的笔记</h1>
        <button type="button" class="notes__btn notes__btn--main" data-test="note-new" @click="add()">新建</button>
      </div>
      <input v-if="notes.length > 5" v-model="filter" class="notes__filter" type="search" placeholder="找笔记" aria-label="找笔记" />
      <p v-if="removed" class="notes__undo" role="status">
        已删除「{{ removed.title }}」
        <button type="button" class="notes__link" data-test="note-undo" @click="undoRemove">撤销</button>
      </p>
      <p v-if="error" class="notes__error" role="alert">{{ error }}</p>
      <ul>
        <li v-for="item in shown" :key="item.id">
          <button
            type="button"
            class="notes__item"
            :aria-current="item.id === noteId ? 'page' : undefined"
            @click="go(item.id)"
          >
            <b>{{ item.title }}</b>
            <span>{{ item.excerpt.replace(/[#>*`$\[\]]/g, "").trim() || "空白笔记" }}</span>
          </button>
        </li>
      </ul>
      <p v-if="!loading && !notes.length" class="notes__empty">
        还没有笔记。写下第一篇后，它会自动进入知识图谱，也能拿来问 AI、出测验题。
      </p>
      <button v-if="slug && notes.length" type="button" class="notes__link" @click="router.push({ name: 'space', params: { slug } })">
        当成一本书来读
      </button>
    </aside>

    <section v-if="note" class="notes__main">
      <header class="notes__head">
        <button type="button" class="notes__link notes__back" @click="go(null)">← 全部笔记</button>
        <input
          ref="titleBox"
          v-model="title"
          class="notes__title"
          type="text"
          maxlength="120"
          aria-label="笔记标题"
          data-test="note-title"
        />
        <div class="notes__tools">
          <span class="notes__status" :data-status="status" role="status" data-test="note-status">{{ STATUS[status] }} · {{ count }} 字</span>
          <button v-if="status === 'failed'" type="button" class="notes__link" @click="editor.flush()">重试</button>
          <div class="notes__modes" role="group" aria-label="显示方式">
            <button type="button" :aria-pressed="mode === 'write'" @click="mode = 'write'">写</button>
            <button v-if="!isCompact" type="button" :aria-pressed="mode === 'both'" @click="mode = 'both'">对照</button>
            <button type="button" :aria-pressed="mode === 'read'" data-test="note-read" @click="mode = 'read'">看</button>
          </div>
          <button type="button" class="notes__btn" :aria-pressed="panelOpen" data-test="note-panel" @click="panelOpen = !panelOpen">
            AI 与关联
          </button>
          <button type="button" class="notes__link" @click="router.push({ name: 'doc', params: { slug: note.slug, nodeId: note.id } })">
            提问 / 测验
          </button>
          <button type="button" class="notes__link" @click="download">下载 .md</button>
          <button type="button" class="notes__link" data-test="note-delete" @click="remove">删除</button>
        </div>
      </header>
      <div v-if="status === 'conflict'" class="notes__conflict" role="alert">
        <span>这篇笔记在别的页面或设备上改过。</span>
        <button type="button" class="notes__btn" @click="resolveConflict(true)">用我现在写的</button>
        <button type="button" class="notes__btn" @click="resolveConflict(false)">用那边的，我的另存一篇</button>
      </div>
      <div class="notes__panes" :data-mode="mode">
        <textarea
          v-if="mode !== 'read'"
          ref="area"
          v-model="body"
          class="notes__area"
          placeholder="用 Markdown 写。[[笔记标题]] 关联另一篇，$x^2$ 写公式。"
          aria-label="笔记正文"
          data-test="note-body"
          @select="onAreaSelect"
          @keyup="onAreaSelect"
          @mouseup="onAreaSelect"
        />
        <div v-if="mode !== 'write'" class="notes__preview" @mouseup="onPreviewSelect" @touchend="onPreviewSelect" @keyup="onPreviewSelect">
          <NotePreview ref="preview" :body="body" :titles="titles" @open="go" @create="add($event)" />
        </div>
      </div>
    </section>
    <section v-else class="notes__blank">
      <p>选一篇笔记，或者新建一篇。</p>
    </section>

    <aside v-if="note && panelOpen" class="notes__panel">
      <div class="notes__tabs" role="tablist">
        <button type="button" role="tab" :aria-selected="tab === 'ai'" @click="tab = 'ai'">AI</button>
        <button type="button" role="tab" :aria-selected="tab === 'links'" data-test="note-tab-links" @click="tab = 'links'">关联</button>
        <button type="button" role="tab" :aria-selected="tab === 'modules'" data-test="note-tab-modules" @click="tab = 'modules'">互动模块</button>
        <button v-if="isCompact" type="button" class="notes__tabs-close" @click="panelOpen = false">收起</button>
      </div>
      <!-- v-show：切到别的页签时，正在生成的结果不能中断。 -->
      <NoteAiPanel
        v-show="tab === 'ai'"
        :key="note.id"
        :note-id="note.id"
        :slug="note.slug"
        :body="body"
        :selection="selection"
        :initial="note.ai_results ?? []"
        @insert="insert"
        @save-as="add"
      />
      <NoteLinkPanel v-if="tab === 'links'" :note="note" @link="link" @open="go" @create="add($event)" />
      <NoteModulePanel v-if="tab === 'modules'" @insert="insert($event)" />
    </aside>
  </div>
</template>

<style scoped>
.notes {
  display: grid;
  grid-template-columns: 250px minmax(0, 1fr);
  height: 100%;
  min-height: 0;
  color: var(--c-text);
}

.notes--panel {
  grid-template-columns: 220px minmax(0, 1fr) minmax(320px, 26vw);
}

.notes__list,
.notes__panel {
  min-height: 0;
  padding: var(--sp-4);
  overflow-y: auto;
}

.notes__list {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  border-right: 1px solid var(--c-border);
}

.notes__panel {
  border-left: 1px solid var(--c-border);
}

.notes__list-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.notes h1 {
  margin: 0;
  font-size: var(--fs-lg);
}

.notes ul {
  margin: 0;
  padding: 0;
  list-style: none;
}

.notes p {
  margin: 0;
}

.notes__item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  padding: var(--sp-3) var(--sp-2);
  border: 0;
  border-radius: var(--r-md);
  background: none;
  color: var(--c-text);
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.notes__item:hover {
  background: var(--c-bg-hover);
}

.notes__item[aria-current] {
  background: var(--c-accent-soft);
}

.notes__item b,
.notes__item span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.notes__item span,
.notes__empty,
.notes__blank,
.notes__status {
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.notes__main {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}

.notes__blank {
  display: grid;
  place-items: center;
}

.notes__head {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-4) var(--sp-5) var(--sp-3);
  border-bottom: 1px solid var(--c-border);
}

.notes__back {
  display: none;
  align-self: flex-start;
}

.notes__title {
  width: 100%;
  padding: 0;
  border: 0;
  background: none;
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-xl);
  font-weight: 680;
}

.notes__title:focus {
  outline: none;
  box-shadow: 0 2px 0 var(--c-accent);
}

.notes__tools {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2) var(--sp-3);
}

.notes__status {
  margin-right: auto;
}

.notes__status[data-status="failed"],
.notes__status[data-status="conflict"],
.notes__error {
  color: var(--c-danger);
}

.notes__error,
.notes__undo {
  font-size: var(--fs-sm);
}

.notes__modes {
  display: flex;
  overflow: hidden;
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
}

.notes__modes button,
.notes__tabs button {
  min-height: 34px;
  padding: 0 var(--sp-3);
  border: 0;
  background: none;
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
}

.notes__modes button[aria-pressed="true"] {
  background: var(--c-accent-soft);
  color: var(--c-accent);
}

.notes__tabs {
  display: flex;
  margin-bottom: var(--sp-4);
  border-bottom: 1px solid var(--c-border);
}

.notes__tabs button[aria-selected="true"] {
  box-shadow: inset 0 -2px 0 var(--c-accent);
  color: var(--c-text);
  font-weight: 650;
}

.notes__tabs-close {
  margin-left: auto;
}

.notes__btn {
  min-height: 34px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
}

.notes__btn--main,
.notes__btn[aria-pressed="true"] {
  border-color: var(--c-accent);
  color: var(--c-accent);
}

.notes__link {
  min-height: 34px;
  padding: 0;
  border: 0;
  background: none;
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-sm);
  text-align: left;
  cursor: pointer;
}

.notes__link:hover {
  color: var(--c-accent);
}

.notes__filter {
  min-height: 38px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
}

.notes__conflict {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-3) var(--sp-5);
  background: var(--co-notice-bg);
  color: var(--co-notice-title);
}

.notes__panes {
  display: grid;
  flex: 1;
  min-height: 0;
}

.notes__panes[data-mode="both"] {
  grid-template-columns: 1fr 1fr;
}

.notes__area,
.notes__preview {
  min-width: 0;
  min-height: 0;
  padding: var(--sp-4) var(--sp-5);
  overflow-y: auto;
}

.notes__area {
  border: 0;
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  /* 小于 16px 时 iOS 聚焦会整页放大。 */
  font-size: 1rem;
  line-height: 1.8;
  resize: none;
}

.notes__area:focus {
  outline: none;
}

.notes__panes[data-mode="both"] .notes__preview {
  border-left: 1px solid var(--c-border);
}

.notes__panes[data-mode="read"] .notes__preview {
  width: 100%;
  max-width: calc(var(--prose-max) + 2 * var(--sp-5));
  margin: 0 auto;
}

/* 平板与手机：一次一栏。面板从下方盖上来，正文仍露出一截。 */
@media (max-width: 1180px) {
  .notes,
  .notes--panel {
    grid-template-columns: minmax(0, 1fr);
  }

  .notes__list {
    border-right: 0;
  }

  .notes--open .notes__list,
  .notes:not(.notes--open) .notes__blank {
    display: none;
  }

  .notes__back {
    display: block;
  }

  .notes__head {
    padding: var(--sp-3) var(--sp-4);
  }

  .notes__panel {
    position: fixed;
    right: 0;
    bottom: 0;
    left: 0;
    z-index: 60;
    max-height: 62vh;
    border-top: 1px solid var(--c-border);
    border-left: 0;
    background: var(--c-bg);
    box-shadow: var(--shadow-3);
  }
}
</style>
