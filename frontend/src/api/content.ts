/**
 * Content read endpoints (B1-B6, B9), one function per route.
 *
 * Every call here requires a signed-in user; the server decides visibility
 * from the token (F2), so the frontend never filters "forbidden" items out of
 * a list itself and never sends a space id to widen access. Hiding a menu entry
 * is a UX decision, not a control.
 */

import { apiGet, apiPatch, apiPost } from "./client";
import type {
  BacklinkOut,
  DetachedAssignResult,
  DetachedSpaceOut,
  GraphOut,
  NodeDetail,
  NodeOut,
  SearchOut,
  SpaceOut,
  SpaceTree,
  TagNodesOut,
  TagOut,
} from "./types";

/**
 * Libraries the caller may browse.
 *
 * Returns:
 *   Promise<SpaceOut[]>: ordered by the server's sort order.
 */
export function listSpaces(): Promise<SpaceOut[]> {
  return apiGet<SpaceOut[]>("/spaces");
}

/**
 * V2.0.0 T3：管理态批量删除「我自己的」自建库。
 *
 * 服务端逐个校验归属：混入他人/无主库时整批 404，绝不半删。
 *
 * Args:
 *   spaceIds: 要删除的知识库 id（1..20 个）。
 *
 * Returns:
 *   Promise<{deleted, count}>: 被删库的 id/slug/name 列表与数量。
 */
export function deleteManagedSpaces(
  spaceIds: string[],
): Promise<{ deleted: { id: string; slug: string; name: string }[]; count: number }> {
  return apiPost("/spaces/manage/delete", { space_ids: spaceIds });
}

/**
 * v4.7.0：给「我自己的」自建库改名（slug 不变，书签不受影响）。
 *
 * 服务端校验：去首尾空白、不能为空、最多 200 字、不含换行、不和自己的其它库重名、
 * 「我的笔记」不能改也不能被占用。别人的库、站长的书一律 404。
 *
 * Args:
 *   spaceId: 知识库 id。
 *   name: 新名称。
 *
 * Returns:
 *   Promise<{id, slug, name, changed}>: 服务端规范化后的名称。
 */
export function renameManagedSpace(
  spaceId: string,
  name: string,
): Promise<{ id: string; slug: string; name: string; changed: boolean }> {
  return apiPatch(`/spaces/${encodeURIComponent(spaceId)}`, { name });
}

/**
 * v4.7.0：已删除知识库留下的「未归属」学习数据（只含本人的）。
 *
 * Returns:
 *   Promise<DetachedSpaceOut[]>: 按删除时间倒序；没有待归属数据的库不出现。
 */
export function listDetachedSpaces(): Promise<DetachedSpaceOut[]> {
  return apiGet<DetachedSpaceOut[]>("/spaces/detached");
}

/**
 * v4.7.0：把一批未归属数据手动指定到某本可见的知识库。
 *
 * 学习记录、费曼会话整体搬过去；画线和题目只在新库里找到对应条目 / 题目时才搬，
 * 其余继续留在未归属里。
 */
export function assignDetachedSpace(
  detachedId: string,
  spaceId: string,
): Promise<DetachedAssignResult> {
  return apiPost<DetachedAssignResult>(
    `/spaces/detached/${encodeURIComponent(detachedId)}/assign`,
    { space_id: spaceId },
  );
}

/**
 * The full document tree of one library, as a FLAT list (B1).
 *
 * Args:
 *   slug: the space identifier.
 *
 * Returns:
 *   Promise<SpaceTree>: the space plus every visible node carrying
 *     `parent_id`. The browser assembles the hierarchy; one round trip instead
 *     of one per folder expansion (G3).
 */
export function getSpaceTree(slug: string): Promise<SpaceTree> {
  return apiGet<SpaceTree>(`/spaces/${encodeURIComponent(slug)}/tree`);
}

/**
 * One document with its markdown source (B2).
 *
 * Args:
 *   nodeId: the document id.
 *
 * Returns:
 *   Promise<NodeDetail>: body, digest, word count and properties.
 */
export function getNode(nodeId: string): Promise<NodeDetail> {
  return apiGet<NodeDetail>(`/nodes/${encodeURIComponent(nodeId)}`);
}

