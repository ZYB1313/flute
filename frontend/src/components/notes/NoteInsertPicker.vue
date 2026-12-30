<script setup lang="ts">
/**
 * V4.3.0 插入位置模式：先选一篇笔记，再点正文里两段之间的位置，把 AI 内容放进去。
 *
 * 位置是「段与段之间」而不是光标：手指在平板上点不准光标，点一条横线却很容易。
 * 点某一段本身，也等于选它后面的那个位置。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";

import { toApiError } from "@/api/client";
import { getNote, listNotes, saveNote, type NoteDetail, type NoteListItem } from "@/api/notes";
import NoteIcon from "@/components/notes/NoteIcon.vue";
import { blockLabel, insertAtSlot, splitBlocks } from "@/utils/noteBlocks";
import { whenText } from "@/utils/noteText";

const props = defineProps<{
  /** 要插入的 Markdown。 */
  content: string;
  /** 直接进到这篇的选位置（笔记页里插到正在写的这篇）。 */
  presetId?: string | null;
  /** 插完后是否给「去看看」（已经在这篇笔记里时不需要）。 */
  showGo?: boolean;
}>();
const emit = defineEmits<{ close: []; done: [note: NoteDetail] }>();
const router = useRouter();

const notes = ref<NoteListItem[]>([]);
const query = ref("");
const loading = ref(true);
const target = ref<NoteDetail | null>(null);
const slot = ref(0);
const saving = ref(false);
const error = ref<string | null>(null);
const done = ref<NoteDetail | null>(null);
const box = ref<HTMLElement | null>(null);

const blocks = computed(() => splitBlocks(target.value?.body ?? ""));
const shown = computed(() => {
  const q = query.value.trim().toLowerCase();
  if (!q) return notes.value;
  return notes.value.filter((n) => n.title.toLowerCase().includes(q) || n.excerpt.toLowerCase().includes(q));
});
const preview = computed(() => props.content.replace(/\s+/g, " ").trim());
const where = computed(() => {
  if (!blocks.value.length || slot.value >= blocks.value.length) return "插到最后";
  if (slot.value === 0) return "插到最前面";
  return `插到第 ${slot.value} 段后面`;
});

