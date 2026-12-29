<script setup lang="ts">
/**
 * 我的笔记：先进笔记夹；打开一篇后左边是笔记夹，中间写，右边 AI / 关联 / 模块。
 *
 * 笔记在后端是读者自己的一本私有书，所以写好的内容自动出现在图谱、搜索、问答和命题里；
 * 这里只负责写。窄屏一次只显示一栏。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from "vue-router";

import { toApiError } from "@/api/client";
import {
  createNote,
  deleteNote,
  getNote,
  listNotes,
  moveNote,
  restoreNote,
  restoreNoteVersion,
  uploadNoteImage,
  type LinkTarget,
  type NoteDetail,
  type NoteListItem,
} from "@/api/notes";
import FolderPicker from "@/components/notes/FolderPicker.vue";
import NoteAiPanel from "@/components/notes/NoteAiPanel.vue";
import NoteFormula from "@/components/notes/NoteFormula.vue";
import NoteIcon from "@/components/notes/NoteIcon.vue";
import NoteInsertPicker from "@/components/notes/NoteInsertPicker.vue";
import NoteHistory from "@/components/notes/NoteHistory.vue";
import NoteLinkPanel from "@/components/notes/NoteLinkPanel.vue";
import NoteModulePanel from "@/components/notes/NoteModulePanel.vue";
import NotePreview from "@/components/notes/NotePreview.vue";
import NoteShelf from "@/components/notes/NoteShelf.vue";
import NoteTrash from "@/components/notes/NoteTrash.vue";
import { useNoteEditor } from "@/composables/useNoteEditor";
import { useViewport } from "@/composables/useViewport";
import { useReaderStore } from "@/stores/reader";
import type { NoteFolder } from "@/utils/noteFolders";
import { formulaAt, formulaMarkdown } from "@/utils/noteFormula";
import { imageMarkdown, imagesIn, shrinkImage } from "@/utils/noteImage";
import { addLink, insertAfter, nextListPrefix, selectedText } from "@/utils/noteText";

const props = defineProps<{ noteId?: string }>();
const router = useRouter();
const route = useRoute();
const { isCompact } = useViewport();

const slug = ref<string | null>(null);
const notes = ref<NoteListItem[]>([]);
const loading = ref(true);
const error = ref<string | null>(null);
const folders = ref<NoteFolder[]>([]);
const moving = ref(false);
const mode = ref<"write" | "both" | "read">(isCompact.value ? "write" : "both");
const tab = ref<"ai" | "links" | "modules" | "history">("ai");
/** 与下方样式的断点一致：这个宽度以内，右侧面板是盖在正文上的。 */
const panelCovers = (): boolean => window.matchMedia?.("(max-width: 1180px)").matches ?? false;
const panelOpen = ref(!panelCovers());
/** 打开过一次就留着：收起侧栏时，正在生成的 AI 结果不能中断。 */
const panelSeen = ref(panelOpen.value);
watch(panelOpen, (open) => {
  if (open) panelSeen.value = true;
});
/** 专注：两边都收起来，只剩纸面。 */
const focus = ref(false);
const TABS = [
  { id: "ai", label: "AI" },
  { id: "links", label: "关联" },
  { id: "modules", label: "互动模块" },
  { id: "history", label: "历史" },
] as const;
const MODES = computed(() =>
  [
    { id: "write", label: "写" },
    { id: "both", label: "对照" },
    { id: "read", label: "看" },
  ].filter((m) => m.id !== "both" || !isCompact.value) as { id: "write" | "both" | "read"; label: string }[],
);
const selection = ref("");
/** 正在看回收站（只在没打开笔记时）。 */
const trash = ref(false);
/** 正文里图片的显示地址：打开时由后端给，新传的随传随加。 */
const images = ref<Record<string, string>>({});
const uploading = ref(0);
const picker = ref<HTMLInputElement | null>(null);
const restoring = ref(false);
const removed = ref<{ id: string; title: string } | null>(null);
const area = ref<HTMLTextAreaElement | null>(null);
const preview = ref<InstanceType<typeof NotePreview> | null>(null);
const titleBox = ref<HTMLInputElement | null>(null);
const aiPanel = ref<InstanceType<typeof NoteAiPanel> | null>(null);
/** V4.3.0 插入位置模式：正在放进笔记的 AI 内容。 */
const placing = ref<string | null>(null);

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
/** 正在看的文件夹：地址里指定的优先，否则跟着打开的这篇走。 */
const folderId = computed(() => {
  const asked = route.query.folder;
  const id = typeof asked === "string" ? asked : notes.value.find((n) => n.id === props.noteId)?.folder_id;
  return folders.value.some((f) => f.id === id) ? id! : null;
});
const homeFolder = computed(() => notes.value.find((n) => n.id === note.value?.id)?.folder_id ?? null);
const STATUS = { saved: "已保存", dirty: "未保存", saving: "保存中…", failed: "保存失败", conflict: "别处改过了" };
const count = computed(() => body.value.replace(/!\[[^\]]*\]\([^)]*\)|\s/g, "").length);

