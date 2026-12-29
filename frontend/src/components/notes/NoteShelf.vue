<script setup lang="ts">
/**
 * 笔记夹：文件夹在前，笔记在后，点进文件夹看里面的。
 *
 * 没打开笔记时铺满页面，打开后缩成左侧一栏，是同一个组件。
 */
import { computed, nextTick, onBeforeUnmount, ref, watch } from "vue";

import { toApiError } from "@/api/client";
import { createFolder, deleteFolder, moveNote, searchNotes, updateFolder, type NoteHit, type NoteListItem } from "@/api/notes";
import FolderPicker from "@/components/notes/FolderPicker.vue";
import NoteIcon from "@/components/notes/NoteIcon.vue";
import { countIn, pathOf, trail, type NoteFolder } from "@/utils/noteFolders";
import { whenText } from "@/utils/noteText";

const props = defineProps<{
  folders: NoteFolder[];
  notes: NoteListItem[];
  /** 正在看的文件夹；null 是最外层。 */
  folderId: string | null;
  activeId?: string;
  loading: boolean;
}>();
const emit = defineEmits<{ open: [id: string]; enter: [folder: string | null]; create: []; changed: [] }>();

type Form =
  | { kind: "create" | "rename"; name: string }
  | { kind: "delete" }
  | { kind: "move"; note?: NoteListItem };
const form = ref<Form | null>(null);
const nameBox = ref<HTMLInputElement | null>(null);
const busy = ref(false);
const error = ref<string | null>(null);
const filter = ref("");

const path = computed(() => trail(props.folders, props.folderId));
const here = computed(() => path.value.at(-1) ?? null);
const query = computed(() => filter.value.trim().toLowerCase());
const subfolders = computed(() =>
  props.folders
    .filter((f) => (query.value ? f.name.toLowerCase().includes(query.value) : f.parent_id === props.folderId))
    .sort((a, b) => a.name.localeCompare(b.name, "zh-CN", { numeric: true })),
);
/** 全文查找的结果；null 表示还没回来，先用标题和开头几行顶上。 */
const hits = ref<NoteHit[] | null>(null);
let round = 0;
let timer: ReturnType<typeof setTimeout> | null = null;

const shown = computed(() => {
  if (!query.value) return props.notes.filter((n) => (n.folder_id ?? null) === props.folderId);
  if (hits.value) {
    const byId = new Map(props.notes.map((n) => [n.id, n]));
    return hits.value.flatMap((h) => byId.get(h.id) ?? []);
  }
  return props.notes.filter((n) => `${n.title} ${n.excerpt}`.toLowerCase().includes(query.value));
});
const snippets = computed(() => new Map(hits.value?.map((h) => [h.id, h.snippet])));

/** 卡片第二行：查找时给命中的那段原文，再给所在文件夹。 */
function caption(n: NoteListItem): string {
  if (!query.value) return plain(n.excerpt);
  const where = pathOf(props.folders, n.folder_id ?? null);
  const text = snippets.value.get(n.id);
  return text ? `${text}（${where}）` : where;
}

watch(query, (q) => {
  const mine = (round += 1);
  hits.value = null;
  if (timer) clearTimeout(timer);
  if (!q) return;
  timer = setTimeout(async () => {
    try {
      const found = await searchNotes(q);
      if (mine === round) hits.value = found;
    } catch {
      // 查找失败时保留按标题和开头的结果，不打断。
    }
  }, 250);
});
onBeforeUnmount(() => {
  round += 1;
  if (timer) clearTimeout(timer);
});

