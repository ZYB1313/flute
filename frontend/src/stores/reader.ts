/**
 * Reader state: the document tree, the open document, and its satellites.
 *
 * One store rather than several because the pieces are always loaded together
 * and always invalidated together -- opening a space re-reads the tree, and
 * opening a document re-reads body + backlinks + tags. Splitting them would
 * mean coordinating three stores' loading flags for one user gesture.
 *
 * The tree arrives FLAT from the server (B1) and is assembled here into a
 * hierarchy the Naive UI tree component can render. Assembling on the client
 * is what keeps a 5 000-node vault to one request instead of one per folder
 * expansion (G3).
 */

import { defineStore } from "pinia";
import { computed, ref } from "vue";

import { toApiError } from "@/api/client";
import * as contentApi from "@/api/content";
import type {
  BacklinkOut,
  NodeDetail,
  NodeOut,
  SpaceOut,
  TagOut,
} from "@/api/types";

/** A `NodeOut` plus assembled children, for the tree component. */
export interface TreeNode {
  key: string;
  title: string;
  kind: NodeOut["kind"];
  isStarred: boolean;
  backlinkCount: number;
  raw: NodeOut;
  children: TreeNode[];
}

/** v1.6 需求13：合成文件夹的固定 key（不来自服务端，revealNode 特判）。 */
export const STUDY_GUIDE_KEY = "__study_guide__";

const GUIDE_TITLE_RE = /学习地图|学习路径|看板|dashboard|错因|易错|快速参考|内容地图|篇幅|来源核验/i;
const TEST_TITLE_RE = /组卷|自测|测试卷|试卷|习题|测验/i;

/**
 * 把导引类节点归入置顶《学习导引》合成文件夹（v1.6 需求13 保留部分）。
 *
 * 判定按标题/路径模式（这些节点在服务端仍是普通 md，没有专用 kind）：
 * 00-Dashboard 文件夹整棵归学习导引。文件夹置顶、默认折叠（loadTree 不把
 * 它加进 expandedKeys），正文排在其后。
 *
 * 测试类笔记**不再**单独合成《测试题》文件夹置顶——它们留在原章节，
 * 由 sortRec 在每一层排序时置底（见 tree computed）。
 *
 * @param roots 排序后的根节点列表。
 * @returns 归组后的根列表。
 */
function groupStudyFolders(roots: TreeNode[]): TreeNode[] {
  const guide: TreeNode[] = [];
  const rest: TreeNode[] = [];
  for (const node of roots) {
    const path = node.raw.path ?? "";
    const title = node.title;
    const isDashboard = node.kind === "folder" && /00-Dashboard/i.test(path);
    if (isDashboard || GUIDE_TITLE_RE.test(title)) {
      guide.push(node);
    } else {
      rest.push(node);
    }
  }
  if (!guide.length) return roots;
  const synthetic = (key: string, title: string, children: TreeNode[]): TreeNode => ({
    key,
    title,
    kind: "folder",
    isStarred: false,
    backlinkCount: 0,
    raw: {
      id: key,
      title,
      kind: "folder",
      path: key,
      parent_id: null,
      sort_order: -1,
      is_starred: false,
      backlink_count: 0,
      published_status: "published",
    } as unknown as NodeOut,
    children,
  });
  const out: TreeNode[] = [];
  if (guide.length) out.push(synthetic(STUDY_GUIDE_KEY, "学习导引", guide));
  return [...out, ...rest];
}

