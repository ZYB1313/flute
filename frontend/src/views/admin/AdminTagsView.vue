<script setup lang="ts">
/**
 * 标签管理页（I15）：该书标签的增删改，改完显示「重算中 / 完成」。
 *
 * 重算状态为什么要显式显示
 * ----------------------
 * 标签计数是**实时算**的，但删除/重命名会触发该书缓存列的刷新，运营需要知道
 * 「数字什么时候可信」。所以每次改动都把状态置为 recalculating，拿到后端返回
 * 的新计数后再置 done —— 而不是让页面上的旧数字静悄悄变掉。
 */
import { onMounted, ref } from "vue";
import { NButton, NInput, NSelect, NSpin, useMessage } from "naive-ui";

import { createTag, deleteTag, listSpaceTags, listSpaces, renameTag } from "@/api/adminConsole";
import type { SpaceRow, SpaceTagRow } from "@/api/adminConsoleTypes";
import { toApiError } from "@/api/client";

const message = useMessage();

const spaces = ref<SpaceRow[]>([]);
const spaceId = ref("");
const tags = ref<SpaceTagRow[]>([]);
const loading = ref(false);
const newName = ref("");
const editing = ref("");
const editValue = ref("");
/** idle / recalculating / done —— I15 要求把重算状态显示出来。 */
const recalcState = ref<"idle" | "recalculating" | "done">("idle");
const counts = ref<{ documents: number; tags: number; graph_nodes: number } | null>(null);

const spaceOptions = ref<{ label: string; value: string }[]>([]);

async function loadSpaces(): Promise<void> {
  spaces.value = await listSpaces();
  spaceOptions.value = spaces.value.map((s) => ({ label: s.name, value: s.id }));
  if (!spaceId.value && spaces.value.length) spaceId.value = spaces.value[0].id;
}

async function refresh(): Promise<void> {
  if (!spaceId.value) return;
  loading.value = true;
  try {
    tags.value = (await listSpaceTags(spaceId.value)).items;
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    loading.value = false;
  }
}

onMounted(async () => {
  try {
    await loadSpaces();
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  }
});

async function withRecalc(action: () => Promise<{ documents: number; tags: number; graph_nodes: number }>) {
  recalcState.value = "recalculating";
  try {
    counts.value = await action();
    recalcState.value = "done";
    await refresh();
  } catch (err) {
    recalcState.value = "idle";
    message.error(toApiError(err).message);
  }
}

async function onCreate(): Promise<void> {
  const name = newName.value.trim();
  if (!name) {
    message.warning("请填写标签名");
    return;
  }
  await withRecalc(() => createTag(spaceId.value, name));
  newName.value = "";
}

function startEdit(row: SpaceTagRow): void {
  editing.value = row.name;
  editValue.value = row.name;
}

async function onRename(): Promise<void> {
  const from = editing.value;
  const to = editValue.value.trim();
  if (!to) return;
  await withRecalc(() => renameTag(spaceId.value, from, to));
  editing.value = "";
}

async function onDelete(row: SpaceTagRow): Promise<void> {
  if (!window.confirm(`确定从本书移除标签「${row.name}」？其他书的同名标签不受影响。`)) return;
  await withRecalc(() => deleteTag(spaceId.value, row.name));
}

async function onSpaceChange(): Promise<void> {
  recalcState.value = "idle";
  counts.value = null;
  await refresh();
}
</script>

<template>
  <div class="tg-view">
    <header class="tg-head">
      <div>
        <h1 class="tg-title">标签管理</h1>
        <p class="tg-sub">增删改只影响所选书籍；改完自动重算该书标签计数。</p>
      </div>
      <NSelect
        v-model:value="spaceId"
        :options="spaceOptions"
        class="tg-select"
        data-test="tg-space"
        @update:value="onSpaceChange"
      />
    </header>

    <section class="tg-add">
      <NInput v-model:value="newName" data-test="tg-new-name" placeholder="新标签名，如 重点章节" />
      <NButton type="primary" data-test="tg-create" :disabled="!spaceId" @click="onCreate">新增标签</NButton>
      <span
        v-if="recalcState !== 'idle'"
        data-test="tg-recalc"
        class="tg-recalc"
        :class="{ 'tg-recalc--done': recalcState === 'done' }"
      >
        {{ recalcState === "recalculating" ? "重算中…" : "重算完成" }}
      </span>
      <span v-if="counts" class="tg-counts">
        文档 {{ counts.documents }} · 标签 {{ counts.tags }} · 图谱 {{ counts.graph_nodes }}
      </span>
    </section>

    <NSpin :show="loading">
      <table class="tg-table">
        <thead><tr><th>标签</th><th>本书使用数</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="row in tags" :key="row.name" data-test="tg-row">
            <td>
              <NInput
                v-if="editing === row.name"
                v-model:value="editValue"
                data-test="tg-edit-input"
                size="small"
              />
              <span v-else>#{{ row.name }}</span>
            </td>
            <td>{{ row.node_count }}</td>
            <td class="tg-ops">
              <template v-if="editing === row.name">
                <NButton size="tiny" type="primary" data-test="tg-rename-save" @click="onRename">保存</NButton>
                <NButton size="tiny" @click="editing = ''">取消</NButton>
              </template>
              <template v-else>
                <NButton size="tiny" data-test="tg-rename" @click="startEdit(row)">重命名</NButton>
                <NButton size="tiny" type="error" secondary data-test="tg-delete" @click="onDelete(row)">
                  删除
                </NButton>
              </template>
            </td>
          </tr>
          <tr v-if="tags.length === 0"><td colspan="3" class="tg-empty">这本书还没有标签。</td></tr>
        </tbody>
      </table>
    </NSpin>
  </div>
</template>

<style scoped>
.tg-view { padding: var(--sp-5); overflow-y: auto; height: 100%; }
.tg-head { display: flex; align-items: flex-end; justify-content: space-between; gap: var(--sp-3); padding-bottom: var(--sp-3); border-bottom: 1px solid var(--c-border); }
.tg-title { margin: 0; font-size: var(--fs-xl); }
.tg-sub { margin: var(--sp-1) 0 0; font-size: var(--fs-sm); color: var(--c-text-muted); }
.tg-select { min-width: 220px; }

.tg-add { display: flex; flex-wrap: wrap; gap: var(--sp-2); align-items: center; margin-top: var(--sp-4); }
.tg-recalc { font-size: var(--fs-sm); color: var(--c-warning); }
.tg-recalc--done { color: var(--c-success); }
.tg-counts { font-size: var(--fs-sm); color: var(--c-text-muted); }

.tg-table { width: 100%; margin-top: var(--sp-3); font-size: var(--fs-sm); border-collapse: collapse; }
.tg-table th, .tg-table td { padding: var(--sp-2); text-align: left; border-bottom: 1px solid var(--c-border); }
.tg-table th { color: var(--c-text-muted); font-weight: 600; }
.tg-ops { display: flex; gap: var(--sp-1); }
.tg-empty { color: var(--c-text-faint); text-align: center; }
</style>