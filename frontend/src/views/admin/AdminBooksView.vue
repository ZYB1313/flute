<script setup lang="ts">
/**
 * 书籍列表页（I9）。
 *
 * 「上传新书」= 新建 space，不是往已有书里加文件
 * --------------------------------------------
 * I9 把这条写得很死：新建入口必须填书名，重名要在**提交前**校验并提示改名，
 * 绝不静默覆盖已有 space。所以这里先建书、拿到 id，再跳到该书的详情页上传 zip；
 * 往已有书增加文件只能走详情页的「新增文件」。
 *
 * 中文书名需要手填标识：slug 会进读者路由与画线的书籍分组，必须是 URL 安全的
 * ASCII。自动音译需要额外依赖（2GB 机器上不值当），随机 slug 又没法收藏，
 * 所以让运营显式填一次。
 */
import { onMounted, ref } from "vue";
import { NButton, NInput, NModal, NSpin, NTag, useMessage } from "naive-ui";
import { useRouter } from "vue-router";

import { createSpace, deleteSpace, listSpaces } from "@/api/adminConsole";
import type { SpaceRow } from "@/api/adminConsoleTypes";
import { toApiError } from "@/api/client";

const message = useMessage();
const router = useRouter();

const spaces = ref<SpaceRow[]>([]);
const loading = ref(false);
const creating = ref(false);
const draft = ref({ name: "", slug: "", description: "" });

async function refresh(): Promise<void> {
  loading.value = true;
  try {
    spaces.value = await listSpaces();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    loading.value = false;
  }
}

onMounted(refresh);

/** 提交前的重名校验：本地先拦一次，后端再拦一次（后端才是权威）。 */
function localClash(): string | null {
  const name = draft.value.name.trim();
  const slug = draft.value.slug.trim();
  if (!name) return "请填写书名";
  const hit = spaces.value.find((s) => s.name === name || (slug && s.slug === slug));
  return hit ? `已存在「${hit.name}」，请改名后再建（不会覆盖已有书籍）` : null;
}