async function refresh(): Promise<void> {
  try {
    const data = await listNotes();
    // 第一篇笔记会新建「我的笔记」这本书，首页和图谱的书目要跟上。
    if (data.slug && !reader.spaces.some((s) => s.slug === data.slug)) void reader.loadSpaces();
    reader.forgetSpace(data.slug);
    slug.value = data.slug;
    notes.value = data.notes;
    folders.value = data.folders ?? [];
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

async function load(id: string | undefined): Promise<void> {
  selection.value = "";
  error.value = null;
  formula.value = null;
  moving.value = false;
  if (!id) {
    editor.close();
    return;
  }
  try {
    const opened = await editor.open(id);
    images.value = opened.images ?? {};
    trash.value = false;
  } catch (err) {
    editor.close();
    error.value = toApiError(err).message;
  }
}

function go(id: string | null): void {
  void router.push({ name: "notes", params: id ? { noteId: id } : {} });
}

/** 看另一个文件夹；正在写的那篇不关。 */
function enter(folder: string | null): void {
  void router.push({
    name: "notes",
    params: props.noteId ? { noteId: props.noteId } : {},
    query: folder || props.noteId ? { folder: folder ?? "root" } : {},
  });
}

/** 收起这篇，回到它所在的文件夹。 */
function back(): void {
  void router.push({ name: "notes", params: {}, query: homeFolder.value ? { folder: homeFolder.value } : {} });
}

async function moveOpen(folder: string | null): Promise<void> {
  if (!note.value) return;
  try {
    await moveNote(note.value.id, folder);
    moving.value = false;
    await refresh();
  } catch (err) {
    error.value = toApiError(err).message;
  }
}

async function add(name = "", text = ""): Promise<void> {
  error.value = null;
  try {
    // 先存好正在写的：新建后其他笔记里的链接会在服务端重新接上。
    await editor.flush();
    const made = await createNote(name, text, folderId.value);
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
    back();
    editor.close();
    await refresh();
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

/** 进入插入位置模式：先把正在写的存好，选位置看到的才是最新的正文。 */
async function startPlace(text: string): Promise<void> {
  if (note.value && !(await editor.flush())) return;
  if (panelCovers()) panelOpen.value = false;
  placing.value = text;
}

/** 插好了：插进的是正在写的这篇，就地换成新正文，不用再跳一次。 */
function onPlaced(next: NoteDetail): void {
  const current = note.value;
  if (current && next.id === current.id) {
    editor.show({ ...next, ai_results: current.ai_results });
    placing.value = null;
  }
  void refresh();
}

/** 选中正文后旁边的「问 AI」：打开侧栏 AI 页，光标进提问框。 */
function askAi(): void {
  tab.value = "ai";
  panelOpen.value = true;
  void nextTick(() => aiPanel.value?.focusAsk());
}

async function link(target: LinkTarget): Promise<void> {
  body.value = addLink(body.value, target);
  // 立刻保存：图谱和反链马上生效，建议列表随之刷新。
  await editor.flush();
}

/** 替换正文里的一段，光标放到后面；走浏览器自己的输入，Ctrl+Z 能撤销。 */
function type(from: number, to: number, text: string, select?: [number, number]): void {
  const el = area.value;
  if (!el) return;
  el.focus();
  el.setSelectionRange(from, to);
  if (!document.execCommand?.("insertText", false, text)) {
    el.setRangeText(text, from, to, "end");
    el.dispatchEvent(new Event("input"));
  }
  if (select) el.setSelectionRange(from + select[0], from + select[1]);
}

function bold(): void {
  const el = area.value;
  if (!el) return;
  const text = el.value.slice(el.selectionStart, el.selectionEnd) || "文字";
  type(el.selectionStart, el.selectionEnd, `**${text}**`, [2, 2 + text.length]);
}

/** 给选中的每一行加上（或去掉）行首标记。 */
function mark(prefix: string): void {
  const el = area.value;
  if (!el) return;
  const from = el.value.lastIndexOf("\n", el.selectionStart - 1) + 1;
  const stop = el.value.indexOf("\n", el.selectionEnd);
  const to = stop < 0 ? el.value.length : stop;
  const lines = el.value.slice(from, to).split("\n");
  const on = lines.every((l) => l.startsWith(prefix));
  const next = lines.map((l) => (on ? l.slice(prefix.length) : prefix + l)).join("\n");
  if (next) type(from, to, next);
  else body.value = el.value.slice(0, from) + el.value.slice(to);
}

/** 上传图片并插到光标处。传的时候可以继续写，插在传完那一刻的光标位置。 */
async function addImages(files: File[]): Promise<void> {
  const current = note.value?.id;
  if (!files.length || !current) return;
  error.value = null;
  uploading.value += files.length;
  const paths: string[] = [];
  for (const file of files) {
    try {
      const saved = await uploadNoteImage(await shrinkImage(file));
      images.value = { ...images.value, [saved.path]: saved.url };
      paths.push(saved.path);
    } catch (err) {
      error.value = toApiError(err).message;
    } finally {
      uploading.value -= 1;
    }
  }
  const el = area.value;
  // 传的过程中换了一篇：不能插进别的笔记里。
  if (!paths.length || note.value?.id !== current || !el) return;
  const { selectionStart: from, selectionEnd: to, value } = el;
  type(from, to, imageMarkdown(paths, value.slice(0, from), value.slice(to)));
}

function onPick(event: Event): void {
  const input = event.target as HTMLInputElement;
  void addImages([...(input.files ?? [])]);
  input.value = "";
}

function onPaste(event: ClipboardEvent): void {
  const files = imagesIn(event.clipboardData);
  // 从网页或文档里复制文字时常附带一张截图，有文字就按文字粘贴。
  if (!files.length || event.clipboardData?.getData("text/plain")) return;
  event.preventDefault();
  void addImages(files);
}

function onDrop(event: DragEvent): void {
  const files = imagesIn(event.dataTransfer);
  if (!files.length) return;
  event.preventDefault();
  void addImages(files);
}

/** 回车时接着写列表；空的一项再回车就结束列表。 */
function onEnter(event: KeyboardEvent): void {
  const el = area.value;
  if (!el || event.isComposing || event.shiftKey || el.selectionStart !== el.selectionEnd) return;
  const at = el.selectionStart;
  const from = el.value.lastIndexOf("\n", at - 1) + 1;
  const next = nextListPrefix(el.value.slice(from, at));
  if (next === null) return;
  event.preventDefault();
  if (next) type(at, at, `\n${next}`);
  else {
    el.setRangeText("", from, at, "end");
    el.dispatchEvent(new Event("input"));
  }
}

function onKey(event: KeyboardEvent): void {
  if (event.key === "Enter" && !event.ctrlKey && !event.metaKey) return onEnter(event);
  if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey) return;
  const run = { b: bold, e: () => openFormula(false), s: () => void editor.flush() }[event.key.toLowerCase()];
  if (!run) return;
  event.preventDefault();
  run();
}

function toggleFocus(): void {
  focus.value = !focus.value;
  if (focus.value) panelOpen.value = false;
}
function onEscape(event: KeyboardEvent): void {
  if (event.key !== "Escape" || event.defaultPrevented) return;
  if (panelOpen.value && panelCovers()) panelOpen.value = false;
  else if (focus.value && !formula.value) focus.value = false;
}

/** 对照时两边一起滚：谁在动听谁的，另一边按比例跟上。 */
const reading = ref<HTMLElement | null>(null);
let leader: HTMLElement | null = null;
let release = 0;
function syncScroll(event: Event): void {
  const from = event.currentTarget as HTMLElement;
  const to = from === area.value ? reading.value : area.value;
  if (mode.value !== "both" || !to || (leader && leader !== from)) return;
  leader = from;
  window.clearTimeout(release);
  release = window.setTimeout(() => (leader = null), 120);
  const room = from.scrollHeight - from.clientHeight;
  if (room > 0) to.scrollTop = (from.scrollTop / room) * (to.scrollHeight - to.clientHeight);
}

async function restoreTo(version: string): Promise<void> {
  if (!note.value || restoring.value) return;
  restoring.value = true;
  error.value = null;
  try {
    // 正在写的先存好，它会成为恢复之前的那一版。
    if (!(await editor.flush())) return;
    const current = note.value;
    const next = await restoreNoteVersion(current.id, version, current.body_sha256);
    editor.show({ ...next, ai_results: current.ai_results });
    images.value = { ...images.value, ...((await getNote(next.id)).images ?? {}) };
    await refresh();
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    restoring.value = false;
  }
}

/** 公式输入：光标在公式里就改那一个，选中了文字就把它写成公式，否则插到光标处。 */
const formula = ref<{ tex: string; block: boolean; ink: boolean; old: string; from: number } | null>(null);
const formulaBox = ref<InstanceType<typeof NoteFormula> | null>(null);

function openFormula(ink: boolean): void {
  if (panelCovers()) panelOpen.value = false;
  if (formula.value) {
    if (ink) formulaBox.value?.openInk();
    return;
  }
  const el = area.value;
  if (!el) return;
  const { selectionStart: from, selectionEnd: to, value } = el;
  const spot = formulaAt(value, from);
  const picked = value.slice(from, to);
  if (spot) formula.value = { ...spot, ink, old: value.slice(spot.from, spot.to) };
  else if (picked.trim() && picked.length <= 300 && !/[\n$]/.test(picked)) {
    formula.value = { tex: picked.trim(), block: false, ink, old: picked, from };
  } else formula.value = { tex: "", block: false, ink, old: "", from };
}

function putFormula(tex: string, block: boolean): void {
  const el = area.value;
  const { old, from } = formula.value!;
  if (!el) return;
  // 输入公式期间又改过正文：原来那处对不上，就放到现在的光标处，不误删。
  const same = old !== "" && el.value.slice(from, from + old.length) === old;
  const start = same ? from : el.selectionStart;
  const end = same ? from + old.length : el.selectionEnd;
  formula.value = null;
  type(start, end, formulaMarkdown(tex, block, el.value.slice(0, start), el.value.slice(end)));
}

function onAreaSelect(): void {
  const el = area.value;
  if (el) selection.value = el.value.slice(el.selectionStart, el.selectionEnd).trim();
}

function onPreviewSelect(): void {
  const root = preview.value?.root;
  if (root) selection.value = selectedText(root);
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
  window.addEventListener("keydown", onEscape, true);
});
onBeforeUnmount(() => {
  window.removeEventListener("keydown", onEscape, true);
  window.clearTimeout(release);
});
</script>

<template>
  <div class="notes" :class="{ 'notes--open': note || (noteId && !error), 'notes--panel': note && panelOpen, 'notes--focus': note && focus }">
    <aside class="notes__list">
      <NoteTrash v-if="trash && !noteId" @back="trash = false" @changed="refresh" />
      <NoteShelf
        v-else
        :folders="folders"
        :notes="notes"
        :folder-id="folderId"
        :active-id="noteId"
        :loading="loading"
        @open="go"
        @enter="enter"
        @create="add()"
        @changed="refresh"
      >
        <Transition name="note-fold">
          <p v-if="removed" class="notes__undo" role="status">
            <span>已删除「{{ removed.title }}」</span>
            <button type="button" class="note-btn note-btn--small" data-test="note-undo" @click="undoRemove">撤销</button>
          </p>
        </Transition>
        <p v-if="error && !note" class="notes__error" role="alert">{{ error }}</p>
        <template v-if="slug && !noteId" #actions>
          <button v-if="notes.length" type="button" class="note-btn" @click="router.push({ name: 'space', params: { slug } })"><NoteIcon name="book" />当成一本书来读</button>
          <button type="button" class="note-btn" data-test="note-trash" @click="trash = true"><NoteIcon name="trash" />回收站</button>
        </template>
      </NoteShelf>
    </aside>

    <section v-if="note" class="notes__main">
      <header class="notes__head">
        <div class="notes__name">
          <button type="button" class="note-btn notes__back" data-test="note-back" @click="back"><NoteIcon name="back" />笔记夹</button>
          <input
            ref="titleBox"
            v-model="title"
            class="notes__title"
            type="text"
            maxlength="120"
            placeholder="给这篇起个名字"
            aria-label="笔记标题"
            data-test="note-title"
          />
          <span class="notes__status" :data-status="status" role="status" data-test="note-status"><i aria-hidden="true" />{{ STATUS[status] }} · {{ count }} 字</span>
          <button v-if="status === 'failed'" type="button" class="note-btn note-btn--small" @click="editor.flush()">重试</button>
        </div>
        <div class="notes__tools">
          <!-- 按下时不抢走正文的焦点，选区才留得住。 -->
          <div v-if="mode !== 'read'" class="notes__write" role="toolbar" aria-label="输入工具" @mousedown.prevent>
            <div class="notes__group">
              <button type="button" class="note-btn note-btn--main" title="公式（Ctrl+E）" data-test="note-formula-open" @click="openFormula(false)"><NoteIcon name="formula" />公式</button>
              <button type="button" class="note-btn note-btn--soft" data-test="note-ink-open" @click="openFormula(true)"><NoteIcon name="ink" />手写公式</button>
            </div>
            <div class="notes__group">
              <button type="button" class="note-btn note-btn--tool" title="标题" data-test="note-heading" @click="mark('## ')"><NoteIcon name="heading" /><span>标题</span></button>
              <button type="button" class="note-btn note-btn--tool" title="加粗（Ctrl+B）" data-test="note-bold" @click="bold"><NoteIcon name="bold" /><span>加粗</span></button>
              <button type="button" class="note-btn note-btn--tool" title="列表" data-test="note-list" @click="mark('- ')"><NoteIcon name="list" /><span>列表</span></button>
              <button type="button" class="note-btn note-btn--tool" title="待办" data-test="note-todo" @click="mark('- [ ] ')"><NoteIcon name="todo" /><span>待办</span></button>
              <button type="button" class="note-btn note-btn--tool" title="引用" data-test="note-quote" @click="mark('> ')"><NoteIcon name="quote" /><span>引用</span></button>
              <button type="button" class="note-btn note-btn--tool" title="图片（也可以直接粘贴或拖进来）" :disabled="uploading > 0" data-test="note-image" @click="picker?.click()">
                <NoteIcon name="image" /><span>{{ uploading ? `上传中（${uploading}）` : "图片" }}</span>
              </button>
            </div>
            <input ref="picker" type="file" accept="image/png,image/jpeg,image/webp,image/gif" multiple hidden data-test="note-image-file" @change="onPick" />
          </div>
          <div class="note-seg notes__modes" role="group" aria-label="显示方式" :style="{ '--n': MODES.length, '--i': MODES.findIndex((m) => m.id === mode) }">
            <button v-for="m in MODES" :key="m.id" type="button" :aria-pressed="mode === m.id" :data-test="`note-${m.id}`" @click="mode = m.id">{{ m.label }}</button>
          </div>
          <div class="notes__group">
            <button type="button" class="note-btn note-btn--tool notes__focus" :aria-pressed="focus" title="只留纸面，按 Esc 退出" data-test="note-focus" @click="toggleFocus"><NoteIcon name="focus" /><span>{{ focus ? "退出专注" : "专注" }}</span></button>
          </div>
          <div class="notes__group">
            <button type="button" class="note-btn note-btn--tool" title="提问 / 测验" @click="router.push({ name: 'doc', params: { slug: note.slug, nodeId: note.id } })"><NoteIcon name="ask" /><span>提问 / 测验</span></button>
            <button type="button" class="note-btn note-btn--tool" title="移动" :aria-pressed="moving" data-test="note-move" @click="moving = !moving"><NoteIcon name="move" /><span>移动</span></button>
            <button type="button" class="note-btn note-btn--tool note-btn--danger" title="删除" data-test="note-delete" @click="remove"><NoteIcon name="trash" /><span>删除</span></button>
          </div>
        </div>
        <p v-if="error" class="notes__error" role="alert">{{ error }}</p>
        <Transition name="note-fold">
          <FolderPicker
            v-if="moving"
            :folders="folders"
            :name="note.title"
            :current="homeFolder"
            @pick="moveOpen"
            @close="moving = false"
          />
        </Transition>
      </header>
      <Transition name="note-fold">
      <NoteFormula
        v-if="formula && mode !== 'read'"
        ref="formulaBox"
        :tex="formula.tex"
        :block="formula.block"
        :ink="formula.ink"
        :replacing="formula.old !== ''"
        @insert="putFormula"
        @close="formula = null"
      />
      </Transition>
      <div v-if="status === 'conflict'" class="notes__conflict" role="alert">
        <span>这篇笔记在别的页面或设备上改过。</span>
        <button type="button" class="note-btn" @click="resolveConflict(true)">用我现在写的</button>
        <button type="button" class="note-btn" @click="resolveConflict(false)">用那边的，我的另存一篇</button>
      </div>
      <div :key="note.id" class="notes__panes" :data-mode="mode">
        <textarea
          v-if="mode !== 'read'"
          ref="area"
          v-model="body"
          class="notes__area"
          placeholder="用 Markdown 写。[[笔记标题]] 关联另一篇，公式点上面的「公式」或「手写公式」，图片可以直接粘贴。"
          aria-label="笔记正文"
          data-test="note-body"
          @select="onAreaSelect"
          @paste="onPaste"
          @dragover.prevent
          @drop="onDrop"
          @keydown="onKey"
          @scroll.passive="syncScroll"
          @keyup="onAreaSelect"
          @mouseup="onAreaSelect"
        />
        <div v-if="mode !== 'write'" ref="reading" class="notes__preview" @scroll.passive="syncScroll" @mouseup="onPreviewSelect" @touchend="onPreviewSelect" @keyup="onPreviewSelect">
          <NotePreview ref="preview" :body="body" :titles="titles" :images="images" @open="go" @create="add($event)" />
        </div>
      </div>
      <Transition name="note-fold">
        <button
          v-if="selection && !(panelOpen && tab === 'ai')"
          type="button"
          class="note-btn note-btn--main notes__ask"
          data-test="note-ask-ai"
          @mousedown.prevent
          @click="askAi"
        >
          <NoteIcon name="explain" />问 AI 选中的 {{ selection.length }} 字
        </button>
      </Transition>
    </section>
    <div v-else-if="noteId && !error" class="notes__blank" role="status">
      <span class="notes__ghost" aria-hidden="true"><i /><i /><i /><i /></span>
      正在打开…
    </div>

    <!-- 侧栏收起后贴在右边的把手：点开从右侧拉出抽屉。 -->
    <button
      v-if="note && !panelOpen"
      type="button"
      class="notes__handle"
      aria-label="展开 AI、关联与历史"
      :aria-expanded="false"
      data-test="note-panel"
      @click="panelOpen = true"
    >
      <NoteIcon name="panel" /><span>AI · 关联 · 历史</span>
    </button>
    <Transition name="notes-veil">
      <div v-if="note && panelOpen" class="notes__veil" aria-hidden="true" @click="panelOpen = false" />
    </Transition>
    <Transition name="notes-panel">
    <aside v-if="note && panelSeen" v-show="panelOpen" class="notes__panel" aria-label="AI、关联与历史">
     <div class="notes__drawer">
      <div class="notes__tabs">
        <div class="note-seg" role="tablist" :style="{ '--n': TABS.length, '--i': TABS.findIndex((t) => t.id === tab) }">
          <button v-for="t in TABS" :key="t.id" type="button" role="tab" :aria-selected="tab === t.id" :data-test="`note-tab-${t.id}`" @click="tab = t.id">{{ t.label }}</button>
        </div>
        <button type="button" class="note-btn note-btn--small notes__tabs-close" data-test="note-panel-close" @click="panelOpen = false">收起</button>
      </div>
      <!-- v-show：切到别的页签时，正在生成的结果不能中断。 -->
      <NoteAiPanel
        v-show="tab === 'ai'"
        ref="aiPanel"
        :key="note.id"
        :note-id="note.id"
        :slug="note.slug"
        :body="body"
        :selection="selection"
        :initial="note.ai_results ?? []"
        @insert="insert"
        @save-as="add"
        @place="startPlace"
      />
      <NoteLinkPanel v-if="tab === 'links'" :note="note" @link="link" @open="go" @create="add($event)" />
      <NoteModulePanel v-if="tab === 'modules'" @insert="insert($event)" />
      <NoteHistory
        v-if="tab === 'history'"
        :key="note.id"
        :note-id="note.id"
        :sha="note.body_sha256"
        :titles="titles"
        :busy="restoring"
        @restore="restoreTo"
      />
     </div>
    </aside>
    </Transition>
    <NoteInsertPicker
      v-if="placing"
      :content="placing"
      :preset-id="note?.id ?? null"
      @done="onPlaced"
      @close="placing = null"
    />
  </div>
</template>

<style scoped>
/* 桌面上放三张纸：笔记夹、正文、侧栏。列宽变化带过渡，收起和展开看得出去了哪里。 */
.notes {
  --list-w: 264px;
  --panel-w: clamp(320px, 25vw, 400px);
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  height: 100%;
  min-height: 0;
  color: var(--c-text);
}

.notes--open {
  grid-template-columns: var(--list-w) minmax(0, 1fr) 0px;
  padding: var(--sp-3);
  background: var(--c-bg-sunken);
  transition: grid-template-columns 320ms var(--ease-out-soft);
  box-shadow: var(--nm-inset-sm);
}

.notes--open.notes--panel {
  grid-template-columns: var(--list-w) minmax(0, 1fr) var(--panel-w);
}

.notes--open.notes--focus {
  grid-template-columns: 0px minmax(0, 1fr) 0px;
}

.notes--open.notes--focus.notes--panel {
  grid-template-columns: 0px minmax(0, 1fr) var(--panel-w);
}

.notes__list {
  min-height: 0;
  overflow-y: auto;
}

/* 没打开笔记：笔记夹铺满，内容居中。 */
.notes:not(.notes--open) .notes__list {
  padding: var(--sp-6) max(var(--sp-4), calc((100% - 1080px) / 2)) var(--sp-7);
}

.notes--open .notes__list {
  padding: var(--sp-2) var(--sp-4) var(--sp-4) var(--sp-1);
  transition:
    opacity 200ms ease,
    translate 320ms var(--ease-out-soft);
}

.notes--focus .notes__list {
  overflow: hidden;
  opacity: 0;
  translate: -24px 0;
  visibility: hidden;
}

.notes p {
  margin: 0;
}

.notes__main,
.notes__blank,
.notes__drawer {
  border: 1px solid var(--nm-edge);
  border-radius: 16px;
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-1);
}

.notes__main {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  animation: kb-rise-in 320ms var(--ease-out-soft) both;
}

.notes__blank {
  display: grid;
  align-content: center;
  justify-items: center;
  gap: var(--sp-4);
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.notes__ghost {
  display: grid;
  gap: 10px;
  width: min(320px, 60%);
}

.notes__ghost i {
  height: 10px;
  border-radius: 5px;
  background: var(--c-border);
  animation: notes-breathe 1.2s ease-in-out infinite;
}

.notes__ghost i:nth-child(1) { width: 46%; height: 16px; }
.notes__ghost i:nth-child(3) { width: 88%; animation-delay: 120ms; }
.notes__ghost i:nth-child(4) { width: 64%; animation-delay: 240ms; }

@keyframes notes-breathe {
  50% { opacity: 0.4; }
}

.notes__head {
  display: flex;
  flex: none;
  flex-direction: column;
  gap: var(--sp-3);
  padding: var(--sp-4) var(--sp-5) var(--sp-3);
  border-bottom: 1px solid var(--c-border);
}

.notes__name {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
}

.notes__title {
  flex: 1;
  min-width: 0;
  padding: 2px 0;
  border: 0;
  background: linear-gradient(var(--c-accent), var(--c-accent)) left bottom / 0 2px no-repeat;
  color: var(--c-text);
  font: inherit;
  font-size: 23px;
  font-weight: 700;
  letter-spacing: 0.01em;
  transition: background-size 320ms var(--ease-out-soft);
}

.notes__title:focus {
  outline: none;
  background-size: 100% 2px;
}

.notes__tools,
.notes__write,
.notes__group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.notes__tools {
  gap: var(--sp-2) var(--sp-3);
}

.notes__write {
  gap: var(--sp-2) var(--sp-3);
  margin-right: auto;
}

.notes__status {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 7px;
  padding: 4px 11px;
  border-radius: 999px;
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  font-variant-numeric: tabular-nums;
  box-shadow: var(--nm-inset-sm);
}

.notes__status i {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--c-success);
  transition: background 200ms ease;
}

.notes__status[data-status="dirty"] i { background: var(--c-warning); }
.notes__status[data-status="saving"] i {
  background: var(--c-accent);
  animation: notes-breathe 0.8s ease-in-out infinite;
}
.notes__status[data-status="failed"] i,
.notes__status[data-status="conflict"] i { background: var(--c-danger); }

.notes__status[data-status="failed"],
.notes__status[data-status="conflict"],
.notes__error {
  color: var(--c-danger);
}

.notes__error {
  font-size: var(--fs-sm);
}

.notes__undo {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  border-radius: 12px;
  background: var(--co-notice-bg);
  color: var(--co-notice-title);
  font-size: var(--fs-sm);
}

.notes__conflict {
  display: flex;
  flex: none;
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
  grid-template-columns: minmax(0, 1fr);
  animation: notes-page 300ms var(--ease-out-soft) both;
}

@keyframes notes-page {
  from { opacity: 0; }
}

.notes__panes[data-mode="both"] {
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
}

.notes__area,
.notes__preview {
  min-width: 0;
  min-height: 0;
  padding: var(--sp-5) var(--sp-6) 18vh;
  overflow-y: auto;
  animation: notes-page 260ms ease both;
}

/* 写的那半边是点阵纸，看的那半边是干净的白页，一眼分得清。 */
.notes__area {
  border: 0;
  background: radial-gradient(var(--c-border) 1px, transparent 1.2px) 0 0 / 22px 22px local var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  /* 小于 16px 时 iOS 聚焦会整页放大。 */
  font-size: 1rem;
  line-height: 1.85;
  caret-color: var(--c-accent);
  resize: none;
}

.notes__area:focus {
  outline: none;
}

.notes__panes[data-mode="both"] .notes__preview {
  border-left: 1px solid var(--c-border);
}

/* 只写或只看时，一行不要太长。 */
.notes__panes:not([data-mode="both"]) > * {
  padding-inline: max(var(--sp-5), calc((100% - var(--prose-max)) / 2));
}

.notes__panel {
  min-width: 0;
  min-height: 0;
  overflow: hidden;
}

/* 抽屉自己定宽：列宽在动的时候，里面的文字不跟着换行。 */
.notes__drawer {
  width: calc(var(--panel-w) - var(--sp-3));
  height: 100%;
  margin-left: var(--sp-3);
  padding: var(--sp-3) var(--sp-4) var(--sp-5);
  overflow-y: auto;
}

.notes__tabs {
  position: sticky;
  top: calc(-1 * var(--sp-3));
  z-index: 2;
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin: 0 calc(-1 * var(--sp-4)) var(--sp-3);
  padding: var(--sp-2) var(--sp-4);
  background: var(--c-bg-elev);
}

.notes__tabs .note-seg {
  flex: 1;
}

.notes__drawer > :not(.notes__tabs) {
  animation: kb-rise-in 280ms var(--ease-out-soft) both;
}

.notes-panel-enter-active,
.notes-panel-leave-active {
  transition:
    opacity 220ms ease,
    translate 320ms var(--ease-out-soft);
}

.notes-panel-enter-from,
.notes-panel-leave-to {
  opacity: 0;
  translate: 32px 0;
}

.notes__veil {
  display: none;
}

/* 收起时贴在右边缘的把手（各种屏幕都一样）。 */
.notes {
  position: relative;
}

.notes__handle {
  position: absolute;
  top: 50%;
  right: 0;
  z-index: 5;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  padding: 14px 7px;
  border: 1px solid var(--nm-edge);
  border-right: 0;
  border-radius: 12px 0 0 12px;
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-2, var(--shadow-1));
  color: var(--c-accent);
  font: inherit;
  font-size: var(--fs-xs);
  font-weight: 600;
  cursor: pointer;
  translate: 0 -50%;
  animation: notes-handle 280ms var(--ease-out-soft) both;
  transition: padding var(--t-fast), background-color var(--t-fast);
}

