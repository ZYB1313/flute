<script setup lang="ts">
/** 关联笔记：说一句想关联哪篇，点一下就连上；不说也会列出该连而没连的。 */
import { onBeforeUnmount, onMounted, ref, watch } from "vue";

import { toApiError } from "@/api/client";
import { findLinkTargets, type LinkTarget, type NoteDetail } from "@/api/notes";

const props = defineProps<{ note: NoteDetail }>();
const emit = defineEmits<{ link: [target: LinkTarget]; open: [id: string]; create: [title: string] }>();

const said = ref("");
const items = ref<LinkTarget[]>([]);
const busy = ref(false);
const error = ref<string | null>(null);
let round = 0;
let timer: ReturnType<typeof setTimeout> | null = null;

async function search(): Promise<void> {
  const mine = (round += 1);
  busy.value = true;
  error.value = null;
  try {
    const found = await findLinkTargets(props.note.id, said.value.trim());
    if (mine === round) items.value = found;
  } catch (err) {
    if (mine === round) error.value = toApiError(err).message;
  } finally {
    if (mine === round) busy.value = false;
  }
}

watch(said, () => {
  if (timer) clearTimeout(timer);
  timer = setTimeout(() => void search(), 350);
});
// 正文保存后重新找：刚连上的不再出现，新提到的会冒出来。
watch(() => [props.note.id, props.note.body_sha256], () => void search());
onMounted(() => void search());
onBeforeUnmount(() => {
  round += 1;
  if (timer) clearTimeout(timer);
});
</script>

<template>
  <section class="nlp" aria-label="关联笔记">
    <label class="nlp__ask">
      <span>想关联哪篇笔记？</span>
      <input
        v-model="said"
        type="search"
        maxlength="200"
        placeholder="比如：讲极限的那篇"
        data-test="note-link-ask"
        @keydown.enter.prevent="items[0] && emit('link', items[0])"
      />
    </label>
    <p v-if="error" class="nlp__error" role="alert">{{ error }}</p>
    <div>
      <h3>{{ said.trim() ? "找到这些" : "可能相关，还没关联" }}</h3>
      <ul v-if="items.length">
        <li v-for="item in items" :key="item.node_id" data-test="note-link-item">
          <span class="nlp__name">
            <b>{{ item.title }}</b>
            <small>{{ item.reason }}{{ item.own ? "" : ` · 来自《${item.space_name}》` }}</small>
          </span>
          <button type="button" class="nlp__btn" @click="emit('link', item)">关联</button>
        </li>
      </ul>
      <p v-else class="nlp__none">
        {{ busy ? "正在找…" : said.trim() ? "没有找到。可以换个说法，或者先新建这篇笔记。" : "暂时没有。多写一点，或者在上面直接说。" }}
      </p>
      <button v-if="said.trim() && !busy && !items.length" type="button" class="nlp__btn" @click="emit('create', said.trim())">
        新建「{{ said.trim().slice(0, 20) }}」
      </button>
    </div>
    <div v-if="note.links.length">
      <h3>这篇连到</h3>
      <ul>
        <li v-for="link in note.links" :key="link.title">
          <button v-if="link.node_id" type="button" class="nlp__open" @click="emit('open', link.node_id)">{{ link.title }}</button>
          <template v-else>
            <span class="nlp__name">{{ link.title }}<small>还没有这篇</small></span>
            <button type="button" class="nlp__btn" @click="emit('create', link.title)">新建</button>
          </template>
        </li>
      </ul>
    </div>
    <div v-if="note.backlinks.length">
      <h3>连到这篇的</h3>
      <ul>
        <li v-for="link in note.backlinks" :key="link.node_id">
          <button type="button" class="nlp__open" @click="emit('open', link.node_id)">{{ link.title }}</button>
        </li>
      </ul>
    </div>
  </section>
</template>

<style scoped>
.nlp {
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
  font-size: var(--fs-sm);
  color: var(--c-text);
}

.nlp h3 {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.nlp ul {
  margin: 0;
  padding: 0;
  list-style: none;
}

.nlp li {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  min-height: 48px;
  border-bottom: 1px solid var(--c-border);
}

.nlp__ask {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  font-weight: 650;
}

.nlp__ask input {
  min-height: 44px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-border-strong);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: 1rem;
  font-weight: 400;
}

.nlp__name {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  overflow-wrap: anywhere;
}

.nlp small,
.nlp__none {
  color: var(--c-text-muted);
}

.nlp__none {
  margin: 0;
}

.nlp__btn {
  min-height: 36px;
  padding: 0 var(--sp-3);
  border: 1px solid var(--c-accent);
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-accent);
  font: inherit;
  cursor: pointer;
}

.nlp__open {
  flex: 1;
  min-height: 44px;
  padding: 0;
  border: 0;
  background: none;
  color: var(--c-accent);
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.nlp__error {
  margin: 0;
  color: var(--c-danger);
}
</style>