/**
 * Documents referencing this one (B4).
 *
 * Args:
 *   nodeId: the document being read.
 *
 * Returns:
 *   Promise<BacklinkOut[]>: newest first; already scoped by the server.
 */
export function getBacklinks(nodeId: string): Promise<BacklinkOut[]> {
  return apiGet<BacklinkOut[]>(`/nodes/${encodeURIComponent(nodeId)}/backlinks`);
}

/**
 * Tags on one document (B5).
 *
 * Args:
 *   nodeId: the document.
 *
 * Returns:
 *   Promise<string[]>: tag names, ordered.
 */
export function getNodeTags(nodeId: string): Promise<string[]> {
  return apiGet<string[]>(`/nodes/${encodeURIComponent(nodeId)}/tags`);
}

/**
 * Pin or unpin a document for the signed-in user (B1).
 *
 * Args:
 *   nodeId: the document.
 *   starred: true to pin, false to unpin.
 *
 * Returns:
 *   Promise<{node_id, starred}>: the resulting per-viewer state.
 */
export function setStar(
  nodeId: string,
  starred: boolean,
): Promise<{ node_id: string; starred: boolean }> {
  return apiPost<{ node_id: string; starred: boolean }>(
    `/nodes/${encodeURIComponent(nodeId)}/star`,
    { starred },
  );
}

/**
 * Chinese full-text search (B9).
 *
 * Args:
 *   q: the query. The server bigram-tokenises it, so continuous Chinese text
 *     matches without spaces.
 *   page: 1-based page.
 *   size: page size, clamped server-side to 100.
 *
 * Returns:
 *   Promise<SearchOut>: hits with `<mark>`-highlighted, already-escaped
 *     snippets. Sanitise with DOMPurify before injecting into the DOM.
 */
export function search(q: string, page = 1, size = 20): Promise<SearchOut> {
  return apiGet<SearchOut>("/search", { q, page, size });
}

/**
 * The tag cloud over the visible corpus (B5).
 *
 * Args:
 *   space: optional library slug (v2.0.6 需求9 book picker). When given, the
 *     cloud counts only that library's visible notes, agreeing with the tag
 *     list opened inside the same library.
 *
 * Returns:
 *   Promise<TagOut[]>: most-used first. Counts exclude anything the caller
 *     cannot see, so a hidden collection's size never leaks.
 */
export function listTags(space?: string): Promise<TagOut[]> {
  return apiGet<TagOut[]>("/tags", space ? { space } : undefined);
}

/**
 * Documents carrying one tag (B5).
 *
 * Args:
 *   tag: the exact tag name, slash-separated names included. Sent as a QUERY
 *     parameter, not a path segment: tags here are hierarchical (`数学/分析`), and
 *     a slash in a path parameter is decoded before routing, so it would split
 *     into extra segments and 404. In a query string the slash is ordinary, and
 *     axios percent-encodes the value regardless.
 *   space: optional library slug to narrow the list.
 *
 * Returns:
 *   Promise<TagNodesOut>: the tag echoed back plus its notes, already scoped by
 *     the server -- the frontend never filters a list for visibility itself.
 */
export function getTagNodes(tag: string, space?: string): Promise<TagNodesOut> {
  return apiGet<TagNodesOut>("/tags/nodes", space ? { tag, space } : { tag });
}

/**
 * Every document the caller has starred, across all libraries (B1).
 *
 * Returns:
 *   Promise<NodeOut[]>: newest star first. Notes the caller can no longer see are
 *     omitted by the server, so this never leaks titles the licence dropped.
 */
export function listStarred(): Promise<NodeOut[]> {
  return apiGet<NodeOut[]>("/stars");
}

/**
 * The link graph (B6).
 *
 * Args:
 *   limit: maximum vertex count, clamped server-side to 500.
 *   space: optional library slug; when given, the graph is confined to that
 *     book (1.1's book picker). Omitted means the whole visible vault.
 *
 * Returns:
 *   Promise<GraphOut>: degree-sized vertices and the edges between them.
 */
export function getGraph(limit = 300, space?: string): Promise<GraphOut> {
  return apiGet<GraphOut>("/graph", space ? { limit, space } : { limit });
}

/** Convenience re-export so views can type a tree row without a deep import. */
export type { NodeOut };