.notes__handle span {
  writing-mode: vertical-rl;
  letter-spacing: 0.12em;
}

.notes__handle:hover {
  padding-right: 11px;
  background: var(--c-accent-soft);
}

@keyframes notes-handle {
  from { translate: 100% -50%; }
}

/* 选中正文后的「问 AI」：浮在纸面右下角，不挡正在写的那一行。 */
.notes__main {
  position: relative;
}

.notes__ask {
  position: absolute;
  right: var(--sp-5);
  bottom: calc(var(--sp-4) + env(safe-area-inset-bottom));
  z-index: 4;
  box-shadow: var(--shadow-3);
}

/* 平板与窄窗口：和电脑一样左边笔记夹、中间正文；侧栏改成从右侧拉出的抽屉。 */
@media (max-width: 1180px) {
  .notes {
    --list-w: clamp(196px, 21vw, 240px);
  }

  .notes--open,
  .notes--open.notes--panel {
    grid-template-columns: var(--list-w) minmax(0, 1fr);
    padding: var(--sp-2);
  }

  .notes--open.notes--focus,
  .notes--open.notes--focus.notes--panel {
    grid-template-columns: 0px minmax(0, 1fr);
  }

  .notes--open .notes__list {
    padding: var(--sp-1) var(--sp-2) var(--sp-2) 0;
  }

  /* 工具只留图标（悬停或长按有文字提示），一行就放得下。 */
  .note-btn--tool > span {
    display: none;
  }

  .note-btn--tool {
    width: 38px;
    padding: 0;
  }

  .notes__write .note-btn--main,
  .notes__write .note-btn--soft {
    padding: 0 10px;
  }

  .notes__tools {
    flex-wrap: nowrap;
    gap: var(--sp-2);
    margin-inline: calc(-1 * var(--sp-4));
    padding: 2px var(--sp-4);
    overflow-x: auto;
    scrollbar-width: none;
  }

  .notes__write,
  .notes__group {
    flex: none;
    flex-wrap: nowrap;
    gap: 4px;
  }

  .notes__write {
    gap: var(--sp-2);
  }

  /* 「写 / 看」最常用，放最前面，不用滑就点得到。 */
  .notes__modes {
    order: -1;
  }

  .notes__head {
    gap: var(--sp-2);
    padding: var(--sp-2) var(--sp-4);
  }

  .notes__title {
    font-size: 19px;
  }

  .notes__area,
  .notes__preview {
    padding: var(--sp-4) var(--sp-5) 18vh;
  }

  .notes__veil {
    position: fixed;
    inset: 0;
    z-index: 59;
    display: block;
    background: rgb(10 14 20 / 32%);
  }

  .notes-veil-enter-active,
  .notes-veil-leave-active {
    transition: opacity 220ms ease;
  }

  .notes-veil-enter-from,
  .notes-veil-leave-to {
    opacity: 0;
  }

  .notes__panel {
    position: fixed;
    top: 0;
    right: 0;
    bottom: 0;
    z-index: 60;
    width: min(420px, 92vw);
    background: var(--c-bg-elev);
    box-shadow: var(--shadow-3);
  }

  .notes__drawer {
    width: 100%;
    margin: 0;
    padding-bottom: calc(var(--sp-5) + env(safe-area-inset-bottom));
    border-width: 0 0 0 1px;
    border-radius: 0;
    box-shadow: none;
  }

  .notes-panel-enter-from,
  .notes-panel-leave-to {
    opacity: 1;
    translate: 100% 0;
  }
}