async function pick(id: string): Promise<void> {
  error.value = null;
  loading.value = true;
  try {
    target.value = await getNote(id);
    slot.value = blocks.value.length;
    // 默认选在最后：先滚到底，让用户一眼看到选中的那条线。
    await nextTick();
    box.value?.querySelector<HTMLElement>("[data-picked='true']")?.scrollIntoView({ block: "center" });
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

async function confirm(): Promise<void> {
  const note = target.value;
  if (!note || saving.value) return;
  saving.value = true;
  error.value = null;
  try {
    const next = await saveNote(note.id, note.title, insertAtSlot(note.body, slot.value, props.content), note.body_sha256);
    done.value = next;
    emit("done", next);
  } catch (err) {
    const failure = toApiError(err);
    if (failure.httpStatus === 409) {
      // 别处刚改过：拿最新的给他重新点，不覆盖。
      target.value = await getNote(note.id).catch(() => note);
      slot.value = Math.min(slot.value, blocks.value.length);
      error.value = "这篇刚在别处改过，已换成最新的，请再确认一次位置";
    } else error.value = failure.message;
  } finally {
    saving.value = false;
  }
}

function onKey(event: KeyboardEvent): void {
  if (event.key !== "Escape") return;
  event.stopPropagation();
  emit("close");
}

watch(() => props.presetId, (id) => id && void pick(id));
onMounted(async () => {
  window.addEventListener("keydown", onKey, true);
  if (props.presetId) void pick(props.presetId);
  try {
    notes.value = (await listNotes()).notes;
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    if (!props.presetId) loading.value = false;
  }
});
onBeforeUnmount(() => window.removeEventListener("keydown", onKey, true));
</script>

<template>
  <Teleport to="body">
    <div class="nip" data-test="note-insert-picker">
      <div class="nip__veil" aria-hidden="true" @click="emit('close')" />
      <section class="nip__sheet" role="dialog" aria-modal="true" aria-label="插入到笔记">
        <header class="nip__head">
          <button v-if="target && !done" type="button" class="note-btn note-btn--small" data-test="nip-back" @click="target = null">
            <NoteIcon name="back" />换一篇
          </button>
          <b>{{ done ? "已插入" : target ? `插到「${target.title}」` : "插到哪篇笔记" }}</b>
          <button type="button" class="note-btn note-btn--small nip__close" aria-label="关闭" @click="emit('close')"><NoteIcon name="close" /></button>
        </header>
        <p class="nip__what"><NoteIcon name="place" /><span>{{ preview }}</span></p>
        <p v-if="error" class="nip__error" role="alert">{{ error }}</p>

        <!-- 插好了 -->
        <div v-if="done" class="nip__done" role="status">
          <p>已经放进「{{ done.title }}」。</p>
          <div class="nip__row">
            <button v-if="showGo !== false" type="button" class="note-btn note-btn--main" data-test="nip-go" @click="router.push({ name: 'notes', params: { noteId: done.id } }); emit('close')">去看看</button>
            <button type="button" class="note-btn" @click="emit('close')">好的</button>
          </div>
        </div>

        <!-- 第一步：选笔记 -->
        <template v-else-if="!target">
          <label class="nip__search">
            <NoteIcon name="search" />
            <input v-model="query" type="search" placeholder="按标题或内容找" aria-label="找笔记" data-test="nip-search" />
          </label>
          <div class="nip__list">
            <p v-if="loading" class="nip__muted">正在读取笔记…</p>
            <p v-else-if="!shown.length" class="nip__muted">{{ notes.length ? "没有对得上的笔记" : "还没有笔记，可以先「存成笔记」" }}</p>
            <button v-for="n in shown" :key="n.id" type="button" class="nip__note" data-test="nip-note" @click="pick(n.id)">
              <b>{{ n.title || "未命名" }}</b>
              <span>{{ n.excerpt || "（空）" }}</span>
              <small>{{ whenText(n.updated_at) }}</small>
            </button>
          </div>
        </template>

        <!-- 第二步：点位置 -->
        <template v-else>
          <p class="nip__tip">点两段之间的横线，或者直接点某一段，内容会放在它后面。</p>
          <div ref="box" class="nip__doc">
            <template v-for="k in blocks.length + 1" :key="k">
              <button
                type="button"
                class="nip__slot"
                :data-picked="slot === k - 1"
                :aria-pressed="slot === k - 1"
                :aria-label="k === 1 ? '插到最前面' : `插到第 ${k - 1} 段后面`"
                data-test="nip-slot"
                @click="slot = k - 1"
              >
                <i aria-hidden="true" />
                <span>{{ slot === k - 1 ? "放在这里" : "＋" }}</span>
                <i aria-hidden="true" />
              </button>
              <button
                v-if="k <= blocks.length"
                type="button"
                class="nip__block"
                :data-kind="blocks[k - 1]!.kind"
                data-test="nip-block"
                @click="slot = k"
              >
                {{ blockLabel(blocks[k - 1]!) }}
              </button>
            </template>
          </div>
          <footer class="nip__foot">
            <span>{{ where }}</span>
            <button type="button" class="note-btn note-btn--main" :disabled="saving" data-test="nip-confirm" @click="confirm">
              {{ saving ? "插入中…" : "插入" }}
            </button>
          </footer>
        </template>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.nip {
  position: fixed;
  inset: 0;
  /* 盖过右边缘的计算器把手（z 77），否则它会浮在侧栏上、看着像被点亮。 */
  z-index: calc(var(--z-overlay) + 30);
  display: flex;
  justify-content: flex-end;
}

.nip p {
  margin: 0;
}

.nip__veil {
  position: absolute;
  inset: 0;
  background: rgb(10 14 20 / 38%);
  animation: nip-fade 200ms ease both;
}

.nip__sheet {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  width: min(480px, 100%);
  height: 100%;
  padding: var(--sp-4);
  border-left: 1px solid var(--c-border);
  background: var(--c-bg-elev);
  /* 只要一束落在左边的暗影：新拟态的高光束压在遮罩上会变成一圈白光。 */
  box-shadow: -10px 0 28px rgb(10 14 20 / 16%);
  color: var(--c-text);
  font-size: var(--fs-sm);
  animation: nip-in 300ms var(--ease-out-soft) both;
}

@keyframes nip-in {
  from { translate: 40px 0; opacity: 0; }
}

@keyframes nip-fade {
  from { opacity: 0; }
}

.nip__head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.nip__head b {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  font-size: var(--fs-md, 16px);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.nip__what {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border-left: 3px solid var(--c-accent);
  border-radius: 4px 10px 10px 4px;
  background: var(--c-accent-soft);
  color: var(--c-text-muted);
}

.nip__what span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.nip__error {
  color: var(--c-danger);
}

.nip__muted,
.nip__tip {
  color: var(--c-text-muted);
}

.nip__search {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  min-height: 44px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-border-strong);
  border-radius: 12px;
  color: var(--c-text-muted);
}

.nip__search input {
  flex: 1;
  min-width: 0;
  border: 0;
  background: transparent;
  color: var(--c-text);
  font: inherit;
  font-size: 1rem;
  outline: none;
}

.nip__list,
.nip__doc {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.nip__list {
  gap: var(--sp-2);
}

.nip__note {
  display: grid;
  gap: 2px;
  padding: var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: 12px;
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: border-color var(--t-fast), background-color var(--t-fast);
  border-color: var(--c-border);
}

.nip__note:hover,
.nip__note:focus-visible {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.nip__note span {
  display: -webkit-box;
  overflow: hidden;
  color: var(--c-text-muted);
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}

.nip__note small {
  color: var(--c-text-faint);
}

.nip__doc {
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: 12px;
  background: var(--c-bg-sunken);
}

/* 位置条：整条都能点，高 36px，手指不用对准。 */
.nip__slot {
  display: flex;
  flex: none;
  align-items: center;
  gap: var(--sp-2);
  min-height: 36px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--c-text-faint);
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
}

.nip__slot i {
  flex: 1;
  height: 0;
  border-top: 1px dashed var(--c-border-strong);
}

.nip__slot:hover {
  color: var(--c-accent);
}

.nip__slot[data-picked="true"] {
  color: var(--c-accent);
  font-weight: 650;
}

.nip__slot[data-picked="true"] i {
  border-top: 2px solid var(--c-accent);
}

.nip__block {
  display: -webkit-box;
  overflow: hidden;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid transparent;
  border-radius: 8px;
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  line-height: 1.6;
  text-align: left;
  cursor: pointer;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 3;
}

.nip__block:hover {
  border-color: var(--c-border-strong);
}

.nip__block[data-kind="heading"] {
  font-weight: 700;
}

.nip__block[data-kind="code"],
.nip__block[data-kind="image"],
.nip__block[data-kind="math"] {
  color: var(--c-text-muted);
}

.nip__foot,
.nip__row {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
}

.nip__foot {
  justify-content: space-between;
  padding-top: var(--sp-2);
  border-top: 1px solid var(--c-border);
  padding-bottom: env(safe-area-inset-bottom);
}

.nip__foot .note-btn {
  min-width: 120px;
  min-height: 44px;
}

.nip__done {
  display: grid;
  gap: var(--sp-3);
}

/* 平板：不再占满半屏，改成右下角一张浮起的小卡片，字和间距都收一档，
   遮罩也淡一些，背后的笔记仍看得清。 */
@media (min-width: 621px) and (max-width: 1180px), (min-width: 621px) and (max-width: 1400px) and (pointer: coarse) {
  .nip {
    align-items: flex-end;
    padding: var(--sp-4);
    padding-bottom: max(var(--sp-4), env(safe-area-inset-bottom));
  }

  .nip__veil {
    background: rgb(10 14 20 / 20%);
  }

  .nip__sheet {
    gap: var(--sp-2);
    width: min(380px, 100%);
    height: auto;
    max-height: min(62vh, 560px);
    padding: var(--sp-3);
    border: 1px solid var(--c-border);
    border-radius: 16px;
    box-shadow: 0 12px 36px rgb(10 14 20 / 20%);
    font-size: var(--fs-xs);
  }

  .nip__head b {
    font-size: var(--fs-sm);
  }

  .nip__what {
    padding: var(--sp-1) var(--sp-2);
  }

  .nip__search {
    min-height: 40px;
  }

  .nip__note {
    padding: var(--sp-2) var(--sp-3);
  }

  .nip__note span {
    -webkit-line-clamp: 1;
  }

  .nip__slot {
    min-height: 32px;
  }

  .nip__block {
    padding: var(--sp-1) var(--sp-2);
    line-height: 1.5;
    -webkit-line-clamp: 2;
  }

  .nip__foot .note-btn {
    min-width: 96px;
    min-height: 40px;
  }
}

/* 手机：从下面升起，留出上面一截看得到原页面。 */
@media (max-width: 620px) {
  .nip {
    align-items: flex-end;
  }

  .nip__sheet {
    height: 88vh;
    border-radius: 18px 18px 0 0;
    animation-name: nip-up;
  }

  @keyframes nip-up {
    from { translate: 0 60px; opacity: 0; }
  }
}

@media (prefers-reduced-motion: reduce) {
  .nip__sheet,
  .nip__veil {
    animation: none;
  }
}
</style>
