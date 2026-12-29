<script setup lang="ts">
/**
 * 画线栏（I4）：书 → 章节两级分组、按书筛选、关键词过滤、批量勾选、流式导出。
 *
 * 导出为什么交给浏览器而不是 axios
 * ------------------------------
 * 后端是 StreamingResponse + 服务端游标，峰值内存与条数无关。前端若用
 * `apiGet(..., {responseType:"blob"})` 接，axios 会把整份攒成一个 Blob 再交给
 * 下载 —— 服务端省下的内存在浏览器这边又吃回去了，几万条时直接卡死标签页。
 * 所以这里造一个 `<a download>` 点一下，让浏览器边下边写盘（J1）。
 *
 * 失配条目为什么仍然显示
 * --------------------
 * I2 要求「保留数据不假装在原位」。把它们过滤掉等于让用户以为自己写的批注
 * 丢了。正确做法是标灰 + 明确写「原文已变动」，让他知道数据还在、只是找不到
 * 原来的位置了。
 */
import { computed, onMounted, ref, watch } from "vue";
import { NButton, NSpin, useMessage } from "naive-ui";
import { useRouter } from "vue-router";

import * as highlightApi from "@/api/highlights";
import EmptyState from "@/components/common/EmptyState.vue";
import { useVirtualWindow } from "@/composables/useVirtualWindow";
import { useHighlightStore } from "@/stores/highlight";
import { useReaderStore } from "@/stores/reader";
import { isNotesSlug } from "@/utils/noteText";

const store = useHighlightStore();
const reader = useReaderStore();
const router = useRouter();
const message = useMessage();

/** 正在编辑批注的条目 id；空串表示没有在编辑。 */
const editingId = ref("");
const editText = ref("");

const books = computed(() => reader.spaces);
const hasAny = computed(() => store.items.length > 0);
const selectedCount = computed(() => store.selected.size);

/**
 * 超过这个条数就切换到虚拟滚动的扁平列表（K5）。
 *
 * 为什么不总是虚拟滚动：两级分组（书 → 章节）是 I4 的硬要求，而分组标题的
 * 高度与卡片不同，混在一个固定行高的窗口里会错位。所以少量条目时保留分组
 * 视图（可读性更好），条目多到会造成卡顿时才切成扁平行 —— 此时每行自带
 * 书名与章节前缀，信息不丢，只是不再用嵌套标题承载。
 */
const VIRTUAL_THRESHOLD = 150;
const ROW_HEIGHT = 132;

const useVirtual = computed(() => store.filtered.length > VIRTUAL_THRESHOLD);
const rowCount = computed(() => store.filtered.length);
const rowHeight = computed(() => ROW_HEIGHT);
const { scroller, window: vWindow, measure } = useVirtualWindow(rowCount, rowHeight);

// 模板里 `ref="scroller"` 绑的就是它。显式在脚本侧引用一次，让 vue-tsc 认这个
// 绑定（组合式返回的 ref 直接用在模板上时会被误报未使用），同时筛选变化后
// 主动重测一次：条目数变了但容器高度没变时，ResizeObserver 不会触发。
watch(
  () => store.filtered.length,
  () => {
    if (scroller.value) requestAnimationFrame(measure);
  },
);

/** 虚拟模式下当前应渲染的行。 */
const virtualRows = computed(() =>
  useVirtual.value ? store.filtered.slice(vWindow.value.start, vWindow.value.end) : [],
);

onMounted(async () => {
  if (reader.spaces.length === 0) await reader.loadSpaces();
  await store.load();
});

// 筛选变化即时生效，不需要点「搜索」：条目已在内存里，过滤是纯计算。
watch(
  () => store.error,
  (text) => {
    if (text) message.error(text);
  },
);

function toggle(id: string): void {
  store.toggleSelect(id);
}

function onSelectAll(): void {
  if (selectedCount.value > 0 && selectedCount.value === store.filtered.length) {
    store.clearSelection();
  } else {
    store.selectAllFiltered();
  }
}

async function onBulkDelete(): Promise<void> {
  if (selectedCount.value === 0) return;
  // 二次确认：批量删除不可撤销，且勾选项可能分布在多个折叠章节里，
  // 用户未必记得自己勾了什么。
  if (!window.confirm(`确定删除勾选的 ${selectedCount.value} 条画线？此操作不可撤销。`)) return;
  const ok = await store.deleteSelected();
  if (ok) message.success("已删除");
}

async function onRemove(id: string): Promise<void> {
  if (!window.confirm("确定删除这条画线？")) return;
  const ok = await store.remove(id);
  if (ok) message.success("已删除");
}