const plain = (text: string): string => text.replace(/[#>*`$\[\]]/g, "").trim() || "空白笔记";

function ask(next: Form): void {
  error.value = null;
  form.value = next;
  if ("name" in next) void nextTick(() => nameBox.value?.select());
}

async function run(work: () => Promise<unknown>): Promise<void> {
  if (busy.value) return;
  busy.value = true;
  error.value = null;
  try {
    await work();
    form.value = null;
    emit("changed");
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    busy.value = false;
  }
}

function submitName(): void {
  const current = form.value;
  if (!current || !("name" in current) || !current.name.trim()) return;
  const folder = here.value;
  void run(() =>
    current.kind === "create"
      ? createFolder(current.name, props.folderId)
      : updateFolder(folder!.id, current.name, folder!.parent_id),
  );
}

function remove(): void {
  const folder = here.value;
  if (!folder) return;
  void run(async () => {
    await deleteFolder(folder.id);
    emit("enter", folder.parent_id);
  });
}

function move(to: string | null): void {
  const current = form.value;
  if (current?.kind !== "move") return;
  const folder = here.value;
  void run(() => (current.note ? moveNote(current.note.id, to) : updateFolder(folder!.id, folder!.name, to)));
}

watch(() => props.folderId, () => {
  form.value = null;
  error.value = null;
});
</script>

<template>
  <section class="shelf" :class="{ 'shelf--side': activeId }" aria-label="我的笔记">
    <header class="shelf__head">
      <nav v-if="here" class="shelf__path" aria-label="所在位置">
        <button type="button" class="note-btn note-btn--small" data-test="folder-root" @click="emit('enter', null)">我的笔记</button>
        <template v-for="f in path.slice(0, -1)" :key="f.id">
          <span aria-hidden="true">/</span>
          <button type="button" class="note-btn note-btn--small" @click="emit('enter', f.id)">{{ f.name }}</button>
        </template>
        <span aria-hidden="true">/</span>
      </nav>
      <div class="shelf__title">
        <h1>{{ here?.name ?? "我的笔记" }}</h1>
        <span v-if="!loading" class="shelf__count">{{ here ? countIn(folders, notes, here.id) : notes.length }} 篇</span>
      </div>
      <div class="shelf__row">
        <button type="button" class="note-btn note-btn--main" data-test="note-new" @click="emit('create')"><NoteIcon name="plus" />新建笔记</button>
        <button type="button" class="note-btn" data-test="folder-new" @click="ask({ kind: 'create', name: '' })"><NoteIcon name="folder" />新建文件夹</button>
        <slot name="actions" />
        <!-- 正在写的时候左栏只留新建，整理文件夹回到笔记夹再做。 -->
        <template v-if="here && !activeId">
          <button type="button" class="note-btn" data-test="folder-rename" @click="ask({ kind: 'rename', name: here.name })">改名</button>
          <button type="button" class="note-btn" data-test="folder-move" @click="ask({ kind: 'move' })">移动</button>
          <button type="button" class="note-btn note-btn--danger" data-test="folder-delete" @click="ask({ kind: 'delete' })">删除文件夹</button>
        </template>
      </div>
      <form v-if="form && 'name' in form" class="shelf__form" @submit.prevent="submitName" @keydown.esc="form = null">
        <input
          ref="nameBox"
          v-model="form.name"
          type="text"
          maxlength="60"
          :aria-label="form.kind === 'create' ? '新文件夹的名字' : '文件夹的新名字'"
          placeholder="文件夹名字，比如：高等数学"
          data-test="folder-name"
        />
        <button type="submit" class="note-btn note-btn--main" :disabled="busy || !form.name.trim()" data-test="folder-ok">
          {{ form.kind === "create" ? "建好" : "改好" }}
        </button>
        <button type="button" class="note-btn" @click="form = null">取消</button>
      </form>
      <div v-else-if="form?.kind === 'delete'" class="shelf__form" role="alert">
        <span>删除文件夹「{{ here?.name }}」？里面的笔记和文件夹会移到上一级，不会被删除。</span>
        <button type="button" class="note-btn note-btn--danger" :disabled="busy" data-test="folder-delete-ok" @click="remove">删除文件夹</button>
        <button type="button" class="note-btn" @click="form = null">取消</button>
      </div>
      <FolderPicker
        v-else-if="form?.kind === 'move'"
        :key="form.note?.id ?? here?.id"
        class="shelf__form"
        :folders="folders"
        :name="form.note?.title ?? here?.name ?? ''"
        :current="form.note ? (form.note.folder_id ?? null) : (here?.parent_id ?? null)"
        :moving="form.note ? undefined : here?.id"
        @pick="move"
        @close="form = null"
      />
      <p v-if="error" class="shelf__error" role="alert">{{ error }}</p>
      <slot />
      <label v-if="notes.length > 5" class="shelf__find">
        <NoteIcon name="search" />
        <input v-model="filter" class="shelf__filter" type="search" placeholder="在全部笔记里找" aria-label="在全部笔记里找" />
      </label>
    </header>

    <div v-if="loading && !notes.length" class="shelf__grid" aria-hidden="true"><i v-for="k in 6" :key="k" class="shelf__ghost" /></div>
    <TransitionGroup v-if="subfolders.length" tag="ul" name="shelf" class="shelf__grid shelf__grid--folders kb-stagger">
      <li v-for="f in subfolders" :key="f.id">
        <button type="button" class="shelf__card shelf__card--folder" data-test="folder-item" @click="filter = ''; emit('enter', f.id)">
          <svg viewBox="0 0 24 24" width="28" height="28" aria-hidden="true">
            <path d="M3 6.5A2.5 2.5 0 0 1 5.5 4h3.4c.6 0 1.2.3 1.6.7L12 6.5h6.5A2.5 2.5 0 0 1 21 9v8.5a2.5 2.5 0 0 1-2.5 2.5h-13A2.5 2.5 0 0 1 3 17.5z" fill="currentColor" />
          </svg>
          <span class="shelf__text">
            <b>{{ f.name }}</b>
            <small>{{ countIn(folders, notes, f.id) }} 篇笔记</small>
          </span>
        </button>
      </li>
    </TransitionGroup>
    <TransitionGroup v-if="shown.length" tag="ul" name="shelf" class="shelf__grid kb-stagger">
      <li v-for="n in shown" :key="n.id" class="shelf__note">
        <button type="button" class="shelf__card" :aria-current="n.id === activeId ? 'page' : undefined" data-test="note-item" @click="emit('open', n.id)">
          <span class="shelf__text">
            <b>{{ n.title }}</b>
            <small>{{ caption(n) }}</small>
            <em v-if="!activeId && n.updated_at">{{ whenText(n.updated_at) }}</em>
          </span>
        </button>
        <button v-if="!activeId" type="button" class="note-btn note-btn--small" :aria-label="`移动「${n.title}」`" data-test="note-item-move" @click="ask({ kind: 'move', note: n })">移动</button>
      </li>
    </TransitionGroup>
    <div v-if="!loading && !subfolders.length && !shown.length" class="shelf__empty kb-rise">
      <svg v-if="!activeId" viewBox="0 0 120 84" width="120" height="84" aria-hidden="true">
        <rect x="30" y="14" width="58" height="62" rx="7" transform="rotate(-7 59 45)" />
        <rect x="34" y="10" width="58" height="62" rx="7" />
        <path d="M44 26h30M44 36h38M44 46h22" />
        <path class="shelf__pen" d="M78 66l3-10 20-20 7 7-20 20z" />
      </svg>
      <p>
      <template v-if="query">没有找到。换个词试试。</template>
      <template v-else-if="here">这个文件夹还是空的。可以在这里新建笔记，或者把别处的笔记移过来。</template>
      <template v-else>还没有笔记。写下第一篇后，它会自动进入知识图谱，也能拿来问 AI、出测验题。</template>
      </p>
    </div>
  </section>
</template>

<style scoped>
.shelf,
.shelf__head {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.shelf {
  gap: var(--sp-4);
}

.shelf h1,
.shelf p,
.shelf ul {
  margin: 0;
  padding: 0;
}

.shelf__title {
  display: flex;
  align-items: baseline;
  gap: var(--sp-3);
}

.shelf h1 {
  font-size: 30px;
  line-height: 1.25;
  letter-spacing: 0.01em;
  overflow-wrap: anywhere;
}

.shelf--side h1 {
  font-size: var(--fs-lg);
}

.shelf__count {
  flex: none;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  font-variant-numeric: tabular-nums;
}

.shelf__path,
.shelf__row,
.shelf__form {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.shelf__path {
  color: var(--c-text-faint);
}

.shelf__form {
  padding: var(--sp-3);
  border-radius: var(--r-lg);
  background: var(--c-bg-sunken);
  font-size: var(--fs-sm);
  box-shadow: var(--nm-inset-sm);
}

.shelf__form input,
.shelf__filter {
  flex: 1 1 180px;
  min-width: 0;
  min-height: 40px;
  padding: 0 var(--sp-3);
  border: 1px solid transparent;
  border-radius: 10px;
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  /* 小于 16px 时 iOS 聚焦会整页放大。 */
  font-size: 1rem;
  box-shadow: var(--nm-inset-sm);
}

.shelf__find {
  position: relative;
  display: flex;
  max-width: 460px;
  color: var(--c-text-faint);
}

.shelf__find .note-icon {
  position: absolute;
  top: 50%;
  left: 13px;
  translate: 0 -50%;
}

.shelf__filter {
  flex: 1;
  width: 100%;
  min-height: 42px;
  padding-left: 38px;
  transition:
    border-color var(--t-fast),
    box-shadow var(--t-base);
}

.shelf__form input:focus,
.shelf__filter:focus {
  border-color: var(--c-accent);
  outline: none;
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--c-accent) 20%, transparent);
}

.shelf__error {
  color: var(--c-danger);
  font-size: var(--fs-sm);
}

/* 左栏里只放得下一列，铺满时自动排成几列。 */
.shelf__grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(260px, 100%), 1fr));
  gap: var(--sp-3);
  list-style: none;
}

