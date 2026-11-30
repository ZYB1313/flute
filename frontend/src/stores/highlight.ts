/**
 * 画线与批注的状态机（I1 / I2 / I4）。
 *
 * 乐观更新为什么必须是「先上屏后请求」
 * ----------------------------------
 * K1 与 I1 都写死了「选中即高亮」。先 await 后端再 push 的写法在正常网络下
 * 看不出区别，但断网或后端 500 时用户什么都看不到，也得不到失败提示 ——
 * 那正是乐观更新要解决的场景。所以 :func:`create` 的顺序是：
 * 造临时项 → 立即入列 → 发请求 → 成功换真实 id / 失败移除并写 error。
 *
 * 临时 id 用 `tmp-` 前缀而不是随机 UUID：上报回找结果与导出都必须**排除**
 * 尚未落库的项，前缀让这个判断在任何地方都是同一个写法，不会漏。
 *
 * 为什么 store 不调 useMessage
 * ---------------------------
 * 与 ai/feynman 两个 store 一致：store 只写 `error`，由视图层 toast。
 * store 里弹 toast 会让它在测试与非组件上下文里炸掉，也会让同一次失败
 * 在多个订阅者处重复弹窗。
 */
import { defineStore } from "pinia";
import { computed, ref } from "vue";

import * as highlightApi from "@/api/highlights";
import { toApiError } from "@/api/client";
import type { AnnotationCounts, HighlightColor, HighlightItem } from "@/api/types";

/** 建画线时视图层给出的草稿（camelCase，与选区计算结果一致）。 */
export interface HighlightDraft {
  nodeId: string;
  anchorText: string;
  contextBefore: string;
  contextAfter: string;
  highlightedText: string;
  annotation?: string | null;
  /** v1.6 需求6：荧光笔颜色，缺省 yellow。 */
  color?: HighlightColor;
}

/** 画线栏第二级：一个章节下的条目。 */
export interface ChapterGroup {
  chapterPath: string;
  items: HighlightItem[];
}

/** 画线栏第一级：一本书下的若干章节。 */
export interface BookGroup {
  bookSlug: string;
  bookName: string;
  chapters: ChapterGroup[];
}

/** 乐观项 id 的前缀；所有「是否已落库」的判断都认它。 */
const TEMP_PREFIX = "tmp-";

/** 判断一条画线是否还只是本地乐观项。 */
export function isPending(item: HighlightItem): boolean {
  return item.pending === true || item.id.startsWith(TEMP_PREFIX);
}