function startEdit(id: string, current: string | null): void {
  editingId.value = id;
  editText.value = current ?? "";
}

async function saveEdit(): Promise<void> {
  const id = editingId.value;
  if (!id) return;
  const ok = await store.saveAnnotation(id, editText.value.trim());
  if (ok) {
    editingId.value = "";
    message.success("批注已保存");
  }
}

function cancelEdit(): void {
  editingId.value = "";
  editText.value = "";
}

/**
 * 导出：造一个下载链接点一下，让浏览器流式写盘。
 *
 * 有勾选就只导勾选的，否则按当前筛选条件导 —— 这与用户在屏幕上看到的一致，
 * 不会出现「筛了一本书却导出全部」。
 */
async function onExport(): Promise<void> {
  const ids = [...store.selected];
  // 笔记不允许导出，后端会略过笔记里的画线；整批都是笔记时直接说明，不给空文件。
  const rows = ids.length > 0 ? store.items.filter((i) => store.selected.has(i.id)) : store.filtered;
  if (rows.length > 0 && rows.every((i) => isNotesSlug(i.book_slug))) {
    message.info("笔记里的画线不支持导出");
    return;
  }
  let url: string;
  try {
    // v1.8：浏览器直连带不了 Authorization 头，先签发短期签名 URL 再下载。
    url = await highlightApi.signedExportUrl({
      book: store.bookFilter || undefined,
      q: store.keyword.trim() || undefined,
      ids: ids.length > 0 ? ids : undefined,
    });
  } catch (err) {
    message.error(err instanceof Error ? err.message : "导出签名失败，请稍后重试");
    return;
  }
  const link = document.createElement("a");
  link.href = url;
  link.download = "highlights.txt";
  link.rel = "noopener";
  document.body.append(link);
  link.click();
  link.remove();
  if (rows.some((i) => isNotesSlug(i.book_slug))) message.info("已导出；笔记里的画线不支持导出，没有包含在内");
}

/** 跳到原文（失配条目不跳：跳过去也找不到位置，不如留在列表里）。 */
function goToDoc(bookSlug: string, nodeId: string, status: string): void {
  if (status === "mismatch") {
    message.info("原文已变动，无法定位到原位置；批注内容仍然保留。");
    return;
  }
  void router.push({ name: "doc", params: { slug: bookSlug, nodeId } });
}

/** 时间显示成本地短格式；导出里仍是完整四要素。 */
function formatTime(iso: string | null): string {
  if (!iso) return "";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleString("zh-CN", { hour12: false });
}
</script>