.shelf--side .shelf__grid {
  gap: 6px;
}

.shelf__ghost {
  height: 104px;
  border-radius: 14px;
  background: var(--c-border);
  opacity: 0.5;
  animation: shelf-breathe 1.2s ease-in-out infinite;
}

@keyframes shelf-breathe {
  50% { opacity: 0.25; }
}

/* 增删、移动、筛选时，剩下的卡片滑到新位置，不是突然跳过去。 */
.shelf-move,
.shelf-enter-active,
.shelf-leave-active {
  transition:
    opacity 200ms ease,
    transform 320ms var(--ease-out-soft);
}

.shelf-enter-from,
.shelf-leave-to {
  opacity: 0;
  transform: scale(0.96);
}

.shelf__grid li {
  min-width: 0;
}

.shelf__note {
  position: relative;
  display: flex;
}

/* 「移动」放在卡片右下角，和日期同一行。 */
.shelf__note > .note-btn {
  position: absolute;
  right: 12px;
  bottom: 11px;
}

.shelf__card {
  display: flex;
  flex: 1;
  align-items: center;
  gap: var(--sp-3);
  width: 100%;
  min-width: 0;
  min-height: 62px;
  padding: var(--sp-3) var(--sp-4);
  border: 1px solid var(--nm-edge);
  border-radius: 14px;
  box-shadow: var(--shadow-1);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition:
    border-color var(--t-fast),
    background-color var(--t-fast),
    box-shadow var(--t-lift),
    translate var(--t-lift),
    scale var(--t-press);
}

