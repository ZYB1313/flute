<script setup lang="ts">
/** 选一个位置，把笔记或文件夹移过去。 */
import { computed, ref } from "vue";

import { places, type NoteFolder } from "@/utils/noteFolders";

const props = defineProps<{
  folders: NoteFolder[];
  name: string;
  current: string | null;
  /** 移动的是文件夹时，它自己的 id。 */
  moving?: string;
}>();
const emit = defineEmits<{ pick: [folder: string | null]; close: [] }>();
const chosen = ref(props.current ?? "");
const options = computed(() => places(props.folders, props.moving));
</script>

<template>
  <form class="fp" data-test="note-move-form" @submit.prevent="emit('pick', chosen || null)">
    <label>
      把「{{ name }}」移到
      <select v-model="chosen" data-test="note-move-to">
        <option v-for="o in options" :key="o.id ?? ''" :value="o.id ?? ''">{{ o.label }}</option>
      </select>
    </label>
    <button type="submit" class="note-btn note-btn--main" :disabled="chosen === (current ?? '')" data-test="note-move-ok">移过去</button>
    <button type="button" class="note-btn" @click="emit('close')">取消</button>
  </form>
</template>

<style scoped>
.fp,
.fp label {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  font-size: var(--fs-sm);
}

.fp select {
  min-height: 38px;
  max-width: 100%;
  padding: 0 var(--sp-2);
  border: 1px solid var(--nm-edge);
  border-radius: 10px;
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: 1rem;
  box-shadow: var(--nm-raised);
}
</style>
