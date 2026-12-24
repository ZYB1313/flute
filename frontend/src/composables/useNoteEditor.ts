/**
 * 一篇笔记的编辑状态：自动保存、离线草稿、别处改过时的处理。
 *
 * 保存总是带着「这次编辑基于哪个版本」。别的标签页先保存过，服务端会拒绝，
 * 这里停下来让用户选，绝不静默覆盖任何一边。
 */
import { computed, onBeforeUnmount, ref, watch } from "vue";

import { ApiError, toApiError } from "@/api/client";
import { createNote, getNote, saveNote, type NoteDetail } from "@/api/notes";

const SAVE_AFTER_MS = 1200;
const draftKey = (id: string): string => `kbsite.note.${id}`;

interface Draft {
  title: string;
  body: string;
  base: string;
}

function readDraft(id: string): Draft | null {
  try {
    const raw = JSON.parse(localStorage.getItem(draftKey(id)) ?? "null") as Draft | null;
    return raw && typeof raw.body === "string" && typeof raw.title === "string" ? raw : null;
  } catch {
    return null;
  }
}

function writeDraft(id: string, draft: Draft | null): void {
  try {
    if (draft) localStorage.setItem(draftKey(id), JSON.stringify(draft));
    else localStorage.removeItem(draftKey(id));
  } catch {
    // 存储满或隐私模式：仍会联网保存，只是断网时没有本地草稿。
  }
}

export function useNoteEditor(onSaved: (note: NoteDetail) => void) {
  const note = ref<NoteDetail | null>(null);
  const title = ref("");
  const body = ref("");
  const status = ref<"saved" | "dirty" | "saving" | "failed" | "conflict">("saved");
  const error = ref<string | null>(null);
  let timer: ReturnType<typeof setTimeout> | null = null;
  let running: Promise<boolean> | null = null;
  /** 正在把服务端内容写进输入框，不算用户编辑。 */
  let loading = false;

  const dirty = computed(
    () => note.value !== null && (title.value !== note.value.title || body.value !== note.value.body),
  );

  function show(next: NoteDetail): void {
    loading = true;
    note.value = next;
    title.value = next.title;
    body.value = next.body;
    status.value = "saved";
    error.value = null;
    loading = false;
  }

  async function open(id: string): Promise<NoteDetail> {
    const next = await getNote(id);
    show(next);
    const draft = readDraft(id);
    // 上次没来得及保存就关掉了：版本没变就接着写，变了就按冲突处理。
    if (draft && (draft.body !== next.body || draft.title !== next.title)) {
      title.value = draft.title;
      body.value = draft.body;
      if (draft.base !== next.body_sha256) status.value = "conflict";
    }
    return next;
  }

  function stopTimer(): void {
    if (timer) clearTimeout(timer);
    timer = null;
  }

  async function push(): Promise<boolean> {
    const current = note.value;
    if (!current || !dirty.value) return true;
    const sent = { title: title.value, body: body.value };
    status.value = "saving";
    try {
      const next = await saveNote(current.id, sent.title, sent.body, current.body_sha256);
      if (note.value?.id !== current.id) return true;
      // 标题可能被去掉特殊字符或加编号；期间又改过就以用户正在写的为准。
      if (title.value === sent.title) title.value = next.title;
      note.value = { ...next, ai_results: current.ai_results };
      error.value = null;
      onSaved(next);
      if (dirty.value) {
        status.value = "dirty";
        schedule();
      } else {
        status.value = "saved";
        writeDraft(current.id, null);
      }
      return true;
    } catch (err) {
      const conflict = err instanceof ApiError && err.httpStatus === 409;
      status.value = conflict ? "conflict" : "failed";
      error.value = toApiError(err).message;
      return false;
    }
  }

  /** 立即保存；离开这篇之前要等它完成。 */
  async function flush(): Promise<boolean> {
    stopTimer();
    if (status.value === "conflict") return false;
    if (running) await running;
    if (!dirty.value) return true;
    running = push().finally(() => (running = null));
    return running;
  }

  function schedule(): void {
    stopTimer();
    timer = setTimeout(() => void flush(), SAVE_AFTER_MS);
  }

  watch([title, body], () => {
    if (loading || !note.value) return;
    if (!dirty.value) return;
    writeDraft(note.value.id, { title: title.value, body: body.value, base: note.value.body_sha256 });
    if (status.value === "conflict") return;
    status.value = "dirty";
    schedule();
  }, { flush: "sync" });

  /** 用别处保存的那一版；自己写的另存成一篇新笔记，不丢。 */
  async function takeTheirs(): Promise<string | null> {
    const current = note.value;
    if (!current) return null;
    const copy = await createNote(`${title.value}（我的版本）`, body.value);
    writeDraft(current.id, null);
    show(await getNote(current.id));
    return copy.id;
  }

  /** 用我正在写的这一版覆盖；被覆盖的那版会进历史版本。 */
  async function keepMine(): Promise<boolean> {
    const current = note.value;
    if (!current) return false;
    const latest = await getNote(current.id);
    note.value = { ...latest, ai_results: current.ai_results };
    status.value = "dirty";
    return flush();
  }

  function close(): void {
    stopTimer();
    note.value = null;
  }

  function onHide(): void {
    if (document.visibilityState === "hidden") void flush();
  }
  document.addEventListener("visibilitychange", onHide);
  onBeforeUnmount(() => {
    document.removeEventListener("visibilitychange", onHide);
    void flush();
  });

  return { note, title, body, status, error, dirty, open, show, flush, takeTheirs, keepMine, close };
}