/* 竖着拿的小平板和手机：一次一栏，笔记夹从「笔记夹」按钮回去。 */
@media (max-width: 767px) {
  .notes--open,
  .notes--open.notes--panel,
  .notes--open.notes--focus,
  .notes--open.notes--focus.notes--panel {
    grid-template-columns: minmax(0, 1fr);
    padding: 0;
  }

  .notes--open .notes__list {
    display: none;
  }

  .notes__main,
  .notes__blank {
    border: 0;
    border-radius: 0;
    box-shadow: none;
  }

  .notes__focus {
    display: none;
  }

  .notes__area,
  .notes__preview {
    padding: var(--sp-4) var(--sp-4) 18vh;
  }

  .notes__ask {
    right: var(--sp-4);
  }
}

/* 手机上标题要留够地方，状态换到下一行。 */
@media (max-width: 620px) {
  .notes__name {
    flex-wrap: wrap;
    gap: 6px var(--sp-3);
  }

  .notes__title {
    flex: 1 1 55%;
  }
}

@media (prefers-reduced-motion: reduce) {
  .notes--open,
  .notes--open .notes__list,
  .notes__title,
  .notes-panel-enter-active,
  .notes-panel-leave-active,
  .notes-veil-enter-active,
  .notes-veil-leave-active {
    transition-duration: 1ms;
  }

  .notes__main,
  .notes__panes,
  .notes__area,
  .notes__preview,
  .notes__ghost i,
  .notes__status i,
  .notes__handle,
  .notes__drawer > :not(.notes__tabs) {
    animation: none;
  }
}
</style>