async function onCreate(): Promise<void> {
  const clash = localClash();
  if (clash) {
    message.warning(clash);
    return;
  }
  try {
    const created = await createSpace({
      name: draft.value.name.trim(),
      slug: draft.value.slug.trim() || undefined,
      description: draft.value.description.trim() || undefined,
    });
    draft.value = { name: "", slug: "", description: "" };
    creating.value = false;
    message.success("书籍已创建，接下来上传 zip");
    await router.push({ name: "admin-book-detail", params: { spaceId: created.id } });
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

function openDetail(row: SpaceRow): void {
  void router.push({ name: "admin-book-detail", params: { spaceId: row.id } });
}

/** v1.6 需求9：删除整本书。正文不可恢复，必须二次确认；v4.7.0 起学生数据保留为未归属。 */
const deleting = ref<SpaceRow | null>(null);
const deleteBusy = ref(false);

async function onConfirmDelete(): Promise<void> {
  const row = deleting.value;
  if (!row) return;
  deleteBusy.value = true;
  try {
    await deleteSpace(row.id);
    message.success(`已删除「${row.name}」`);
    deleting.value = null;
    await refresh();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    deleteBusy.value = false;
  }
}

function mb(bytes: number): string {
  return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
}

function fmtDate(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString("zh-CN", { hour12: false }) : "从未导入";
}
</script>

<template>
  <div class="bk-view">
    <header class="bk-head">
      <div>
        <h1 class="bk-title">书籍</h1>
        <p class="bk-sub">「上传新书」会新建一本书；往已有书加文件请进入该书详情。</p>
      </div>
      <NButton type="primary" data-test="book-add" @click="creating = !creating">
        {{ creating ? "收起" : "上传新书（新建）" }}
      </NButton>
    </header>

    <section v-if="creating" class="bk-form" data-test="book-form">
      <label class="bk-field">
        <span>书名（不可与已有书重复）</span>
        <NInput v-model:value="draft.name" data-test="book-name-input" placeholder="吉林大学微积分上" />
      </label>
      <label class="bk-field">
        <span>书籍标识（URL 用，小写字母数字连字符）</span>
        <NInput v-model:value="draft.slug" data-test="book-slug-input" placeholder="jlu-calculus-1" />
      </label>
      <label class="bk-field">
        <span>简介（可空）</span>
        <NInput v-model:value="draft.description" />
      </label>
      <div class="bk-actions">
        <NButton type="primary" data-test="book-create-save" @click="onCreate">创建并上传</NButton>
      </div>
    </section>

    <NSpin :show="loading">
      <table class="bk-table">
        <thead>
          <tr>
            <th>书名</th><th>文档数</th><th>标签数</th><th>图谱节点</th>
            <th>占用</th><th>最近导入</th><th>状态</th><th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in spaces" :key="row.id" data-test="book-row">
            <td>{{ row.name }}</td>
            <td>{{ row.documents }}</td>
            <td>{{ row.tags }}</td>
            <td>{{ row.graph_nodes }}</td>
            <td>{{ mb(row.size_bytes) }}</td>
            <td>{{ fmtDate(row.last_import_at) }}</td>
            <td>
              <NTag v-if="row.is_archived" size="small" type="warning">已归档</NTag>
              <NTag v-else size="small" type="success">在用</NTag>
            </td>
            <td class="bk-ops">
              <NButton size="tiny" data-test="book-open" @click="openDetail(row)">详情</NButton>
              <NButton size="tiny" type="error" secondary data-test="book-delete" @click="deleting = row">
                删除
              </NButton>
            </td>
          </tr>
          <tr v-if="spaces.length === 0">
            <td colspan="8" class="bk-empty">还没有书籍，点右上「上传新书」。</td>
          </tr>
        </tbody>
      </table>
    </NSpin>

    <!-- v1.6 需求9：删书二次确认（不可恢复）。 -->
    <NModal
      :show="deleting !== null"
      preset="dialog"
      type="error"
      title="删除知识库"
      :content="`将永久删除「${deleting?.name ?? ''}」及其全部文档，不可恢复。学生的画线、学习记录和做题记录会保留为「未归属」，以后导入内容相近的书会自动接上。确定继续？`"
      positive-text="永久删除"
      negative-text="取消"
      :positive-button-props="{ loading: deleteBusy, type: 'error' }"
      data-test="book-delete-confirm"
      @positive-click="onConfirmDelete"
      @negative-click="deleting = null"
      @close="deleting = null"
    />
  </div>
</template>

<style scoped>
.bk-view { padding: var(--sp-5); overflow-y: auto; height: 100%; }
.bk-head { display: flex; align-items: flex-end; justify-content: space-between; gap: var(--sp-3); padding-bottom: var(--sp-3); border-bottom: 1px solid var(--c-border); }
.bk-title { margin: 0; font-size: var(--fs-xl); }
.bk-sub { margin: var(--sp-1) 0 0; font-size: var(--fs-sm); color: var(--c-text-muted); }

.bk-form { display: grid; gap: var(--sp-3); margin-top: var(--sp-4); padding: var(--sp-4); background: var(--c-bg-elev); border: 1px solid var(--c-border); border-radius: var(--r-md); }
.bk-field { display: flex; flex-direction: column; gap: var(--sp-1); font-size: var(--fs-sm); }
.bk-field > span { color: var(--c-text-muted); }
.bk-actions { display: flex; justify-content: flex-end; }

.bk-table { width: 100%; margin-top: var(--sp-3); font-size: var(--fs-sm); border-collapse: collapse; }
.bk-table th, .bk-table td { padding: var(--sp-2); text-align: left; border-bottom: 1px solid var(--c-border); white-space: nowrap; }
.bk-table th { color: var(--c-text-muted); font-weight: 600; }
.bk-empty { color: var(--c-text-faint); text-align: center; }
.bk-ops { display: flex; gap: var(--sp-1); }
</style>