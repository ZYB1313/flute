<script setup lang="ts">
/** 把一条 AI 回答连同问题和出处存成一篇自己的笔记。 */
import { ref } from "vue";
import { useRouter } from "vue-router";

import type { AiSource } from "@/utils/sources";
import { toApiError } from "@/api/client";
import { createNote } from "@/api/notes";
import { useReaderStore } from "@/stores/reader";

const props = defineProps<{ slug: string; question: string; answer: string; sources: AiSource[] }>();
const router = useRouter();
const reader = useReaderStore();
const saved = ref<string | null>(null);
const busy = ref(false);
const error = ref<string | null>(null);

async function save(): Promise<void> {
  busy.value = true;
  error.value = null;
  const title = props.question.replace(/[?？。！!]+$/, "").slice(0, 40) || "AI 问答";
  const own = props.slug.startsWith("notes-");
  const from = props.sources.map((s) =>
    own ? `- [[${s.title}]]` : `- [${s.title.replace(/[[\]]/g, "")}](/s/${props.slug}/n/${s.node_id})`,
  );
  const body = [
    props.question ? `> ${props.question.replace(/\n/g, "\n> ")}` : "",
    props.answer.trim(),
    from.length ? `## 出处\n\n${from.join("\n")}` : "",
  ].filter(Boolean).join("\n\n");
  try {
    const note = await createNote(title, `${body}\n`);
    saved.value = note.id;
    // 正在读自己的笔记时，左侧目录马上出现新的这篇。
    if (reader.currentSpaceSlug === note.slug) void reader.loadTree(note.slug);
  } catch (err) {
    error.value = toApiError(err).message;
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="save-note">
    <button
      v-if="!saved"
      type="button"
      :disabled="busy"
      data-test="save-to-note"
      @click="save"
    >
      {{ busy ? "保存中…" : "存成笔记" }}
    </button>
    <button v-else type="button" @click="router.push({ name: 'notes', params: { noteId: saved } })">
      已存好，去看看
    </button>
    <span v-if="error" role="alert">{{ error }}</span>
  </div>
</template>

<style scoped>
.save-note {
  margin-top: var(--sp-1);
  font-size: var(--fs-xs);
  color: var(--c-danger);
}

.save-note button {
  min-height: 30px;
  padding: 0;
  border: 0;
  background: none;
  color: var(--c-text-muted);
  font: inherit;
  text-decoration: underline;
  text-underline-offset: 3px;
  cursor: pointer;
}

.save-note button:hover {
  color: var(--c-accent);
}
</style>
