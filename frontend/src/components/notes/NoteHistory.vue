<script setup lang="ts">
/** 历史版本：先看那一版写了什么，再决定要不要恢复。恢复前的内容也会留成一个版本。 */
import { onMounted, ref, watch } from "vue";

import { toApiError } from "@/api/client";
import { getNoteVersion, listNoteVersions, type NoteVersion, type NoteVersionBody } from "@/api/notes";
import NotePreview from "@/components/notes/NotePreview.vue";
import { whenText } from "@/utils/noteText";

const props = defineProps<{ noteId: string; sha: string; titles: Map<string, string>; busy: boolean }>();
const emit = defineEmits<{ restore: [versionId: string] }>();

const items = ref<NoteVersion[]>([]);
const open = ref<NoteVersionBody | null>(null);
const loading = ref(true);
const error = ref<string | null>(null);

async function load(): Promise<void> {
  try {
    items.value = await listNoteVersions(props.noteId);
    error.value = null;
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

async function look(item: NoteVersion): Promise<void> {
  if (open.value?.id === item.id) {
    open.value = null;
    return;
  }
  try {
    open.value = await getNoteVersion(props.noteId, item.id);
    error.value = null;
  } catch (err) {
    error.value = toApiError(err).message;
  }
}

// 保存或恢复之后，版本列表会变。
watch(() => props.sha, () => {
  open.value = null;
  void load();
});
onMounted(load);
</script>

<template>
  <div class="history">
    <p class="history__tip">写作时每隔十分钟左右留一版，最多留 10 版。</p>
    <p v-if="error" class="history__error" role="alert">{{ error }}</p>
    <p v-if="!loading && !error && !items.length" class="history__tip">还没有历史版本。改过一阵子之后就会出现。</p>
    <ul>
      <li v-for="item in items" :key="item.id">
        <button type="button" class="note-btn" :aria-expanded="open?.id === item.id" data-test="note-version" @click="look(item)">
          {{ whenText(item.created_at) }}
        </button>
        <div v-if="open?.id === item.id" class="history__body">
          <button type="button" class="note-btn note-btn--main" :disabled="busy" data-test="note-version-restore" @click="emit('restore', item.id)">
            {{ busy ? "恢复中…" : "恢复到这一版" }}
          </button>
          <NotePreview :body="open.body" :titles="titles" :images="open.images" />
        </div>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.history,
.history ul,
.history__body {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

/* 时间线：左边一条线，每一版一个点。 */
.history ul {
  margin: 0;
  padding: 0 0 0 18px;
  border-left: 2px solid var(--c-border);
  list-style: none;
}

.history ul:empty {
  display: none;
}

.history li {
  position: relative;
}

.history li::before {
  position: absolute;
  top: 14px;
  left: -24px;
  width: 10px;
  height: 10px;
  border: 2px solid var(--c-accent);
  border-radius: 50%;
  background: var(--c-bg-elev);
  content: "";
}

.history__body {
  align-items: flex-start;
  margin-top: var(--sp-2);
  padding: var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: 12px;
  background: var(--c-bg);
  animation: kb-rise-in 260ms var(--ease-out-soft) both;
}

.history__body > :last-child {
  width: 100%;
}

.history__tip {
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.history__error {
  color: var(--c-danger);
  font-size: var(--fs-sm);
}
</style>