<template>
  <div class="hl-view">
    <header class="hl-view__head">
      <div class="hl-view__titles">
        <h1 class="hl-view__title">我的画线</h1>
        <p class="hl-view__sub">
          共 {{ store.total }} 条<span v-if="store.filtered.length !== store.total">
            · 当前筛选 {{ store.filtered.length }} 条</span
          >
        </p>
      </div>

      <div class="hl-view__tools">
        <select v-model="store.bookFilter" data-test="hl-book-filter" class="hl-view__select">
          <option value="">全部书籍</option>
          <option v-for="b in books" :key="b.slug" :value="b.slug">{{ b.name }}</option>
        </select>
        <input
          v-model="store.keyword"
          data-test="hl-search"
          class="hl-view__search"
          type="search"
          placeholder="搜索语句或批注…"
        />
        <NButton size="small" secondary data-test="hl-export" @click="onExport">导出 txt</NButton>
      </div>
    </header>

    <div v-if="hasAny" class="hl-view__bulk">
      <button data-test="hl-select-all" class="hl-view__link" type="button" @click="onSelectAll">
        {{ selectedCount === store.filtered.length && selectedCount > 0 ? "取消全选" : "全选当前" }}
      </button>
      <span v-if="selectedCount" class="hl-view__count">已选 {{ selectedCount }} 条</span>
      <NButton
        size="tiny"
        type="error"
        secondary
        :disabled="selectedCount === 0"
        data-test="hl-bulk-delete"
        @click="onBulkDelete"
      >
        删除勾选
      </NButton>
    </div>

    <NSpin :show="store.loading">
      <div ref="scroller" class="hl-view__body">
        <EmptyState
          v-if="!hasAny && !store.loading"
          data-test="hl-empty"
          title="还没有画线"
          description="在文档里划词即可高亮或加批注；触屏长按整段可收藏。"
        />

        <!-- 大列表（K5）：只渲染视口内的行，DOM 节点数与总条数无关。
             撑高元素负责滚动条长度，渲染块用 translateY 定位。 -->
        <div
          v-if="useVirtual"
          class="hl-virtual"
          data-test="hl-virtual"
          :style="{ height: `${vWindow.totalHeight}px` }"
        >
          <div :style="{ transform: `translateY(${vWindow.offsetY}px)` }">
            <article
              v-for="row in virtualRows"
              :key="row.id"
              data-test="hl-row"
              class="hl-row hl-row--virtual"
              :class="{ 'hl-row--mismatch': row.status === 'mismatch' }"
              :style="{ height: `${ROW_HEIGHT}px` }"
            >
              <input
                data-test="hl-row-check"
                class="hl-row__check"
                type="checkbox"
                :checked="store.selected.has(row.id)"
                :aria-label="`选择：${row.highlighted_text.slice(0, 20)}`"
                @change="toggle(row.id)"
              />
              <div class="hl-row__main">
                <p class="hl-row__where">{{ row.book_name }} · {{ row.chapter_path }}</p>
                <blockquote class="hl-row__quote" @click="goToDoc(row.book_slug, row.node_id, row.status)">
                  {{ row.highlighted_text }}
                </blockquote>
                <p v-if="row.status === 'mismatch'" class="hl-row__warn">原文已变动 · 内容已保留</p>
                <p v-else-if="row.annotation" class="hl-row__note">{{ row.annotation }}</p>
              </div>
            </article>
          </div>
        </div>

        <section
          v-for="book in useVirtual ? [] : store.grouped"
          :key="book.bookSlug"
          data-test="hl-book"
          class="hl-book"
        >
          <h2 class="hl-book__name">{{ book.bookName || book.bookSlug }}</h2>

          <div v-for="chapter in book.chapters" :key="chapter.chapterPath" data-test="hl-chapter" class="hl-chapter">
            <h3 class="hl-chapter__name">{{ chapter.chapterPath || "未分章" }}</h3>

            <article
              v-for="row in chapter.items"
              :key="row.id"
              data-test="hl-row"
              class="hl-row"
              :class="{ 'hl-row--mismatch': row.status === 'mismatch', 'hl-row--pending': row.pending }"
            >
              <input
                data-test="hl-row-check"
                class="hl-row__check"
                type="checkbox"
                :checked="store.selected.has(row.id)"
                :aria-label="`选择：${row.highlighted_text.slice(0, 20)}`"
                @change="toggle(row.id)"
              />

              <div class="hl-row__main">
                <blockquote class="hl-row__quote" @click="goToDoc(book.bookSlug, row.node_id, row.status)">
                  {{ row.highlighted_text }}
                </blockquote>

                <p v-if="row.status === 'mismatch'" class="hl-row__warn">
                  原文已变动 · 无法定位到原位置，内容已保留
                </p>

                <div v-if="editingId === row.id" class="hl-row__editor">
                  <textarea v-model="editText" class="hl-row__input" rows="3" />
                  <div class="hl-row__editor-actions">
                    <NButton size="tiny" @click="cancelEdit">取消</NButton>
                    <NButton size="tiny" type="primary" data-test="hl-note-save" @click="saveEdit">
                      保存
                    </NButton>
                  </div>
                </div>
                <p v-else-if="row.annotation" class="hl-row__note">{{ row.annotation }}</p>
                <p v-else class="hl-row__note hl-row__note--empty">（无批注）</p>

                <div class="hl-row__meta">
                  <time class="hl-row__time">{{ formatTime(row.created_at) }}</time>
                  <button
                    class="hl-view__link"
                    type="button"
                    data-test="hl-note-edit"
                    @click="startEdit(row.id, row.annotation)"
                  >
                    {{ row.annotation ? "改批注" : "加批注" }}
                  </button>
                  <button
                    class="hl-view__link hl-view__link--danger"
                    type="button"
                    data-test="hl-row-delete"
                    @click="onRemove(row.id)"
                  >
                    删除
                  </button>
                </div>
              </div>
            </article>
          </div>
        </section>
      </div>
    </NSpin>
  </div>
</template>

<style scoped>
.hl-view {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  padding: var(--sp-5) var(--sp-5) 0;
}

.hl-view__head {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-3);
  align-items: flex-end;
  justify-content: space-between;
  padding-bottom: var(--sp-3);
  border-bottom: 1px solid var(--c-border);
}

.hl-view__title {
  margin: 0;
  font-size: var(--fs-xl);
}