export const useReaderStore = defineStore("reader", () => {
  const spaces = ref<SpaceOut[]>([]);
  const currentSpaceSlug = ref<string | null>(null);
  const currentSpace = ref<SpaceOut | null>(null);
  /** Flat list exactly as the server sent it; the tree is derived. */
  const flatNodes = ref<NodeOut[]>([]);

  const doc = ref<NodeDetail | null>(null);
  const backlinks = ref<BacklinkOut[]>([]);
  const docTags = ref<string[]>([]);

  const tags = ref<TagOut[]>([]);

  const treeLoading = ref(false);
  const docLoading = ref(false);
  const spacesLoading = ref(false);
  const error = ref<string | null>(null);

  /** Keys of tree folders the user has expanded, so a re-render keeps state. */
  const expandedKeys = ref<string[]>([]);
  /** Id of the document currently open, for tree row highlighting. */
  const activeNodeId = ref<string | null>(null);

  /**
   * Assemble the flat node list into a folder-first tree.
   *
   * Orphan safety: a node whose `parent_id` names a folder absent from the
   * visible set (filtered out by F2) is hoisted to the root rather than
   * dropped, so a permission change can never make documents silently vanish
   * from the tree.
   */
  const tree = computed<TreeNode[]>(() => {
    const byId = new Map<string, TreeNode>();
    for (const n of flatNodes.value) {
      byId.set(n.id, {
        key: n.id,
        title: n.title,
        kind: n.kind,
        isStarred: n.is_starred,
        backlinkCount: n.backlink_count,
        raw: n,
        children: [],
      });
    }
    const roots: TreeNode[] = [];
    for (const n of flatNodes.value) {
      // 笔记里上传的图片以内容摘要命名，列进目录只是一串乱码。
      if (n.kind === "asset" && /^assets\/[0-9a-f]{32}\./.test(n.path)) continue;
      const node = byId.get(n.id) as TreeNode;
      const parent = n.parent_id ? byId.get(n.parent_id) : undefined;
      if (parent) {
        parent.children.push(node);
      } else {
        roots.push(node);
      }
    }
    // Stable order: folders first, then by the server's sort order, matching
    // what list_nodes already returns so the client does not re-sort bodies.
    // 测试类笔记（组卷/自测/试卷…）在**每一层**都排到该层内容最后：
    // 每章的题目/测试放在章内末尾，不再抽去置顶合成文件夹。
    const sortRec = (list: TreeNode[]): void => {
      list.sort((a, b) => {
        const af = a.kind === "folder" ? 0 : 1;
        const bf = b.kind === "folder" ? 0 : 1;
        if (af !== bf) return af - bf;
        const at = af === 1 && TEST_TITLE_RE.test(a.title) ? 1 : 0;
        const bt = bf === 1 && TEST_TITLE_RE.test(b.title) ? 1 : 0;
        if (at !== bt) return at - bt;
        return a.raw.sort_order - b.raw.sort_order;
      });
      for (const item of list) {
        if (item.children.length) sortRec(item.children);
      }
    };
    sortRec(roots);
    return groupStudyFolders(roots);
  });

  /** Ids of every folder, used to auto-expand the tree on first load. */
  const folderKeys = computed<string[]>(() =>
    flatNodes.value.filter((n) => n.kind === "folder").map((n) => n.id),
  );

  async function loadSpaces(): Promise<void> {
    spacesLoading.value = true;
    error.value = null;
    try {
      // 信封 data 可能为 null（库初始态/接口异常），unwrap 的 as T 会放行，
      // 这里必须兜底成数组，否则首页读 .length 直接白屏（2026-12-02 线上事故）。
      const list = await contentApi.listSpaces();
      spaces.value = Array.isArray(list) ? list : [];
    } catch (err) {
      error.value = toApiError(err).message;
      spaces.value = [];
    } finally {
      spacesLoading.value = false;
    }
  }

  /**
   * Load one library's tree (B1).
   *
   * Args:
   *   slug: the space identifier.
   */
  async function loadTree(slug: string): Promise<void> {
    treeLoading.value = true;
    error.value = null;
    try {
      const payload = await contentApi.getSpaceTree(slug);
      currentSpaceSlug.value = slug;
      // payload 或其 nodes 可能为 null/undefined：一律兜底，派生的 tree/folderKeys
      // 与侧栏都读 flatNodes，一处兜底全链路安全。
      currentSpace.value = payload?.space ?? null;
      flatNodes.value = Array.isArray(payload?.nodes) ? payload.nodes : [];
      // Expand the top level by default; deep folders stay collapsed so a large
      // vault does not open as an unreadable wall.
      if (expandedKeys.value.length === 0) {
        expandedKeys.value = flatNodes.value
          .filter((n) => n.kind === "folder" && n.parent_id === null)
          .map((n) => n.id);
      }
    } catch (err) {
      error.value = toApiError(err).message;
      flatNodes.value = [];
      currentSpace.value = null;
    } finally {
      treeLoading.value = false;
    }
  }

  /**
   * 一本书在别处改过（我的笔记）：忘掉缓存，下次打开时重新取目录与正文。
   *
   * Args:
   *   slug: 改过的那本书；不是当前这本就不用管。
   */
  function forgetSpace(slug: string | null): void {
    if (!slug || slug !== currentSpaceSlug.value) return;
    currentSpaceSlug.value = null;
    activeNodeId.value = null;
  }

  /**
   * Open a document and load its body, backlinks and tags together (B2/B4/B5).
   *
   * The three reads fire in parallel: they are independent, and serialising
   * them would triple the perceived latency of every click in the tree.
   *
   * Args:
   *   nodeId: the document to open.
   */
  async function openDoc(nodeId: string): Promise<void> {
    docLoading.value = true;
    error.value = null;
    activeNodeId.value = nodeId;
    // Reset satellites immediately so a slow load never shows the previous
    // document's backlinks under a new title.
    backlinks.value = [];
    docTags.value = [];
    try {
      const [detail, links, tagList] = await Promise.all([
        contentApi.getNode(nodeId),
        contentApi.getBacklinks(nodeId).catch(() => [] as BacklinkOut[]),
        contentApi.getNodeTags(nodeId).catch(() => [] as string[]),
      ]);
      doc.value = detail;
      // resolve 出 null 时 catch 不到，赋值处兜底成空数组。
      backlinks.value = Array.isArray(links) ? links : [];
      docTags.value = Array.isArray(tagList) ? tagList : [];
    } catch (err) {
      doc.value = null;
      error.value = toApiError(err).message;
    } finally {
      docLoading.value = false;
    }
  }

  /**
   * 展开某篇文档的所有祖先文件夹，让它在目录树里可见。
   *
   * 为什么需要：树默认只展开顶层文件夹，深层文档所在的文件夹是收起的。
   * 用户从收藏、搜索结果或直链打开一篇深层文档时，树上根本看不到那一行，
   * 「我现在读到哪了」就断了。
   *
   * 只**追加**展开项、不重置已有展开：用户手动展开的分支不该被这次定位收掉。
   *
   * Args:
   *   nodeId: 目标文档 id。
   * Returns:
   *   本次新增展开的文件夹 id 列表，供调用方判断是否需要滚动。
   */
  function revealNode(nodeId: string): string[] {
    const byId = new Map(flatNodes.value.map((n) => [n.id, n]));
    const ancestors: string[] = [];
    // v1.6 需求13：被归入《学习导引》的根节点，定位时要把该文件夹展开。
    // 测试类笔记留在原章节（章内置底），只沿真实 parent_id 上溯即可。
    const target = byId.get(nodeId);
    if (target && target.parent_id === null) {
      const path = target.path ?? "";
      if (/00-Dashboard/i.test(path) || GUIDE_TITLE_RE.test(target.title)) {
        ancestors.push(STUDY_GUIDE_KEY);
      }
    }
    let cursor = byId.get(nodeId);
    // 沿 parent_id 上溯。用 seen 防御环形父子关系导致的死循环 —— 数据正常
    // 时不会发生，但一次脏数据不该把整个页面卡死。
    const seen = new Set<string>();
    while (cursor?.parent_id && !seen.has(cursor.parent_id)) {
      seen.add(cursor.parent_id);
      const parent = byId.get(cursor.parent_id);
      if (!parent) break;
      if (parent.kind === "folder") ancestors.push(parent.id);
      cursor = parent;
    }
    const missing = ancestors.filter((k) => !expandedKeys.value.includes(k));
    if (missing.length) {
      expandedKeys.value = [...expandedKeys.value, ...missing];
    }
    return missing;
  }

  /**
   * Toggle a document's star, updating both the doc and the tree row (B1).
   *
   * Args:
   *   nodeId: the document.
   *   starred: the desired state.
   */
  async function toggleStar(nodeId: string, starred: boolean): Promise<void> {
    try {
      const out = await contentApi.setStar(nodeId, starred);
      const flat = flatNodes.value.find((n) => n.id === nodeId);
      if (flat) {
        flat.is_starred = out.starred;
      }
      if (doc.value && doc.value.id === nodeId) {
        doc.value.is_starred = out.starred;
      }
    } catch (err) {
      error.value = toApiError(err).message;
    }
  }

  /**
   * Load the tag cloud (B5).
   *
   * Args:
   *   space: optional library slug (v2.0.6 需求9). The server narrows the
   *     counts; the frontend never filters visibility itself.
   */
  async function loadTags(space?: string): Promise<void> {
    try {
      const list = await contentApi.listTags(space);
      tags.value = Array.isArray(list) ? list : [];
    } catch (err) {
      error.value = toApiError(err).message;
      tags.value = [];
    }
  }

  /** Forget the open document, e.g. when switching libraries. */
  function clearDoc(): void {
    doc.value = null;
    backlinks.value = [];
    docTags.value = [];
    activeNodeId.value = null;
  }

  return {
    spaces,
    currentSpaceSlug,
    currentSpace,
    flatNodes,
    tree,
    folderKeys,
    doc,
    backlinks,
    docTags,
    tags,
    treeLoading,
    docLoading,
    spacesLoading,
    error,
    expandedKeys,
    activeNodeId,
    loadSpaces,
    loadTree,
    openDoc,
    revealNode,
    toggleStar,
    loadTags,
    clearDoc,
    forgetSpace,
  };
});