.shelf:not(.shelf--side) .shelf__note .shelf__card {
  align-items: flex-start;
  min-height: 138px;
}

.shelf--side .shelf__card {
  min-height: 54px;
  padding: var(--sp-2) var(--sp-3);
  border-radius: 11px;
  box-shadow: none;
}

.shelf__card:hover {
  border-color: var(--c-accent);
}

.shelf:not(.shelf--side) .shelf__card:hover {
  box-shadow: var(--shadow-2);
  translate: 0 -3px;
}

.shelf__card:active {
  scale: 0.985;
}

.shelf__card[aria-current] {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
  box-shadow: inset 3px 0 0 var(--c-accent);
}

.shelf__card:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 2px;
}

.shelf__card--folder {
  background: linear-gradient(135deg, var(--c-accent-soft), var(--c-bg-elev) 62%);
}

.shelf__card--folder svg {
  flex: none;
  color: var(--c-accent);
  transition: rotate var(--t-lift);
}

.shelf__card--folder:hover svg {
  rotate: -7deg;
}

.shelf__text {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.shelf__text b,
.shelf__text small {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.shelf__text small,
.shelf__empty {
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

/* 铺满时摘要给三行，像翻开的纸片；左栏里只留一行。 */
.shelf:not(.shelf--side) .shelf__note .shelf__text {
  align-self: stretch;
  gap: 5px;
  width: 100%;
}

.shelf:not(.shelf--side) .shelf__note b {
  font-size: var(--fs-base);
}

.shelf:not(.shelf--side) .shelf__note small {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-height: 1.6;
  white-space: normal;
}

.shelf__text em {
  margin-top: auto;
  color: var(--c-text-faint);
  font-size: var(--fs-xs);
  font-style: normal;
}

.shelf__empty {
  display: grid;
  justify-items: start;
  gap: var(--sp-4);
}

.shelf:not(.shelf--side) .shelf__empty {
  justify-items: center;
  padding: var(--sp-7) var(--sp-4);
  border: 1px dashed var(--c-border-strong);
  border-radius: 18px;
  text-align: center;
}

.shelf__empty svg {
  fill: var(--c-bg-elev);
  stroke: var(--c-border-strong);
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.shelf__empty .shelf__pen {
  fill: var(--c-accent-soft);
  stroke: var(--c-accent);
  animation: shelf-write 2.4s ease-in-out infinite;
}

@keyframes shelf-write {
  0%, 100% { translate: -14px -8px; }
  50% { translate: 2px -8px; }
}

@media (prefers-reduced-motion: reduce) {
  .shelf__ghost,
  .shelf__empty .shelf__pen {
    animation: none;
  }

  .shelf-move,
  .shelf-enter-active,
  .shelf-leave-active,
  .shelf__card {
    transition-duration: 1ms;
  }

  .shelf:not(.shelf--side) .shelf__card:hover,
  .shelf__card:active {
    translate: none;
    scale: none;
  }
}
</style>
