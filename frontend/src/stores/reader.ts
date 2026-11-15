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
    const sortRec = (list: TreeNode[]): void => {
      list.sort((a, b) => {
        const af = a.kind === "folder" ? 0 : 1;
        const bf = b.kind === "folder" ? 0 : 1;
        if (af !== bf) return af - bf;
        return a.raw.sort_order - b.raw.sort_order;
      });
      for (const item of list) {
        if (item.children.length) sortRec(item.children);
      }
    };
    sortRec(roots);
    return roots;
  });

  /** Ids of every folder, used to auto-expand the tree on first load. */
  const folderKeys = computed<string[]>(() =>
    flatNodes.value.filter((n) => n.kind === "folder").map((n) => n.id),
  );

  async function loadSpaces(): Promise<void> {
    spacesLoading.value = true;
    error.value = null;
    try {
      spaces.value = await contentApi.listSpaces();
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
      currentSpace.value = payload.space;
      flatNodes.value = payload.nodes;
      // Expand the top level by default; deep folders stay collapsed so a large
      // vault does not open as an unreadable wall.
      if (expandedKeys.value.length === 0) {
        expandedKeys.value = payload.nodes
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
      backlinks.value = links;
      docTags.value = tagList;
    } catch (err) {
      doc.value = null;
      error.value = toApiError(err).message;
    } finally {
      docLoading.value = false;
    }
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

  async function loadTags(): Promise<void> {
    try {
      tags.value = await contentApi.listTags();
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
    toggleStar,
    loadTags,
    clearDoc,
  };
});