.hl-view__sub {
  margin: var(--sp-1) 0 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.hl-view__tools {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
  align-items: center;
}

.hl-view__select,
.hl-view__search {
  height: 32px;
  padding: 0 var(--sp-2);
  font: inherit;
  font-size: var(--fs-sm);
  color: var(--c-text);
  background: var(--c-bg-elev);
  border: 1px solid transparent;
  border-radius: var(--r-sm);
  box-shadow: var(--nm-inset-sm);
}

.hl-view__search {
  min-width: 200px;
}

.hl-view__search:focus,
.hl-view__select:focus {
  border-color: var(--c-accent);
  outline: none;
}

.hl-view__bulk {
  display: flex;
  gap: var(--sp-3);
  align-items: center;
  padding: var(--sp-2) 0;
}

.hl-view__count {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.hl-view__link {
  padding: 0;
  font: inherit;
  font-size: var(--fs-sm);
  color: var(--c-accent);
  cursor: pointer;
  background: none;
  border: none;
}

.hl-view__link--danger {
  color: var(--c-danger);
}

/* v1.6 需求4：NSpin 的容器/内容层默认没有 flex 高度传递，高度链在这里
   断裂 → body 按内容长高、被外层 overflow:hidden 裁掉，平板上无法下滑。
   把两层都贯通成 flex 列（与 LearningView 看板同款修法）。 */
.hl-view :deep(.n-spin-container) {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.hl-view :deep(.n-spin-content) {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

/* 页面本身不滚（base.css 把 body 锁住了），滚动区在这里。 */
.hl-view__body {
  flex: 1;
  min-height: 0;
  padding-bottom: var(--sp-6);
  overflow-y: auto;
}

.hl-book {
  margin-top: var(--sp-5);
}

.hl-book__name {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-lg);
  color: var(--c-text);
}

.hl-chapter {
  margin-bottom: var(--sp-4);
  padding-left: var(--sp-3);
  border-left: 2px solid var(--c-border);
}

.hl-chapter__name {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--c-text-muted);
}

.hl-row {
  display: flex;
  gap: var(--sp-2);
  padding: var(--sp-3);
  margin-bottom: var(--sp-2);
  background: var(--c-bg-elev);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-md);
  box-shadow: var(--nm-raised);
}

.hl-row--mismatch {
  background: var(--c-bg-sunken);
  border-style: dashed;
  box-shadow: var(--nm-inset-sm);
}

.hl-row--mismatch .hl-row__quote {
  color: var(--c-text-faint);
}

.hl-row--pending {
  opacity: 0.6;
}

/* 虚拟滚动（K5）：撑高元素相对定位，渲染块绝对定位后用 translateY 摆放。 */
.hl-virtual {
  position: relative;
  width: 100%;
}

.hl-virtual > div {
  position: absolute;
  top: 0;
  left: 0;
  width: 100%;
  will-change: transform;
}

/* 固定行高是窗口化正确的前提：摘要夹到两行，超长也不会把行撑高。 */
.hl-row--virtual {
  box-sizing: border-box;
  overflow: hidden;
}

.hl-row--virtual .hl-row__quote,
.hl-row--virtual .hl-row__note {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  overflow: hidden;
}

.hl-row__where {
  margin: 0 0 var(--sp-1);
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.hl-row__check {
  margin-top: 4px;
  accent-color: var(--c-accent);
  cursor: pointer;
  flex: none;
}

.hl-row__main {
  flex: 1;
  min-width: 0;
}

.hl-row__quote {
  padding-left: var(--sp-3);
  margin: 0;
  font-size: var(--fs-md);
  line-height: 1.7;
  color: var(--c-text);
  cursor: pointer;
  border-left: 3px solid var(--c-mark);
}

.hl-row__warn {
  margin: var(--sp-2) 0 0;
  font-size: var(--fs-xs);
  color: var(--c-warning);
}

.hl-row__note {
  margin: var(--sp-2) 0 0;
  font-size: var(--fs-sm);
  line-height: 1.7;
  color: var(--c-text-muted);
  white-space: pre-wrap;
}

.hl-row__note--empty {
  color: var(--c-text-faint);
}

.hl-row__editor {
  margin-top: var(--sp-2);
}

.hl-row__input {
  width: 100%;
  padding: var(--sp-2);
  font: inherit;
  font-size: var(--fs-sm);
  color: var(--c-text);
  resize: vertical;
  background: var(--c-bg);
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
}

.hl-row__editor-actions {
  display: flex;
  gap: var(--sp-2);
  justify-content: flex-end;
  margin-top: var(--sp-2);
}

.hl-row__meta {
  display: flex;
  gap: var(--sp-3);
  align-items: center;
  margin-top: var(--sp-2);
}

.hl-row__time {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

@media (max-width: 720px) {
  .hl-view {
    padding: var(--sp-3) var(--sp-3) 0;
  }

  .hl-view__tools {
    width: 100%;
  }

  .hl-view__search {
    flex: 1;
    min-width: 0;
  }
}
</style>