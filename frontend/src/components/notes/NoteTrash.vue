<script setup lang="ts">
/** 回收站：删掉的笔记在这里找回；彻底删除要再点一次确认。 */
import { onMounted, ref } from "vue";

import { toApiError } from "@/api/client";
import { emptyTrash, listTrash, purgeNote, restoreNote, type TrashedNote } from "@/api/notes";
import { whenText } from "@/utils/noteText";

const emit = defineEmits<{ back: []; changed: [] }>();

const items = ref<TrashedNote[]>([]);
const loading = ref(true);
const busy = ref(false);
/** 正在等确认的：某一篇的 id，或 "all"。 */
const asking = ref<string | null>(null);
const error = ref<string | null>(null);

async function load(): Promise<void> {
  try {
    items.value = await listTrash();
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

async function run(work: () => Promise<unknown>): Promise<void> {
  if (busy.value) return;
  busy.value = true;
  error.value = null;
  try {
    await work();
    asking.value = null;
    await load();
    emit("changed");
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    busy.value = false;
  }
}

onMounted(load);
</script>

<template>
  <section class="trash" aria-label="回收站">
    <div class="trash__row">
      <button type="button" class="note-btn" data-test="trash-back" @click="emit('back')">← 笔记夹</button>
      <button v-if="items.length && asking !== 'all'" type="button" class="note-btn note-btn--danger" data-test="trash-empty" @click="asking = 'all'">清空回收站</button>
    </div>
    <h1>回收站</h1>
    <div v-if="asking === 'all'" class="trash__ask" role="alert">
      <span>彻底删除这 {{ items.length }} 篇笔记？删除后无法找回。</span>
      <button type="button" class="note-btn note-btn--danger" :disabled="busy" data-test="trash-empty-ok" @click="run(emptyTrash)">彻底删除</button>
      <button type="button" class="note-btn" @click="asking = null">取消</button>
    </div>
    <p v-if="error" class="trash__error" role="alert">{{ error }}</p>
    <p v-if="!loading && !items.length && !error" class="trash__tip">回收站是空的。删除的笔记会先放到这里。</p>
    <ul class="kb-stagger">
      <li v-for="n in items" :key="n.id" data-test="trash-item">
        <span class="trash__text">
          <b>{{ n.title }}</b>
          <small>{{ whenText(n.deleted_at) }}删除 · {{ n.word_count }} 字</small>
        </span>
        <template v-if="asking === n.id">
          <span class="trash__tip">删除后无法找回</span>
          <button type="button" class="note-btn note-btn--small note-btn--danger" :disabled="busy" data-test="trash-purge-ok" @click="run(() => purgeNote(n.id))">彻底删除</button>
          <button type="button" class="note-btn note-btn--small" @click="asking = null">取消</button>
        </template>
        <template v-else>
          <button type="button" class="note-btn note-btn--small note-btn--main" :disabled="busy" data-test="trash-restore" @click="run(() => restoreNote(n.id))">恢复</button>
          <button type="button" class="note-btn note-btn--small note-btn--danger" data-test="trash-purge" @click="asking = n.id">彻底删除</button>
        </template>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.trash,
.trash ul {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.trash h1,
.trash p,
.trash ul {
  margin: 0;
  padding: 0;
}

.trash h1 {
  font-size: 30px;
}

.trash__row,
.trash__ask,
.trash li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.trash li {
  padding: var(--sp-3);
  border: 1px solid var(--nm-edge);
  border-radius: 12px;
  background: var(--c-bg-elev);
  list-style: none;
  box-shadow: var(--nm-raised);
}

.trash__ask {
  padding: var(--sp-3);
  border-radius: var(--r-lg);
  background: var(--c-bg-sunken);
  font-size: var(--fs-sm);
  box-shadow: var(--nm-inset-sm);
}

.trash__text {
  display: flex;
  flex: 1 1 180px;
  flex-direction: column;
  min-width: 0;
  overflow-wrap: anywhere;
}

.trash__text small,
.trash__tip {
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
}

.trash__error {
  color: var(--c-danger);
}
</style>