export const useHighlightStore = defineStore("highlight", () => {
  const items = ref<HighlightItem[]>([]);
  const total = ref(0);
  const loading = ref(false);
  const error = ref<string | null>(null);
  const annotationCounts = ref<AnnotationCounts>({});

  /** 画线栏筛选：书 slug，空串表示全部。 */
  const bookFilter = ref("");
  /** 画线栏关键词，同时匹配语句与批注。 */
  const keyword = ref("");
  /** 批量勾选的 id 集合。 */
  const selected = ref<Set<string>>(new Set());

  /**
   * 关键词与书筛选后的可见条目。
   *
   * 失配项**默认仍然显示**：I2 要求「保留数据不假装在原位」，把它们藏起来
   * 等于让用户以为自己写的批注丢了。标灰是展示层的事，不是过滤掉的理由。
   */
  const filtered = computed<HighlightItem[]>(() => {
    const kw = keyword.value.trim().toLowerCase();
    return items.value.filter((item) => {
      if (bookFilter.value && item.book_slug !== bookFilter.value) return false;
      if (!kw) return true;
      return (
        item.highlighted_text.toLowerCase().includes(kw) ||
        (item.annotation ?? "").toLowerCase().includes(kw)
      );
    });
  });

  /**
   * 「书 → 章节」两级分组（I4）。
   *
   * 用 Map 保序而不是先 sort 再 reduce：条目已按时间倒序 arriving，
   * 分组只需保持首次出现顺序，排序会打乱用户刚建立的时间感。
   */
  const grouped = computed<BookGroup[]>(() => {
    const books = new Map<string, BookGroup>();
    for (const item of filtered.value) {
      let book = books.get(item.book_slug);
      if (!book) {
        book = { bookSlug: item.book_slug, bookName: item.book_name, chapters: [] };
        books.set(item.book_slug, book);
      }
      let chapter = book.chapters.find((c) => c.chapterPath === item.chapter_path);
      if (!chapter) {
        chapter = { chapterPath: item.chapter_path, items: [] };
        book.chapters.push(chapter);
      }
      chapter.items.push(item);
    }
    return [...books.values()];
  });

  /** 拉取画线栏数据。 */
  async function load(params: { book?: string; q?: string } = {}): Promise<void> {
    loading.value = true;
    error.value = null;
    try {
      const data = await highlightApi.list({ book: params.book, q: params.q });
      items.value = data.items;
      total.value = data.total;
    } catch (err) {
      error.value = toApiError(err).message;
    } finally {
      loading.value = false;
    }
  }

  /**
   * 新建画线（I1 乐观更新 / I5 整段收藏）。
   *
   * @param slug 当前书 slug。
   * @param draft 选区算出的锚点四要素与批注。
   * @returns 落库后的条目；失败返回 null（错误已写进 error）。
   */
  async function create(slug: string, draft: HighlightDraft): Promise<HighlightItem | null> {
    const tempId = `${TEMP_PREFIX}${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    const optimistic: HighlightItem = {
      id: tempId,
      node_id: draft.nodeId,
      space_id: "",
      book_slug: slug,
      book_name: "",
      chapter_path: "",
      anchor_text: draft.anchorText,
      context_before: draft.contextBefore,
      context_after: draft.contextAfter,
      highlighted_text: draft.highlightedText,
      annotation: draft.annotation ?? null,
      color: draft.color ?? "yellow",
      status: "active",
      created_at: new Date().toISOString(),
      pending: true,
    };
    // 先上屏。这一行的位置就是「乐观」与「假乐观」的全部区别。
    items.value = [optimistic, ...items.value];
    error.value = null;

    try {
      const saved = await highlightApi.create(slug, draft.nodeId, {
        anchor_text: draft.anchorText,
        context_before: draft.contextBefore,
        context_after: draft.contextAfter,
        highlighted_text: draft.highlightedText,
        annotation: draft.annotation ?? null,
        color: draft.color ?? "yellow",
      });
      // 显式写 pending:false，而不是依赖服务端「不带这个字段」。
      // 服务端契约里没有 pending，缺字段读出来是 undefined；渲染层若用
      // `item.pending === false` 判断已落库就会永远为假，高亮一直显示成
      // 半透明的待确认态。
      const confirmed: HighlightItem = { ...saved, pending: false };
      items.value = items.value.map((item) => (item.id === tempId ? confirmed : item));
      return confirmed;
    } catch (err) {
      // 回滚只撤自己那条：并发画线时别人的乐观项可能也在列表里。
      items.value = items.value.filter((item) => item.id !== tempId);
      error.value = toApiError(err).message;
      return null;
    }
  }

  /** 保存批注（I1）。失败保留原文，不把用户写的字丢掉。 */
  async function saveAnnotation(id: string, annotation: string): Promise<boolean> {
    const previous = items.value.find((item) => item.id === id);
    if (!previous) return false;
    error.value = null;
    try {
      await highlightApi.patch(id, annotation);
      items.value = items.value.map((item) =>
        item.id === id ? { ...item, annotation } : item,
      );
      return true;
    } catch (err) {
      error.value = toApiError(err).message;
      return false;
    }
  }

  /** 删一条画线。 */
  async function remove(id: string): Promise<boolean> {
    error.value = null;
    try {
      await highlightApi.remove(id);
      items.value = items.value.filter((item) => item.id !== id);
      selected.value.delete(id);
      return true;
    } catch (err) {
      error.value = toApiError(err).message;
      return false;
    }
  }

  /** 切换一条的勾选状态。 */
  function toggleSelect(id: string): void {
    const next = new Set(selected.value);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    selected.value = next;
  }

  /**
   * 全选**当前筛选结果**。
   *
   * 不是全选整库：用户筛出一本书后点全选，期望的是「这一本」，
   * 把其他书的画线也勾上会让紧接着的批量删除删掉他没看见的东西。
   */
  function selectAllFiltered(): void {
    selected.value = new Set(filtered.value.map((item) => item.id));
  }

  /** 清空勾选。 */
  function clearSelection(): void {
    selected.value = new Set();
  }

  /** 批量删除勾选项（I4）。乐观移除，失败整批还原。 */
  async function deleteSelected(): Promise<boolean> {
    const ids = [...selected.value].filter((id) => !id.startsWith(TEMP_PREFIX));
    if (ids.length === 0) return true;
    const snapshot = items.value;
    const snapshotSelection = selected.value;
    items.value = items.value.filter((item) => !ids.includes(item.id));
    selected.value = new Set();
    error.value = null;
    try {
      await highlightApi.bulkDelete(ids);
      return true;
    } catch (err) {
      items.value = snapshot;
      selected.value = snapshotSelection;
      error.value = toApiError(err).message;
      return false;
    }
  }

  /**
   * 本地记录回找结果（I2）。只改 status，其余字段一律不动。
   *
   * @param results 一批 `{id, status}`。
   */
  function markResolution(results: { id: string; status: "active" | "mismatch" }[]): void {
    const byId = new Map(results.map((r) => [r.id, r.status]));
    items.value = items.value.map((item) => {
      const next = byId.get(item.id);
      return next && next !== item.status ? { ...item, status: next } : item;
    });
  }

  /**
   * 上报回找结果，只报**真的变了**的那些。
   *
   * 每次打开文档都全量上报会把「读一篇文档」变成一次几十行的写库，
   * 而绝大多数时候什么都没变。
   *
   * @param results 本地判定结果。
   */
  async function reportResolution(
    results: { id: string; status: "active" | "mismatch" }[],
  ): Promise<void> {
    const current = new Map(items.value.map((item) => [item.id, item.status]));
    const changed = results.filter(
      (r) => !r.id.startsWith(TEMP_PREFIX) && current.has(r.id) && current.get(r.id) !== r.status,
    );
    markResolution(results);
    if (changed.length === 0) return;
    try {
      await highlightApi.resolve({ results: changed });
    } catch (err) {
      error.value = toApiError(err).message;
    }
  }

  /** 拉取当前书的批注条数徽标（I1）。 */
  async function loadCounts(slug: string): Promise<void> {
    try {
      annotationCounts.value = await highlightApi.counts(slug);
    } catch (err) {
      error.value = toApiError(err).message;
    }
  }

  /** 换书、换账号或登出时清空，避免上一位读者的画线留在内存里。 */
  function reset(): void {
    items.value = [];
    total.value = 0;
    selected.value = new Set();
    annotationCounts.value = {};
    error.value = null;
    bookFilter.value = "";
    keyword.value = "";
  }

  return {
    items,
    total,
    loading,
    error,
    annotationCounts,
    bookFilter,
    keyword,
    selected,
    filtered,
    grouped,
    load,
    create,
    saveAnnotation,
    remove,
    toggleSelect,
    selectAllFiltered,
    clearSelection,
    deleteSelected,
    markResolution,
    reportResolution,
    loadCounts,
    reset,
  };
});